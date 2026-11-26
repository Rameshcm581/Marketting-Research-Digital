"""CSV import models: what a parser produces and what an import records."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import Field

from publishing_research.domain.base import TEXT_BLOCK, CountryCode, DomainModel, length
from publishing_research.domain.enums import (
    CollectionMethod,
    EvidenceClassification,
    ImportType,
    LlmUsePermission,
    MetricKind,
    SourceType,
)


class ImportSourceDetails(DomainModel):
    """Provenance the user supplies for an imported file.

    Validation happens when these are combined into a SourceCreate.
    """

    title: str
    collected_on: date | str
    country: str
    url: str | None = None
    reference: str | None = None
    publisher: str | None = None
    llm_use_permission: LlmUsePermission | str = LlmUsePermission.UNKNOWN
    llm_permission_basis: str | None = None
    is_marketplace_content: bool = False

    def source_values(
        self, source_type: SourceType, method: CollectionMethod, file_reference: str
    ) -> dict[str, Any]:
        values = self.model_dump()
        reference = f"{self.reference}\n{file_reference}" if self.reference else file_reference
        return {
            **values,
            "reference": reference,
            "source_type": source_type,
            "collection_method": method,
            "is_synthetic": method is CollectionMethod.SAMPLE_DATA,
        }


@dataclass(frozen=True)
class MetricRow:
    """One validated measurement from a file. `row` is the spreadsheet row number."""

    row: int
    keyword: str
    metric_kind: MetricKind
    value: int
    country: str
    period_start: date
    period_end: date
    classification: EvidenceClassification
    excerpt: str
    method_note: str | None = None


@dataclass(frozen=True)
class ParsedImport:
    measurements: tuple[MetricRow, ...]
    data_rows: int
    values_skipped: int = 0
    notes: tuple[str, ...] = ()
    reference_notes: tuple[str, ...] = ()
    # (keyword, period_start, period_end) of "<1" cells: part of the data, never stored.
    unstored: tuple[tuple[str, date, date], ...] = ()


class ImportBatch(DomainModel):
    id: int = Field(gt=0)
    project_id: int = Field(gt=0)
    run_id: int = Field(gt=0)
    source_id: int = Field(gt=0)
    import_type: ImportType
    file_name: str
    checksum: str
    data_rows: int
    evidence_created: int
    keywords_created: int
    values_skipped: int
    imported_at: datetime


MAX_REASON = 500
# A written explanation for overriding a check.
Reason = Annotated[str, TEXT_BLOCK, length(MAX_REASON)]
# "sample_project" alone only says where the data was put. The others IDENTIFY it as
# synthetic: real projects refuse identified synthetic figures with no override.
SyntheticReason = Literal[
    "sample_project",
    "file_marker",
    "shipped_sample_content",
    "declared_synthetic",
    "identified_earlier",
]
IDENTIFYING_REASONS: frozenset[str] = frozenset(
    {"file_marker", "shipped_sample_content", "declared_synthetic", "identified_earlier"}
)
Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class ImportProvenance(DomainModel):
    """Saved with the research run of every import. Runs cannot be rewritten."""

    provenance_version: Literal[1] = 1
    metric_type: MetricKind
    source_type: SourceType
    synthetic: bool  # the containment flag: true for everything in a sample project
    synthetic_reasons: tuple[SyntheticReason, ...] = ()
    fingerprint_version: Literal[1] = 1
    content_fingerprint: Fingerprint
    figures_fingerprint: Fingerprint
    # Set only when the user chose to import data that another batch already holds.
    same_content_reason: Reason | None = None
    same_content_as: tuple[int, ...] = ()
    # The user confirmed putting data not identified as synthetic into a sample project.
    sample_history_confirmed: bool = False
    # Set only when a real-project import overrode a match with sample-project history.
    history_override_reason: Reason | None = None
    history_override_matches: tuple[int, ...] = ()

    @property
    def identified_synthetic(self) -> bool:
        return bool(IDENTIFYING_REASONS & set(self.synthetic_reasons))


@dataclass(frozen=True)
class ImportSummary:
    batch: ImportBatch
    countries: tuple[CountryCode, ...]
    period_start: date
    period_end: date
    keywords_in_file: int
    seed_keywords_recorded: int
    notes: tuple[str, ...]
    provenance: ImportProvenance
