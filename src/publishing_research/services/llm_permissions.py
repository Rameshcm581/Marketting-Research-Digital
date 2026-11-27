"""Give and withdraw permission to send records to a model: a grant for each evidence
record, and revocation of a whole source's permission.

Nothing is sent from here. A grant is necessary for sending, never sufficient:
the gateway checks every rule again at the time of a request.
"""

import logging
import sqlite3
from dataclasses import dataclass

from publishing_research.db.database import Database
from publishing_research.db.repositories.evidence import EvidenceRepository
from publishing_research.db.repositories.llm import LlmRepository
from publishing_research.db.repositories.retractions import RetractionRepository
from publishing_research.domain.enums import ProjectStatus
from publishing_research.domain.llm import (
    EvidenceGrant,
    GrantCreate,
    RevocationCreate,
    SourceRevocation,
)
from publishing_research.domain.llm_payload import (
    block_sha256,
    canonical_json,
    evidence_block,
    strings_in,
)
from publishing_research.domain.llm_policy import evidence_llm_block_reason
from publishing_research.domain.marketplace import mentions_marketplace
from publishing_research.errors import InputError, NotFoundError
from publishing_research.services.projects import require_project

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GrantPreview:
    """What a person must read before granting, and whether granting is possible."""

    evidence_id: int
    project_id: int
    exact_text: str
    text_sha256: str
    blocked_reason: str | None
    active_grant_id: int | None


def _preview_in(connection: sqlite3.Connection, evidence_id: int) -> GrantPreview:
    repository = EvidenceRepository(connection)
    evidence = repository.get_evidence(evidence_id)
    if evidence is None:
        raise NotFoundError(f"Evidence {evidence_id} does not exist")
    source = repository.get_source(evidence.source_id)
    assert source is not None  # noqa: S101 - a foreign key guarantees it
    retractions = RetractionRepository(connection)
    block = evidence_block(source, evidence)
    reason = evidence_llm_block_reason(
        source,
        evidence,
        source_retracted=retractions.for_source(source.id) is not None,
        source_revoked=LlmRepository(connection).source_revocation(source.id) is not None,
        evidence_retracted=retractions.for_evidence(evidence.id) is not None,
    )
    if reason is None and any(mentions_marketplace(text) for text in strings_in(block)):
        reason = "the text to be sent has a marketplace link"
    active = LlmRepository(connection).active_grants(source.project_id).get(evidence_id)
    return GrantPreview(
        evidence_id=evidence_id,
        project_id=source.project_id,
        exact_text=canonical_json(block),
        text_sha256=block_sha256(block),
        blocked_reason=reason,
        active_grant_id=None if active is None else active.id,
    )


class EvidencePermissionService:
    def __init__(self, database: Database) -> None:
        self._database = database

    def preview(self, evidence_id: int) -> GrantPreview:
        with self._database.transaction() as connection:
            return _preview_in(connection, evidence_id)

    def grant(self, evidence_id: int, data: GrantCreate) -> EvidenceGrant:
        with self._database.transaction(write=True) as connection:
            preview = _preview_in(connection, evidence_id)
            if require_project(connection, preview.project_id).status is ProjectStatus.ARCHIVED:
                raise InputError(f"Project {preview.project_id} is archived; restore it first")
            if preview.blocked_reason is not None:
                raise InputError(
                    f"Evidence {evidence_id} cannot be permitted: {preview.blocked_reason}"
                )
            if data.text_sha256 != preview.text_sha256:
                raise InputError(
                    f"The fingerprint does not match the text of evidence {evidence_id}. "
                    "Read the preview again and use the fingerprint shown with it."
                )
            if preview.active_grant_id is not None:
                raise InputError(
                    f"Evidence {evidence_id} already has grant {preview.active_grant_id}; "
                    "revoke it first"
                )
            repository = LlmRepository(connection)
            grant = repository.get_grant(repository.add_grant(evidence_id, data))
            assert grant is not None  # noqa: S101
        logger.info("Granted LLM use of evidence %d (grant %d)", evidence_id, grant.id)
        return grant

    def revoke(self, grant_id: int, data: RevocationCreate) -> EvidenceGrant:
        """Always possible, also in an archived project: it only takes permission away."""
        with self._database.transaction(write=True) as connection:
            repository = LlmRepository(connection)
            grant = repository.get_grant(grant_id)
            if grant is None:
                raise NotFoundError(f"Grant {grant_id} does not exist")
            if not grant.is_active:
                raise InputError(f"Grant {grant_id} is already revoked")
            repository.revoke_grant(grant_id, data.reason)
            revoked = repository.get_grant(grant_id)
            assert revoked is not None  # noqa: S101
        logger.info("Revoked LLM grant %d", grant_id)
        return revoked

    def revoke_source(self, source_id: int, data: RevocationCreate) -> SourceRevocation:
        """Stop a source's evidence **and keywords** being sent, from now on.

        The source is not retracted: it still counts in all other research. This
        cannot be undone. It is always possible, whatever the source's standing.
        A request that has not started transmitting is checked again before it can
        be sent. One that has started transmitting is not stopped.
        """
        with self._database.transaction(write=True) as connection:
            if EvidenceRepository(connection).get_source(source_id) is None:
                raise NotFoundError(f"Source {source_id} does not exist")
            repository = LlmRepository(connection)
            if repository.source_revocation(source_id) is not None:
                raise InputError(f"LLM permission for source {source_id} is already revoked")
            repository.revoke_source(source_id, data.reason)
            revocation = repository.source_revocation(source_id)
            assert revocation is not None  # noqa: S101
        logger.info("Revoked LLM permission of source %d", source_id)
        return revocation

    def list_grants(self, project_id: int) -> list[EvidenceGrant]:
        with self._database.transaction() as connection:
            require_project(connection, project_id)
            return LlmRepository(connection).grants_for_project(project_id)
