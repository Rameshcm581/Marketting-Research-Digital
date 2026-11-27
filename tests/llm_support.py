"""A small world for gateway tests. All content is invented. Nothing uses a network."""

import traceback
from dataclasses import replace
from datetime import date
from typing import Any

from publishing_research.db.database import Database
from publishing_research.domain.evidence import Evidence, EvidenceCreate, Source, SourceCreate
from publishing_research.domain.llm import (
    Approval,
    GrantCreate,
    LlmTask,
    ProviderKind,
    ProviderRequest,
    ProviderResult,
    RequestPreview,
    RequestSpec,
    StopReason,
    Usage,
)
from publishing_research.llm.budget import InMemoryBudget
from publishing_research.llm.config import parse_llm_config
from publishing_research.llm.gateway import LLMGateway
from publishing_research.llm.providers.base import ProviderAdapter
from publishing_research.llm.providers.fake import FakeBehaviour, FakeProvider
from publishing_research.llm.registry import (
    ProviderRegistry,
    ProviderSpec,
    fake_provider_spec,
)
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.llm_permissions import EvidencePermissionService
from tests.factories import evidence_data, source_data
from tests.test_database_guards import raw_insert, raw_source

TODAY = date(2026, 11, 27)
MODEL = "fake-model-1"
ALLOWED = {"llm_use_permission": "allowed", "llm_permission_basis": "my own written basis"}
CONFIG = """
[llm]
enabled = true

[llm.providers.fake]
enabled = true

[llm.tasks.research_summary]
provider = "fake"
model = "fake-model-1"

[llm.tasks.keyword_expansion]
provider = "fake"
model = "fake-model-1"
"""


class Fakes:
    """Builds fakes for the registry and remembers every one, with all it received."""

    def __init__(self, behaviour: FakeBehaviour = FakeBehaviour.SUCCEED) -> None:
        self.behaviour = behaviour
        self.created: list[FakeProvider] = []

    def factory(self, key: Any) -> FakeProvider:
        self.created.append(FakeProvider(self.behaviour, api_key=key))
        return self.created[-1]

    @property
    def sent(self) -> list[ProviderRequest]:
        return [request for fake in self.created for request in fake.received]


class StubExternal(ProviderAdapter):
    """Stands in for a future real adapter, in order to test the rules for one."""

    def __init__(self, sent: list[ProviderRequest], on_send: Any = None) -> None:
        self.sent = sent
        self.on_send = on_send

    def send(self, request: ProviderRequest, *, timeout_seconds: int) -> ProviderResult:
        self.sent.append(request)
        if self.on_send:
            self.on_send()
        return ProviderResult(
            text="stub", model=request.model, stop_reason=StopReason.COMPLETED, usage=Usage()
        )


class DurableBudget(InMemoryBudget):
    """Claims to be the future ledger. The claim must unlock nothing."""

    is_shared_and_durable = True


def external_spec(sent: list[ProviderRequest], on_send: Any = None) -> ProviderSpec:
    return replace(
        fake_provider_spec(TODAY),
        provider_id="stub",
        kind=ProviderKind.EXTERNAL,
        factory=lambda _key: StubExternal(sent, on_send),
        api_key_variable="STUB_API_KEY",
        requires_api_key=True,
    )


EXTERNAL_CONFIG = CONFIG + "\n[llm.providers.stub]\nenabled = true\n"


class World:
    def __init__(self, database: Database, project_id: int) -> None:
        self.database = database
        self.project_id = project_id
        self.records = EvidenceService(database)
        self.permissions = EvidencePermissionService(database)
        self.fakes = Fakes()
        self.budget: InMemoryBudget = InMemoryBudget(20_000_000)

    # ---- records

    def source(self, project_id: int | None = None, **overrides: Any) -> Source:
        values = source_data(**{**ALLOWED, **overrides})
        return self.records.add_source(
            project_id or self.project_id, SourceCreate.model_validate(values)
        )

    def old_source(self, **overrides: Any) -> Source:
        """A record as an earlier version could have saved it: allowed and not flagged."""
        values = raw_source(
            project_id=self.project_id,
            **{"title": "A report", "url": "https://example.com/a", **overrides},
            llm_use_permission="allowed",
            llm_permission_basis="basis",
            is_marketplace_content=0,
        )
        with self.database.transaction() as connection:
            before = {row[0] for row in connection.execute("SELECT id FROM sources")}
        raw_insert(self.database, "sources", values)
        [new] = [s for s in self.records.list_sources(self.project_id) if s.id not in before]
        return new

    def evidence(self, source_id: int, **overrides: Any) -> Evidence:
        data = EvidenceCreate.model_validate(evidence_data(source_id, **overrides))
        return self.records.add_evidence(data)

    def grant(self, evidence_id: int) -> int:
        shown = self.permissions.preview(evidence_id)
        data = GrantCreate(basis="I read this text", text_sha256=shown.text_sha256)
        return self.permissions.grant(evidence_id, data).id

    def forced_grant(self, evidence_id: int, text_sha256: str | None = None) -> None:
        """A grant written directly, as if older rules had accepted it."""
        raw_insert(
            self.database,
            "llm_evidence_grants",
            {
                "evidence_id": evidence_id,
                "text_sha256": text_sha256 or self.permissions.preview(evidence_id).text_sha256,
                "basis": "granted under older rules",
                "granted_at": "2026-01-01T00:00:00+00:00",
            },
        )

    def permitted(self, **source_overrides: Any) -> Evidence:
        item = self.evidence(self.source(**source_overrides).id)
        self.grant(item.id)
        return item

    # ---- gateway

    def gateway(
        self,
        config: str = CONFIG,
        *,
        extra: tuple[ProviderSpec, ...] = (),
        today: date = TODAY,
        environment: dict[str, str] | None = None,
        **options: Any,
    ) -> LLMGateway:
        registry = ProviderRegistry([fake_provider_spec(TODAY, factory=self.fakes.factory), *extra])
        options.setdefault("budget", self.budget)
        return LLMGateway(
            self.database,
            config=parse_llm_config(config),
            registry=registry,
            today=lambda: today,
            environment=environment if environment is not None else {},
            **options,
        )

    def spec(self, *evidence_ids: int, **overrides: Any) -> RequestSpec:
        values = {
            "project_id": self.project_id,
            "task": LlmTask.RESEARCH_SUMMARY,
            "evidence_ids": evidence_ids,
            **overrides,
        }
        return RequestSpec.model_validate(values)

    def count(self, table: str) -> int:
        with self.database.transaction() as connection:
            return int(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0])

    def rows(self, table: str) -> list[dict[str, Any]]:
        with self.database.transaction() as connection:
            return [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]


def approve(preview: RequestPreview) -> Approval:
    """What a person would do after reading the preview."""
    return Approval(plan_id=preview.plan_id, cost_micro_usd=preview.estimate.cost_micro_usd)


FORGED = Approval(plan_id="0" * 64, cost_micro_usd=0)


def everything_about(error: BaseException) -> str:
    """The message and full traceback, including any chained or hidden exception."""
    parts = ["".join(traceback.format_exception(error))]
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        parts += [str(current), repr(current), repr(getattr(current, "__dict__", {}))]
        current = current.__cause__ or current.__context__
    return "\n".join(parts)
