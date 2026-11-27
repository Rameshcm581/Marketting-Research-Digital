"""What may never reach a provider. In every refusal here the provider receives nothing."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from publishing_research.db.database import Database
from publishing_research.db.repositories.keywords import KeywordRepository
from publishing_research.db.repositories.projects import ProjectRepository
from publishing_research.domain.enums import KeywordOrigin, MetricKind, SourceType
from publishing_research.domain.llm import (
    GrantCreate,
    LlmTask,
    ProviderKind,
    RevocationCreate,
)
from publishing_research.domain.llm_policy import (
    Association,
    external_data_block_reason,
    grant_block_reason,
    keyword_llm_block_reason,
)
from publishing_research.domain.project import ProjectCreate
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.errors import (
    DatabaseError,
    InputError,
    LlmConfigurationError,
    NotFoundError,
    PolicyDeniedError,
)
from publishing_research.services.imports import ImportService
from publishing_research.services.keywords import KeywordService
from publishing_research.services.projects import ProjectService
from tests.factories import project_data
from tests.helpers import details, dump, make_project, metrics_csv, write_file
from tests.llm_support import (
    ALLOWED,
    EXTERNAL_CONFIG,
    FORGED,
    DurableBudget,
    World,
    approve,
    external_spec,
)
from tests.test_database_guards import raw_insert, raw_source
from tests.test_marketplace_protection import IDENTIFIED

WHY = RetractionCreate(reason="test")
BLOCKED = "marketplace content is blocked"
NO_GRANT = "no permission has been granted for this evidence record"


@pytest.fixture
def world(database: Database) -> World:
    return World(database, make_project(database).id)


def denied(world: World, spec: Any, gateway: Any = None) -> dict[str, str]:
    """Both preview and execute refuse; nothing is created, reserved, recorded or sent."""
    gateway = gateway or world.gateway()
    before = dump(world.database)
    with pytest.raises(PolicyDeniedError) as first:
        gateway.preview(spec)
    with pytest.raises(PolicyDeniedError) as second:
        gateway.execute(spec, FORGED)
    assert first.value.denials == second.value.denials
    assert world.fakes.created == []
    assert world.fakes.sent == []
    assert world.budget.committed_micro_usd() == 0
    assert dump(world.database) == before
    return {denial.item: denial.reason for denial in first.value.denials}


def refused_for_real_provider(world: World, spec: Any, gateway: Any) -> dict[str, str]:
    """Preview applies the content rules; execute refuses any real provider outright."""
    before = dump(world.database)
    with pytest.raises(PolicyDeniedError) as caught:
        gateway.preview(spec)
    with pytest.raises(LlmConfigurationError, match="Real providers are unavailable"):
        gateway.execute(spec, FORGED)
    assert world.fakes.created == []
    assert dump(world.database) == before
    return {denial.item: denial.reason for denial in caught.value.denials}


# ---------------------------------------------------------------- the permitted case


def test_the_control_request_is_permitted_and_sent(world: World) -> None:
    # Every refusal below would be meaningless if nothing could ever be sent.
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    gateway.execute(spec, approve(gateway.preview(spec)))
    assert len(world.fakes.sent) == 1


# ---------------------------------------------------------------- sources


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"llm_use_permission": "unknown"}, "permission for LLM use has not been recorded"),
        ({"llm_use_permission": "prohibited"}, "LLM use is prohibited for this source"),
    ],
)
def test_unknown_and_prohibited_sources_are_refused(
    world: World, overrides: dict[str, str], reason: str
) -> None:
    item = world.evidence(world.source(llm_permission_basis=None, **overrides).id)
    assert denied(world, world.spec(item.id)) == {f"E{item.id}": reason}
    # Not even a forced grant makes an unpermitted source sendable.
    with pytest.raises(DatabaseError, match="cannot be permitted"):
        world.forced_grant(item.id)
    with pytest.raises(InputError, match="cannot be permitted"):
        world.grant(item.id)


def test_a_source_that_records_no_choice_defaults_to_refused(world: World) -> None:
    source = world.source(llm_use_permission="unknown", llm_permission_basis=None)
    item = world.evidence(source.id)
    assert "not been recorded" in denied(world, world.spec(item.id))[f"E{item.id}"]


def test_a_retracted_source_is_refused_even_with_a_grant(world: World) -> None:
    item = world.permitted()
    world.records.retract_source(item.source_id, WHY)
    assert denied(world, world.spec(item.id)) == {f"E{item.id}": "source is retracted"}


def test_retracted_evidence_is_refused_even_with_a_grant(world: World) -> None:
    item = world.permitted()
    world.records.retract_evidence(item.id, WHY)
    assert denied(world, world.spec(item.id)) == {f"E{item.id}": "evidence is retracted"}
    with pytest.raises(InputError, match="evidence is retracted"):
        world.grant(item.id)


# ---------------------------------------------------------------- evidence grants


def test_an_allowed_source_is_not_enough_without_an_evidence_grant(world: World) -> None:
    item = world.evidence(world.source().id)
    assert denied(world, world.spec(item.id)) == {f"E{item.id}": NO_GRANT}


def test_evidence_added_later_to_a_permitted_source_is_refused(world: World) -> None:
    item = world.permitted()
    later = world.evidence(item.source_id, excerpt="pasted afterwards")
    assert denied(world, world.spec(later.id)) == {f"E{later.id}": NO_GRANT}


def test_a_revoked_grant_is_refused_and_can_be_given_again(world: World) -> None:
    item = world.evidence(world.source().id)
    grant = world.grant(item.id)
    revoked = world.permissions.revoke(grant, RevocationCreate(reason="changed my mind"))
    assert not revoked.is_active
    assert denied(world, world.spec(item.id)) == {f"E{item.id}": NO_GRANT}
    world.grant(item.id)
    assert world.gateway().preview(world.spec(item.id)).evidence[0].grant_id != grant
    assert [g.is_active for g in world.permissions.list_grants(world.project_id)] == [
        False,
        True,
    ]


def test_a_grant_covers_only_the_exact_text_it_was_given_for(world: World) -> None:
    item = world.evidence(world.source().id)
    world.forced_grant(item.id, "a" * 64)
    reason = denied(world, world.spec(item.id))[f"E{item.id}"]
    assert reason == "the text to be sent differs from the text permission was granted for"


def test_granting_needs_the_fingerprint_that_was_shown(world: World) -> None:
    first, second = (world.evidence(world.source().id, excerpt=text) for text in ("a", "b"))
    wrong = world.permissions.preview(second.id).text_sha256
    with pytest.raises(InputError, match="fingerprint does not match"):
        world.permissions.grant(first.id, GrantCreate(basis="b", text_sha256=wrong))
    assert world.count("llm_evidence_grants") == 0


def test_only_one_grant_is_active_at_a_time(world: World) -> None:
    item = world.permitted()
    with pytest.raises(InputError, match="already has grant"):
        world.grant(item.id)
    with pytest.raises(DatabaseError, match="already has an active grant"):
        world.forced_grant(item.id)


def test_grant_errors(world: World) -> None:
    with pytest.raises(NotFoundError, match="Evidence 9"):
        world.permissions.preview(9)
    with pytest.raises(NotFoundError, match="Grant 9"):
        world.permissions.revoke(9, RevocationCreate(reason="r"))
    grant = world.grant(world.evidence(world.source().id).id)
    world.permissions.revoke(grant, RevocationCreate(reason="r"))
    with pytest.raises(InputError, match="already revoked"):
        world.permissions.revoke(grant, RevocationCreate(reason="r"))


@pytest.mark.parametrize("field", ["basis", "reason"])
def test_a_grant_and_a_revocation_need_words(field: str) -> None:
    model = GrantCreate if field == "basis" else RevocationCreate
    extra = {"text_sha256": "a" * 64} if field == "basis" else {}
    with pytest.raises(ValueError, match=field):
        model.model_validate({field: "   ", **extra})


def test_an_archived_project_sends_and_grants_nothing_but_can_revoke(world: World) -> None:
    item = world.permitted()
    other = world.evidence(item.source_id, excerpt="other")
    ProjectService(world.database).archive(world.project_id)
    assert denied(world, world.spec(item.id))["project"] == "the project is archived"
    with pytest.raises(InputError, match="archived"):
        world.grant(other.id)
    [grant] = world.permissions.list_grants(world.project_id)
    assert not world.permissions.revoke(grant.id, RevocationCreate(reason="r")).is_active


# ---------------------------------------------------------------- marketplace


@pytest.mark.parametrize("bypass", list(IDENTIFIED))
def test_identified_bypasses_are_refused_at_the_gateway(world: World, bypass: str) -> None:
    """Even with every permission recorded under the old rules."""
    source = world.old_source(**IDENTIFIED[bypass])
    item = world.evidence(source.id)
    with pytest.raises(InputError, match="cannot be permitted"):
        world.grant(item.id)
    world.forced_grant(item.id)
    assert denied(world, world.spec(item.id)) == {f"E{item.id}": BLOCKED}


def test_identified_bypass_in_an_excerpt_is_refused_at_the_gateway(world: World) -> None:
    item = world.evidence(world.source().id, excerpt="from https://www.amazon.com/dp/B000")
    with pytest.raises(InputError, match="marketplace link"):
        world.grant(item.id)
    world.forced_grant(item.id)
    reason = denied(world, world.spec(item.id))[f"E{item.id}"]
    assert reason == "the evidence text has a marketplace link"


@pytest.mark.parametrize("bypass", list(IDENTIFIED))
def test_keywords_tied_to_each_bypass_are_refused(world: World, bypass: str) -> None:
    source = world.old_source(source_type="data_provider", **IDENTIFIED[bypass])
    keyword = measured_keyword(world, source.id)
    spec = world.spec(keyword_ids=(keyword,), task=LlmTask.KEYWORD_EXPANSION)
    reason = denied(world, spec)[f"K{keyword}"]
    assert reason == f"associated source S{source.id} is not permitted: {BLOCKED}"


def test_marketplace_wins_over_every_recorded_permission(world: World) -> None:
    """Source allowed, evidence granted, durable budget, external provider enabled."""
    item = world.evidence(world.old_source(title="Payhip sales page").id)
    world.forced_grant(item.id)
    sent: list[Any] = []
    spec = world.spec(item.id, provider="stub", model="fake-model-1")
    reasons = refused_for_real_provider(world, spec, external(world, sent))
    assert reasons == {f"E{item.id}": BLOCKED}
    assert sent == []


@pytest.mark.parametrize(
    ("project_field", "question"),
    [
        ("niche", None),
        ("target_audience", None),
        (None, "What does https://www.etsy.com/listing/1 show?"),
        (None, "Compare with\npayhip.com"),  # JSON escaping must not hide it
    ],
)
def test_marketplace_links_in_the_users_own_words_are_refused(
    database: Database, project_field: str | None, question: str | None
) -> None:
    overrides = {project_field: "see gumroad.com/l/x"} if project_field else {}
    world = World(database, make_project(database, **overrides).id)
    item = world.permitted()
    reasons = denied(world, world.spec(item.id, question=question))
    assert reasons == {project_field or "question": "the text has a marketplace link"}


def test_the_users_own_words_may_name_a_marketplace(world: World) -> None:
    item = world.permitted()
    world.gateway().preview(world.spec(item.id, question="Is this unlike Etsy buyers?"))


def test_a_final_scan_of_everything_sent_stands_on_its_own(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If an earlier rule ever missed a link, the scan of the whole request still refuses."""
    item = world.evidence(world.source().id, excerpt="at zazzle.com/x")
    world.forced_grant(item.id)
    monkeypatch.setattr(
        "publishing_research.llm.policy.evidence_llm_block_reason", lambda *_, **__: None
    )
    reasons = denied(world, world.spec(item.id))
    assert reasons == {"request": "the content to be sent has a marketplace link"}


def test_the_grant_service_also_scans_the_exact_text(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = world.evidence(world.source().id, excerpt="at zazzle.com/x")
    monkeypatch.setattr(
        "publishing_research.services.llm_permissions.evidence_llm_block_reason",
        lambda *_, **__: None,
    )
    with pytest.raises(InputError, match="the text to be sent has a marketplace link"):
        world.grant(item.id)


# ---------------------------------------------------------------- mixed requests


def test_one_refused_record_refuses_the_whole_request_and_all_are_reported(
    world: World,
) -> None:
    good = world.permitted()
    ungranted = world.evidence(world.source().id)
    retracted = world.permitted()
    world.records.retract_evidence(retracted.id, WHY)
    unknown = world.evidence(
        world.source(llm_use_permission="unknown", llm_permission_basis=None).id
    )
    keyword = measured_keyword(world, unknown.source_id)
    spec = world.spec(
        good.id, ungranted.id, retracted.id, unknown.id, 999, keyword_ids=(keyword, 998)
    )
    reasons = denied(world, spec)
    assert set(reasons) == {
        f"E{ungranted.id}", f"E{retracted.id}", f"E{unknown.id}", "E999",
        f"K{keyword}", "K998",
    }  # fmt: skip
    assert reasons["E999"] == "there is no such evidence in this project"
    assert reasons["K998"] == "there is no such keyword in this project"


def test_records_of_another_project_cannot_be_named(world: World) -> None:
    other = World(world.database, make_project(world.database, name="Other").id)
    theirs = other.permitted()
    their_keyword = seed_keyword(other)
    spec = world.spec(theirs.id, keyword_ids=(their_keyword,))
    assert denied(world, spec) == {
        f"E{theirs.id}": "there is no such evidence in this project",
        f"K{their_keyword}": "there is no such keyword in this project",
    }


@pytest.mark.parametrize("task", [LlmTask.RESEARCH_SUMMARY, LlmTask.DEMAND_INTERPRETATION])
def test_interpreting_without_evidence_calls_no_model(world: World, task: LlmTask) -> None:
    keyword = seed_keyword(world)
    spec = world.spec(task=task, keyword_ids=(keyword,), provider="fake", model="fake-model-1")
    assert "needs evidence" in denied(world, spec)["request"]


def test_an_unknown_project_is_an_error(world: World) -> None:
    with pytest.raises(NotFoundError, match="Project 99"):
        world.gateway().preview(world.spec(1, project_id=99))


# ---------------------------------------------------------------- keywords


@pytest.mark.parametrize("which", ["import source", "measurement"])
def test_the_keyword_rule_checks_each_kind_of_association(world: World, which: str) -> None:
    allowed = world.source()
    blocked = world.source(llm_use_permission="unknown", llm_permission_basis=None)
    first, second = (blocked, allowed) if which == "import source" else (allowed, blocked)
    reason = keyword_llm_block_reason(
        KeywordOrigin.IMPORTED,
        "a phrase",
        import_source=Association(first, source_retracted=False, source_revoked=False),
        measured_by=[Association(second, source_retracted=False, source_revoked=False)],
    )
    assert reason is not None
    assert reason.startswith(f"associated source S{blocked.id} is not permitted")


def seed_keyword(world: World) -> int:
    KeywordService(world.database).research(world.project_id)
    return KeywordService(world.database).list_keywords(world.project_id)[0].keyword.id


def measured_keyword(world: World, source_id: int) -> int:
    """A user's own keyword with a measurement from `source_id` linked to it."""
    keyword = seed_keyword(world)
    item = world.evidence(
        source_id, metric_name="search_volume", metric_value=5, metric_unit="searches_per_month"
    )
    with world.database.transaction(write=True) as connection:
        KeywordRepository(connection).add_metric(keyword, item.id, MetricKind.SEARCH_VOLUME)
    return keyword


def keyword_spec(world: World, *ids: int, **overrides: Any) -> Any:
    return world.spec(task=LlmTask.KEYWORD_EXPANSION, keyword_ids=ids, **overrides)


def import_keywords(world: World, tmp_path: Path, *rows: str, **permission: Any) -> list[int]:
    """Imports a made-up file and returns the IDs of the keywords it brought in."""
    rows = rows or ("imported phrase,5,US,2025-01-01,2025-12-31",)
    ImportService(world.database).import_keyword_metrics(
        world.project_id,
        write_file(tmp_path, metrics_csv(*rows)),
        source_type=SourceType.DATA_PROVIDER,
        details=details(**permission),
    )
    records = KeywordService(world.database).list_keywords(world.project_id)
    return [r.keyword.id for r in records if r.keyword.origin is KeywordOrigin.IMPORTED]


def test_a_users_own_keyword_with_no_source_is_permitted(world: World) -> None:
    keyword = seed_keyword(world)
    preview = world.gateway().preview(keyword_spec(world, keyword))
    assert preview.keywords[0].source_ids == ()


def test_an_imported_keyword_from_a_permitted_source_is_permitted(
    world: World, tmp_path: Path
) -> None:
    [keyword] = import_keywords(world, tmp_path, **ALLOWED)
    gateway = world.gateway()
    spec = keyword_spec(world, keyword)
    gateway.execute(spec, approve(gateway.preview(spec)))
    assert '"imported phrase"' in world.fakes.sent[0].user_prompt
    assert [row["keyword_id"] for row in world.rows("llm_request_keywords")] == [keyword]


@pytest.mark.parametrize(
    "permission",
    [{}, {"llm_use_permission": "prohibited"}, {"is_marketplace_content": True}],
)
def test_an_imported_keyword_from_a_blocked_source_is_refused(
    world: World, tmp_path: Path, permission: dict[str, Any]
) -> None:
    [keyword] = import_keywords(world, tmp_path, **permission)
    assert "is not permitted" in denied(world, keyword_spec(world, keyword))[f"K{keyword}"]


def test_every_associated_source_must_be_permitted(world: World, tmp_path: Path) -> None:
    [keyword] = import_keywords(world, tmp_path, **ALLOWED)
    import_keywords(
        world, tmp_path, "imported phrase,6,US,2024-01-01,2024-12-31", title="Second file"
    )
    reason = denied(world, keyword_spec(world, keyword))[f"K{keyword}"]
    assert "permission for LLM use has not been recorded" in reason


def test_a_users_keyword_measured_by_a_blocked_source_is_refused(world: World) -> None:
    source = world.source(
        source_type="data_provider", llm_use_permission="unknown", llm_permission_basis=None
    )
    keyword = measured_keyword(world, source.id)
    assert "is not permitted" in denied(world, keyword_spec(world, keyword))[f"K{keyword}"]


def test_one_keywords_provenance_does_not_affect_another(world: World) -> None:
    blocked = world.source(
        source_type="data_provider", llm_use_permission="unknown", llm_permission_basis=None
    )
    measured = measured_keyword(world, blocked.id)
    records = KeywordService(world.database).list_keywords(world.project_id)
    clean = next(r.keyword.id for r in records if r.keyword.id != measured)
    world.gateway().preview(keyword_spec(world, clean))


def test_retracted_provenance_refuses_a_keyword(world: World, tmp_path: Path) -> None:
    [keyword] = import_keywords(world, tmp_path, **ALLOWED)
    [source] = world.records.list_sources(world.project_id)
    [measure] = world.records.list_evidence(world.project_id)
    world.records.retract_evidence(measure.id, WHY)
    assert "evidence is retracted" in denied(world, keyword_spec(world, keyword))[f"K{keyword}"]
    world.records.retract_source(source.id, WHY)
    assert "source is retracted" in denied(world, keyword_spec(world, keyword))[f"K{keyword}"]


def test_importing_again_with_permission_does_not_unblock_a_keyword(
    world: World, tmp_path: Path
) -> None:
    """Documented consequence of the strict rule. The retracted, unpermitted import stays
    associated with the keyword for good."""
    [keyword] = import_keywords(world, tmp_path)
    [first] = world.records.list_sources(world.project_id)
    world.records.retract_source(first.id, WHY)
    import_keywords(world, tmp_path, **ALLOWED)
    assert "source is retracted" in denied(world, keyword_spec(world, keyword))[f"K{keyword}"]


def raw_keyword(world: World, origin: str, text: str = "raw phrase") -> int:
    raw_insert(
        world.database,
        "research_runs",
        {
            "project_id": world.project_id,
            "agent": "keyword_research",
            "parameters": "{}",
            "status": "running",
            "started_at": "t",
        },
    )
    run = world.rows("research_runs")[-1]["id"]
    raw_insert(
        world.database,
        "keywords",
        {
            "project_id": world.project_id,
            "run_id": run,
            "text": text,
            "normalized_text": text,
            "tier": "primary",
            "intent": "unclassified",
            "origin": origin,
            "created_at": "2026-01-15T00:00:00+00:00",
        },
    )
    return int(world.rows("keywords")[-1]["id"])


@pytest.mark.parametrize(
    ("origin", "reason"),
    [
        ("imported", "no recorded source supplied this imported keyword"),
        ("llm_generated", "model-generated keywords cannot be sent"),
    ],
)
def test_keywords_without_trustworthy_provenance_are_refused(
    world: World, origin: str, reason: str
) -> None:
    keyword = raw_keyword(world, origin)
    assert denied(world, keyword_spec(world, keyword)) == {f"K{keyword}": reason}


@pytest.mark.parametrize("origin", ["user_entered", "rule_generated"])
def test_marketplace_links_in_keyword_text_are_refused(world: World, origin: str) -> None:
    keyword = raw_keyword(world, origin, "etsy.com planners")
    reason = denied(world, keyword_spec(world, keyword))[f"K{keyword}"]
    assert reason == "the keyword has a marketplace link"


def test_a_keyword_measurement_that_cannot_be_checked_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = world.source(source_type="data_provider")
    keyword = measured_keyword(world, source.id)
    monkeypatch.setattr("publishing_research.llm.policy.evidence_records_in", lambda *_: [])
    reason = denied(world, keyword_spec(world, keyword))[f"K{keyword}"]
    assert reason == "it is linked to a record that cannot be checked"


# ---------------------------------------------------------------- sample and synthetic


SYNTHETIC = {"is_synthetic": True, "collection_method": "sample_data"}


def sample_world(database: Database) -> World:
    with database.transaction(write=True) as connection:
        data = ProjectCreate.model_validate(project_data(name="A sample"))
        project = ProjectRepository(connection).add(data, is_sample=True)
    return World(database, project.id)


def external(world: World, sent: list[Any]) -> Any:
    return world.gateway(
        EXTERNAL_CONFIG,
        extra=(external_spec(sent),),
        budget=DurableBudget(20_000_000),
        environment={"STUB_API_KEY": "stub-key-123456"},
    )


def test_a_sample_project_may_use_the_offline_fake(database: Database) -> None:
    world = sample_world(database)
    item = world.permitted(**SYNTHETIC)
    gateway = world.gateway()
    spec = world.spec(item.id, keyword_ids=(seed_keyword(world),))
    gateway.execute(spec, approve(gateway.preview(spec)))
    assert len(world.fakes.sent) == 1


def test_a_sample_project_may_not_use_an_external_provider(database: Database) -> None:
    world = sample_world(database)
    item = world.permitted(**SYNTHETIC)
    keyword = measured_keyword(world, world.source(source_type="data_provider", **SYNTHETIC).id)
    sent: list[Any] = []
    spec = world.spec(item.id, keyword_ids=(keyword,), provider="stub", model="fake-model-1")
    reasons = refused_for_real_provider(world, spec, external(world, sent))
    assert reasons == {
        "project": "a sample project may only use the offline fake provider",
        f"E{item.id}": "synthetic data may only be used with the offline fake provider",
        f"K{keyword}": "synthetic data may only be used with the offline fake provider",
    }
    assert sent == []


def test_a_real_project_may_preview_but_never_call_a_real_provider(world: World) -> None:
    # The preview is the control for the two refusals above: for a real project,
    # the content rules themselves pass.
    item = world.permitted()
    sent: list[Any] = []
    gateway = external(world, sent)
    spec = world.spec(item.id, provider="stub", model="fake-model-1")
    preview = gateway.preview(spec)
    assert preview.provider_kind is ProviderKind.EXTERNAL
    with pytest.raises(LlmConfigurationError, match="Real providers are unavailable"):
        gateway.execute(spec, approve(preview))
    assert sent == []
    assert world.count("llm_requests") == 0
    assert gateway._budget.committed_micro_usd() == 0


@pytest.mark.parametrize(
    ("kind", "sample", "synthetic", "blocked"),
    [
        (ProviderKind.OFFLINE, True, True, False),
        (ProviderKind.EXTERNAL, False, False, False),
        (ProviderKind.EXTERNAL, True, False, True),
        (ProviderKind.EXTERNAL, False, True, True),
    ],
)
def test_the_sample_rule(kind: ProviderKind, sample: bool, synthetic: bool, blocked: bool) -> None:
    reason = external_data_block_reason(
        kind, project_is_sample=sample, source_is_synthetic=synthetic
    )
    assert (reason is not None) == blocked


def test_the_grant_rule_denies_by_default() -> None:
    assert grant_block_reason(None, "a") is not None
    assert grant_block_reason("b", "a") is not None
    assert grant_block_reason("a", "a") is None


# ---------------------------------------------------------------- database backstops


def request_row(world: World, **overrides: Any) -> int:
    """A request record written directly, to test the database's own rules."""
    values = {
        "project_id": world.project_id,
        "plan_id": f"{world.count('llm_requests'):064d}",
        "task": "research_summary",
        "provider": "fake",
        "provider_kind": "offline",
        "model": "m",
        "prompt_id": "p",
        "prompt_version": 1,
        "prompt_sha256": "a" * 64,
        "content_sha256": "a" * 64,
        "price_entry": "{}",
        "estimated_input_tokens": 1,
        "max_output_tokens": 1,
        "estimated_micro_usd": 1,
        "requested_at": "t",
        **overrides,
    }
    raw_insert(world.database, "llm_requests", values)
    return int(world.rows("llm_requests")[-1]["id"])


def link_evidence(world: World, request: int, evidence_id: int, **overrides: Any) -> None:
    grant = world.rows("llm_evidence_grants")[0]
    values = {
        "request_id": request,
        "evidence_id": evidence_id,
        "grant_id": grant["id"],
        "text_sha256": grant["text_sha256"],
        "recorded_at": "t",
        **overrides,
    }
    raw_insert(world.database, "llm_request_evidence", values)


def link_keyword(world: World, request: int, keyword_id: int) -> None:
    values = {"request_id": request, "keyword_id": keyword_id, "recorded_at": "t"}
    raw_insert(world.database, "llm_request_keywords", values)


def finish_row(world: World, request: int) -> None:
    """Take a request through its lifecycle to the point where it has an outcome."""
    for state in ("approved", "queued", "transmitting"):
        raw_insert(
            world.database,
            "llm_request_events",
            {"request_id": request, "state": state, "recorded_at": "t"},
        )
    outcome_row(world, request)


def outcome_row(world: World, request: int) -> None:
    raw_insert(
        world.database,
        "llm_request_outcomes",
        {
            "request_id": request,
            "status": "succeeded",
            "may_have_been_processed": 1,
            "latency_ms": 1,
            "finished_at": "t",
        },
    )


@pytest.mark.parametrize(
    "problem",
    ["source retracted", "evidence retracted", "revoked", "other text", "other project",
     "after the outcome", "grant of other evidence"],
)  # fmt: skip
def test_the_database_refuses_to_record_unpermitted_evidence(world: World, problem: str) -> None:
    item = world.permitted()
    project, overrides = world.project_id, {}
    if problem == "source retracted":
        world.records.retract_source(item.source_id, WHY)
    elif problem == "evidence retracted":
        world.records.retract_evidence(item.id, WHY)
    elif problem == "revoked":
        world.permissions.revoke(1, RevocationCreate(reason="r"))
    elif problem == "other text":
        overrides = {"text_sha256": "b" * 64}
    elif problem == "other project":
        project = make_project(world.database, name="Other").id
    request = request_row(world, project_id=project)
    evidence_id = item.id
    if problem == "after the outcome":
        finish_row(world, request)
        # A later rule also refuses this, so it is removed to test the one from 0005.
        without_earlier_safeguards(world, "DROP TRIGGER llm_request_evidence_only_at_approval")
    if problem == "grant of other evidence":
        evidence_id = world.evidence(item.source_id, excerpt="other").id
    with pytest.raises(DatabaseError, match="may not be part of this LLM request"):
        link_evidence(world, request, evidence_id, **overrides)


def test_the_database_accepts_the_permitted_case(world: World, tmp_path: Path) -> None:
    item = world.permitted()
    [keyword] = import_keywords(world, tmp_path, **ALLOWED)
    request = request_row(world)
    link_evidence(world, request, item.id)
    link_keyword(world, request, keyword)


@pytest.mark.parametrize(
    "problem", ["unknown import", "retracted", "other project", "no source", "model keyword",
                "unknown measurement", "after the outcome"]
)  # fmt: skip
def test_the_database_refuses_to_record_unpermitted_keywords(
    world: World, tmp_path: Path, problem: str
) -> None:
    project = world.project_id
    if problem == "unknown import":
        [keyword] = import_keywords(world, tmp_path)
    elif problem == "no source":
        keyword = raw_keyword(world, "imported")
    elif problem == "model keyword":
        keyword = raw_keyword(world, "llm_generated")
    elif problem == "unknown measurement":
        source = world.source(
            source_type="data_provider", llm_use_permission="unknown", llm_permission_basis=None
        )
        keyword = measured_keyword(world, source.id)
    else:
        [keyword] = import_keywords(world, tmp_path, **ALLOWED)
    if problem == "retracted":
        world.records.retract_source(world.records.list_sources(project)[0].id, WHY)
    if problem == "other project":
        project = make_project(world.database, name="Other").id
    request = request_row(world, project_id=project)
    if problem == "after the outcome":
        finish_row(world, request)
        without_earlier_safeguards(world, "DROP TRIGGER llm_request_keywords_only_at_approval")
    with pytest.raises(DatabaseError, match="may not be part of this LLM request"):
        link_keyword(world, request, keyword)


def test_the_database_refuses_external_requests_in_a_sample_project(
    database: Database,
) -> None:
    world = sample_world(database)
    with pytest.raises(DatabaseError, match="cannot make this LLM request"):
        request_row(world, provider_kind="external")
    request_row(world, provider_kind="offline")


def without_earlier_safeguards(world: World, *statements: str) -> None:
    """In a throwaway database, remove an older rule so that a backstop stands alone."""
    connection = sqlite3.connect(world.database.path)
    try:
        for statement in statements:
            connection.execute(statement)
        connection.commit()
    finally:
        connection.close()


def impossible_source(world: World, **flags: int) -> int:
    """A source that older rules never allow: synthetic in a real project, or
    marketplace content marked as allowed."""
    values = raw_source(
        project_id=world.project_id,
        source_type="data_provider",
        llm_use_permission="allowed",
        llm_permission_basis="basis",
        **flags,
    )
    if flags.get("is_synthetic"):
        values["collection_method"] = "sample_data"
    connection = sqlite3.connect(world.database.path)
    try:
        connection.execute("DROP TRIGGER IF EXISTS sources_synthetic_only_in_sample")
        connection.execute("PRAGMA ignore_check_constraints = ON")
        columns = ", ".join(values)
        marks = ", ".join(f":{name}" for name in values)
        cursor = connection.execute(f"INSERT INTO sources ({columns}) VALUES ({marks})", values)
        connection.commit()
        assert cursor.lastrowid
        return cursor.lastrowid
    finally:
        connection.close()


def test_the_database_alone_refuses_synthetic_content_for_external_requests(
    world: World,
) -> None:
    source = impossible_source(world, is_synthetic=1)
    keyword = measured_keyword(world, source)
    item = world.evidence(source, excerpt="made up")
    world.forced_grant(item.id)
    external_request = request_row(world, provider_kind="external")
    with pytest.raises(DatabaseError, match="this evidence may not be part"):
        link_evidence(world, external_request, item.id)
    with pytest.raises(DatabaseError, match="this keyword may not be part"):
        link_keyword(world, external_request, keyword)
    # The control: for the offline fake the same records are accepted.
    offline = request_row(world)
    link_evidence(world, offline, item.id)
    link_keyword(world, offline, keyword)


def test_the_database_alone_refuses_marketplace_content(world: World) -> None:
    source = impossible_source(world, is_marketplace_content=1)
    item = world.evidence(source)
    with pytest.raises(DatabaseError, match="cannot be permitted"):
        world.forced_grant(item.id, "a" * 64)
    keyword = measured_keyword(world, source)
    with pytest.raises(DatabaseError, match="this keyword may not be part"):
        link_keyword(world, request_row(world), keyword)


def imported_without_measurements(world: World, source_id: int) -> tuple[int, int]:
    """An imported keyword tied to a source only through its import batch."""
    keyword = raw_keyword(world, "imported")
    run = world.rows("keywords")[-1]["run_id"]
    without_earlier_safeguards(
        world,
        "DROP TRIGGER import_batches_consistent",
        "DROP TRIGGER import_batches_need_provenance",
    )
    raw_insert(
        world.database,
        "import_batches",
        {
            "project_id": world.project_id,
            "run_id": run,
            "source_id": source_id,
            "import_type": "keyword_metrics",
            "file_name": "made-up.csv",
            "checksum": "c" * 64,
            "data_rows": 1,
            "evidence_created": 1,
            "keywords_created": 1,
            "values_skipped": 0,
            "imported_at": "t",
        },
    )
    assert world.rows("keyword_metrics") == []
    return keyword, source_id


def test_the_database_checks_the_import_that_brought_a_keyword_in(world: World) -> None:
    """Even when no measurement links the keyword to that import."""
    blocked = world.source(
        source_type="data_provider", llm_use_permission="unknown", llm_permission_basis=None
    )
    keyword, _ = imported_without_measurements(world, blocked.id)
    with pytest.raises(DatabaseError, match="this keyword may not be part"):
        link_keyword(world, request_row(world), keyword)
    reason = denied(world, keyword_spec(world, keyword))[f"K{keyword}"]
    assert "permission for LLM use has not been recorded" in reason


def test_the_database_allows_one_request_per_plan(world: World) -> None:
    request_row(world, plan_id="d" * 64)
    with pytest.raises(DatabaseError, match="UNIQUE constraint failed"):
        request_row(world, plan_id="d" * 64)


@pytest.mark.parametrize("problem", ["retracted source", "retracted evidence", "archived"])
def test_the_database_refuses_grants_on_withdrawn_records(world: World, problem: str) -> None:
    item = world.evidence(world.source().id)
    shown = world.permissions.preview(item.id).text_sha256
    if problem == "retracted source":
        world.records.retract_source(item.source_id, WHY)
    elif problem == "retracted evidence":
        world.records.retract_evidence(item.id, WHY)
    else:
        ProjectService(world.database).archive(world.project_id)
    with pytest.raises(DatabaseError, match="cannot be permitted"):
        world.forced_grant(item.id, shown)


def test_the_database_refuses_requests_for_an_archived_project(world: World) -> None:
    ProjectService(world.database).archive(world.project_id)
    with pytest.raises(DatabaseError, match="cannot make this LLM request"):
        request_row(world)


def test_existing_source_and_evidence_behaviour_is_unchanged_by_grants(world: World) -> None:
    item = world.permitted()
    before = world.records.list_evidence_records(world.project_id)
    world.permissions.revoke(1, RevocationCreate(reason="r"))
    assert world.records.list_evidence_records(world.project_id) == before
    world.records.retract_evidence(item.id, WHY)
    [record] = world.records.list_evidence_records(world.project_id)
    assert not record.is_active
