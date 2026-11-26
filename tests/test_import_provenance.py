"""Import provenance: what is recorded, synthetic data, and metric-type conflicts."""

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from publishing_research.db.database import Database
from publishing_research.db.migrator import MIGRATIONS_DIR
from publishing_research.db.repositories.imports import ImportRepository
from publishing_research.domain.enums import MetricKind, SourceType
from publishing_research.domain.evidence import EvidenceCreate, SourceCreate
from publishing_research.domain.imports import ImportSummary
from publishing_research.domain.keyword import SupportStatus
from publishing_research.domain.provenance import (
    SHIPPED_SAMPLE_FINGERPRINTS,
    figures_fingerprint,
    mentions_google_trends,
    points_of,
)
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.errors import DatabaseError, ImportRejectedError, InputError
from publishing_research.providers.csv_table import read_csv_file, read_table
from publishing_research.providers.google_trends import parse_google_trends
from publishing_research.providers.keyword_metrics import parse_keyword_metrics
from publishing_research.services import imports as imports_module
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.imports import ImportService
from publishing_research.services.keywords import KeywordService
from publishing_research.services.samples import load_samples
from tests.conftest import SAMPLE_FILE
from tests.factories import evidence_data, source_data
from tests.helpers import (
    METRICS_HEADER,
    SAMPLE_METRICS,
    SAMPLE_TRENDS,
    TRENDS,
    details,
    dump,
    make_project,
    metrics_csv,
    write_file,
)
from tests.test_database_guards import raw_evidence, raw_insert, raw_source
from tests.test_database_guards_m2 import raw_batch, raw_run

REASON = RetractionCreate(reason="test")
COLLECTED = date(2026, 1, 15)
FULL_HEADER = f"{METRICS_HEADER},classification,method_note"
SAMPLE_ID = 1


def volumes(
    database: Database, project_id: int, path: Path, *, confirm: bool = False, **source: Any
) -> ImportSummary:
    return ImportService(database).import_keyword_metrics(
        project_id,
        path,
        source_type=SourceType.DATA_PROVIDER,
        details=details(**source),
        confirm_sample_history=confirm,
    )


def trends(
    database: Database, project_id: int, path: Path, *, confirm: bool = False, **source: Any
) -> ImportSummary:
    return ImportService(database).import_google_trends(
        project_id, path, details=details(**source), confirm_sample_history=confirm
    )


def without_marker(path: Path) -> str:
    first, _, rest = path.read_text(encoding="utf-8").partition("\n")
    assert first.startswith("# SYNTHETIC")
    return rest


@pytest.fixture
def samples(database: Database) -> Database:
    load_samples(database, SAMPLE_FILE)
    return database


def real_project(database: Database, name: str = "Real") -> int:
    return make_project(database, name=name).id


# ---------------------------------------------------------------- what is recorded


@pytest.mark.parametrize(
    ("importer", "content", "metric", "source_type"),
    [
        (volumes, metrics_csv(), "search_volume", "data_provider"),
        (trends, TRENDS, "relative_interest", "google_trends_export"),
    ],
)
def test_every_import_records_its_provenance(
    tmp_path: Path, database: Database, importer: Any, content: str, metric: str, source_type: str
) -> None:
    project = real_project(database)
    summary = importer(database, project, write_file(tmp_path, content))

    [run] = KeywordService(database).list_runs(project)
    stored = run.parameters
    assert (stored["metric_type"], stored["source_type"]) == (metric, source_type)
    assert stored["synthetic"] is False
    assert stored["synthetic_reasons"] == []
    assert stored["provenance_version"] == stored["fingerprint_version"] == 1
    assert len(stored["content_fingerprint"]) == len(stored["figures_fingerprint"]) == 64
    assert stored["checksum"] == summary.batch.checksum  # the original checksum is kept
    assert "same_content_reason" not in stored

    [record] = ImportService(database).list_imports(project)
    assert record.provenance == summary.provenance
    assert record.metric_type.value == metric
    kinds = {e.metric_name for e in EvidenceService(database).list_evidence(project)}
    assert kinds == {metric}


def test_sample_project_imports_are_recorded_as_synthetic(
    tmp_path: Path, samples: Database
) -> None:
    marked = volumes(samples, SAMPLE_ID, SAMPLE_METRICS)
    assert marked.provenance.synthetic
    assert marked.provenance.synthetic_reasons == (
        "sample_project",
        "file_marker",
        "shipped_sample_content",
    )
    plain = volumes(samples, SAMPLE_ID, write_file(tmp_path, metrics_csv()), confirm=True)
    # Held in a sample project, but not claimed to be synthetic.
    assert plain.provenance.synthetic_reasons == ("sample_project",)
    assert plain.provenance.sample_history_confirmed
    assert not plain.provenance.identified_synthetic
    assert marked.provenance.identified_synthetic
    assert any("NOT identified as synthetic" in note for note in plain.notes)
    assert not any("NOT identified as synthetic" in note for note in marked.notes)


def test_a_stored_provenance_record_that_is_invalid_is_reported(database: Database) -> None:
    project = real_project(database)
    provenance = {
        "provenance_version": 1,
        "metric_type": "search_volume",
        "source_type": "data_provider",
        "synthetic": False,
        "synthetic_reasons": ["invented reason"],
        "fingerprint_version": 1,
        "content_fingerprint": "a" * 64,
        "figures_fingerprint": "b" * 64,
    }
    raw_insert(database, "research_runs", raw_run(parameters=json.dumps(provenance)))
    raw_insert(
        database,
        "sources",
        raw_source(source_type="data_provider", url=None, reference="r"),
    )
    raw_insert(database, "import_batches", raw_batch())
    with pytest.raises(DatabaseError, match="provenance record is invalid"):
        ImportService(database).list_imports(project)


# ---------------------------------------------------------------- synthetic data


def resaved_metrics() -> dict[str, str | bytes]:
    body = without_marker(SAMPLE_METRICS)
    lines = body.splitlines()
    reordered_rows = "\n".join([lines[0], *reversed(lines[1:])]) + "\n"
    swapped = "\n".join(
        ",".join([cells[1], cells[0], *cells[2:]]) for cells in (r.split(",") for r in lines)
    )
    return {
        "marker deleted": body,
        "CRLF and BOM": b"\xef\xbb\xbf" + body.replace("\n", "\r\n").encode(),
        "rows reordered": reordered_rows,
        "columns reordered": swapped + "\n",
        "padded and blank lines": body.replace(",", " , ").replace("\n", "\n\n"),
        "notes and labels removed": body.replace(
            "estimate,Invented estimate method for testing", "reported,"
        ),
        "keyword case changed": body.replace("ocean coloring book", "OCEAN  Coloring Book"),
    }


@pytest.mark.parametrize("variant", list(resaved_metrics()))
def test_shipped_volume_sample_is_refused_without_its_marker(
    tmp_path: Path, database: Database, variant: str
) -> None:
    project = real_project(database)
    path = write_file(tmp_path, resaved_metrics()[variant])
    before = dump(database)
    with pytest.raises(InputError, match="synthetic sample data shipped"):
        volumes(database, project, path)
    assert dump(database) == before


@pytest.mark.parametrize(
    "change",
    [
        lambda text: text,
        lambda text: text.replace("Category: All categories\n\n", ""),
        lambda text: text.replace("\n", "\r\n"),
        lambda text: "\n".join(
            ",".join([c[0], c[2], c[1]]) if len(c) == 3 else ",".join(c)
            for c in (line.split(",") for line in text.split("\n"))
        ),
    ],
    ids=["marker deleted", "category removed", "CRLF", "term columns swapped"],
)
def test_shipped_trends_sample_is_refused_without_its_marker(
    tmp_path: Path, database: Database, change: Any
) -> None:
    project = real_project(database)
    path = write_file(tmp_path, change(without_marker(SAMPLE_TRENDS)))
    before = dump(database)
    with pytest.raises(InputError, match="synthetic sample data shipped"):
        trends(database, project, path)
    assert dump(database) == before


def test_an_edited_sample_is_not_recognised(tmp_path: Path, database: Database) -> None:
    """A documented limit: changed figures are new figures. Nothing can tell their origin."""
    project = real_project(database)
    edited = without_marker(SAMPLE_METRICS).replace(",22,", ",23,")
    assert volumes(database, project, write_file(tmp_path, edited)).batch.data_rows == 3


def test_figures_imported_into_a_sample_project_are_refused_by_default(
    tmp_path: Path, samples: Database
) -> None:
    project = real_project(samples)
    mine = metrics_csv("invented by me,5,US,2025-01-01,2025-12-31")
    sample_batch = volumes(samples, SAMPLE_ID, write_file(tmp_path, mine, "a.csv"), confirm=True)
    resaved = write_file(tmp_path, mine.replace("\n", "\r\n"), "b.csv")
    relabelled = write_file(
        tmp_path,
        metrics_csv("invented by me,5,US,2025-01-01,2025-12-31,estimate,x", header=FULL_HEADER),
        "c.csv",
    )
    for path in (tmp_path / "a.csv", resaved, relabelled):
        before = dump(samples)
        with pytest.raises(InputError, match="imported into sample project 1"):
            volumes(samples, project, path)
        assert dump(samples) == before

    # Retracting the sample copy withdraws it; it does not lift the check.
    EvidenceService(samples).retract_source(sample_batch.batch.source_id, REASON)
    with pytest.raises(InputError, match="Retracting the sample copy does not lift"):
        volumes(samples, project, resaved)


def test_trends_figures_from_a_sample_project_are_refused_by_default(
    tmp_path: Path, samples: Database
) -> None:
    project = real_project(samples)
    path = write_file(tmp_path, TRENDS)
    trends(samples, SAMPLE_ID, path, confirm=True)
    with pytest.raises(InputError, match="imported into sample project"):
        trends(samples, project, path)


def test_other_databases_do_not_share_sample_history(tmp_path: Path, samples: Database) -> None:
    path = write_file(tmp_path, metrics_csv())
    volumes(samples, SAMPLE_ID, path, confirm=True)
    other = Database(tmp_path / "other.db")
    other.migrate()
    assert volumes(other, real_project(other), path).provenance.synthetic is False


def test_real_data_may_later_be_copied_into_a_sample_project(
    tmp_path: Path, samples: Database
) -> None:
    project = real_project(samples)
    path = write_file(tmp_path, metrics_csv())
    first = volumes(samples, project, path)
    assert volumes(samples, SAMPLE_ID, path, confirm=True).provenance.synthetic
    # The earlier real records are history and are not re-judged...
    [kept] = ImportService(samples).list_imports(project)
    assert kept.batch == first.batch
    assert not kept.source_record.source.is_synthetic
    # ...but importing these figures again now needs an explanation.
    EvidenceService(samples).retract_source(first.batch.source_id, REASON)
    with pytest.raises(InputError, match="imported into sample project"):
        volumes(samples, project, path)


@pytest.mark.parametrize("known", ["shipped", "history"])
def test_database_refuses_synthetic_figures_without_the_service_check(
    tmp_path: Path, samples: Database, monkeypatch: pytest.MonkeyPatch, known: str
) -> None:
    project = real_project(samples)
    if known == "shipped":
        path = write_file(tmp_path, without_marker(SAMPLE_METRICS))
        monkeypatch.setattr(imports_module, "SHIPPED_SAMPLE_FINGERPRINTS", frozenset())
    else:
        path = write_file(tmp_path, metrics_csv())
        volumes(samples, SAMPLE_ID, path, confirm=True)
        monkeypatch.setattr(ImportRepository, "sample_batches_with_figures", lambda *_: [])
    before = dump(samples)
    message = "synthetic sample figures" if known == "shipped" else "need a recorded override"
    with pytest.raises(DatabaseError, match=message):
        volumes(samples, project, path)
    assert dump(samples) == before


def test_synthetic_check_is_repeated_under_the_write_lock(
    tmp_path: Path, samples: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another process may import into a sample project between the two checks."""
    project = real_project(samples)
    path = write_file(tmp_path, metrics_csv())
    original = ImportService._save

    def another_process_first(self: ImportService, project_id: int, *args: Any) -> Any:
        if project_id == project:
            volumes(samples, SAMPLE_ID, path, confirm=True)
        return original(self, project_id, *args)

    monkeypatch.setattr(ImportService, "_save", another_process_first)
    with pytest.raises(InputError, match="imported into sample project"):
        volumes(samples, project, path)
    assert ImportService(samples).list_imports(project) == []
    assert EvidenceService(samples).list_sources(project) == []


def test_shipped_fingerprints_match_the_sample_files_and_the_migration() -> None:
    metrics = read_csv_file(SAMPLE_METRICS)
    table = read_table(metrics.text, header_row=metrics.first_row)
    parsed = parse_keyword_metrics(table, collected_on=COLLECTED)
    export = parse_google_trends(read_csv_file(SAMPLE_TRENDS), country="US", collected_on=COLLECTED)
    computed = {
        figures_fingerprint(MetricKind.SEARCH_VOLUME, points_of(parsed, "US")),
        figures_fingerprint(MetricKind.RELATIVE_INTEREST, points_of(export, "US")),
    }
    assert computed == SHIPPED_SAMPLE_FINGERPRINTS
    sql = (MIGRATIONS_DIR / "0003_import_provenance.sql").read_text(encoding="utf-8")
    listed = re.search(r"'\$\.figures_fingerprint'\) IN \(([^)]*)\)", sql)
    assert listed is not None
    assert set(re.findall(r"[0-9a-f]{64}", listed[1])) == SHIPPED_SAMPLE_FINGERPRINTS


def test_every_shipped_csv_sample_is_covered() -> None:
    shipped = sorted(path.name for path in SAMPLE_METRICS.parent.glob("*.csv"))
    assert shipped == [SAMPLE_TRENDS.name, SAMPLE_METRICS.name]
    assert len(SHIPPED_SAMPLE_FINGERPRINTS) == len(shipped)


# ---------------------------------------------------------------- metric-type conflicts

NAMES_TRENDS = [
    "Google Trends",
    "google trends export",
    "GOOGLE-TRENDS",
    "google_trends",
    "GoogleTrends",
    "Google   Trend data",
    "from trends.google.com",
    "(Google\tTrends)",
]
DOES_NOT_NAME_TRENDS = [
    "Publishing Trends 2026",
    "Google Ads Keyword Planner",
    "Google Ads search trends",
    "Market trends: Google",
    "Trends in children's books",
]


@pytest.mark.parametrize("text", NAMES_TRENDS)
def test_wording_that_names_google_trends(text: str) -> None:
    assert mentions_google_trends(text)


@pytest.mark.parametrize("text", [*DOES_NOT_NAME_TRENDS, "", None])
def test_wording_that_does_not_name_google_trends(text: str | None) -> None:
    assert not mentions_google_trends(text)


def test_full_width_letters_are_recognised() -> None:
    wide = "".join(chr(ord(letter) + 0xFEE0) for letter in "Google")
    assert wide != "Google"
    assert mentions_google_trends(f"{wide} Trends")


@pytest.mark.parametrize(
    ("field", "source", "label"),
    [
        ("title", {"title": "Google Trends numbers"}, "The title"),
        ("publisher", {"publisher": "GoogleTrends"}, "The publisher"),
        ("url", {"url": "https://example.com/google-trends-report"}, "The URL"),
        ("reference", {"reference": "copied from Google\nTrends"}, "The reference"),
    ],
)
def test_source_wording_that_conflicts_with_search_volume_is_rejected(
    tmp_path: Path, database: Database, field: str, source: dict[str, str], label: str
) -> None:
    project = real_project(database)
    before = dump(database)
    with pytest.raises(InputError, match=f"{label} mentions Google Trends") as caught:
        volumes(database, project, write_file(tmp_path, metrics_csv()), **source)
    assert "conflicts with the metric type search_volume" in str(caught.value)
    assert dump(database) == before


def test_file_name_that_names_google_trends_is_rejected(tmp_path: Path, database: Database) -> None:
    project = real_project(database)
    path = write_file(tmp_path, metrics_csv(), "google_trends_volumes.csv")
    with pytest.raises(InputError, match="The file name mentions Google Trends"):
        volumes(database, project, path)


def test_method_note_conflicts_are_reported_by_row(tmp_path: Path, database: Database) -> None:
    project = real_project(database)
    content = metrics_csv(
        "a,1,US,2025-01-01,2025-12-31,estimate,Provider model",
        "b,2,US,2025-01-01,2025-12-31,estimate,Scaled from Google Trends",
        "c,3,US,2025-01-01,2025-12-31,reported,see GOOGLE-TRENDS",
        header=FULL_HEADER,
    )
    before = dump(database)
    with pytest.raises(ImportRejectedError) as caught:
        volumes(database, project, write_file(tmp_path, content))
    assert [(e.row, e.column) for e in caught.value.errors] == [
        (3, "method_note"),
        (4, "method_note"),
    ]
    assert dump(database) == before


@pytest.mark.parametrize("wording", DOES_NOT_NAME_TRENDS)
def test_other_wording_is_not_a_conflict(tmp_path: Path, database: Database, wording: str) -> None:
    project = real_project(database)
    volumes(database, project, write_file(tmp_path, metrics_csv()), title=wording)


def test_keyword_text_and_trends_imports_are_not_conflicts(
    tmp_path: Path, database: Database
) -> None:
    project = real_project(database)
    content = metrics_csv("google trends planner,4,US,2025-01-01,2025-12-31")
    volumes(database, project, write_file(tmp_path, content))
    trends(database, project, write_file(tmp_path, TRENDS, "t.csv"), title="Google Trends")


def test_a_number_alone_cannot_reveal_its_origin(tmp_path: Path, database: Database) -> None:
    """A documented limit: Trends figures with silent metadata are accepted as volume."""
    project = real_project(database)
    content = metrics_csv("first,100,US,2025-01-05,2025-01-11")
    assert volumes(database, project, write_file(tmp_path, content)).batch.data_rows == 1


def manual_source(database: Database, project: int, **values: Any) -> int:
    data = SourceCreate.model_validate(
        source_data(source_type="data_provider", url=None, **{"reference": "r", **values})
    )
    return EvidenceService(database).add_source(project, data).id


@pytest.mark.parametrize(
    ("source", "evidence"),
    [
        ({"title": "Google Trends notes"}, {}),
        ({"publisher": "google-trends"}, {}),
        ({"reference": "Google Trends"}, {}),
        ({}, {"method_note": "from Google Trends"}),
        ({"title": "Google Trends"}, {"metric_name": "Search Volume", "metric_unit": "u"}),
        ({"title": "Google Trends"}, {"metric_name": "volume"}),
    ],
)
def test_manual_search_volume_cannot_name_google_trends(
    database: Database, source: dict[str, str], evidence: dict[str, str]
) -> None:
    project = real_project(database)
    source_id = manual_source(database, project, **source)
    values: dict[str, Any] = {
        "metric_name": "search_volume",
        "metric_unit": "searches_per_month",
        "metric_value": 5,
        **evidence,
    }
    data = EvidenceCreate.model_validate(evidence_data(source_id, **values))
    before = dump(database)
    with pytest.raises(InputError, match="mentions Google Trends"):
        EvidenceService(database).add_evidence(data)
    # The database refuses it too, if application checks are skipped.
    with pytest.raises(DatabaseError, match="never search volume"):
        raw_insert(
            database,
            "evidence",
            raw_evidence(
                source_id=source_id,
                metric_name=values["metric_name"],
                metric_value=5,
                metric_unit=values["metric_unit"],
                method_note=values.get("method_note"),
            ),
        )
    assert dump(database) == before


def test_other_manual_evidence_on_such_a_source_is_allowed(database: Database) -> None:
    project = real_project(database)
    source_id = manual_source(database, project, title="Notes about Google Trends")
    data = EvidenceCreate.model_validate(
        evidence_data(source_id, metric_name="pages", metric_unit="count", metric_value=3)
    )
    assert EvidenceService(database).add_evidence(data).metric_name == "pages"


# ---------------------------------------------------------------- database rules

PROVENANCE: dict[str, Any] = {
    "provenance_version": 1,
    "metric_type": "search_volume",
    "source_type": "data_provider",
    "synthetic": False,
    "fingerprint_version": 1,
    "content_fingerprint": "c" * 64,
    "figures_fingerprint": "d" * 64,
}


def raw_file_import(database: Database, parameters: dict[str, Any], **source: Any) -> None:
    real_project(database)
    raw_insert(database, "research_runs", raw_run(parameters=json.dumps(parameters)))
    values: dict[str, Any] = {
        "source_type": "data_provider",
        "url": None,
        "reference": "r",
        "collection_method": "file_import",
        **source,
    }
    raw_insert(database, "sources", raw_source(**values))
    raw_insert(database, "import_batches", raw_batch())


def test_database_accepts_a_complete_provenance_record(database: Database) -> None:
    # Guards the refusals below against failing for an unrelated reason.
    raw_file_import(database, PROVENANCE)


@pytest.mark.parametrize(
    "missing",
    ["provenance_version", "fingerprint_version", "content_fingerprint", "figures_fingerprint"],
)
def test_database_requires_provenance_for_a_file_import(database: Database, missing: str) -> None:
    parameters = {k: v for k, v in PROVENANCE.items() if k != missing}
    with pytest.raises(DatabaseError, match="must record its provenance"):
        raw_file_import(database, parameters)


@pytest.mark.parametrize(
    "wrong",
    [
        {"metric_type": "relative_interest"},
        {"metric_type": None},
        {"source_type": "public_report"},
        {"synthetic": True},
        {"synthetic": None},
    ],
)
def test_database_refuses_provenance_that_contradicts_the_records(
    database: Database, wrong: dict[str, Any]
) -> None:
    with pytest.raises(DatabaseError, match="does not match"):
        raw_file_import(database, {**PROVENANCE, **wrong})


def test_database_refuses_a_trends_source_for_a_volume_batch(database: Database) -> None:
    parameters = {**PROVENANCE, "source_type": "google_trends_export"}
    with pytest.raises(DatabaseError, match="does not match"):
        raw_file_import(database, parameters, source_type="google_trends_export")


def test_recorded_provenance_cannot_be_rewritten(tmp_path: Path, database: Database) -> None:
    project = real_project(database)
    volumes(database, project, write_file(tmp_path, metrics_csv()))
    before = dump(database)
    for sql in (
        "UPDATE research_runs SET parameters = json_set(parameters, '$.synthetic', 1)",
        "INSERT OR REPLACE INTO research_runs SELECT * FROM research_runs",
        "DELETE FROM research_runs",
    ):
        with pytest.raises(DatabaseError), database.transaction(write=True) as connection:
            connection.execute(sql)
    assert dump(database) == before


def test_imports_still_support_keywords_and_retraction_removes_it(
    tmp_path: Path, database: Database
) -> None:
    project = real_project(database)
    summary = volumes(database, project, write_file(tmp_path, metrics_csv()))

    def status() -> SupportStatus:
        records = KeywordService(database).list_keywords(project)
        return next(r for r in records if r.keyword.text == "first").status

    assert status() is SupportStatus.SUPPORTED
    EvidenceService(database).retract_source(summary.batch.source_id, REASON)
    assert status() is SupportStatus.UNVERIFIED
