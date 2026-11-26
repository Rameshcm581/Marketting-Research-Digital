from typing import Any

import pytest
from pydantic import ValidationError

from publishing_research.domain.project import ProjectCreate
from tests.factories import project_data


def test_valid_input_is_normalised() -> None:
    project = ProjectCreate.model_validate(
        project_data(
            name="  Ocean \n  book ",
            target_country="gb",
            language="PT_br",
            research_keywords=[" Ocean  Book ", "ocean book", "", "  ", "Reef"],
        )
    )
    assert project.name == "Ocean book"
    assert project.target_country == "GB"
    assert project.language == "pt-BR"
    assert project.research_keywords == ("Ocean Book", "Reef")


def test_keywords_deduplicate_unicode_forms_and_case() -> None:
    project = ProjectCreate.model_validate(
        project_data(research_keywords=["Café", "CAFÉ", "Straße", "STRASSE"])
    )
    assert project.research_keywords == ("Café", "Straße")


def test_worldwide_country_is_accepted() -> None:
    assert ProjectCreate.model_validate(project_data(target_country="ww")).target_country == "WW"


@pytest.mark.parametrize("field", list(project_data()))
def test_every_field_is_required(field: str) -> None:
    data = project_data()
    del data[field]
    with pytest.raises(ValidationError, match=field):
        ProjectCreate.model_validate(data)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "   "),
        ("name", "x" * 121),
        ("name", "bad\x1b[31mname"),
        ("category", "novel"),
        ("niche", ""),
        ("niche", "x" * 201),
        ("target_audience", " "),
        ("target_audience", "x" * 501),
        ("target_country", "XX"),
        ("target_country", "USA"),
        ("language", "english"),
        ("language", "zz"),
        ("language", "en-ZZ"),
        ("language", "en-"),
        ("product_format", "vinyl"),
        ("research_keywords", []),
        ("research_keywords", ["", "  "]),
        ("research_keywords", ["x" * 101]),
        ("research_keywords", [f"keyword {n}" for n in range(51)]),
        ("research_keywords", "not a list"),
        ("research_keywords", [5]),
    ],
)
def test_invalid_values_are_rejected(field: str, value: Any) -> None:
    with pytest.raises(ValidationError, match=field):
        ProjectCreate.model_validate(project_data(**{field: value}))


def test_limits_are_inclusive() -> None:
    project = ProjectCreate.model_validate(
        project_data(
            name="n" * 120, research_keywords=[f"keyword {n}" for n in range(50)] + ["KEYWORD 0"]
        )
    )
    assert len(project.research_keywords) == 50


def test_uk_gets_a_helpful_message() -> None:
    with pytest.raises(ValidationError, match="'GB'"):
        ProjectCreate.model_validate(project_data(target_country="UK"))


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError, match="is_sample"):
        ProjectCreate.model_validate(project_data(is_sample=True))
