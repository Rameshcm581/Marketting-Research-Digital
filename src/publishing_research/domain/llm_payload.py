"""How records are written into a request. Permission is given for exactly this form."""

import hashlib
import json
from collections.abc import Iterator
from typing import Any

from publishing_research.domain.evidence import Evidence, Source


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def evidence_block(source: Source, evidence: Evidence) -> dict[str, Any]:
    """Everything transmitted for one evidence record, and nothing else.

    A source's address, reference, publisher and permission basis stay local.
    """
    record = evidence.model_dump(
        mode="json",
        include={
            "classification", "excerpt", "metric_name", "metric_value", "metric_unit",
            "method_note", "country", "period_start", "period_end",
        },
    )  # fmt: skip
    return {
        "ref": f"E{evidence.id}",
        **record,
        "source": {
            "ref": f"S{source.id}",
            **source.model_dump(
                mode="json", include={"source_type", "title", "collected_on", "country"}
            ),
        },
    }


def block_sha256(block: dict[str, Any]) -> str:
    return sha256_text(canonical_json(block))


def strings_in(value: Any) -> Iterator[str]:
    """Every text inside a request, before JSON escaping can hide anything in it."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings_in(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from strings_in(item)
