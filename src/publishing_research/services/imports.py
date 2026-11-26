"""CSV imports. An import saves everything in a file, or nothing at all."""

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from publishing_research.agents.keywords.intent import classify_intent
from publishing_research.db.database import Database
from publishing_research.db.repositories.evidence import EvidenceRepository
from publishing_research.db.repositories.imports import ImportRepository
from publishing_research.db.repositories.keywords import KeywordRepository
from publishing_research.db.repositories.runs import RunRepository
from publishing_research.domain.base import CountryCode, parse_iso_date
from publishing_research.domain.enums import (
    CollectionMethod,
    ImportType,
    KeywordOrigin,
    MetricKind,
    ProjectStatus,
    ResearchAgent,
    SourceType,
)
from publishing_research.domain.evidence import EvidenceCreate, SourceCreate
from publishing_research.domain.imports import (
    IDENTIFYING_REASONS,
    ImportBatch,
    ImportProvenance,
    ImportSourceDetails,
    ImportSummary,
    ParsedImport,
    Reason,
    SyntheticReason,
)
from publishing_research.domain.keyword import KeywordCreate, keyword_key
from publishing_research.domain.metrics import (
    METRIC_UNITS,
    SEARCH_VOLUME_SOURCE_TYPES,
    is_google_trends_source,
    metric_link_problem,
)
from publishing_research.domain.project import Project
from publishing_research.domain.provenance import (
    SHIPPED_SAMPLE_FINGERPRINTS,
    conflict_message,
    content_fingerprint,
    figures_fingerprint,
    google_trends_conflict,
    points_of,
)
from publishing_research.domain.retraction import SourceRecord
from publishing_research.errors import (
    DatabaseError,
    DuplicateError,
    ImportRejectedError,
    InputError,
    RowError,
)
from publishing_research.providers.csv_table import CsvFile, read_csv_file, read_table
from publishing_research.providers.google_trends import parse_google_trends
from publishing_research.providers.keyword_metrics import parse_keyword_metrics
from publishing_research.providers.trends_check import TrendsCheck, check_export
from publishing_research.services.evidence import add_source_in, source_records_in
from publishing_research.services.keywords import ensure_seed_keywords
from publishing_research.services.projects import require_project

logger = logging.getLogger(__name__)

Parser = Callable[[CsvFile, SourceCreate], ParsedImport]


_REASON: TypeAdapter[str] = TypeAdapter(Reason)
_METRIC_OF = {
    ImportType.KEYWORD_METRICS: MetricKind.SEARCH_VOLUME,
    ImportType.GOOGLE_TRENDS: MetricKind.RELATIVE_INTEREST,
}


@dataclass(frozen=True)
class ImportRecord:
    batch: ImportBatch
    source_record: SourceRecord
    # None for batches saved before provenance was recorded; it is never filled in later.
    provenance: ImportProvenance | None

    @property
    def metric_type(self) -> MetricKind:
        return _METRIC_OF[self.batch.import_type]


@dataclass(frozen=True)
class _Choices:
    """What the user explicitly decided for one import."""

    same_content_reason: str | None = None
    history_override_reason: str | None = None
    confirm_sample_history: bool = False
    declare_synthetic: bool = False


def _choices(
    same_content_reason: str | None,
    history_override_reason: str | None,
    confirm_sample_history: bool,
    declare_synthetic: bool,
) -> _Choices:
    if history_override_reason is not None:
        history_override_reason = history_override_reason.strip()
        if not history_override_reason:
            raise InputError("--override-sample-history needs a non-empty explanation")
        history_override_reason = _REASON.validate_python(history_override_reason)
    if confirm_sample_history and declare_synthetic:
        raise InputError(
            "Use either --confirm-sample-history (origin not identified) or "
            "--declare-synthetic (the data is synthetic), not both"
        )
    return _Choices(
        (same_content_reason or "").strip() or None,
        history_override_reason,
        confirm_sample_history,
        declare_synthetic,
    )


@dataclass(frozen=True)
class _ContentCheck:
    same_content: tuple[int, ...]  # active batches of this project holding the same data
    relabelled: tuple[int, ...]  # same figures, different classification or method note
    history_matches: tuple[int, ...] = ()  # sample-project batches being overridden
    identified_earlier: bool = False  # sample import of figures already identified
    held_by_real: tuple[int, ...] = ()  # sample import of figures a real project holds


def _check_target(connection: sqlite3.Connection, project_id: int, file: CsvFile) -> Project:
    project = require_project(connection, project_id)
    if project.status is ProjectStatus.ARCHIVED:
        raise InputError(f"Project {project_id} is archived; restore it before importing")
    if file.is_synthetic and not project.is_sample:
        raise InputError(
            "This file is marked as synthetic sample data. It can only be imported "
            "into a sample project. No option overrides this."
        )
    earlier = ImportRepository(connection).find_active_duplicate(project_id, file.checksum)
    if earlier is not None:
        raise DuplicateError(
            f"This file was already imported into project {project_id} as batch {earlier.id} "
            f"(source {earlier.source_id}). To import it again, retract that source first."
        )
    return project


class _Fingerprints:
    """Fingerprints of one parsed file, computed once and before the write lock."""

    def __init__(self, import_type: ImportType, parsed: ParsedImport, country: str) -> None:
        self.import_type = import_type
        self.kind = _METRIC_OF[import_type]
        self.parsed = parsed
        self._points = points_of(parsed, country)
        self.figures = figures_fingerprint(self.kind, self._points)
        self.content = content_fingerprint(self.kind, self._points)

    @cached_property
    def numeric(self) -> tuple[str, str]:
        """(figures, content) without "<1" cells, to compare with older batches."""
        numeric = [point for point in self._points if point.value is not None]
        return figures_fingerprint(self.kind, numeric), content_fingerprint(self.kind, numeric)


def _older_matches(
    repository: ImportRepository, new: _Fingerprints
) -> tuple[list[ImportBatch], list[ImportBatch]]:
    """Batches saved before fingerprints existed: (same figures, same content).

    They are compared through their stored evidence. "<1" cells were never stored,
    so for them only the numbers and the row and skipped counts can be compared.
    Nothing is written back.
    """
    same_figures: list[ImportBatch] = []
    same_content: list[ImportBatch] = []
    parsed = new.parsed
    for batch in repository.unfingerprinted_like(
        new.import_type, parsed.data_rows, len(parsed.measurements), parsed.values_skipped
    ):
        points = repository.stored_points(batch)
        figures, content = new.numeric
        if figures_fingerprint(new.kind, points) == figures:
            same_figures.append(batch)
        if content_fingerprint(new.kind, points) == content:
            same_content.append(batch)
    return same_figures, same_content


def _check_real_target(
    repository: ImportRepository,
    sample_matches: list[ImportBatch],
    figures: str,
    choices: _Choices,
) -> tuple[int, ...]:
    """What a real project accepts. Returns the sample batches being overridden.

    Absolute refusals come first; no choice the user makes can get past them.
    """
    if choices.declare_synthetic:
        raise InputError(
            "You declared this data synthetic, so it can only be imported into a sample "
            "project. No option overrides this."
        )
    if choices.confirm_sample_history:
        raise InputError(
            "--confirm-sample-history applies only to sample projects, and this is a real "
            "project. Check the project ID. Nothing was written."
        )
    if figures in SHIPPED_SAMPLE_FINGERPRINTS:
        raise InputError(
            "These figures are the synthetic sample data shipped with the application. "
            "They can only be imported into a sample project, with or without the "
            "marker line. No option overrides this."
        )
    identified = [b for b in sample_matches if repository.is_identified_synthetic(b)]
    if identified:
        first = identified[0]
        raise InputError(
            f"These figures were identified as synthetic when imported into sample project "
            f"{first.project_id} (batch {first.id}). Real projects cannot take them, even "
            "after retraction. No option overrides this."
        )
    if sample_matches and choices.history_override_reason is None:
        first = sample_matches[0]
        raise InputError(
            f"These figures were also imported into sample project {first.project_id} "
            f"(batch {first.id}), so they are in this database's sample-project history. "
            "They were not identified as synthetic. If this is real research data, import "
            'it with --override-sample-history "why this is real data". Retracting the '
            "sample copy does not lift this check."
        )
    return tuple(sorted(b.id for b in sample_matches))


def _check_content(
    connection: sqlite3.Connection,
    project: Project,
    new: _Fingerprints,
    file: CsvFile,
    choices: _Choices,
) -> _ContentCheck:
    """Judge the parsed data itself: synthetic, sample history, or already imported?"""
    figures, content = new.figures, new.content
    repository = ImportRepository(connection)
    old_same_figures, old_same_content = _older_matches(repository, new)
    sample_matches = repository.sample_batches_with_figures(figures) + [
        b for b in old_same_figures if repository.is_in_sample_project(b)
    ]

    history_matches: tuple[int, ...] = ()
    identified_earlier = False
    held_by_real: tuple[int, ...] = ()
    if not project.is_sample:
        history_matches = _check_real_target(repository, sample_matches, figures, choices)
    else:
        identified_earlier = any(repository.is_identified_synthetic(b) for b in sample_matches)
        identified = (
            file.is_synthetic
            or figures in SHIPPED_SAMPLE_FINGERPRINTS
            or choices.declare_synthetic
            or identified_earlier
        )
        if not identified and not choices.confirm_sample_history:
            raise InputError(
                f"Project {project.id} is a sample project, and this file is not marked or "
                "recognised as synthetic sample data. If you import it, its figures become "
                "sample-project history in this database: a later import of matching figures "
                "into a real project will be rejected unless it uses "
                "--override-sample-history with a reason. Nothing was written. To go ahead, "
                "add --confirm-sample-history. If the data is invented, use "
                "--declare-synthetic instead: real projects will then refuse those figures "
                "with no override. To try out real data without affecting this database, "
                "use another one (--db)."
            )
        real = repository.real_batches_with_figures(figures) + [
            b for b in old_same_figures if not repository.is_in_sample_project(b)
        ]
        held_by_real = tuple(sorted(b.id for b in real))

    matches = repository.active_with_content(project.id, content) + [
        b for b in old_same_content if repository.is_active_in(b, project.id)
    ]
    # Identical bytes are the checksum check's job, which has no override. This
    # check is about files that differ but say the same thing.
    matches = [b for b in matches if b.checksum != file.checksum]
    same_content = tuple(sorted({b.id for b in matches}))
    if same_content and choices.same_content_reason is None:
        first = min(matches, key=lambda b: b.id)
        raise DuplicateError(
            f"The same data was already imported into project {project.id} as batch {first.id} "
            f"(source {first.source_id}); only the file differs. To replace it, retract that "
            "source first. If this is separate data that happens to be identical, import it "
            "with --allow-same-content and a reason."
        )
    others = repository.active_with_figures(project.id, figures) + [
        b for b in old_same_figures if repository.is_active_in(b, project.id)
    ]
    relabelled = tuple(sorted({b.id for b in others} - set(same_content)))
    return _ContentCheck(
        same_content, relabelled, history_matches, identified_earlier, held_by_real
    )


def _provenance(
    project: Project,
    file: CsvFile,
    source: SourceCreate,
    new: _Fingerprints,
    check: _ContentCheck,
    choices: _Choices,
) -> ImportProvenance:
    reasons: list[SyntheticReason] = []
    if project.is_sample:
        reasons.append("sample_project")
        if file.is_synthetic:
            reasons.append("file_marker")
        if new.figures in SHIPPED_SAMPLE_FINGERPRINTS:
            reasons.append("shipped_sample_content")
        if choices.declare_synthetic:
            reasons.append("declared_synthetic")
        if check.identified_earlier:
            reasons.append("identified_earlier")
    identified = bool(IDENTIFYING_REASONS & set(reasons))
    return ImportProvenance(
        metric_type=new.kind,
        source_type=source.source_type,
        synthetic=source.is_synthetic,
        synthetic_reasons=tuple(reasons),
        content_fingerprint=new.content,
        figures_fingerprint=new.figures,
        same_content_reason=choices.same_content_reason if check.same_content else None,
        same_content_as=check.same_content,
        sample_history_confirmed=(
            project.is_sample and choices.confirm_sample_history and not identified
        ),
        history_override_reason=(
            choices.history_override_reason if check.history_matches else None
        ),
        history_override_matches=check.history_matches,
    )


def _decision_notes(
    project: Project,
    batch_id: int,
    provenance: ImportProvenance,
    check: _ContentCheck,
    choices: _Choices,
) -> list[str]:
    """What the user should know about the synthetic and sample-history decisions."""
    notes: list[str] = []
    if check.history_matches:
        held = ", ".join(str(b) for b in check.history_matches)
        notes.append(
            f"Sample-history override recorded: this import (batch {batch_id}) matches "
            f"sample-project batch(es) {held}. Your reason was saved. Only the "
            "sample-history check was overridden."
        )
    elif choices.history_override_reason is not None:
        notes.append("--override-sample-history was not needed, so no reason was recorded.")
    if choices.confirm_sample_history and not provenance.sample_history_confirmed:
        notes.append("--confirm-sample-history was not needed: the data is identified synthetic.")
    if provenance.sample_history_confirmed:
        notes.append(
            "These figures are now sample-project history in this database. They were NOT "
            "identified as synthetic; like everything in a sample project they carry the "
            "sample-data flag. Importing matching figures into a real project will be "
            "rejected unless it uses --override-sample-history with a reason."
        )
    if project.is_sample and provenance.identified_synthetic:
        notes.append(
            "Identified as synthetic. Real projects in this database will refuse these "
            "figures, with no override."
        )
    if check.held_by_real:
        held = ", ".join(str(b) for b in check.held_by_real)
        notes.append(
            f"WARNING: real-project batch(es) {held} already hold these figures. Nothing was "
            "changed; review them ('audit records')."
        )
    return notes


def _reject_trends_wording(
    file: CsvFile, details: ImportSourceDetails, parsed: ParsedImport | None = None
) -> None:
    """For search_volume imports: no description may name Google Trends."""
    if parsed is None:
        field = google_trends_conflict(
            {
                "The title": details.title,
                "The publisher": details.publisher,
                "The URL": details.url,
                "The reference": details.reference,
                "The file name": file.name,
            }
        )
        if field is not None:
            raise InputError(conflict_message(field))
        return
    errors = [
        RowError(conflict_message("the method note"), row.row, "method_note")
        for row in parsed.measurements
        if google_trends_conflict({"method_note": row.method_note})
    ]
    if errors:
        raise ImportRejectedError(errors)


def _stored_provenance(parameters: dict[str, Any]) -> ImportProvenance | None:
    if "provenance_version" not in parameters:
        return None
    known = {k: v for k, v in parameters.items() if k in ImportProvenance.model_fields}
    try:
        return ImportProvenance.model_validate(known)
    except ValidationError as exc:
        raise DatabaseError(f"A stored import provenance record is invalid: {exc}") from exc


def _file_name(file: CsvFile) -> str:
    return "".join(c if c.isprintable() else "?" for c in file.name)[:255]


def check_trends_export(path: Path, *, country: str, collected_on: str | None) -> TrendsCheck:
    """Dry run of the Trends parser. Needs no database and saves nothing."""
    code = TypeAdapter(CountryCode).validate_python(country)
    if collected_on is None:
        day = date.today()  # noqa: DTZ011 - the user's local calendar date is intended
    else:
        try:
            day = parse_iso_date(collected_on)
        except ValueError as exc:
            raise InputError(f"--collected-on {exc}") from exc
    return check_export(path, country=code, collected_on=day)


class ImportService:
    def __init__(self, database: Database) -> None:
        self._database = database

    def import_keyword_metrics(
        self,
        project_id: int,
        path: Path,
        *,
        source_type: SourceType,
        details: ImportSourceDetails,
        same_content_reason: str | None = None,
        history_override_reason: str | None = None,
        confirm_sample_history: bool = False,
        declare_synthetic: bool = False,
    ) -> ImportSummary:
        choices = _choices(
            same_content_reason, history_override_reason, confirm_sample_history, declare_synthetic
        )
        if source_type not in SEARCH_VOLUME_SOURCE_TYPES:
            allowed = ", ".join(SEARCH_VOLUME_SOURCE_TYPES)
            raise InputError(f"Search volume can only come from these source types: {allowed}")

        def parse(file: CsvFile, source: SourceCreate) -> ParsedImport:
            if is_google_trends_source(source):
                raise InputError(
                    "Google Trends data is relative interest and cannot be imported as "
                    "search volume. Use 'import trends'."
                )
            _reject_trends_wording(file, details)
            table = read_table(file.text, header_row=file.first_row)
            parsed = parse_keyword_metrics(table, collected_on=source.collected_on)
            _reject_trends_wording(file, details, parsed)
            return parsed

        return self._import(
            project_id,
            path,
            ImportType.KEYWORD_METRICS,
            source_type,
            details,
            parse,
            choices,
        )

    def import_google_trends(
        self,
        project_id: int,
        path: Path,
        *,
        details: ImportSourceDetails,
        same_content_reason: str | None = None,
        history_override_reason: str | None = None,
        confirm_sample_history: bool = False,
        declare_synthetic: bool = False,
    ) -> ImportSummary:
        choices = _choices(
            same_content_reason, history_override_reason, confirm_sample_history, declare_synthetic
        )

        def parse(file: CsvFile, source: SourceCreate) -> ParsedImport:
            return parse_google_trends(
                file, country=source.country, collected_on=source.collected_on
            )

        return self._import(
            project_id,
            path,
            ImportType.GOOGLE_TRENDS,
            SourceType.GOOGLE_TRENDS_EXPORT,
            details,
            parse,
            choices,
        )

    def list_imports(self, project_id: int) -> list[ImportRecord]:
        with self._database.transaction() as connection:
            require_project(connection, project_id)
            sources = {r.source.id: r for r in source_records_in(connection, project_id)}
            runs = {r.id: r for r in RunRepository(connection).list_for_project(project_id)}
            return [
                ImportRecord(
                    batch,
                    sources[batch.source_id],
                    _stored_provenance(runs[batch.run_id].parameters),
                )
                for batch in ImportRepository(connection).list_for_project(project_id)
            ]

    def _import(
        self,
        project_id: int,
        path: Path,
        import_type: ImportType,
        source_type: SourceType,
        details: ImportSourceDetails,
        parse: Parser,
        choices: _Choices,
    ) -> ImportSummary:
        file = read_csv_file(path)
        with self._database.transaction() as connection:
            project = _check_target(connection, project_id, file)

        # Everything is validated before the write transaction starts.
        method = CollectionMethod.SAMPLE_DATA if project.is_sample else CollectionMethod.FILE_IMPORT
        reference = f"Imported file '{_file_name(file)}' (SHA-256 {file.checksum})"
        source = SourceCreate.model_validate(details.source_values(source_type, method, reference))
        parsed = parse(file, source)
        if parsed.reference_notes:
            extra = "; ".join(parsed.reference_notes)
            source = SourceCreate.model_validate(
                {**source.model_dump(), "reference": f"{source.reference}\n{extra}"}
            )
        fingerprints = _Fingerprints(import_type, parsed, source.country)
        with self._database.transaction() as connection:
            _check_content(connection, project, fingerprints, file, choices)
        return self._save(project_id, file, source, fingerprints, choices)

    def _save(
        self,
        project_id: int,
        file: CsvFile,
        source_data: SourceCreate,
        fingerprints: _Fingerprints,
        choices: _Choices,
    ) -> ImportSummary:
        import_type, parsed = fingerprints.import_type, fingerprints.parsed
        with self._database.transaction(write=True) as connection:
            # Repeated under the write lock: another process may have changed things.
            project = _check_target(connection, project_id, file)
            check = _check_content(connection, project, fingerprints, file, choices)
            provenance = _provenance(project, file, source_data, fingerprints, check, choices)
            runs = RunRepository(connection)
            run_id = runs.start(
                project_id,
                ResearchAgent(f"{import_type.value}_import"),
                {
                    "file_name": _file_name(file),
                    "checksum": file.checksum,
                    "country": source_data.country,
                    **provenance.model_dump(mode="json", exclude_none=True),
                },
            )
            source = add_source_in(connection, project_id, source_data)
            keywords = KeywordRepository(connection)
            evidence = EvidenceRepository(connection)
            known = keywords.ids_by_key(project_id)
            seeds = ensure_seed_keywords(connection, project, run_id, known)
            created = 0
            in_file: set[str] = set()
            for row in parsed.measurements:
                key = keyword_key(row.keyword)
                in_file.add(key)
                if key not in known:
                    intent = classify_intent(row.keyword, project.language)
                    keyword = KeywordCreate(
                        text=row.keyword,
                        intent=intent.intent,
                        intent_signal=intent.signal,
                        origin=KeywordOrigin.IMPORTED,
                    )
                    known[key] = keywords.add(project_id, run_id, keyword)
                    created += 1
                data = EvidenceCreate(
                    source_id=source.id,
                    classification=row.classification,
                    excerpt=row.excerpt,
                    metric_name=row.metric_kind.value,
                    metric_value=row.value,
                    metric_unit=METRIC_UNITS[row.metric_kind],
                    method_note=row.method_note,
                    country=row.country,
                    period_start=row.period_start,
                    period_end=row.period_end,
                )
                problem = metric_link_problem(source, data, row.metric_kind)
                if problem is not None:
                    raise InputError(f"Row {row.row}: {problem}")
                record = evidence.add_evidence(data)
                keywords.add_metric(known[key], record.id, row.metric_kind)
            batch = ImportRepository(connection).add(
                {
                    "project_id": project_id,
                    "run_id": run_id,
                    "source_id": source.id,
                    "import_type": import_type.value,
                    "file_name": _file_name(file),
                    "checksum": file.checksum,
                    "data_rows": parsed.data_rows,
                    "evidence_created": len(parsed.measurements),
                    "keywords_created": created,
                    "values_skipped": parsed.values_skipped,
                }
            )
            if provenance.history_override_reason is not None:
                imports = ImportRepository(connection)
                for matched in provenance.history_override_matches:
                    imports.add_history_override(
                        batch.id, matched, provenance.history_override_reason
                    )
            runs.complete(run_id)  # the database checks the override records are complete

        countries = tuple(sorted({m.country for m in parsed.measurements}))
        notes = list(parsed.notes)
        elsewhere = [c for c in countries if c != project.target_country]
        if elsewhere:
            notes.append(
                f"Data covers {', '.join(elsewhere)}; the project targets {project.target_country}."
            )
        if check.same_content:
            held = ", ".join(str(b) for b in check.same_content)
            notes.append(
                f"Imported although batch {held} holds the same data. Your reason was recorded. "
                "Both now count as separate evidence."
            )
        elif choices.same_content_reason is not None:
            notes.append("--allow-same-content was not needed, so no reason was recorded.")
        if check.relabelled:
            held = ", ".join(str(b) for b in check.relabelled)
            notes.append(
                f"Batch {held} holds the same figures with different classification or method "
                "notes. If this file replaces it, retract that source."
            )
        notes += _decision_notes(project, batch.id, provenance, check, choices)
        logger.info(
            "Import batch %d: %d evidence records, %d new keywords",
            batch.id,
            batch.evidence_created,
            created,
        )
        return ImportSummary(
            batch=batch,
            countries=countries,
            period_start=min(m.period_start for m in parsed.measurements),
            period_end=max(m.period_end for m in parsed.measurements),
            keywords_in_file=len(in_file),
            seed_keywords_recorded=seeds,
            notes=tuple(notes),
            provenance=provenance,
        )
