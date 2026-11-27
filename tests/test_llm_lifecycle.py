"""Step 3.1.1: the lifecycle of a request, and where it can no longer be stopped."""

import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from publishing_research.db.database import Database
from publishing_research.db.repositories.llm_requests import LlmRequestRepository
from publishing_research.domain.llm import LlmTask, RequestState, RevocationCreate
from publishing_research.domain.llm_requests import STALE_AFTER, ReasonGiven, expiry_for
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.errors import (
    ApprovalError,
    BudgetExceededError,
    DatabaseError,
    InputError,
    LlmConfigurationError,
    NotFoundError,
    PolicyDeniedError,
    PricingError,
    ProviderCallError,
)
from publishing_research.llm.budget import InMemoryBudget
from publishing_research.llm.execution_log import DatabaseExecutionLog
from publishing_research.llm.gateway import ApprovedRequest, LLMGateway
from publishing_research.llm.providers.fake import FakeBehaviour, FakeProvider
from publishing_research.llm.registry import ProviderRegistry, fake_provider_spec
from publishing_research.services.llm_requests import RequestService
from publishing_research.services.projects import ProjectService
from tests.helpers import dump, make_project
from tests.llm_support import ALLOWED, FORGED, TODAY, World, approve
from tests.test_database_guards import raw_insert
from tests.test_llm_gateway import can_write
from tests.test_llm_permissions import (
    import_keywords,
    impossible_source,
    keyword_spec,
    measured_keyword,
    request_row,
    without_earlier_safeguards,
)

WHY = ReasonGiven(reason="changed my mind")
FULL = ["approved", "queued", "transmitting", "transmitted"]


@pytest.fixture
def world(database: Database) -> World:
    return World(database, make_project(database).id)


def history(world: World, request_id: int) -> list[str]:
    rows = world.rows("llm_request_events")
    return [row["state"] for row in rows if row["request_id"] == request_id]


def state(world: World, request_id: int) -> str:
    return RequestService(world.database).get(request_id).state.value


def approved(world: World, gateway: LLMGateway, spec: Any) -> ApprovedRequest:
    return gateway.approve(spec, approve(gateway.preview(spec)))


def queued(world: World, gateway: LLMGateway, spec: Any) -> ApprovedRequest:
    handle = approved(world, gateway, spec)
    gateway.queue(handle)
    return handle


# ---------------------------------------------------------------- the states


def test_a_preview_is_only_previewed_and_stores_nothing(world: World) -> None:
    item = world.permitted()
    before = dump(world.database)
    preview = world.gateway().preview(world.spec(item.id))
    assert preview.state is RequestState.PREVIEWED
    assert dump(world.database) == before


def test_each_stage_is_distinct(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    preview = gateway.preview(spec)

    handle = gateway.approve(spec, approve(preview))
    assert state(world, handle.request_id) == "approved"
    assert world.budget.committed_micro_usd() == 0
    assert world.fakes.created == []  # not even an adapter

    gateway.queue(handle)
    assert state(world, handle.request_id) == "queued"
    assert world.budget.committed_micro_usd() == preview.estimate.cost_micro_usd
    assert world.fakes.sent == []

    response = gateway.transmit(handle)
    assert state(world, handle.request_id) == "transmitted"
    assert history(world, handle.request_id) == FULL
    assert world.fakes.sent == [preview.request]
    assert response.request_id == handle.request_id
    assert world.budget.committed_micro_usd() == response.computed_micro_usd


def test_execute_passes_through_the_same_states(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    response = gateway.execute(spec, approve(gateway.preview(spec)))
    assert history(world, response.request_id) == FULL


def test_the_state_is_transmitting_while_the_provider_is_being_called(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = world.permitted()
    seen: list[list[str]] = []
    original = FakeProvider.send

    def looking(self: FakeProvider, request: Any, *, timeout_seconds: int) -> Any:
        seen.append(history(world, 1))
        return original(self, request, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(FakeProvider, "send", looking)
    gateway = world.gateway()
    gateway.transmit(queued(world, gateway, world.spec(item.id)))
    assert seen == [["approved", "queued", "transmitting"]]


@pytest.mark.parametrize(
    "behaviour",
    [FakeBehaviour.REFUSE, FakeBehaviour.TIMEOUT, FakeBehaviour.CRASH,
     FakeBehaviour.WRONG_MODEL, FakeBehaviour.MALFORMED],
)  # fmt: skip
def test_a_call_without_a_usable_answer_ends_as_failed(
    world: World, behaviour: FakeBehaviour
) -> None:
    world.fakes.behaviour = behaviour
    item = world.permitted()
    gateway = world.gateway()
    handle = queued(world, gateway, world.spec(item.id))
    with pytest.raises(ProviderCallError):
        gateway.transmit(handle)
    assert history(world, handle.request_id) == ["approved", "queued", "transmitting", "failed"]


def test_an_interrupted_call_ends_as_failed_not_cancelled(world: World) -> None:
    world.fakes.behaviour = FakeBehaviour.INTERRUPT
    item = world.permitted()
    gateway = world.gateway()
    handle = queued(world, gateway, world.spec(item.id))
    with pytest.raises(KeyboardInterrupt):
        gateway.transmit(handle)
    assert state(world, handle.request_id) == "failed"
    assert world.rows("llm_request_outcomes")[0]["may_have_been_processed"] == 1


# ---------------------------------------------------------------- order and reuse


def test_stages_cannot_be_skipped_or_repeated(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    handle = approved(world, gateway, world.spec(item.id))
    with pytest.raises(ApprovalError, match="has not queued"):
        gateway.transmit(handle)
    gateway.queue(handle)
    with pytest.raises(ApprovalError, match="is queued, not approved"):
        gateway.queue(handle)
    gateway.transmit(handle)
    for again in (lambda: gateway.transmit(handle), lambda: gateway.queue(handle)):
        with pytest.raises(ApprovalError):
            again()
    assert len(world.fakes.sent) == 1


def test_an_approval_can_be_approved_only_once(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    approval = approve(gateway.preview(spec))
    gateway.approve(spec, approval)
    for again in (gateway.approve, gateway.execute):
        with pytest.raises(ApprovalError, match="already used"):
            again(spec, approval)
    assert world.count("llm_requests") == 1


@pytest.mark.parametrize("bad", [None, "yes", object()])
def test_approving_needs_an_approval(world: World, bad: Any) -> None:
    item = world.permitted()
    with pytest.raises(ApprovalError, match="approval of the previewed request"):
        world.gateway().approve(world.spec(item.id), bad)
    with pytest.raises(ApprovalError, match="does not match"):
        world.gateway().approve(world.spec(item.id), FORGED)
    assert world.count("llm_requests") == 0


def test_another_gateway_cannot_transmit_what_it_did_not_queue(world: World) -> None:
    item = world.permitted()
    handle = queued(world, world.gateway(), world.spec(item.id))
    with pytest.raises(ApprovalError, match="has not queued"):
        world.gateway().transmit(handle)
    assert world.fakes.sent == []


@pytest.mark.parametrize("what", ["question", "evidence", "number", "plan"])
def test_an_altered_handle_cannot_send_something_else(world: World, what: str) -> None:
    item = world.permitted()
    other = world.permitted()
    gateway = world.gateway()
    handle = queued(world, gateway, world.spec(item.id))
    if what == "question":
        altered = replace(handle, spec=world.spec(item.id, question="something else"))
    elif what == "evidence":
        altered = replace(handle, spec=world.spec(other.id))
    elif what == "number":
        altered = replace(handle, request_id=99)
        gateway._reservations[99] = gateway._reservations[handle.request_id]
    else:
        altered = replace(handle, plan_id="a" * 64)
    with pytest.raises(ApprovalError):
        gateway.transmit(altered)
    assert world.fakes.sent == []


@pytest.mark.parametrize("stage", ["queue", "transmit"])
def test_a_handle_cannot_borrow_another_requests_number(world: World, stage: str) -> None:
    """Otherwise one request's text would be sent and another recorded as sent."""
    gateway = world.gateway()
    make = approved if stage == "queue" else queued
    first = make(world, gateway, world.spec(world.permitted().id))
    second = make(world, gateway, world.spec(world.permitted().id))
    before = dump(world.database)
    with pytest.raises(ApprovalError, match="not a request approved in this database"):
        getattr(gateway, stage)(replace(second, request_id=first.request_id))
    assert world.fakes.sent == []
    assert dump(world.database) == before


@pytest.mark.parametrize("stage", ["transmit", "queue"])
def test_concurrent_calls_on_one_request_act_once(world: World, stage: str) -> None:
    item = world.permitted()
    gateway = world.gateway()
    make = queued if stage == "transmit" else approved
    handle = make(world, gateway, world.spec(item.id))
    outcomes: list[str] = []

    def attempt() -> None:
        try:
            getattr(gateway, stage)(handle)
            outcomes.append("done")
        except ApprovalError:
            outcomes.append("refused")

    threads = [threading.Thread(target=attempt) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["done"] + ["refused"] * 5
    assert len(world.fakes.sent) == (1 if stage == "transmit" else 0)
    if stage == "queue":
        assert (
            world.budget.committed_micro_usd()
            == gateway.preview(world.spec(item.id)).estimate.cost_micro_usd
        )


# ---------------------------------------------------------------- permission changes


def withdraw(world: World, what: str, item: Any) -> None:
    reason = RevocationCreate(reason="r")
    if what == "evidence grant":
        grant = world.permissions.preview(item.id).active_grant_id
        assert grant is not None
        world.permissions.revoke(grant, reason)
    elif what == "source permission":
        world.permissions.revoke_source(item.source_id, reason)
    elif what == "source retraction":
        world.records.retract_source(item.source_id, RetractionCreate(reason="r"))
    elif what == "evidence retraction":
        world.records.retract_evidence(item.id, RetractionCreate(reason="r"))
    else:
        ProjectService(world.database).archive(world.project_id)


CHANGES = [
    "evidence grant", "source permission", "source retraction", "evidence retraction",
    "project archived",
]  # fmt: skip


@pytest.mark.parametrize("what", CHANGES)
def test_a_change_between_preview_and_approval(world: World, what: str) -> None:
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    approval = approve(gateway.preview(spec))
    withdraw(world, what, item)
    with pytest.raises(PolicyDeniedError):
        gateway.approve(spec, approval)
    assert world.count("llm_requests") == 0
    assert world.fakes.sent == []


@pytest.mark.parametrize("what", CHANGES)
@pytest.mark.parametrize("when", ["after approval", "after queueing"])
def test_a_change_before_transmission_cancels_the_request(
    world: World, what: str, when: str
) -> None:
    item = world.permitted()
    gateway = world.gateway()
    handle = approved(world, gateway, world.spec(item.id))
    if when == "after approval":
        withdraw(world, what, item)
        gateway.queue(handle)  # queueing only sets money aside
    else:
        gateway.queue(handle)
        withdraw(world, what, item)
    with pytest.raises(PolicyDeniedError):
        gateway.transmit(handle)
    assert history(world, handle.request_id) == ["approved", "queued", "cancelled"]
    assert world.fakes.sent == []
    assert world.budget.committed_micro_usd() == 0
    assert world.count("llm_request_outcomes") == 0
    detail = world.rows("llm_request_events")[-1]["detail"]
    assert detail.startswith("no longer permitted before transmission: ")
    assert "Test excerpt" not in detail
    # And it stays cancelled.
    with pytest.raises(ApprovalError):
        gateway.transmit(handle)


@pytest.mark.parametrize("what", ["source permission", "source retraction"])
def test_a_keywords_source_changing_before_transmission(
    world: World, tmp_path: Any, what: str
) -> None:
    [keyword] = import_keywords(world, tmp_path, **ALLOWED)
    gateway = world.gateway()
    handle = queued(world, gateway, keyword_spec(world, keyword))
    [source] = world.records.list_sources(world.project_id)
    if what == "source permission":
        world.permissions.revoke_source(source.id, RevocationCreate(reason="r"))
    else:
        world.records.retract_source(source.id, RetractionCreate(reason="r"))
    with pytest.raises(PolicyDeniedError):
        gateway.transmit(handle)
    assert state(world, handle.request_id) == "cancelled"
    assert world.fakes.sent == []


def test_a_grant_given_again_does_not_revive_the_old_approval(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    handle = queued(world, gateway, world.spec(item.id))
    withdraw(world, "evidence grant", item)
    world.grant(item.id)
    with pytest.raises(ApprovalError, match="changed since it was approved"):
        gateway.transmit(handle)
    assert state(world, handle.request_id) == "cancelled"
    assert world.fakes.sent == []


@pytest.mark.parametrize("what", ["price changed", "price stale", "no key", "settings"])
def test_other_changes_before_transmission_also_cancel(world: World, what: str) -> None:
    item = world.permitted()
    gateway = world.gateway()
    handle = queued(world, gateway, world.spec(item.id))
    only = fake_provider_spec(TODAY, factory=world.fakes.factory)
    expected: type[Exception] = ApprovalError
    if what == "price changed":
        model = only.models[0]
        price = model.prices[0].model_copy(update={"source": "read again"})
        gateway._registry = ProviderRegistry(
            [replace(only, models=(replace(model, prices=(price,)),))]
        )
    elif what == "price stale":
        gateway._today = lambda: TODAY + timedelta(days=31)
        expected = PricingError
    elif what == "no key":
        gateway._registry = ProviderRegistry([replace(only, requires_api_key=True)])
        expected = LlmConfigurationError
    else:
        gateway._config = gateway._config.model_copy(update={"enabled": False})
        expected = LlmConfigurationError
    with pytest.raises(expected):
        gateway.transmit(handle)
    assert state(world, handle.request_id) == "cancelled"
    assert world.fakes.sent == []
    assert world.budget.committed_micro_usd() == 0


def test_nothing_can_be_withdrawn_between_the_last_check_and_the_boundary(
    world: World,
) -> None:
    item = world.permitted()
    writable: list[bool] = []

    def watching(key: Any) -> FakeProvider:  # runs inside the final check
        writable.append(can_write(world.database))  # a revocation is a write
        return world.fakes.factory(key)

    gateway = world.gateway()
    gateway._registry = ProviderRegistry([fake_provider_spec(TODAY, factory=watching)])
    gateway.transmit(queued(world, gateway, world.spec(item.id)))
    assert writable == [False]


@pytest.mark.parametrize("what", ["source permission", "source retraction"])
def test_a_transmitting_request_cannot_be_recalled(
    world: World, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """The documented limit. The withdrawal succeeds and stops only what comes later."""
    item = world.permitted()
    original = FakeProvider.send

    def withdraw_meanwhile(self: FakeProvider, request: Any, *, timeout_seconds: int) -> Any:
        withdraw(world, what, item)
        with pytest.raises(InputError, match="cannot be recalled"):
            RequestService(world.database).cancel(1, WHY)
        return original(self, request, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(FakeProvider, "send", withdraw_meanwhile)
    gateway = world.gateway()
    spec = world.spec(item.id)
    response = gateway.transmit(queued(world, gateway, spec))
    assert state(world, response.request_id) == "transmitted"
    assert len(world.fakes.sent) == 1
    with pytest.raises(PolicyDeniedError):
        gateway.preview(spec)


# ---------------------------------------------------------------- cancelling


@pytest.mark.parametrize("stage", ["approved", "queued"])
def test_cancelling_before_transmission_sends_nothing(world: World, stage: str) -> None:
    item = world.permitted()
    gateway = world.gateway()
    make = approved if stage == "approved" else queued
    handle = make(world, gateway, world.spec(item.id))
    gateway.cancel(handle, WHY)
    assert state(world, handle.request_id) == "cancelled"
    assert world.rows("llm_request_events")[-1]["detail"] == WHY.reason
    assert world.budget.committed_micro_usd() == 0
    for attempt in (gateway.queue, gateway.transmit):
        with pytest.raises(ApprovalError):
            attempt(handle)
    with pytest.raises(InputError, match="cannot be cancelled"):
        gateway.cancel(handle, WHY)
    assert world.fakes.sent == []


def test_a_finished_request_cannot_be_cancelled(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    handle = queued(world, gateway, world.spec(item.id))
    gateway.transmit(handle)
    with pytest.raises(InputError, match="cannot be recalled"):
        gateway.cancel(handle, WHY)
    assert state(world, handle.request_id) == "transmitted"


def test_a_request_cancelled_elsewhere_is_not_transmitted(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    handle = queued(world, gateway, world.spec(item.id))
    RequestService(world.database).cancel(handle.request_id, WHY)
    with pytest.raises(ApprovalError, match="is cancelled, not queued"):
        gateway.transmit(handle)
    assert world.fakes.sent == []


def test_cancel_errors(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    handle = approved(world, gateway, world.spec(item.id))
    with pytest.raises(NotFoundError, match="Request 9"):
        RequestService(world.database).cancel(9, WHY)
    with pytest.raises(ApprovalError, match="not a request approved"):
        gateway.cancel(replace(handle, request_id=9), WHY)
    with pytest.raises(ValidationError):
        ReasonGiven(reason="  ")


def test_a_budget_that_does_not_fit_cancels_the_queued_request(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway(budget=InMemoryBudget(10))
    handle = approved(world, gateway, world.spec(item.id))
    with pytest.raises(BudgetExceededError):
        gateway.queue(handle)
    assert history(world, handle.request_id) == ["approved", "cancelled"]
    assert world.fakes.sent == []


def test_a_failure_while_queueing_gives_the_money_back(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reservation succeeds and recording the new state fails."""
    item = world.permitted()
    gateway = world.gateway()
    handle = approved(world, gateway, world.spec(item.id))

    def cannot_record(*_: Any, **__: Any) -> None:
        raise DatabaseError("the state cannot be recorded")

    monkeypatch.setattr(LlmRequestRepository, "add_event", cannot_record)
    with pytest.raises(DatabaseError, match="cannot be recorded"):
        gateway.queue(handle)
    monkeypatch.undo()
    assert world.budget.committed_micro_usd() == 0
    assert state(world, handle.request_id) == "approved"
    gateway.queue(handle)  # and it can be queued again


@pytest.mark.parametrize("failing", [RequestState.QUEUED, RequestState.TRANSMITTING])
def test_a_failure_after_reserving_in_one_step_gives_the_money_back(
    world: World, monkeypatch: pytest.MonkeyPatch, failing: RequestState
) -> None:
    """`execute` has set the money aside and then cannot record a later state."""
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    approval = approve(gateway.preview(spec))
    original = LlmRequestRepository.add_event
    reserved: list[int] = []

    def fail_at(
        self: LlmRequestRepository, request_id: int, new: RequestState, detail: str | None = None
    ) -> None:
        if new is failing:
            reserved.append(world.budget.committed_micro_usd())
            raise DatabaseError("the state cannot be recorded")
        original(self, request_id, new, detail)

    monkeypatch.setattr(LlmRequestRepository, "add_event", fail_at)
    with pytest.raises(DatabaseError, match="cannot be recorded"):
        gateway.execute(spec, approval)
    monkeypatch.undo()
    assert reserved == [approval.cost_micro_usd]  # the money really had been set aside
    assert world.budget.committed_micro_usd() == 0
    assert world.fakes.sent == []
    assert world.count("llm_requests") == 0
    gateway.execute(spec, approval)  # nothing was recorded, so the approval still works


# ---------------------------------------------------------------- abandoned requests


class NoFinish(DatabaseExecutionLog):
    """As if the program stopped after transmission began."""

    def finish(self, request_id: int, outcome: Any) -> None:
        raise DatabaseError("stopped")


def abandoned(world: World) -> int:
    item = world.permitted()
    gateway = world.gateway(execution_log=NoFinish(world.database))
    handle = queued(world, gateway, world.spec(item.id))
    with pytest.raises(DatabaseError):
        gateway.transmit(handle)
    assert state(world, handle.request_id) == "transmitting"
    return handle.request_id


def later(delta: timedelta) -> Any:
    return lambda: datetime.now(UTC) + delta


def test_an_abandoned_request_is_closed_as_possibly_sent(world: World) -> None:
    request = abandoned(world)
    service = RequestService(world.database, now=later(STALE_AFTER + timedelta(minutes=1)))
    assert service.close_abandoned(request, WHY).state is RequestState.FAILED
    [outcome] = world.rows("llm_request_outcomes")
    assert (outcome["status"], outcome["may_have_been_processed"]) == ("interrupted", 1)
    assert outcome["input_tokens"] is None


def test_a_request_that_may_still_be_running_cannot_be_closed(world: World) -> None:
    request = abandoned(world)
    for soon in (timedelta(0), STALE_AFTER - timedelta(minutes=1)):
        with pytest.raises(InputError, match="may still be in progress"):
            RequestService(world.database, now=later(soon)).close_abandoned(request, WHY)
    assert state(world, request) == "transmitting"


def test_only_a_transmitting_request_can_be_closed(world: World) -> None:
    item = world.permitted()
    handle = approved(world, world.gateway(), world.spec(item.id))
    service = RequestService(world.database, now=later(timedelta(days=1)))
    with pytest.raises(InputError, match="only a request left transmitting"):
        service.close_abandoned(handle.request_id, WHY)
    with pytest.raises(NotFoundError):
        service.close_abandoned(9, WHY)


def test_an_unsent_request_can_be_cancelled_after_a_restart(world: World) -> None:
    item = world.permitted()
    handle = queued(world, world.gateway(), world.spec(item.id))
    status = RequestService(world.database).cancel(handle.request_id, WHY)
    assert status.state is RequestState.CANCELLED


# ---------------------------------------------------------------- the database boundary


def event(world: World, request: int, to: str) -> None:
    raw_insert(
        world.database,
        "llm_request_events",
        {"request_id": request, "state": to, "recorded_at": "2026-01-01T00:00:00+00:00"},
    )


@pytest.mark.parametrize("what", CHANGES)
def test_the_database_alone_refuses_to_start_transmission_after_a_change(
    world: World, what: str
) -> None:
    item = world.permitted()
    handle = queued(world, world.gateway(), world.spec(item.id))
    withdraw(world, what, item)
    with pytest.raises(DatabaseError, match="may not be transmitted"):
        event(world, handle.request_id, "transmitting")


def test_the_database_allows_transmission_when_nothing_changed(world: World, tmp_path: Any) -> None:
    item = world.permitted()
    [keyword] = import_keywords(world, tmp_path, **ALLOWED)
    handle = queued(world, world.gateway(), world.spec(item.id, keyword_ids=(keyword,)))
    event(world, handle.request_id, "transmitting")


@pytest.mark.parametrize(
    ("provenance", "what"),
    [
        ("imported", "source permission"),
        ("imported", "source retraction"),
        ("measured", "source permission"),
        ("measured", "source retraction"),
        ("measured", "evidence retraction"),
    ],
)
def test_the_database_boundary_covers_keywords(
    world: World, tmp_path: Any, provenance: str, what: str
) -> None:
    if provenance == "imported":
        [keyword] = import_keywords(world, tmp_path, **ALLOWED)
    else:
        keyword = measured_keyword(world, world.source(source_type="data_provider").id)
    handle = queued(world, world.gateway(), keyword_spec(world, keyword))
    measure = world.records.list_evidence(world.project_id)[-1]
    withdraw(world, what, measure)
    with pytest.raises(DatabaseError, match="may not be transmitted"):
        event(world, handle.request_id, "transmitting")


@pytest.mark.parametrize("what", ["source permission", "source retraction"])
def test_the_database_boundary_covers_the_import_without_measurements(
    world: World, what: str
) -> None:
    from tests.test_llm_permissions import imported_without_measurements, link_keyword

    keyword, source = imported_without_measurements(world, world.source().id)
    request = request_row(world)
    link_keyword(world, request, keyword)
    event(world, request, "approved")
    event(world, request, "queued")
    if what == "source permission":
        world.permissions.revoke_source(source, RevocationCreate(reason="r"))
    else:
        world.records.retract_source(source, RetractionCreate(reason="r"))
    with pytest.raises(DatabaseError, match="may not be transmitted"):
        event(world, request, "transmitting")


@pytest.mark.parametrize("kind", ["synthetic", "marketplace", "unknown permission"])
@pytest.mark.parametrize("through", ["evidence", "imported keyword", "measured keyword"])
def test_the_boundary_checks_every_rule_by_itself(world: World, kind: str, through: str) -> None:
    """States that earlier rules prevent, built by removing those rules, to show that
    the last check does not depend on them."""
    from tests.test_llm_permissions import (
        imported_without_measurements,
        link_evidence,
        link_keyword,
    )

    if kind == "unknown permission":
        source = world.source(
            source_type="data_provider",
            llm_use_permission="unknown",
            llm_permission_basis=None,
        ).id
    else:
        flag = "is_synthetic" if kind == "synthetic" else "is_marketplace_content"
        source = impossible_source(world, **{flag: 1})
    external = "external" if kind == "synthetic" else "offline"
    without_earlier_safeguards(
        world,
        "DROP TRIGGER llm_evidence_grants_must_be_permitted",
        "DROP TRIGGER llm_request_evidence_must_be_permitted",
        "DROP TRIGGER llm_request_keywords_must_be_permitted",
    )
    if through == "evidence":
        item = world.evidence(source)
        world.forced_grant(item.id, "a" * 64)
        request = request_row(world, provider_kind=external)
        link_evidence(world, request, item.id)
    else:
        if through == "imported keyword":
            keyword, _ = imported_without_measurements(world, source)
        else:
            keyword = measured_keyword(world, source)
        request = request_row(world, provider_kind=external)
        link_keyword(world, request, keyword)
    event(world, request, "approved")
    event(world, request, "queued")
    with pytest.raises(DatabaseError, match="may not be transmitted"):
        event(world, request, "transmitting")


def test_the_boundary_refuses_an_external_request_of_a_sample_project(
    database: Database,
) -> None:
    from tests.test_llm_permissions import sample_world

    world = sample_world(database)
    without_earlier_safeguards(world, "DROP TRIGGER llm_requests_project_rules")
    request = request_row(world, provider_kind="external")
    event(world, request, "approved")
    event(world, request, "queued")
    with pytest.raises(DatabaseError, match="may not be transmitted"):
        event(world, request, "transmitting")


def test_the_database_backstop_stands_if_the_application_check_were_wrong(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = world.permitted()
    gateway = world.gateway()
    handle = queued(world, gateway, world.spec(item.id))
    withdraw(world, "source permission", item)
    monkeypatch.setattr(
        "publishing_research.llm.policy.evidence_llm_block_reason", lambda *_, **__: None
    )
    with pytest.raises(DatabaseError, match="may not be transmitted"):
        gateway.transmit(handle)
    assert world.fakes.sent == []
    assert state(world, handle.request_id) == "queued"


ORDER = ["approved", "queued", "transmitting", "transmitted", "failed", "cancelled"]
ALLOWED_MOVES = {
    None: {"approved"},
    "approved": {"queued", "cancelled"},
    "queued": {"transmitting", "cancelled"},
    "transmitting": {"transmitted", "failed"},
    "transmitted": set(),
    "failed": set(),
    "cancelled": set(),
}
ROUTE_TO: dict[str | None, list[str]] = {
    None: [],
    "approved": ["approved"],
    "queued": ["approved", "queued"],
    "transmitting": ["approved", "queued", "transmitting"],
    "cancelled": ["approved", "cancelled"],
}


@pytest.mark.parametrize("present", list(ROUTE_TO))
@pytest.mark.parametrize("target", ORDER)
def test_the_database_allows_only_the_lifecycle(
    world: World, present: str | None, target: str
) -> None:
    # Outcome rules are tested separately, so they are removed here.
    without_earlier_safeguards(world, "DROP TRIGGER llm_request_events_match_the_outcome")
    request = request_row(world)
    for step in ROUTE_TO[present]:
        event(world, request, step)
    if target in ALLOWED_MOVES[present]:
        event(world, request, target)
    else:
        with pytest.raises(DatabaseError, match="cannot move to that state"):
            event(world, request, target)


@pytest.mark.parametrize("ended", ["transmitted", "failed"])
def test_an_end_state_needs_the_matching_outcome(world: World, ended: str) -> None:
    request = request_row(world)
    for step in ROUTE_TO["transmitting"]:
        event(world, request, step)
    with pytest.raises(DatabaseError, match="does not match the recorded outcome"):
        event(world, request, ended)
    wrong = "failed" if ended == "transmitted" else "succeeded"
    raw_insert(
        world.database,
        "llm_request_outcomes",
        {
            "request_id": request,
            "status": wrong,
            "error_kind": None if wrong == "succeeded" else "timeout",
            "may_have_been_processed": 1,
            "latency_ms": 1,
            "finished_at": "t",
        },
    )
    with pytest.raises(DatabaseError, match="does not match the recorded outcome"):
        event(world, request, ended)


@pytest.mark.parametrize("present", [None, "approved", "queued", "cancelled"])
def test_only_a_transmitting_request_can_have_an_outcome(world: World, present: str | None) -> None:
    from tests.test_llm_permissions import outcome_row

    request = request_row(world)
    for step in ROUTE_TO[present]:
        event(world, request, step)
    with pytest.raises(DatabaseError, match="only a request being transmitted"):
        outcome_row(world, request)


@pytest.mark.parametrize("what", ["evidence", "keyword", "content"])
def test_nothing_can_be_added_to_a_request_after_approval(world: World, what: str) -> None:
    from tests.test_llm_permissions import link_evidence, link_keyword, seed_keyword

    item = world.permitted()
    keyword = seed_keyword(world)
    request = request_row(world)
    event(world, request, "approved")
    additions = {
        "evidence": lambda: link_evidence(world, request, item.id),
        "keyword": lambda: link_keyword(world, request, keyword),
        "content": lambda: raw_insert(
            world.database, "llm_request_content", {"request_id": request, "content": "{}"}
        ),
    }
    with pytest.raises(DatabaseError, match=r"after its approval|written once"):
        additions[what]()


def test_every_request_records_creation_and_expiry(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    before = datetime.now(UTC)
    handle = approved(world, gateway, world.spec(item.id))
    status = RequestService(world.database).get(handle.request_id)
    assert before <= status.created_at <= datetime.now(UTC)
    assert status.expires_at == expiry_for(status.created_at)
    assert status.expires_at - status.created_at == timedelta(days=90)
    assert status.task is LlmTask.RESEARCH_SUMMARY
