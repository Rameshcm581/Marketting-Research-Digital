"""Apply every permission rule to a whole request. All of it is permitted, or none.

There is one entry point and it takes no options. Every record is loaded from the
requesting project, so nothing a caller supplies is trusted but the IDs.
"""

import sqlite3
from dataclasses import dataclass
from typing import Any

from publishing_research.db.repositories.keywords import KeywordRepository, MetricLink
from publishing_research.db.repositories.llm import LlmRepository
from publishing_research.domain.enums import ProjectStatus
from publishing_research.domain.llm import (
    MAX_KEYWORD_MEASUREMENTS_PER_REQUEST,
    TASKS_NEEDING_EVIDENCE,
    EvidenceReference,
    KeywordReference,
    ProviderKind,
    RequestSpec,
)
from publishing_research.domain.llm_payload import block_sha256, evidence_block, strings_in
from publishing_research.domain.llm_policy import (
    Association,
    evidence_llm_block_reason,
    external_data_block_reason,
    grant_block_reason,
    keyword_llm_block_reason,
    user_text_block_reason,
)
from publishing_research.domain.marketplace import mentions_marketplace
from publishing_research.domain.project import Project
from publishing_research.errors import Denial, PolicyDeniedError
from publishing_research.services.evidence import evidence_records_in, source_records_in
from publishing_research.services.projects import require_project


@dataclass(frozen=True)
class PermittedContent:
    data: dict[str, Any]  # what goes into the user message
    evidence: tuple[EvidenceReference, ...]
    keywords: tuple[KeywordReference, ...]


class _Check:
    """Collects every denial, so that one report shows everything that is wrong."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        project: Project,
        provider_kind: ProviderKind,
    ) -> None:
        self.project = project
        self.kind = provider_kind
        self.denials: list[Denial] = []
        self.sources = {r.source.id: r for r in source_records_in(connection, project.id)}
        self.evidence = {r.evidence.id: r for r in evidence_records_in(connection, project.id)}
        keywords = KeywordRepository(connection)
        self.keywords = {k.id: k for k in keywords.list_for_project(project.id)}
        self.links: dict[int, list[MetricLink]] = {}
        for link in keywords.metric_links(project.id):
            self.links.setdefault(link.keyword_id, []).append(link)
        repository = LlmRepository(connection)
        self.grants = repository.active_grants(project.id)
        self.import_sources = repository.import_sources(project.id)

    def deny(self, item: str, reason: str) -> None:
        self.denials.append(Denial(item, reason))

    def project_rules(self, question: str | None) -> dict[str, Any]:
        if self.project.status is not ProjectStatus.ACTIVE:
            self.deny("project", "the project is archived")
        reason = external_data_block_reason(self.kind, project_is_sample=self.project.is_sample)
        if reason is not None:
            self.deny("project", reason)
        own_text = {
            "niche": self.project.niche,
            "target_audience": self.project.target_audience,
            "question": question,
        }
        for name, text in own_text.items():
            if text is not None and (reason := user_text_block_reason(text)) is not None:
                self.deny(name, reason)
        return self.project.model_dump(
            mode="json",
            include={
                "category", "niche", "target_audience", "target_country", "language",
                "product_format",
            },
        )  # fmt: skip

    def _synthetic_reason(self, source_id: int) -> str | None:
        return external_data_block_reason(
            self.kind,
            project_is_sample=False,
            source_is_synthetic=self.sources[source_id].source.is_synthetic,
        )

    def measurement_limit(self, keyword_ids: tuple[int, ...]) -> None:
        """Refused before any of them is checked, so that the work stays bounded."""
        total = sum(len(self.links.get(i, ())) for i in keyword_ids)
        if total > MAX_KEYWORD_MEASUREMENTS_PER_REQUEST:
            self.deny("request", "the keywords have too many measurements; send fewer keywords")
            raise PolicyDeniedError(self.denials)

    def evidence_item(self, evidence_id: int) -> tuple[EvidenceReference, dict[str, Any]] | None:
        label = f"E{evidence_id}"
        record = self.evidence.get(evidence_id)
        if record is None:
            self.deny(label, "there is no such evidence in this project")
            return None
        source = self.sources[record.evidence.source_id]
        block = evidence_block(source.source, record.evidence)
        fingerprint = block_sha256(block)
        grant = self.grants.get(evidence_id)
        reason = (
            evidence_llm_block_reason(
                source.source,
                record.evidence,
                source_retracted=not source.is_active,
                source_revoked=source.llm_revoked,
                evidence_retracted=record.retraction is not None,
            )
            or self._synthetic_reason(source.source.id)
            or grant_block_reason(None if grant is None else grant.text_sha256, fingerprint)
        )
        if reason is not None or grant is None:
            self.deny(label, reason or "no permission has been granted")
            return None
        reference = EvidenceReference(
            ref=label,
            evidence_id=evidence_id,
            source_id=source.source.id,
            grant_id=grant.id,
            text_sha256=fingerprint,
        )
        return reference, block

    def keyword_item(self, keyword_id: int) -> tuple[KeywordReference, dict[str, Any]] | None:
        label = f"K{keyword_id}"
        keyword = self.keywords.get(keyword_id)
        if keyword is None:
            self.deny(label, "there is no such keyword in this project")
            return None
        measured_by, unknown = [], False
        for link in self.links.get(keyword_id, ()):
            record = self.evidence.get(link.evidence_id)
            if record is None:  # a measurement from outside the project
                unknown = True
                continue
            source = self.sources[record.evidence.source_id]
            measured_by.append(
                Association(
                    source=source.source,
                    source_retracted=not source.is_active,
                    source_revoked=source.llm_revoked,
                    evidence=record.evidence,
                    evidence_retracted=record.retraction is not None,
                )
            )
        imported_from = None
        source_id = self.import_sources.get(keyword_id)
        if source_id is not None and source_id in self.sources:
            source = self.sources[source_id]
            imported_from = Association(
                source.source,
                source_retracted=not source.is_active,
                source_revoked=source.llm_revoked,
            )
        associations = [*([imported_from] if imported_from else []), *measured_by]
        source_ids = tuple(sorted({a.source.id for a in associations}))
        reason = keyword_llm_block_reason(
            keyword.origin, keyword.text, import_source=imported_from, measured_by=measured_by
        )
        if reason is None and unknown:
            reason = "it is linked to a record that cannot be checked"
        if reason is None:
            reason = next(filter(None, map(self._synthetic_reason, source_ids)), None)
        if reason is not None:
            self.deny(label, reason)
            return None
        reference = KeywordReference(ref=label, keyword_id=keyword_id, source_ids=source_ids)
        return reference, {"ref": label, "text": keyword.text}


def permitted_content(
    connection: sqlite3.Connection, spec: RequestSpec, provider_kind: ProviderKind
) -> PermittedContent:
    """The content of a request, or PolicyDeniedError listing everything refused."""
    check = _Check(connection, require_project(connection, spec.project_id), provider_kind)
    context = check.project_rules(spec.question)
    if spec.task in TASKS_NEEDING_EVIDENCE and not spec.evidence_ids:
        check.deny("request", "this task needs evidence; without it no model is called")
    check.measurement_limit(spec.keyword_ids)
    evidence = [found for i in spec.evidence_ids if (found := check.evidence_item(i))]
    keywords = [term for i in spec.keyword_ids if (term := check.keyword_item(i))]
    data = {
        "project": context,
        "question": spec.question,
        "evidence": [block for _, block in evidence],
        "keywords": [block for _, block in keywords],
    }
    # Last line of defence: every string that would leave, whatever field it came from.
    if not check.denials and any(mentions_marketplace(text) for text in strings_in(data)):
        check.deny("request", "the content to be sent has a marketplace link")
    if check.denials:
        raise PolicyDeniedError(check.denials)
    return PermittedContent(
        data=data,
        evidence=tuple(reference for reference, _ in evidence),
        keywords=tuple(reference for reference, _ in keywords),
    )
