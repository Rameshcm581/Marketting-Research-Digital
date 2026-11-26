"""The read-only audit of stored records."""

import hashlib
import shutil
import sqlite3
import stat
import tempfile
from pathlib import Path
from typing import Any

import pytest

from publishing_research.db import snapshot
from publishing_research.db.database import Database
from publishing_research.db.migrator import MIGRATIONS_DIR
from publishing_research.db.repositories.runs import RunRepository
from publishing_research.domain.audit import Category, Finding, Level
from publishing_research.domain.enums import MetricKind, SourceType
from publishing_research.domain.evidence import EvidenceCreate, SourceCreate
from publishing_research.domain.provenance import (
    SHIPPED_SAMPLE_POINTS,
    figures_fingerprint,
    points_of,
)
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.errors import DatabaseError
from publishing_research.providers.csv_table import read_csv_file, read_table
from publishing_research.providers.google_trends import parse_google_trends
from publishing_research.providers.keyword_metrics import parse_keyword_metrics
from publishing_research.services import evidence as evidence_module
from publishing_research.services import imports as imports_module
from publishing_research.services.audit import AuditReport, audit_database
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.imports import ImportService
from publishing_research.services.samples import load_samples
from tests.conftest import SAMPLE_FILE
from tests.factories import evidence_data, source_data
from tests.helpers import (
    METRICS_HEADER,
    SAMPLE_METRICS,
    SAMPLE_TRENDS,
    TRENDS,
    details,
    make_project,
    metrics_csv,
    write_file,
)
from tests.test_cli_and_config import run

REAL = 4
M2_KEYS = ("file_name", "checksum", "country", "source_type")


def row(keyword: str, volume: int, extra: str = "", start: str = "2025-01-01") -> str:
    return f"{keyword},{volume},US,{start},2025-12-31{extra}"


def volumes(database: Database, project: int, path: Path, **options: Any) -> Any:
    title = options.pop("title", "Tool export")
    return ImportService(database).import_keyword_metrics(
        project,
        path,
        source_type=SourceType.DATA_PROVIDER,
        details=details(title=title),
        **options,
    )


def manual(database: Database, project: int, source: dict[str, Any], **metric: Any) -> None:
    service = EvidenceService(database)
    stored = service.add_source(project, SourceCreate.model_validate(source_data(**source)))
    service.add_evidence(EvidenceCreate.model_validate(evidence_data(stored.id, **metric)))


def contents(folder: Path) -> dict[str, str]:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in folder.iterdir()
        if path.is_file()
    }


def schema_database(folder: Path, versions: int) -> Database:
    scripts = folder / "scripts"
    scripts.mkdir(parents=True)
    for path in sorted(MIGRATIONS_DIR.glob("*.sql"))[:versions]:
        shutil.copy(path, scripts)
    database = Database(folder / "old.db", scripts)
    database.migrate()
    return database


@pytest.fixture
def old(tmp_path: Path) -> Database:
    """A Milestone 2 database holding mistakes that its rules allowed.

    Today's services write it, with the later checks switched off.
    """
    database = schema_database(tmp_path / "m2", 2)
    load_samples(database, SAMPLE_FILE)
    assert make_project(database, name="Real").id == REAL
    start = RunRepository.start

    def start_as_m2(self: RunRepository, project: int, agent: Any, parameters: Any) -> int:
        return start(self, project, agent, {k: parameters[k] for k in M2_KEYS})

    full = f"{METRICS_HEADER},classification,method_note"
    unmarked = SAMPLE_METRICS.read_text(encoding="utf-8").partition("\n")[2]
    files = {
        "clean.csv": metrics_csv(row("clean keyword", 5400)),
        "noted.csv": metrics_csv(
            row("noted", 40, ",estimate,scaled from Google Trends"), header=full
        ),
        "time_series_copied.csv": metrics_csv(
            row("beta", 100),
            row("beta", 55, start="2025-02-01"),
            row("beta", 70, start="2025-03-01"),
        ),
        "unmarked.csv": unmarked,
        "edited.csv": unmarked.replace(",22,", ",23,"),
        "tried.csv": metrics_csv(row("tried phrase", 8)),
    }
    paths = {name: write_file(tmp_path, content, name) for name, content in files.items()}
    with pytest.MonkeyPatch.context() as as_m2:
        as_m2.setattr(RunRepository, "start", start_as_m2)
        as_m2.setattr(imports_module, "_reject_trends_wording", lambda *_: None)
        as_m2.setattr(imports_module, "SHIPPED_SAMPLE_FINGERPRINTS", frozenset())
        as_m2.setattr(evidence_module, "is_search_volume_claim", lambda *_: False)
        for name in ("clean.csv", "noted.csv", "time_series_copied.csv", "unmarked.csv"):
            volumes(database, REAL, paths[name], title=f"Import {name}")
        volumes(database, REAL, paths["edited.csv"], title="Import edited")
        volumes(database, 1, paths["tried.csv"], confirm_sample_history=True)
        manual(
            database,
            REAL,
            {
                "source_type": "data_provider",
                "url": None,
                "reference": "r",
                "title": "Google Trends figures",
            },
            metric_name="search_volume",
            metric_unit="searches_per_month",
            metric_value=80,
        )
        manual(
            database,
            REAL,
            {"source_type": "survey", "url": None, "reference": "r", "title": "Notes"},
            metric_name="monthly searches",
            metric_unit="searches",
            metric_value=64,
            excerpt="Google Trends showed 64",
        )
    return database


def found(report: AuditReport, title: str) -> list[Finding]:
    return [f for f in report.findings if f.source_title == title]


def one(report: AuditReport, title: str, level: Level, text: str) -> Finding:
    matches = [f for f in found(report, title) if f.level is level and text in f.problem]
    assert len(matches) == 1, (title, text, found(report, title))
    return matches[0]


def test_misclassified_google_trends_records_are_identified(old: Database) -> None:
    report = audit_database(old.path)
    noted = one(report, "Import noted.csv", Level.LIKELY_WRONG, "tied to Trends")
    assert "method note" in noted.problem
    assert (noted.category, noted.counting_as_support) == (Category.METRIC, 1)
    typed = one(report, "Google Trends figures", Level.LIKELY_WRONG, "tied to Trends")
    assert "title" in typed.problem
    assert typed.counting_as_support == 0  # manual evidence links to no keyword
    other = one(report, "Notes", Level.REVIEW, "looks like search volume")
    assert "excerpt" in other.problem


def test_records_needing_manual_review_are_identified(old: Database) -> None:
    report = audit_database(old.path)
    title = "Import time_series_copied.csv"
    named = one(report, title, Level.REVIEW, "named like a Trends export")
    shaped = one(report, title, Level.WEAK_HINT, "like an index")
    assert len(named.evidence_ids) == len(shaped.evidence_ids) == 3
    assert named.counting_as_support == 3


def test_possible_synthetic_contamination_is_identified(old: Database) -> None:
    report = audit_database(old.path)
    shipped = one(
        report, "Import unmarked.csv", Level.LIKELY_WRONG, "shipped synthetic sample figures"
    )
    assert (len(shipped.evidence_ids), shipped.counting_as_support) == (3, 2)
    assert shipped.category is Category.SYNTHETIC
    edited = one(report, "Import edited", Level.REVIEW, "identical to shipped sample figures")
    assert len(edited.evidence_ids) == 1  # only the unchanged non-zero row


def test_clean_records_and_sample_projects_are_not_flagged(old: Database) -> None:
    report = audit_database(old.path)
    assert found(report, "Import clean.csv") == []
    assert {f.project_id for f in report.findings} == {REAL}
    assert (report.real_projects, report.sample_projects) == (1, 3)
    assert report.schema_versions == (1, 2)
    assert report.import_batches == 6


def test_retracted_records_are_reported_but_count_for_nothing(old: Database) -> None:
    [target] = found(audit_database(old.path), "Import noted.csv")
    EvidenceService(old).retract_source(target.source_id, RetractionCreate(reason="checked"))
    [after] = found(audit_database(old.path), "Import noted.csv")
    assert after.source_retracted
    assert after.counting_as_support == 0


def sample_then_real(tmp_path: Path, database: Database, **sample: Any) -> None:
    """The same figures imported for real first, then into a sample project."""
    load_samples(database, SAMPLE_FILE)
    make_project(database, name="Real")
    path = write_file(tmp_path, metrics_csv(row("shared", 12)), "shared.csv")
    volumes(database, REAL, path, title="Real copy")
    volumes(database, 1, path, **sample)


@pytest.mark.parametrize(
    ("sample", "level", "text"),
    [
        ({"declare_synthetic": True}, Level.LIKELY_WRONG, "identified as synthetic"),
        ({"confirm_sample_history": True}, Level.REVIEW, "no override recorded"),
    ],
)
def test_real_records_matching_sample_batches(
    tmp_path: Path, database: Database, sample: dict[str, Any], level: Level, text: str
) -> None:
    sample_then_real(tmp_path, database, **sample)
    one(audit_database(database.path), "Real copy", level, text)


def test_a_recorded_override_is_shown_for_review(tmp_path: Path, database: Database) -> None:
    load_samples(database, SAMPLE_FILE)
    make_project(database, name="Real")
    path = write_file(tmp_path, metrics_csv(row("shared", 12)), "shared.csv")
    volumes(database, 1, path, confirm_sample_history=True)
    volumes(database, REAL, path, title="Real copy", history_override_reason="my own export")
    one(
        audit_database(database.path),
        "Real copy",
        Level.REVIEW,
        "override recorded: my own export",
    )


def test_descriptions_that_mention_sample_data(database: Database) -> None:
    project = make_project(database).id
    manual(
        database,
        project,
        {"title": "SYNTHETIC trends sample"},
        metric_name="m",
        metric_unit="u",
        metric_value=1,
    )
    manual(
        database,
        project,
        {"title": "Ordinary", "reference": "Copied from sample data"},
        metric_name="m",
        metric_unit="u",
        metric_value=1,
    )
    report = audit_database(database.path)
    assert [f.level for f in report.findings] == [Level.REVIEW, Level.REVIEW]


def test_a_synthetic_flag_in_a_real_project_is_found(database: Database) -> None:
    """Only possible if the database was edited with its trigger removed."""
    project = make_project(database).id
    manual(
        database, project, {"title": "Planted"}, metric_name="m", metric_unit="u", metric_value=1
    )
    with database.transaction(write=True) as connection:
        connection.execute("DROP TRIGGER sources_no_update")
        connection.execute("UPDATE sources SET is_synthetic = 1, collection_method = 'sample_data'")
    one(audit_database(database.path), "Planted", Level.LIKELY_WRONG, "flagged synthetic")


def test_misplaced_relative_interest(database: Database) -> None:
    project = make_project(database).id
    manual(
        database,
        project,
        {"title": "Survey"},
        metric_name="relative_interest",
        metric_unit="index_0_100",
        metric_value=5,
    )
    one(audit_database(database.path), "Survey", Level.REVIEW, "relative_interest outside")


def test_correct_trends_imports_are_not_flagged(tmp_path: Path, database: Database) -> None:
    project = make_project(database).id
    ImportService(database).import_google_trends(
        project, write_file(tmp_path, TRENDS), details=details(title="Google Trends export")
    )
    report = audit_database(database.path)
    assert (report.metric_records, report.findings) == (3, ())


def test_shipped_points_match_the_sample_files() -> None:
    from datetime import date

    collected = date(2026, 1, 15)
    metrics = read_csv_file(SAMPLE_METRICS)
    table = read_table(metrics.text, header_row=metrics.first_row)
    parsed = {
        MetricKind.SEARCH_VOLUME: parse_keyword_metrics(table, collected_on=collected),
        MetricKind.RELATIVE_INTEREST: parse_google_trends(
            read_csv_file(SAMPLE_TRENDS), country="US", collected_on=collected
        ),
    }
    for kind, result in parsed.items():
        stored = [p for p in points_of(result, "US") if p.value is not None]
        shipped = SHIPPED_SAMPLE_POINTS[kind]
        assert figures_fingerprint(kind, stored) == figures_fingerprint(kind, shipped)


# ---------------------------------------------------------------- it changes nothing


def test_the_original_is_untouched(old: Database) -> None:
    folder = old.path.parent
    before = contents(folder)
    times = {p.name: p.stat().st_mtime_ns for p in folder.iterdir() if p.is_file()}
    assert audit_database(old.path).findings
    assert contents(folder) == before  # same files, same bytes: no -wal or -shm appeared
    assert {p.name: p.stat().st_mtime_ns for p in folder.iterdir() if p.is_file()} == times


def test_sqlite_is_never_pointed_at_the_original(
    old: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    connect = sqlite3.connect

    def spy(target: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(target))
        return connect(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", spy)
    audit_database(old.path)
    assert opened
    assert all(str(old.path) not in target for target in opened)


def test_the_copy_is_private_and_removed(old: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[Path, int]] = []
    copy = snapshot.copy_database

    def watch(source: Path, folder: Path) -> Path:
        seen.append((folder, stat.S_IMODE(folder.stat().st_mode)))
        return copy(source, folder)

    monkeypatch.setattr("publishing_research.services.audit.copy_database", watch)
    audit_database(old.path)
    [(folder, mode)] = seen
    assert mode == 0o700
    assert folder.parent == Path(tempfile.gettempdir())
    assert not folder.exists()


def test_unsaved_log_changes_are_included(tmp_path: Path, database: Database) -> None:
    """Recent writes can be only in the write-ahead log while another program is open."""
    holder = sqlite3.connect(database.path)
    try:
        holder.execute("PRAGMA journal_mode = WAL")
        holder.execute("PRAGMA wal_autocheckpoint = 0")
        holder.execute("SELECT count(*) FROM research_projects").fetchone()
        project = make_project(database).id
        manual(
            database,
            project,
            {"title": "Google Trends"},
            metric_name="searches",
            metric_unit="u",
            metric_value=1,
        )
        assert Path(f"{database.path}-wal").stat().st_size > 0
        before = Path(database.path).read_bytes(), Path(f"{database.path}-wal").read_bytes()
        assert audit_database(database.path).metric_records == 1
        assert (
            Path(database.path).read_bytes(),
            Path(f"{database.path}-wal").read_bytes(),
        ) == before
    finally:
        holder.close()


def test_a_database_that_changes_while_copied_is_refused(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    copyfile = shutil.copyfile

    def write_during_copy(source: str, target: str) -> None:
        copyfile(source, target)
        with open(source, "ab") as handle:
            handle.write(b"\x00")

    monkeypatch.setattr(snapshot.shutil, "copyfile", write_during_copy)
    with pytest.raises(DatabaseError, match="changed while it was being copied"):
        audit_database(database.path)


def test_a_database_failing_the_integrity_check_is_not_reported_on(database: Database) -> None:
    make_project(database)
    raw = sqlite3.connect(database.path)
    try:
        # A value the schema forbids. The audit's own queries would read it happily.
        raw.execute("PRAGMA ignore_check_constraints = ON")
        raw.execute("UPDATE research_projects SET status = 'impossible'")
        raw.commit()
    finally:
        raw.close()
    with pytest.raises(DatabaseError, match="failed SQLite's integrity check"):
        audit_database(database.path)


@pytest.mark.parametrize("versions", [1, 2, 3, 4])
def test_every_schema_version_can_be_audited(tmp_path: Path, versions: int) -> None:
    database = schema_database(tmp_path / str(versions), versions)
    report = audit_database(database.path)
    assert report.schema_versions == tuple(range(1, versions + 1))
    assert report.findings == ()


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("missing", "does not exist. Nothing was created"),
        ("text", "Cannot audit"),
        ("other database", "not a research assistant database"),
        ("directory", "does not exist"),
    ],
)
def test_unusable_paths_are_refused(tmp_path: Path, kind: str, message: str) -> None:
    path = tmp_path / "target.db"
    if kind == "text":
        path.write_text("not a database " * 100)
    elif kind == "other database":
        other = sqlite3.connect(path)
        other.execute("CREATE TABLE t (x)")
        other.commit()
        other.close()
    elif kind == "directory":
        path.mkdir()
    with pytest.raises(DatabaseError, match=message):
        audit_database(path)
    assert kind != "missing" or not path.exists()


# ---------------------------------------------------------------- command line


def test_command_reports_and_changes_nothing(
    old: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    before = contents(old.path.parent)
    # The database is not upgraded; the audit works on it all the same.
    code, out, err = run(capsys, "--db", str(old.path), "audit", "records")
    assert code == 0, err
    for text in (
        "A temporary copy was examined. No records were changed.",
        "Schema versions:       1, 2",
        "[LIKELY WRONG] metric classification",
        "[LIKELY WRONG] possible synthetic data",
        "[REVIEW]",
        "[WEAK HINT]",
        "NO FINDINGS DOES NOT MEAN THE RECORDS ARE CORRECT",
        "Nothing is retracted automatically",
    ):
        assert text in out
    assert contents(old.path.parent) == before


def test_command_without_findings_does_not_claim_the_data_is_clean(
    database: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run(capsys, "--db", str(database.path), "audit", "records")
    assert code == 0
    assert "Findings: 0 LIKELY WRONG, 0 REVIEW, 0 WEAK HINT" in out
    assert "NO FINDINGS DOES NOT MEAN THE RECORDS ARE CORRECT" in out
    assert "clean" not in out.casefold()


def test_command_does_not_create_a_missing_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "absent" / "none.db"
    code, _, err = run(capsys, "--db", str(path), "audit", "records")
    assert code == 1
    assert "does not exist" in err
    assert not path.parent.exists()


def test_command_shortens_long_lists_and_hides_control_codes(
    tmp_path: Path, database: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_project(database).id
    rows = [row(f"k{n}", 10) for n in range(12)]
    path = write_file(tmp_path, metrics_csv(*rows), "time_series_x.csv")
    volumes(database, project, path)
    with database.transaction(write=True) as connection:  # as a tampered title would be
        connection.execute("DROP TRIGGER sources_no_update")
        connection.execute("UPDATE sources SET title = 'bad' || char(27) || '[2Jtitle'")
    _, out, _ = run(capsys, "--db", str(database.path), "audit", "records")
    assert "and 4 more" in out
    assert "\x1b" not in out
    assert "bad?[2Jtitle" in out
