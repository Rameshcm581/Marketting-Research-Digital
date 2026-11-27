"""The sample-data policy.

Synthetic data (shipped samples, marked files, declared or earlier-identified
datasets) can never enter a real project. Figures that are only in sample-project
history are refused by default and can be imported with a recorded explanation.
Putting unrecognised data into a sample project needs confirmation.
"""

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from publishing_research.db.database import Database
from publishing_research.db.migrator import MIGRATIONS_DIR
from publishing_research.db.repositories.imports import ImportRepository
from publishing_research.domain.enums import SourceType
from publishing_research.domain.imports import ImportSummary
from publishing_research.domain.keyword import SupportStatus
from publishing_research.domain.provenance import SHIPPED_SAMPLE_FINGERPRINTS
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.errors import DatabaseError, DuplicateError, InputError
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.imports import ImportService
from publishing_research.services.keywords import KeywordService
from publishing_research.services.samples import load_samples
from tests.conftest import SAMPLE_FILE
from tests.helpers import (
    SAMPLE_METRICS,
    SAMPLE_TRENDS,
    TRENDS,
    details,
    dump,
    make_project,
    metrics_csv,
    write_file,
)
from tests.test_cli_and_config import CREATE, run
from tests.test_database_guards import raw_insert, raw_source
from tests.test_database_guards_m2 import raw_batch, raw_run

REASON = RetractionCreate(reason="test")
WHY = "My own export; I had only tried it in a sample project"
SAMPLE, SAMPLE_2, REAL, REAL_2 = 1, 2, 4, 5
MINE = metrics_csv("my phrase,320,US,2025-01-01,2025-12-31")
MARKER = "# SYNTHETIC SAMPLE DATA - mine\n"


@pytest.fixture
def world(database: Database) -> Database:
    """Sample projects 1 to 3 and two real projects, 4 and 5."""
    load_samples(database, SAMPLE_FILE)
    assert make_project(database, name="Real").id == REAL
    assert make_project(database, name="Real two").id == REAL_2
    return database


def volumes(database: Database, project: int, path: Path, **choices: Any) -> ImportSummary:
    return ImportService(database).import_keyword_metrics(
        project, path, source_type=SourceType.DATA_PROVIDER, details=details(), **choices
    )


def trends(database: Database, project: int, path: Path, **choices: Any) -> ImportSummary:
    return ImportService(database).import_google_trends(project, path, details=details(), **choices)


def mine(tmp_path: Path, name: str = "mine.csv", content: str = MINE) -> Path:
    return write_file(tmp_path, content, name)


def without_marker(path: Path) -> str:
    return path.read_text(encoding="utf-8").partition("\n")[2]


def overrides(database: Database) -> list[tuple[Any, ...]]:
    return dump(database)["sample_history_overrides"]


def refused(database: Database, match: str, action: Any) -> None:
    before = dump(database)
    with pytest.raises(InputError, match=match):
        action()
    assert dump(database) == before


# ---------------------------------------------------------------- absolute protections

EVERY_CHOICE: list[dict[str, Any]] = [{}, {"history_override_reason": WHY}]


@pytest.mark.parametrize("choices", EVERY_CHOICE, ids=["no option", "history override"])
@pytest.mark.parametrize("kind", ["volumes", "trends"])
def test_shipped_sample_content_stays_blocked(
    tmp_path: Path, world: Database, kind: str, choices: dict[str, Any]
) -> None:
    importer, sample = (volumes, SAMPLE_METRICS) if kind == "volumes" else (trends, SAMPLE_TRENDS)
    path = mine(tmp_path, "unmarked.csv", without_marker(sample))
    refused(world, "synthetic sample data shipped", lambda: importer(world, REAL, path, **choices))


@pytest.mark.parametrize("choices", EVERY_CHOICE, ids=["no option", "history override"])
def test_shipped_content_stays_blocked_when_it_is_also_in_history(
    tmp_path: Path, world: Database, choices: dict[str, Any]
) -> None:
    path = mine(tmp_path, "unmarked.csv", without_marker(SAMPLE_METRICS))
    volumes(world, SAMPLE, path)  # recognised, so no confirmation is needed
    resaved = mine(tmp_path, "again.csv", path.read_text().replace("\n", "\r\n"))
    refused(
        world, "synthetic sample data shipped", lambda: volumes(world, REAL, resaved, **choices)
    )


@pytest.mark.parametrize("choices", EVERY_CHOICE, ids=["no option", "history override"])
def test_the_synthetic_marker_stays_blocked(
    tmp_path: Path, world: Database, choices: dict[str, Any]
) -> None:
    path = mine(tmp_path, content=MARKER + MINE)
    refused(
        world,
        "marked as synthetic sample data.*No option overrides this",
        lambda: volumes(world, REAL, path, **choices),
    )


@pytest.mark.parametrize("choices", EVERY_CHOICE, ids=["no option", "history override"])
def test_removing_the_marker_after_a_sample_import_does_not_help(
    tmp_path: Path, world: Database, choices: dict[str, Any]
) -> None:
    marked = volumes(world, SAMPLE, mine(tmp_path, "marked.csv", MARKER + MINE))
    assert marked.provenance.identified_synthetic
    unmarked = mine(tmp_path, "unmarked.csv")
    refused(
        world,
        "identified as synthetic when imported into sample project 1",
        lambda: volumes(world, REAL, unmarked, **choices),
    )


@pytest.mark.parametrize("choices", EVERY_CHOICE, ids=["no option", "history override"])
def test_a_declared_synthetic_dataset_stays_blocked(
    tmp_path: Path, world: Database, choices: dict[str, Any]
) -> None:
    declared = volumes(world, SAMPLE, mine(tmp_path), declare_synthetic=True)
    assert declared.provenance.synthetic_reasons == ("sample_project", "declared_synthetic")
    assert not declared.provenance.sample_history_confirmed
    EvidenceService(world).retract_source(declared.batch.source_id, REASON)
    resaved = mine(tmp_path, "again.csv", MINE.replace("\n", "\r\n"))
    refused(
        world,
        "identified as synthetic.*even after retraction",
        lambda: volumes(world, REAL, resaved, **choices),
    )


@pytest.mark.parametrize("choices", EVERY_CHOICE, ids=["no option", "history override"])
def test_declaring_data_synthetic_in_a_real_project_is_refused(
    tmp_path: Path, world: Database, choices: dict[str, Any]
) -> None:
    path = mine(tmp_path)
    refused(
        world,
        "declared this data synthetic",
        lambda: volumes(world, REAL, path, declare_synthetic=True, **choices),
    )


def test_identification_wins_over_plain_history(tmp_path: Path, world: Database) -> None:
    volumes(world, SAMPLE, mine(tmp_path), confirm_sample_history=True)
    resaved = mine(tmp_path, "declared.csv", MINE.replace("\n", "\r\n"))
    volumes(world, SAMPLE_2, resaved, declare_synthetic=True)
    third = mine(tmp_path, "third.csv", MINE.replace("\n", "\r"))
    refused(
        world,
        "identified as synthetic.*sample project 2",
        lambda: volumes(world, REAL, third, history_override_reason=WHY),
    )


def test_identification_carries_to_later_copies(tmp_path: Path, world: Database) -> None:
    volumes(world, SAMPLE, mine(tmp_path), declare_synthetic=True)
    copy = volumes(world, SAMPLE_2, mine(tmp_path))  # recognised: no confirmation asked
    assert copy.provenance.synthetic_reasons == ("sample_project", "identified_earlier")
    assert copy.provenance.identified_synthetic


# ---------------------------------------------------------------- sample-project history


@pytest.fixture
def tried(tmp_path: Path, world: Database) -> Database:
    """MINE was tried in sample project 1, without being identified as synthetic."""
    volumes(world, SAMPLE, mine(tmp_path, "tried.csv"), confirm_sample_history=True)
    return world


@pytest.mark.parametrize("kind", ["volumes", "trends"])
def test_history_matches_are_rejected_by_default(
    tmp_path: Path, world: Database, kind: str
) -> None:
    importer, content = (volumes, MINE) if kind == "volumes" else (trends, TRENDS)
    importer(world, SAMPLE, mine(tmp_path, content=content), confirm_sample_history=True)
    resaved = mine(tmp_path, "again.csv", content.replace("\n", "\r\n"))
    for path in (tmp_path / "mine.csv", resaved):
        refused(
            world,
            "imported into sample project 1 .*--override-sample-history",
            lambda p=path: importer(world, REAL, p),
        )


def test_history_can_be_overridden_with_a_reason(tmp_path: Path, tried: Database) -> None:
    summary = volumes(tried, REAL, mine(tmp_path), history_override_reason=f"  {WHY}  ")
    [sample_batch, real_batch] = [r[0] for r in dump(tried)["import_batches"]]
    assert summary.batch.id == real_batch
    assert summary.provenance.history_override_reason == WHY
    assert summary.provenance.history_override_matches == (sample_batch,)
    assert not summary.provenance.synthetic
    assert summary.provenance.synthetic_reasons == ()
    assert any(
        f"this import (batch {real_batch}) matches sample-project batch(es) {sample_batch}" in n
        for n in summary.notes
    )
    records = KeywordService(tried).list_keywords(REAL)
    mine_record = next(r for r in records if r.keyword.text == "my phrase")
    assert mine_record.status is SupportStatus.SUPPORTED


def test_the_audit_trail_is_complete(tmp_path: Path, tried: Database) -> None:
    before = dump(tried)
    summary = volumes(tried, REAL, mine(tmp_path), history_override_reason=WHY)

    [row] = overrides(tried)
    _, current_batch, matched_batch, reason, recorded_at = row
    assert (current_batch, matched_batch, reason) == (summary.batch.id, 1, WHY)
    assert recorded_at.startswith("20")
    # The same facts are in the import's own immutable run record...
    run_record = KeywordService(tried).list_runs(REAL)[-1]
    assert run_record.id == summary.batch.run_id
    assert run_record.parameters["history_override_reason"] == WHY
    assert run_record.parameters["history_override_matches"] == [1]
    # ...and are what listing the imports reads back.
    [listed] = ImportService(tried).list_imports(REAL)
    assert listed.provenance == summary.provenance
    # Nothing that existed before was touched.
    after = dump(tried)
    for table, rows in before.items():
        if table != "sqlite_sequence":
            assert after[table][: len(rows)] == rows, table


def test_every_matching_sample_batch_is_recorded(tmp_path: Path, tried: Database) -> None:
    resaved = mine(tmp_path, "two.csv", MINE.replace("\n", "\r\n"))
    volumes(tried, SAMPLE_2, resaved, confirm_sample_history=True)
    summary = volumes(tried, REAL, mine(tmp_path), history_override_reason=WHY)
    assert summary.provenance.history_override_matches == (1, 2)
    assert [(r[1], r[2]) for r in overrides(tried)] == [(3, 1), (3, 2)]


@pytest.mark.parametrize("blank", ["", "   ", "\n\t "])
def test_an_empty_override_reason_is_rejected(tmp_path: Path, tried: Database, blank: str) -> None:
    path = mine(tmp_path)
    refused(
        tried,
        "needs a non-empty explanation",
        lambda: volumes(tried, REAL, path, history_override_reason=blank),
    )


@pytest.mark.parametrize("bad", ["x" * 501, "bad\x00reason"], ids=["too long", "control"])
def test_an_invalid_override_reason_writes_nothing(
    tmp_path: Path, tried: Database, bad: str
) -> None:
    before = dump(tried)
    with pytest.raises(ValidationError):
        volumes(tried, REAL, mine(tmp_path), history_override_reason=bad)
    assert dump(tried) == before


@pytest.mark.parametrize("bad", ["x" * 501, "bad\x00reason"], ids=["too long", "control"])
def test_an_invalid_reason_is_refused_even_when_not_needed(
    tmp_path: Path, world: Database, bad: str
) -> None:
    before = dump(world)
    with pytest.raises(ValidationError):
        volumes(world, REAL, mine(tmp_path), history_override_reason=bad)
    assert dump(world) == before


def test_the_override_must_be_given_every_time(tmp_path: Path, tried: Database) -> None:
    first = volumes(tried, REAL, mine(tmp_path), history_override_reason=WHY)
    refused(tried, "--override-sample-history", lambda: volumes(tried, REAL_2, mine(tmp_path)))
    EvidenceService(tried).retract_source(first.batch.source_id, REASON)
    refused(tried, "--override-sample-history", lambda: volumes(tried, REAL, mine(tmp_path)))
    volumes(tried, REAL, mine(tmp_path), history_override_reason="Redone after retraction")
    assert [r[3] for r in overrides(tried)] == [WHY, "Redone after retraction"]  # both kept


def test_an_unneeded_override_is_not_recorded(tmp_path: Path, world: Database) -> None:
    summary = volumes(world, REAL, mine(tmp_path), history_override_reason=WHY)
    assert summary.provenance.history_override_reason is None
    assert any("--override-sample-history was not needed" in n for n in summary.notes)
    assert overrides(world) == []


def test_the_override_has_no_effect_in_a_sample_project(tmp_path: Path, tried: Database) -> None:
    resaved = mine(tmp_path, "two.csv", MINE.replace("\n", "\r\n"))
    refused(
        tried,
        "--confirm-sample-history",
        lambda: volumes(tried, SAMPLE_2, resaved, history_override_reason=WHY),
    )
    assert overrides(tried) == []


# ------------------------------------------- the override overrides nothing else


def test_override_does_not_bypass_the_identical_file_check(tmp_path: Path, tried: Database) -> None:
    volumes(tried, REAL, mine(tmp_path), history_override_reason=WHY)
    with pytest.raises(DuplicateError, match="This file was already imported"):
        volumes(tried, REAL, mine(tmp_path), history_override_reason=WHY)


def test_override_and_same_content_reason_are_separate(tmp_path: Path, tried: Database) -> None:
    volumes(tried, REAL, mine(tmp_path), history_override_reason=WHY)
    resaved = mine(tmp_path, "two.csv", MINE.replace("\n", "\r\n"))
    with pytest.raises(DuplicateError, match="--allow-same-content"):
        volumes(tried, REAL, resaved, history_override_reason=WHY)
    refused(
        tried,
        "--override-sample-history",
        lambda: volumes(tried, REAL, resaved, same_content_reason="second source"),
    )
    both = volumes(
        tried, REAL, resaved, history_override_reason=WHY, same_content_reason="second source"
    )
    assert both.provenance.history_override_matches == (1,)
    assert both.provenance.same_content_as == (2,)


def test_override_does_not_bypass_the_trends_wording_rule(tmp_path: Path, tried: Database) -> None:
    path = mine(tmp_path, "google_trends.csv")
    refused(
        tried,
        "mentions Google Trends",
        lambda: volumes(tried, REAL, path, history_override_reason=WHY),
    )


# ---------------------------------------------------------------- confirmation


@pytest.mark.parametrize("kind", ["volumes", "trends"])
def test_unrecognised_data_needs_confirmation_for_a_sample_project(
    tmp_path: Path, world: Database, kind: str
) -> None:
    importer, content = (volumes, MINE) if kind == "volumes" else (trends, TRENDS)
    path = mine(tmp_path, content=content)
    before = dump(world)
    with pytest.raises(InputError) as caught:
        importer(world, SAMPLE, path)
    message = str(caught.value)
    for part in (
        "Project 1 is a sample project",
        "not marked or recognised as synthetic",
        "sample-project history",
        "into a real project will be rejected unless it uses --override-sample-history",
        "Nothing was written",
        "--confirm-sample-history",
        "--declare-synthetic",
        "use another one (--db)",
    ):
        assert part in message
    assert dump(world) == before


def test_confirmed_data_is_not_called_synthetic(tmp_path: Path, world: Database) -> None:
    summary = volumes(world, SAMPLE, mine(tmp_path), confirm_sample_history=True)
    provenance = summary.provenance
    assert provenance.synthetic_reasons == ("sample_project",)
    assert provenance.sample_history_confirmed
    assert not provenance.identified_synthetic
    # It still carries the containment flag that everything in a sample project has.
    assert provenance.synthetic
    assert any("They were NOT identified as synthetic" in n for n in summary.notes)
    assert not any(n.startswith("Identified as synthetic") for n in summary.notes)


def test_confirmation_is_needed_again_for_another_sample_project(
    tmp_path: Path, tried: Database
) -> None:
    refused(tried, "--confirm-sample-history", lambda: volumes(tried, SAMPLE_2, mine(tmp_path)))


@pytest.mark.parametrize("kind", ["marked", "shipped without marker"])
def test_recognised_synthetic_data_needs_no_confirmation(
    tmp_path: Path, world: Database, kind: str
) -> None:
    content = MARKER + MINE if kind == "marked" else without_marker(SAMPLE_METRICS)
    summary = volumes(world, SAMPLE, mine(tmp_path, content=content))
    assert summary.provenance.identified_synthetic
    assert not summary.provenance.sample_history_confirmed


def test_unneeded_confirmation_is_not_recorded(world: Database) -> None:
    summary = volumes(world, SAMPLE, SAMPLE_METRICS, confirm_sample_history=True)
    assert not summary.provenance.sample_history_confirmed
    assert any("--confirm-sample-history was not needed" in n for n in summary.notes)


def test_confirming_for_a_real_project_flags_a_likely_wrong_id(
    tmp_path: Path, world: Database
) -> None:
    path = mine(tmp_path)
    refused(
        world,
        "applies only to sample projects.*Check the project ID",
        lambda: volumes(world, REAL, path, confirm_sample_history=True),
    )


def test_confirm_and_declare_cannot_be_combined(tmp_path: Path, world: Database) -> None:
    path = mine(tmp_path)
    refused(
        world,
        "not both",
        lambda: volumes(world, SAMPLE, path, confirm_sample_history=True, declare_synthetic=True),
    )


@pytest.mark.parametrize("choice", ["confirm_sample_history", "declare_synthetic"])
def test_a_warning_when_a_real_project_already_holds_the_figures(
    tmp_path: Path, world: Database, choice: str
) -> None:
    volumes(world, REAL, mine(tmp_path))
    summary = volumes(world, SAMPLE, mine(tmp_path), **{choice: True})
    assert any("WARNING: real-project batch(es) 1 already hold" in n for n in summary.notes)
    assert ImportService(world).list_imports(REAL)[0].batch.id == 1  # left as it was


# ---------------------------------------------------------------- ordinary real imports


@pytest.mark.parametrize("kind", ["volumes", "trends"])
def test_normal_real_imports_are_unaffected(tmp_path: Path, tried: Database, kind: str) -> None:
    importer, content = (volumes, metrics_csv()) if kind == "volumes" else (trends, TRENDS)
    summary = importer(tried, REAL, mine(tmp_path, "other.csv", content))
    provenance = summary.provenance
    assert not provenance.synthetic
    assert (provenance.synthetic_reasons, provenance.sample_history_confirmed) == ((), False)
    assert (provenance.history_override_reason, provenance.history_override_matches) == (None, ())
    assert overrides(tried) == []
    assert not any("sample" in note.casefold() for note in summary.notes)
    # A second real project is isolated from the first.
    importer(tried, REAL_2, mine(tmp_path, "other.csv", content))


# ---------------------------------------------------------------- nothing partial


def test_a_failure_writing_the_audit_record_saves_nothing(
    tmp_path: Path, tried: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*_: object) -> None:
        raise RuntimeError("crash")

    monkeypatch.setattr(ImportRepository, "add_history_override", explode)
    before = dump(tried)
    with pytest.raises(RuntimeError):
        volumes(tried, REAL, mine(tmp_path), history_override_reason=WHY)
    assert dump(tried) == before


def test_the_database_will_not_complete_an_override_without_its_audit_record(
    tmp_path: Path, tried: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ImportRepository, "add_history_override", lambda *_: None)
    before = dump(tried)
    with pytest.raises(DatabaseError, match="must be recorded before the run completes"):
        volumes(tried, REAL, mine(tmp_path), history_override_reason=WHY)
    assert dump(tried) == before


# ---------------------------------------------------------------- checks under the lock


def race(monkeypatch: pytest.MonkeyPatch, first: Any) -> None:
    """Run `first` between the early checks and the write transaction."""
    original = ImportService._save
    done: list[bool] = []

    def another_process_first(self: ImportService, *args: Any) -> Any:
        if not done:
            done.append(True)
            first()
        return original(self, *args)

    monkeypatch.setattr(ImportService, "_save", another_process_first)


def test_data_identified_during_an_import_is_still_refused(
    tmp_path: Path, tried: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = mine(tmp_path)
    copy = mine(tmp_path, "copy.csv", MINE.replace("\n", "\r\n"))
    race(monkeypatch, lambda: volumes(tried, SAMPLE_2, copy, declare_synthetic=True))
    with pytest.raises(InputError, match="identified as synthetic"):
        volumes(tried, REAL, path, history_override_reason=WHY)
    assert ImportService(tried).list_imports(REAL) == []


def test_a_match_that_appears_during_an_import_is_recorded(
    tmp_path: Path, tried: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = mine(tmp_path)
    copy = mine(tmp_path, "copy.csv", MINE.replace("\n", "\r\n"))
    race(monkeypatch, lambda: volumes(tried, SAMPLE_2, copy, confirm_sample_history=True))
    summary = volumes(tried, REAL, path, history_override_reason=WHY)
    assert summary.provenance.history_override_matches == (1, 2)


# ---------------------------------------------------------------- database backstops


def test_override_records_are_append_only(tmp_path: Path, tried: Database) -> None:
    volumes(tried, REAL, mine(tmp_path), history_override_reason=WHY)
    before = dump(tried)
    for sql in (
        "UPDATE sample_history_overrides SET reason = 'changed'",
        "DELETE FROM sample_history_overrides",
        "INSERT OR REPLACE INTO sample_history_overrides SELECT * FROM sample_history_overrides",
    ):
        with pytest.raises(DatabaseError), tried.transaction(write=True) as connection:
            connection.execute(sql)
    assert dump(tried) == before


@pytest.mark.parametrize("known", ["shipped", "identified"])
def test_database_refuses_synthetic_data_even_with_a_valid_looking_override(
    tmp_path: Path, tried: Database, monkeypatch: pytest.MonkeyPatch, known: str
) -> None:
    if known == "shipped":
        path = mine(tmp_path, content=without_marker(SAMPLE_METRICS))
        volumes(tried, SAMPLE_2, path)
        monkeypatch.setattr(
            "publishing_research.services.imports.SHIPPED_SAMPLE_FINGERPRINTS", frozenset()
        )
    else:
        path = mine(tmp_path)
        resaved = mine(tmp_path, "d.csv", MINE.replace("\n", "\r\n"))
        volumes(tried, SAMPLE_2, resaved, declare_synthetic=True)
    # As if the application's own refusal were missing.
    monkeypatch.setattr(ImportRepository, "is_identified_synthetic", lambda *_: False)
    before = dump(tried)
    with pytest.raises(DatabaseError, match="synthetic sample figures"):
        volumes(tried, REAL, path, history_override_reason=WHY)
    assert dump(tried) == before


FIGURES, OTHER = "d" * 64, "e" * 64


def record(**extra: Any) -> str:
    values = {
        "provenance_version": 1,
        "metric_type": "search_volume",
        "source_type": "data_provider",
        "synthetic": False,
        "synthetic_reasons": [],
        "fingerprint_version": 1,
        "figures_fingerprint": FIGURES,
    }
    return json.dumps({**values, **extra})


def raw_import(
    database: Database, project: int, parameters: str, *, synthetic: bool = False
) -> int:
    """One batch written with SQL alone. Returns its ID."""
    number = len(dump(database)["research_runs"]) + 1
    # Every row gets its own content fingerprint, so the same-data rule stays out of it.
    own = hashlib.sha256(f"content {number}".encode()).hexdigest()
    parameters = json.dumps({**json.loads(parameters), "content_fingerprint": own})
    raw_insert(database, "research_runs", raw_run(project_id=project, parameters=parameters))
    raw_insert(
        database,
        "sources",
        raw_source(
            project_id=project,
            source_type="data_provider",
            url=None,
            reference="r",
            collection_method="sample_data" if synthetic else "file_import",
            is_synthetic=int(synthetic),
        ),
    )
    source_id = len(dump(database)["sources"])
    raw_insert(
        database,
        "import_batches",
        raw_batch(
            project_id=project,
            run_id=number,
            source_id=source_id,
            checksum=hashlib.sha256(str(number).encode()).hexdigest(),
        ),
    )
    return len(dump(database)["import_batches"])


@pytest.fixture
def raw_world(database: Database) -> Database:
    """Batch 1: sample history. Batch 2: other figures, sample. Batch 3: real."""
    for sample in (True, False, False):
        number = len(dump(database)["research_projects"]) + 1
        if sample:
            load_samples(database, SAMPLE_FILE)  # projects 1 to 3
        else:
            make_project(database, name=f"Real {number}")
    sample_record = {"synthetic": True, "synthetic_reasons": ["sample_project"]}
    # load_samples added its own sources; batches are numbered from 1.
    raw_import(database, SAMPLE, record(**sample_record), synthetic=True)
    raw_import(
        database,
        SAMPLE,
        record(**sample_record, figures_fingerprint=OTHER),
        synthetic=True,
    )
    raw_import(database, REAL, record(figures_fingerprint="f" * 64))
    return database


GOOD_OVERRIDE = {"history_override_reason": "why", "history_override_matches": [1]}


def test_database_accepts_a_complete_override(raw_world: Database) -> None:
    # Guards the refusals below against failing for an unrelated reason.
    batch = raw_import(raw_world, REAL_2, record(**GOOD_OVERRIDE))
    raw_insert(
        raw_world,
        "sample_history_overrides",
        {"import_batch_id": batch, "matched_batch_id": 1, "reason": "why", "recorded_at": "t"},
    )


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"history_override_reason": "why"},
        {"history_override_matches": [1]},
        {"history_override_reason": " \n ", "history_override_matches": [1]},
        {"history_override_reason": "why", "history_override_matches": []},
    ],
    ids=["nothing", "no matches", "no reason", "blank reason", "empty matches"],
)
def test_database_requires_a_complete_override_for_history(
    raw_world: Database, extra: dict[str, Any]
) -> None:
    before = len(dump(raw_world)["import_batches"])
    with pytest.raises(DatabaseError, match=r"recorded override|must give a reason"):
        raw_import(raw_world, REAL_2, record(**extra))
    assert len(dump(raw_world)["import_batches"]) == before


@pytest.mark.parametrize(
    "matches",
    [[1, 2], [1, 3], [1, 99]],
    ids=["other figures", "a real batch", "no such batch"],
)
def test_database_refuses_an_override_naming_the_wrong_batches(
    raw_world: Database, matches: list[int]
) -> None:
    parameters = record(history_override_reason="why", history_override_matches=matches)
    with pytest.raises(DatabaseError, match="name matching sample imports"):
        raw_import(raw_world, REAL_2, parameters)


def test_database_refuses_a_real_batch_named_as_sample_history(raw_world: Database) -> None:
    """Even one holding the very same figures."""
    real = raw_import(raw_world, REAL, record(**GOOD_OVERRIDE))
    raw_insert(
        raw_world,
        "sample_history_overrides",
        {"import_batch_id": real, "matched_batch_id": 1, "reason": "why", "recorded_at": "t"},
    )
    parameters = record(history_override_reason="why", history_override_matches=[1, real])
    with pytest.raises(DatabaseError, match="name matching sample imports"):
        raw_import(raw_world, REAL_2, parameters)


@pytest.mark.parametrize("reason", [None, "", " \n\t "])
def test_the_history_rule_requires_a_reason_on_its_own(
    raw_world: Database, reason: str | None
) -> None:
    """Two rules check the reason. This one must hold if the other were missing."""
    with raw_world.transaction(write=True) as connection:
        connection.execute("DROP TRIGGER import_batches_history_override_is_applicable")
    extra: dict[str, Any] = {"history_override_matches": [1]}
    if reason is not None:
        extra["history_override_reason"] = reason
    with pytest.raises(DatabaseError, match="need a recorded override"):
        raw_import(raw_world, REAL_2, record(**extra))


def test_database_requires_every_match_to_be_named(raw_world: Database) -> None:
    sample_record = {"synthetic": True, "synthetic_reasons": ["sample_project"]}
    raw_import(raw_world, SAMPLE_2, record(**sample_record), synthetic=True)
    with pytest.raises(DatabaseError, match="need a recorded override"):
        raw_import(raw_world, REAL_2, record(**GOOD_OVERRIDE))


@pytest.mark.parametrize(
    ("project", "figures"),
    [(REAL_2, "a" * 64), (SAMPLE_2, FIGURES)],
    ids=["no history to override", "sample project"],
)
def test_database_refuses_an_override_where_none_applies(
    raw_world: Database, project: int, figures: str
) -> None:
    sample = project == SAMPLE_2
    extra: dict[str, Any] = {**GOOD_OVERRIDE, "figures_fingerprint": figures}
    if sample:
        extra |= {"synthetic": True, "synthetic_reasons": ["sample_project"]}
    with pytest.raises(DatabaseError, match="must give a reason and name matching"):
        raw_import(raw_world, project, record(**extra), synthetic=sample)


@pytest.mark.parametrize(
    "reason", ["file_marker", "shipped_sample_content", "declared_synthetic", "identified_earlier"]
)
def test_database_applies_every_identifying_reason(raw_world: Database, reason: str) -> None:
    identified = record(synthetic=True, synthetic_reasons=["sample_project", reason])
    raw_import(raw_world, SAMPLE_2, identified, synthetic=True)
    override = record(history_override_reason="why", history_override_matches=[1, 4])
    with pytest.raises(DatabaseError, match="synthetic sample figures"):
        raw_import(raw_world, REAL_2, override)
    # A real project's own record claiming the reason is refused as well. These
    # figures are in no history, so only the synthetic-data rule can refuse them.
    claimed = record(synthetic_reasons=[reason], figures_fingerprint="a" * 64)
    with pytest.raises(DatabaseError, match="synthetic sample figures"):
        raw_import(raw_world, REAL_2, claimed)


@pytest.mark.parametrize(
    "change",
    [
        {"matched_batch_id": 2},  # not named by the import
        {"reason": "another reason"},
        {"import_batch_id": 3},  # an import without an override
        {"reason": "   "},
        {"matched_batch_id": None},
    ],
)
def test_database_refuses_an_audit_row_that_does_not_match(
    raw_world: Database, change: dict[str, Any]
) -> None:
    batch = raw_import(raw_world, REAL_2, record(**GOOD_OVERRIDE))
    row = {"import_batch_id": batch, "matched_batch_id": 1, "reason": "why", "recorded_at": "t"}
    with pytest.raises(DatabaseError):
        raw_insert(raw_world, "sample_history_overrides", {**row, **change})


def test_no_audit_row_can_be_added_after_the_import_finished(
    tmp_path: Path, tried: Database
) -> None:
    summary = volumes(tried, REAL, mine(tmp_path), history_override_reason=WHY)
    with pytest.raises(DatabaseError, match="unfinished import"):
        raw_insert(
            tried,
            "sample_history_overrides",
            {
                "import_batch_id": summary.batch.id,
                "matched_batch_id": 1,
                "reason": WHY,
                "recorded_at": "t",
            },
        )


# ---------------------------------------------------------------- migration 0004

RELEASED = {
    "0001_foundation.sql": ("c283985105e304cd9f06512217b56da37c825a62dea1090709e507c36b2ec897"),
    "0002_keyword_research.sql": (
        "5e1dc1730aa4bd72e72e38550d8ea148aa06b72a832ff0f1a9d9dea30b17b9c5"
    ),
    "0003_import_provenance.sql": (
        "c5975b20b48e119fc2010ce1a6ce32a3c44358ce17c88233f3ea17e5e5aaf4dd"
    ),
}


@pytest.mark.parametrize("name", list(RELEASED))
def test_earlier_migrations_are_unchanged(name: str) -> None:
    assert hashlib.sha256((MIGRATIONS_DIR / name).read_bytes()).hexdigest() == RELEASED[name]


def schema(database: Database) -> dict[tuple[str, str], str]:
    with database.transaction() as connection:
        rows = connection.execute(
            "SELECT type, name, coalesce(sql, '') FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
        )
        return {(r[0], r[1]): r[2] for r in rows}


def test_0004_replaces_one_trigger_and_adds_the_audit_table(tmp_path: Path) -> None:
    earlier = tmp_path / "scripts"
    earlier.mkdir()
    for name in RELEASED:
        shutil.copy(MIGRATIONS_DIR / name, earlier)
    path = tmp_path / "upgrade.db"
    old = Database(path, earlier)
    assert old.migrate() == [1, 2, 3]
    load_samples(old, SAMPLE_FILE)
    make_project(old, name="Real")
    before_schema, before_rows = schema(old), dump(old)

    # Only up to 0004, so that this shows what 0004 itself does.
    four = tmp_path / "up-to-0004"
    shutil.copytree(earlier, four)
    shutil.copy(MIGRATIONS_DIR / "0004_sample_history_override.sql", four)
    new = Database(path, four)
    with pytest.raises(DatabaseError, match="not up to date"):
        new.check_ready()
    assert new.migrate() == [4]
    assert new.migrate() == []
    after_schema, after_rows = schema(new), dump(new)

    assert set(before_schema) - set(after_schema) == {
        ("trigger", "import_batches_no_synthetic_figures_in_real_project")
    }
    for key in set(before_schema) & set(after_schema):
        assert after_schema[key] == before_schema[key], key
    added = set(after_schema) - set(before_schema)
    assert {name for kind, name in added if kind == "table"} == {"sample_history_overrides"}
    assert sum(kind == "trigger" for kind, _ in added) == 7
    for table, rows in before_rows.items():
        if table not in ("schema_migrations", "sqlite_sequence"):
            assert after_rows[table] == rows, table
    with pytest.raises(DatabaseError, match="newer"):
        Database(path, earlier).check_ready()


def test_shipped_fingerprints_match_migration_0004() -> None:
    sql = (MIGRATIONS_DIR / "0004_sample_history_override.sql").read_text(encoding="utf-8")
    listed = sql.split("'$.figures_fingerprint') IN (")[1].split(")")[0]
    assert {part.strip(" \n'") for part in listed.split(",")} == SHIPPED_SAMPLE_FINGERPRINTS


# ---------------------------------------------------------------- command line


def cli_import(capsys: pytest.CaptureFixture[str], project: str, *extra: str) -> Any:
    return run(
        capsys, "import", "keywords", project, "--file", "mine.csv", "--source-type",
        "data_provider", "--title", "t", "--collected-on", "2026-01-15", "--country", "US",
        *extra,
    )  # fmt: skip


def test_command_line_confirmation_and_override(capsys: pytest.CaptureFixture[str]) -> None:
    Path("mine.csv").write_text(MINE)
    run(capsys, "init-db")
    run(capsys, "samples", "load", "--file", str(SAMPLE_FILE))
    run(capsys, *CREATE)

    code, _, err = cli_import(capsys, "1")
    assert code == 1
    assert "add --confirm-sample-history" in err
    code, out, err = cli_import(capsys, "1", "--confirm-sample-history")
    assert code == 0, err
    assert "Data origin:             sample project; NOT identified as synthetic" in out
    assert "sample project, not identified as synthetic" in run(capsys, "import", "list", "1")[1]

    code, _, err = cli_import(capsys, "4")
    assert code == 1
    assert "--override-sample-history" in err
    code, _, err = cli_import(capsys, "4", "--override-sample-history", "  ")
    assert code == 1
    assert "non-empty explanation" in err
    code, out, err = cli_import(capsys, "4", "--override-sample-history", WHY)
    assert code == 0, err
    assert "this import (batch 2) matches sample-project batch(es) 1" in out
    listed = run(capsys, "import", "list", "4")[1]
    assert f"Sample-history override: batch 2 matches sample batch(es) 1; reason: {WHY}" in listed


def test_command_line_declare_synthetic(capsys: pytest.CaptureFixture[str]) -> None:
    Path("mine.csv").write_text(MINE)
    run(capsys, "init-db")
    run(capsys, "samples", "load", "--file", str(SAMPLE_FILE))
    code, out, err = cli_import(capsys, "1", "--declare-synthetic")
    assert code == 0, err
    assert "SYNTHETIC (sample project, declared synthetic)" in out
    assert "data origin: SYNTHETIC" in run(capsys, "import", "list", "1")[1]


def test_command_line_refuses_both_origin_flags(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli_import(capsys, "1", "--confirm-sample-history", "--declare-synthetic")
    assert stopped.value.code == 2
    assert "not allowed with" in capsys.readouterr().err
