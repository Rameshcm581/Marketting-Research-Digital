import json
from pathlib import Path
from typing import Any

import pytest

from publishing_research.db.database import Database
from publishing_research.domain.llm_policy import can_send_to_llm
from publishing_research.domain.project import ProjectCreate
from publishing_research.errors import DuplicateError, InputError
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.projects import ProjectService
from publishing_research.services.samples import load_samples
from tests.conftest import SAMPLE_FILE
from tests.factories import project_data


def sample_content() -> dict[str, Any]:
    return json.loads(SAMPLE_FILE.read_text(encoding="utf-8"))


def write(tmp_path: Path, content: dict[str, Any]) -> Path:
    path = tmp_path / "samples.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def test_shipped_samples_load_and_are_clearly_synthetic(
    database: Database, projects: ProjectService, evidence: EvidenceService
) -> None:
    result = load_samples(database, SAMPLE_FILE)
    assert len(result.created) == 3
    allowed = []
    for project in projects.list_projects():
        assert project.is_sample
        assert project.name.startswith("SAMPLE")
        for source in evidence.list_sources(project.id):
            assert source.is_synthetic
            assert source.title.startswith("SYNTHETIC")
            if source.url:
                assert source.url.startswith("https://example.com/")
            if can_send_to_llm(source):
                allowed.append(source.source_type)
    assert allowed == ["survey"]


def test_loading_twice_creates_no_duplicates(
    database: Database, projects: ProjectService, evidence: EvidenceService
) -> None:
    first = load_samples(database, SAMPLE_FILE)
    counts = [len(evidence.list_evidence(p.id)) for p in projects.list_projects()]
    second = load_samples(database, SAMPLE_FILE)
    assert second.created == ()
    assert second.skipped == first.created
    assert [len(evidence.list_evidence(p.id)) for p in projects.list_projects()] == counts


@pytest.mark.parametrize(
    "bad_evidence",
    [
        {"classification": "estimate", "excerpt": "no method"},
        {"classification": "observed", "excerpt": "x", "source_id": 1},
    ],
)
def test_failed_load_leaves_nothing_behind(
    tmp_path: Path, database: Database, projects: ProjectService, bad_evidence: dict[str, Any]
) -> None:
    content = sample_content()
    content["projects"][1]["sources"][0]["evidence"].append(bad_evidence)
    with pytest.raises(InputError):
        load_samples(database, write(tmp_path, content))
    assert projects.list_projects() == []


def test_sample_sources_must_be_synthetic(tmp_path: Path, database: Database) -> None:
    content = sample_content()
    source = content["projects"][0]["sources"][0]["source"]
    source.update(is_synthetic=False, collection_method="manual_entry")
    with pytest.raises(InputError, match="is_synthetic"):
        load_samples(database, write(tmp_path, content))


def test_samples_never_touch_a_real_project(
    database: Database, projects: ProjectService, evidence: EvidenceService
) -> None:
    name = sample_content()["projects"][1]["project"]["name"]
    real = projects.create(ProjectCreate.model_validate(project_data(name=name)))
    with pytest.raises(DuplicateError, match="real project"):
        load_samples(database, SAMPLE_FILE)
    assert projects.list_projects() == [real]
    assert evidence.list_sources(real.id) == []


@pytest.mark.parametrize("content", [b"not json", b"\xff\xfe", b"{}"])
def test_unreadable_sample_files_are_input_errors(
    tmp_path: Path, database: Database, content: bytes
) -> None:
    path = tmp_path / "bad.json"
    path.write_bytes(content)
    with pytest.raises(InputError):
        load_samples(database, path)


def test_missing_sample_file(tmp_path: Path, database: Database) -> None:
    with pytest.raises(InputError, match="Cannot read"):
        load_samples(database, tmp_path / "none.json")
