"""Decides whether a source's content may be sent to a language model.

Deny by default. The Milestone 3 LLM gateway must call this for every source.
Nothing in Milestone 1 calls a model.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from publishing_research.domain.enums import KeywordOrigin, LlmUsePermission
from publishing_research.domain.evidence import Evidence, Source, SourceBase, marketplace_signal
from publishing_research.domain.llm import ProviderKind
from publishing_research.domain.marketplace import mentions_marketplace


def llm_block_reason(
    source: SourceBase, *, retracted: bool = False, permission_revoked: bool = False
) -> str | None:
    """Return why the content must not be sent, or None if it may be.

    Stored sources do not carry their retraction or revocation. For a stored record
    use SourceRecord.llm_block_reason, which passes them in.
    """
    if retracted:
        return "source is retracted"
    # Checked again here, so that today's rules also block records saved under older
    # ones. This comes before the permission: "allowed" never overrides it.
    if source.is_marketplace_content or marketplace_signal(
        url=source.url,
        title=source.title,
        reference=source.reference,
        publisher=source.publisher,
    ):
        return "marketplace content is blocked"
    if permission_revoked:
        return "LLM permission for this source has been revoked"
    if source.llm_use_permission is LlmUsePermission.PROHIBITED:
        return "LLM use is prohibited for this source"
    if source.llm_use_permission is not LlmUsePermission.ALLOWED:
        return "permission for LLM use has not been recorded"
    if not source.llm_permission_basis:
        return "no basis is recorded for the permission"
    return None


def can_send_to_llm(source: SourceBase) -> bool:
    return llm_block_reason(source) is None


def evidence_llm_block_reason(
    source: Source,
    evidence: Evidence,
    *,
    source_retracted: bool = False,
    source_revoked: bool = False,
    evidence_retracted: bool = False,
) -> str | None:
    """Why one evidence record must not be sent, or None if nothing here forbids it.

    This is a block check, not a grant: it never makes a blocked source sendable.
    The gateway calls it for every record and also requires a grant.
    """
    if evidence.source_id != source.id:
        return "the evidence does not belong to this source"
    reason = llm_block_reason(source, retracted=source_retracted, permission_revoked=source_revoked)
    if reason is not None:
        return reason
    if evidence_retracted:
        return "evidence is retracted"
    # Links only: an excerpt, such as a survey answer, may simply mention a marketplace.
    texts = (evidence.excerpt, evidence.method_note, evidence.metric_name, evidence.metric_unit)
    if any(text and mentions_marketplace(text) for text in texts):
        return "the evidence text has a marketplace link"
    return None


def external_data_block_reason(
    provider_kind: ProviderKind, *, project_is_sample: bool, source_is_synthetic: bool = False
) -> str | None:
    """Sample projects and synthetic records are for the offline fake provider only."""
    if provider_kind is ProviderKind.OFFLINE:
        return None
    if project_is_sample:
        return "a sample project may only use the offline fake provider"
    if source_is_synthetic:
        return "synthetic data may only be used with the offline fake provider"
    return None


def grant_block_reason(granted_sha256: str | None, current_sha256: str) -> str | None:
    """Evidence needs its own permission, for exactly the text that would be sent."""
    if granted_sha256 is None:
        return "no permission has been granted for this evidence record"
    if granted_sha256 != current_sha256:
        return "the text to be sent differs from the text permission was granted for"
    return None


def user_text_block_reason(text: str) -> str | None:
    """The user's own words may name a marketplace but may not link to one."""
    return "the text has a marketplace link" if mentions_marketplace(text) else None


@dataclass(frozen=True)
class Association:
    """A source that supplied a keyword, with the measurement that links them if any."""

    source: Source
    source_retracted: bool
    source_revoked: bool
    evidence: Evidence | None = None
    evidence_retracted: bool = False


def keyword_llm_block_reason(
    origin: KeywordOrigin,
    text: str,
    *,
    import_source: Association | None,
    measured_by: Sequence[Association],
) -> str | None:
    """Why a keyword's text must not be sent, or None.

    **Every** source associated with it must be permitted, whatever its origin: a
    blocked or retracted one is never outweighed by an allowed one.
    """
    if origin is KeywordOrigin.LLM_GENERATED:
        return "model-generated keywords cannot be sent"
    if origin is KeywordOrigin.IMPORTED and import_source is None:
        return "no recorded source supplied this imported keyword"
    if mentions_marketplace(text):
        return "the keyword has a marketplace link"
    associations = [*([import_source] if import_source else []), *measured_by]
    for item in associations:
        if item.evidence is None:
            reason = llm_block_reason(
                item.source,
                retracted=item.source_retracted,
                permission_revoked=item.source_revoked,
            )
        else:
            reason = evidence_llm_block_reason(
                item.source,
                item.evidence,
                source_retracted=item.source_retracted,
                source_revoked=item.source_revoked,
                evidence_retracted=item.evidence_retracted,
            )
        if reason is not None:
            return f"associated source S{item.source.id} is not permitted: {reason}"
    return None
