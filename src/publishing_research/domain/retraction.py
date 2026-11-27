"""Retractions withdraw a record without editing or deleting it."""

from datetime import datetime
from typing import Annotated, Self

from pydantic import Field, model_validator

from publishing_research.domain.base import TEXT_BLOCK, DomainModel, length
from publishing_research.domain.evidence import Evidence, Source
from publishing_research.domain.llm_policy import llm_block_reason


class RetractionCreate(DomainModel):
    reason: Annotated[str, TEXT_BLOCK, length(1000)]


class Retraction(RetractionCreate):
    id: int = Field(gt=0)
    source_id: int | None = None
    evidence_id: int | None = None
    retracted_at: datetime

    @model_validator(mode="after")
    def _exactly_one_target(self) -> Self:
        if (self.source_id is None) == (self.evidence_id is None):
            raise ValueError("a retraction targets either a source or an evidence record")
        return self


class SourceRecord(DomainModel):
    """A source with its current standing. History keeps retracted sources."""

    source: Source
    retraction: Retraction | None = None
    llm_revoked: bool = False  # permission for LLM use taken away; nothing else changes

    @property
    def is_active(self) -> bool:
        return self.retraction is None

    @property
    def llm_block_reason(self) -> str | None:
        return llm_block_reason(
            self.source, retracted=not self.is_active, permission_revoked=self.llm_revoked
        )


class EvidenceRecord(DomainModel):
    """Evidence with its own retraction and that of its source."""

    evidence: Evidence
    retraction: Retraction | None = None
    source_retraction: Retraction | None = None

    @property
    def is_active(self) -> bool:
        return self.retraction is None and self.source_retraction is None
