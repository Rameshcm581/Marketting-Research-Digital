from typing import Any


def project_data(**overrides: Any) -> dict[str, Any]:
    return {
        "name": "Test project",
        "category": "coloring_book",
        "niche": "Test niche",
        "target_audience": "Test audience",
        "target_country": "US",
        "language": "en",
        "product_format": "paperback",
        "research_keywords": ["first", "second"],
        **overrides,
    }


def source_data(**overrides: Any) -> dict[str, Any]:
    return {
        "source_type": "web_page",
        "title": "Test source",
        "url": "https://example.com/page",
        "collected_on": "2026-01-15",
        "country": "US",
        **overrides,
    }


def evidence_data(source_id: int = 1, **overrides: Any) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "classification": "observed",
        "excerpt": "Test excerpt",
        **overrides,
    }
