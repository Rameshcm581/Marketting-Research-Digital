"""How support status is derived, and how keyword research is saved."""

from pathlib import Path
from typing import Any

import pytest

from publishing_research.db.database import Database
from publishing_research.domain.enums import (
    KeywordOrigin,
    KeywordTier,
    MetricKind,
    ResearchAgent,
    RunStatus,
    SourceType,
)
from publishing_research.domain.keyword import (
    KeywordMetric,
    KeywordRecord,
    SupportStatus,
    derive_support_status,
    keyword_key,
    supports,
)
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.errors import InputError, NotFoundError
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.imports import ImportService
from publishing_research.services.keywords import KeywordService
from publishing_research.services.projects import ProjectService
from tests.helpers import details, dump, make_project, metrics_csv, write_file

REASON = RetractionCreate(reason="test")
YEAR = "US,2025-01-01,2025-12-31"


def import_rows(database: Database, tmp_path: Path, *rows: str, name: str = "a.csv") -> int:
    path = write_file(tmp_path, metrics_csv(*rows), name)
    summary = ImportService(database).import_keyword_metrics(
        1, path, source_type=SourceType.DATA_PROVIDER, details=details(title=name)
    )
    return summary.batch.source_id


def record(database: Database, text: str, project_id: int = 1) -> KeywordRecord:
    records = KeywordService(database).list_keywords(project_id)
    return next(r for r in records if r.keyword.text == text)


def test_research_is_saved_and_repeatable(database: Database) -> None:
    make_project(database, niche="Ocean")
    service = KeywordService(database)
    first = service.research(1)
    keywords = service.list_keywords(1)
    ideas = service.list_ideas(1)
    second = service.research(1)

    assert len(first.keywords_added) == len(keywords) > 2
    assert first.ideas_added == len(ideas) > 0
    assert (second.keywords_added, second.ideas_added) == ((), 0)
    assert second.keywords_already_recorded == len(keywords)
    assert second.ideas_already_recorded == len(ideas)
    assert service.list_keywords(1) == keywords
    assert service.list_ideas(1) == ideas
    runs = service.list_runs(1)
    assert [(r.agent, r.status) for r in runs] == [
        (ResearchAgent.KEYWORD_RESEARCH, RunStatus.COMPLETED)
    ] * 2
    assert runs[0].parameters["rules_version"] == "1"
    assert runs[0].parameters["niche"] == "Ocean"
    assert {k.keyword.run_id for k in keywords} == {first.run_id}


def test_generation_alone_supports_nothing_and_creates_no_evidence(database: Database) -> None:
    make_project(database)
    KeywordService(database).research(1)
    assert {r.status for r in KeywordService(database).list_keywords(1)} == {
        SupportStatus.UNVERIFIED
    }
    assert EvidenceService(database).list_sources(1) == []
    assert EvidenceService(database).list_evidence(1) == []
    origins = {r.keyword.origin for r in KeywordService(database).list_keywords(1)}
    assert origins == {KeywordOrigin.USER_ENTERED, KeywordOrigin.RULE_GENERATED}


def test_metric_changes_status_but_not_origin(tmp_path: Path, database: Database) -> None:
    make_project(database, niche="Ocean")
    KeywordService(database).research(1)
    generated = "Ocean coloring book".lower()
    assert record(database, generated).status is SupportStatus.UNVERIFIED
    import_rows(database, tmp_path, f"OCEAN Coloring Book,50,{YEAR}")
    after = record(database, generated)
    assert after.status is SupportStatus.SUPPORTED
    assert after.keyword.origin is KeywordOrigin.RULE_GENERATED
    assert len(after.supporting_metrics) == 1


def test_imported_keyword_keeps_its_origin_after_research(
    tmp_path: Path, database: Database
) -> None:
    make_project(database, niche="Ocean")
    import_rows(database, tmp_path, f"ocean coloring book,5,{YEAR}")
    summary = KeywordService(database).research(1)
    kept = record(database, "ocean coloring book").keyword
    assert (kept.origin, kept.tier) == (KeywordOrigin.IMPORTED, None)
    assert "ocean coloring book" not in {k.text for k in summary.keywords_added}
    # The user's keywords were recorded first, by the import.
    seed = record(database, "first").keyword
    assert (seed.origin, seed.tier) == (KeywordOrigin.USER_ENTERED, KeywordTier.PRIMARY)


def test_zero_volume_does_not_support(tmp_path: Path, database: Database) -> None:
    make_project(database)
    import_rows(database, tmp_path, f"first,0,{YEAR}")
    found = record(database, "first")
    assert len(found.metrics) == 1
    assert found.status is SupportStatus.UNVERIFIED


def test_retraction_withdraws_support(tmp_path: Path, database: Database) -> None:
    make_project(database)
    import_rows(database, tmp_path, f"first,10,{YEAR}", f"second,20,{YEAR}")
    service = EvidenceService(database)
    first_evidence = record(database, "first").metrics[0].evidence_record.evidence.id
    service.retract_evidence(first_evidence, REASON)
    assert record(database, "first").status is SupportStatus.UNVERIFIED
    assert record(database, "second").status is SupportStatus.SUPPORTED
    assert len(record(database, "first").metrics) == 1  # still in the history


def test_retracting_a_source_withdraws_only_its_support(tmp_path: Path, database: Database) -> None:
    make_project(database)
    old = import_rows(database, tmp_path, f"first,10,{YEAR}", f"second,20,{YEAR}")
    new = import_rows(database, tmp_path, f"first,11,{YEAR}", name="b.csv")
    service = EvidenceService(database)
    service.retract_source(old, REASON)
    assert record(database, "first").status is SupportStatus.SUPPORTED
    assert record(database, "second").status is SupportStatus.UNVERIFIED
    service.retract_source(new, REASON)
    assert record(database, "first").status is SupportStatus.UNVERIFIED


def tampered(metric: KeywordMetric, part: str, **changes: Any) -> KeywordMetric:
    """A copy with one thing wrong, as if it had slipped past the database."""
    if part == "metric":
        return metric.model_copy(update=changes)
    if part == "evidence":
        inner = metric.evidence_record.evidence.model_copy(update=changes)
        return metric.model_copy(
            update={
                "evidence_record": metric.evidence_record.model_copy(update={"evidence": inner})
            }
        )
    inner_source = metric.source_record.source.model_copy(update=changes)
    return metric.model_copy(
        update={"source_record": metric.source_record.model_copy(update={"source": inner_source})}
    )


@pytest.mark.parametrize(
    ("part", "changes"),
    [
        ("metric", {"keyword_id": 999}),
        ("metric", {"metric_kind": MetricKind.RELATIVE_INTEREST}),
        ("evidence", {"source_id": 999}),
        ("evidence", {"metric_value": None}),
        ("evidence", {"metric_value": -5.0}),
        ("evidence", {"metric_value": 2.5}),
        ("evidence", {"metric_unit": "clicks"}),
        ("evidence", {"metric_name": "other"}),
        ("source", {"project_id": 2}),
        ("source", {"id": 999}),
        ("source", {"source_type": SourceType.SURVEY}),
        ("source", {"source_type": SourceType.GOOGLE_TRENDS_EXPORT}),
        ("source", {"url": "https://trends.google.com/x"}),
    ],
)
def test_status_derivation_rechecks_every_condition(
    tmp_path: Path, database: Database, part: str, changes: dict[str, Any]
) -> None:
    make_project(database)
    import_rows(database, tmp_path, f"first,10,{YEAR}")
    found = record(database, "first")
    metric = found.metrics[0]
    assert supports(found.keyword, metric)  # the untouched metric counts
    assert not supports(found.keyword, tampered(metric, part, **changes))


def test_no_metrics_means_unverified(database: Database) -> None:
    make_project(database)
    KeywordService(database).research(1)
    keyword = KeywordService(database).list_keywords(1)[0].keyword
    assert derive_support_status(keyword, []) is SupportStatus.UNVERIFIED
    assert SupportStatus.UNVERIFIED.value == "Suggestion (unverified)"
    assert SupportStatus.SUPPORTED.value == "Supported by data"


def test_no_support_status_is_stored_anywhere(database: Database) -> None:
    with database.transaction() as connection:
        for table in ("keywords", "keyword_metrics", "keyword_ideas"):
            columns = [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]
            assert columns
            assert not [c for c in columns if any(w in c for w in ("status", "support", "verif"))]


def test_get_keyword_and_missing_records(database: Database) -> None:
    make_project(database)
    service = KeywordService(database)
    service.research(1)
    first = service.list_keywords(1)[0]
    assert service.get_keyword(first.keyword.id) == first
    for call in (
        lambda: service.get_keyword(999),
        lambda: service.list_keywords(999),
        lambda: service.list_ideas(999),
        lambda: service.list_runs(999),
        lambda: service.research(999),
    ):
        with pytest.raises(NotFoundError):
            call()


def test_archived_projects_cannot_be_researched(database: Database) -> None:
    make_project(database)
    ProjectService(database).archive(1)
    before = dump(database)
    with pytest.raises(InputError, match="archived"):
        KeywordService(database).research(1)
    assert dump(database) == before


def test_failed_research_leaves_nothing(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_project(database, niche="Ocean")

    def explode(*_: object) -> None:
        raise RuntimeError("crash")

    monkeypatch.setattr(
        "publishing_research.db.repositories.keywords.KeywordRepository.add_idea", explode
    )
    before = dump(database)
    with pytest.raises(RuntimeError):
        KeywordService(database).research(1)
    assert dump(database) == before


def test_keyword_identity_ignores_case_spacing_and_unicode_form() -> None:
    assert keyword_key("  CAFÉ  Books ") == keyword_key("café books")
    assert keyword_key("Straße") == keyword_key("STRASSE")
