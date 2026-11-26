"""Research project models."""

from datetime import datetime
from typing import Annotated

from pydantic import Field, field_validator

from publishing_research.domain.base import (
    SINGLE_LINE,
    CountryCode,
    DomainModel,
    LanguageTag,
    length,
    normalise_line,
)
from publishing_research.domain.enums import ProductCategory, ProductFormat, ProjectStatus

MAX_SEED_KEYWORDS = 50
MAX_KEYWORD_LENGTH = 100


class ProjectCreate(DomainModel):
    """What a user enters to start a research project."""

    name: Annotated[str, SINGLE_LINE, length(120)]
    category: ProductCategory
    niche: Annotated[str, SINGLE_LINE, length(200)]
    target_audience: Annotated[str, SINGLE_LINE, length(500)]
    target_country: CountryCode
    language: LanguageTag
    product_format: ProductFormat
    research_keywords: tuple[str, ...]

    @field_validator("research_keywords")
    @classmethod
    def _clean_keywords(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """Normalise, drop blanks and remove case-insensitive duplicates, keeping order."""
        unique: dict[str, str] = {}
        for value in values:
            keyword = normalise_line(value)
            if len(keyword) > MAX_KEYWORD_LENGTH:
                raise ValueError(f"each keyword must be at most {MAX_KEYWORD_LENGTH} characters")
            if keyword:
                unique.setdefault(keyword.casefold(), keyword)
        if not unique:
            raise ValueError("at least one research keyword is required")
        if len(unique) > MAX_SEED_KEYWORDS:
            raise ValueError(f"at most {MAX_SEED_KEYWORDS} research keywords are allowed")
        return tuple(unique.values())


class Project(ProjectCreate):
    """A stored research project."""

    id: int = Field(gt=0)
    status: ProjectStatus
    is_sample: bool
    created_at: datetime
    updated_at: datetime
