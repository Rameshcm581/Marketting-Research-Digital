from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from publishing_research.agents.keywords.generator import KeywordPlan, plan_keywords, topic_of
from publishing_research.agents.keywords.intent import classify_intent
from publishing_research.agents.keywords.seasonal import CALENDARS, occasions_for
from publishing_research.domain.enums import (
    IdeaType,
    KeywordOrigin,
    KeywordTier,
    ProductCategory,
    ProductFormat,
    ProjectStatus,
    SearchIntent,
)
from publishing_research.domain.keyword import IdeaCreate, KeywordCreate, keyword_key
from publishing_research.domain.project import Project
from tests.factories import project_data

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def project(**overrides: Any) -> Project:
    defaults = {
        "niche": "Ocean animals coloring book",
        "target_audience": "Parents of children aged 4 to 8",
        "research_keywords": ["ocean coloring book"],
    }
    values = project_data(**(defaults | overrides))
    return Project(
        **values,
        id=1,
        status=ProjectStatus.ACTIVE,
        is_sample=False,
        created_at=NOW,
        updated_at=NOW,
    )


def texts(plan: KeywordPlan, tier: KeywordTier | None = None) -> list[str]:
    return [k.text for k in plan.keywords if tier is None or k.tier is tier]


def test_exact_output_for_a_known_project() -> None:
    plan = plan_keywords(project())
    assert [(k.tier.value if k.tier else None, k.origin.value, k.text) for k in plan.keywords] == [
        ("primary", "user_entered", "ocean coloring book"),
        ("primary", "rule_generated", "ocean animals coloring book"),
        ("secondary", "rule_generated", "ocean animals coloring pages"),
        ("secondary", "rule_generated", "ocean animals coloring book paperback"),
        ("long_tail", "rule_generated", "ocean animals coloring book for kids"),
        ("long_tail", "rule_generated", "ocean animals coloring book for ages 4-8"),
        ("long_tail", "rule_generated", "ocean animals coloring book gift idea"),
    ]


def test_generation_is_deterministic() -> None:
    assert plan_keywords(project()) == plan_keywords(project())


@pytest.mark.parametrize("category", list(ProductCategory))
@pytest.mark.parametrize("product_format", list(ProductFormat))
def test_every_category_and_format(category: ProductCategory, product_format: str) -> None:
    plan = plan_keywords(
        project(niche="Space rockets", category=category, product_format=product_format)
    )
    assert texts(plan, KeywordTier.PRIMARY)[1:]
    assert texts(plan, KeywordTier.SECONDARY)
    assert texts(plan, KeywordTier.LONG_TAIL)
    keys = [keyword_key(t) for t in texts(plan)]
    assert len(keys) == len(set(keys))
    for keyword in plan.keywords:
        assert len(keyword.text) <= 100
        assert keyword.origin in (KeywordOrigin.USER_ENTERED, KeywordOrigin.RULE_GENERATED)
        if keyword.tier is KeywordTier.LONG_TAIL:
            assert len(keyword.text.split()) >= 4
    assert any(i.idea_type is IdeaType.RELATED_PRODUCT for i in plan.ideas)
    assert all(i.origin is KeywordOrigin.RULE_GENERATED for i in plan.ideas)


def test_seed_duplicates_of_generated_phrases_keep_user_origin() -> None:
    plan = plan_keywords(project(niche="Ocean"))
    matching = [k for k in plan.keywords if keyword_key(k.text) == "ocean coloring book"]
    assert [k.origin for k in matching] == [KeywordOrigin.USER_ENTERED]


@pytest.mark.parametrize(
    ("niche", "category", "topic"),
    [
        ("Ocean animals coloring book", ProductCategory.COLORING_BOOK, "ocean animals"),
        ("Farm Colouring Pages for toddlers", ProductCategory.COLORING_BOOK, "farm"),
        ("Dinosaur puzzles and mazes", ProductCategory.CHILDRENS_ACTIVITY_BOOK,
         "dinosaur puzzles and mazes"),
        ("Gardening e-book", ProductCategory.EDUCATIONAL_EBOOK, "gardening"),
        ("Adult mandala coloring books", ProductCategory.ADULT_COLORING_BOOK, "mandala"),
        ("Printable phonics worksheets", ProductCategory.PRINTABLE_DIGITAL_PRODUCT,
         "phonics worksheets"),
        ("Coloring book", ProductCategory.COLORING_BOOK, ""),
    ],
)  # fmt: skip
def test_topic_extraction(niche: str, category: ProductCategory, topic: str) -> None:
    assert topic_of(niche, category) == topic


def test_repeated_words_are_not_generated() -> None:
    plan = plan_keywords(project(niche="Dinosaur puzzle", category="childrens_activity_book"))
    assert "dinosaur puzzle puzzle book" not in texts(plan)


@pytest.mark.parametrize(
    ("language", "country", "spelling"),
    [
        ("en", "US", "coloring"),
        ("en", "GB", "colouring"),
        ("en", "AU", "colouring"),
        ("en-GB", "US", "colouring"),
        ("en-US", "GB", "coloring"),
    ],
)
def test_spelling_follows_language_then_country(language: str, country: str, spelling: str) -> None:
    plan = plan_keywords(project(language=language, target_country=country))
    assert f"ocean animals {spelling} book" in texts(plan)


def test_non_english_projects_get_only_their_own_keywords() -> None:
    plan = plan_keywords(project(language="pt-BR", target_country="BR"))
    assert [k.origin for k in plan.keywords] == [KeywordOrigin.USER_ENTERED]
    assert plan.keywords[0].intent is SearchIntent.UNCLASSIFIED
    assert plan.ideas == ()
    assert "only for English" in plan.notes[0]


def test_a_niche_without_a_subject_builds_nothing() -> None:
    plan = plan_keywords(project(niche="Coloring book"))
    assert len(plan.keywords) == 1
    assert "no phrases" in plan.notes[0]


def test_audience_phrases_come_only_from_the_stated_audience() -> None:
    plain = project(product_format="ebook_pdf").model_copy(
        update={"target_audience": "People who like the sea"}
    )
    assert texts(plan_keywords(plain), KeywordTier.LONG_TAIL) == []
    adults = project(category="adult_coloring_book").model_copy(
        update={"target_audience": "Adults, and seniors aged 12 to 16"}
    )
    long_tail = texts(plan_keywords(adults), KeywordTier.LONG_TAIL)
    assert any("for seniors" in t for t in long_tail)
    assert not any(" for ages " in t for t in long_tail)


@pytest.mark.parametrize("audience", ["aged 8 to 4", "adults aged 25 to 40"])
def test_unusable_age_ranges_are_ignored(audience: str) -> None:
    changed = project().model_copy(update={"target_audience": audience})
    assert not any(" for ages " in t for t in texts(plan_keywords(changed)))


def test_over_long_phrases_are_skipped() -> None:
    plan = plan_keywords(project(niche="x" * 90))
    assert all(len(t) <= 100 for t in texts(plan))


@pytest.mark.parametrize(
    ("text", "intent", "signal"),
    [
        ("ocean coloring book amazon", SearchIntent.NAVIGATIONAL, "amazon"),
        ("teachers pay teachers phonics", SearchIntent.NAVIGATIONAL, "teachers pay teachers"),
        ("How to color the sea", SearchIntent.INFORMATIONAL, "how"),
        ("free coloring pages", SearchIntent.INFORMATIONAL, "free"),
        ("how to buy a coloring book", SearchIntent.INFORMATIONAL, "how"),
        ("buy ocean coloring book", SearchIntent.TRANSACTIONAL, "buy"),
        ("ocean book for sale", SearchIntent.TRANSACTIONAL, "for sale"),
        ("planner instant download", SearchIntent.TRANSACTIONAL, "download"),
        ("best coloring book for kids", SearchIntent.COMMERCIAL, "best"),
        ("ocean coloring book gift idea", SearchIntent.COMMERCIAL, "gift"),
        ("ocean coloring book", SearchIntent.COMMERCIAL, "book"),
        ("ocean animals", SearchIntent.UNCLASSIFIED, None),
        # Whole words only: "shop" is not found inside "workshop".
        ("workshop ideas", SearchIntent.UNCLASSIFIED, None),
        ("showtime", SearchIntent.UNCLASSIFIED, None),
    ],
)
def test_intent_classification(text: str, intent: SearchIntent, signal: str | None) -> None:
    assert classify_intent(text, "en-GB") == (intent, signal)


def test_intent_is_not_guessed_for_other_languages() -> None:
    assert classify_intent("buy book", "de").intent is SearchIntent.UNCLASSIFIED


@pytest.mark.parametrize("country", sorted(CALENDARS))
def test_seasonal_ideas_use_the_countrys_calendar(country: str) -> None:
    plan = plan_keywords(project(target_country=country))
    seasonal = [i for i in plan.ideas if i.idea_type is IdeaType.SEASONAL_OPPORTUNITY]
    assert {i.occasion for i in seasonal} <= {o.name for o in CALENDARS[country]}
    assert seasonal
    for idea in seasonal:
        assert idea.country == country
        assert idea.months
        assert "no demand data" in idea.rationale
        assert not any(char.isdigit() for char in idea.rationale)  # no figures


def test_calendar_differences() -> None:
    def months(country: str, name: str) -> tuple[int, ...]:
        found = occasions_for(country, ProductCategory.COLORING_BOOK)
        return next(o.months for o in found if o.name == name)

    assert months("US", "Thanksgiving") == (11,)
    assert months("CA", "Thanksgiving") == (10,)
    assert months("AU", "Father's Day") == (9,)
    assert months("GB", "Mother's Day") == (3, 4)


def test_occasions_depend_on_the_product() -> None:
    def names(category: ProductCategory) -> set[str]:
        return {o.name for o in occasions_for("US", category)}

    assert "Back to school" in names(ProductCategory.CHILDRENS_ACTIVITY_BOOK)
    assert "Back to school" not in names(ProductCategory.ADULT_COLORING_BOOK)
    assert "Halloween" not in names(ProductCategory.EDUCATIONAL_EBOOK)


@pytest.mark.parametrize("country", ["WW", "DE", "BR"])
def test_no_borrowed_calendar(country: str) -> None:
    plan = plan_keywords(project(target_country=country))
    assert not [i for i in plan.ideas if i.idea_type is IdeaType.SEASONAL_OPPORTUNITY]
    assert "No seasonal calendar" in plan.notes[0]


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"origin": "llm_generated", "tier": "primary"}, "not supported yet"),
        ({"origin": "rule_generated"}, "tier"),
    ],
)
def test_keyword_model_rules(values: dict[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        KeywordCreate.model_validate({"text": "x", "intent": "commercial", **values})


SEASONAL = {"idea_type": "seasonal_opportunity", "occasion": "Easter", "country": "US"}


@pytest.mark.parametrize(
    "values",
    [
        {**SEASONAL},
        {**SEASONAL, "months": (13,)},
        {"idea_type": "related_product", "occasion": "Easter"},
        {"idea_type": "related_product", "origin": "llm_generated"},
    ],
)
def test_idea_model_rules(values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        IdeaCreate.model_validate({"title": "t", "rationale": "r", **values})
