"""Decides whether a source's content may be sent to a language model.

Deny by default. The Milestone 3 LLM gateway must call this for every source.
Nothing in Milestone 1 calls a model.
"""

from publishing_research.domain.enums import LlmUsePermission
from publishing_research.domain.evidence import SourceBase, points_to_marketplace


def llm_block_reason(source: SourceBase, *, retracted: bool = False) -> str | None:
    """Return why the content must not be sent, or None if it may be.

    Stored sources do not carry their retraction. When one is available, use
    SourceRecord.llm_block_reason, which passes it in.
    """
    if retracted:
        return "source is retracted"
    # Links are checked again so that a newly listed marketplace also blocks old records.
    if source.is_marketplace_content or points_to_marketplace(source.url, source.reference):
        return "marketplace content is blocked"
    if source.llm_use_permission is LlmUsePermission.PROHIBITED:
        return "LLM use is prohibited for this source"
    if source.llm_use_permission is not LlmUsePermission.ALLOWED:
        return "permission for LLM use has not been recorded"
    if not source.llm_permission_basis:
        return "no basis is recorded for the permission"
    return None


def can_send_to_llm(source: SourceBase) -> bool:
    return llm_block_reason(source) is None
