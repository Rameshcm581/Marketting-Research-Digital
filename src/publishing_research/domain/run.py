"""Research runs record each execution, so earlier research stays visible."""

import json
from datetime import datetime
from typing import Any

from pydantic import Field, field_validator

from publishing_research.domain.base import DomainModel
from publishing_research.domain.enums import ResearchAgent, RunStatus


class ResearchRun(DomainModel):
    id: int = Field(gt=0)
    project_id: int = Field(gt=0)
    agent: ResearchAgent
    parameters: dict[str, Any]
    status: RunStatus
    started_at: datetime
    finished_at: datetime | None = None

    @field_validator("parameters", mode="before")
    @classmethod
    def _parse_stored_json(cls, value: object) -> object:
        return json.loads(value) if isinstance(value, str) else value
