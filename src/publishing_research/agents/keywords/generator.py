"""Template-based keyword suggestions.

The output depends only on the project's fields and the rules in this package. It
contains no figures: a generated phrase says nothing about whether anyone
searches for it.

Tiers describe how a phrase was built:
- primary: the user's own keywords and the topic plus product type
- secondary: product, format and wording variations
- long_tail: four or more words that add an audience or purpose
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from publishing_research.agents.keywords.intent import classify_intent
from publishing_research.agents.keywords.seasonal import CALENDARS, occasions_for
from publishing_research.domain.enums import (
    IdeaType,
    KeywordOrigin,
    KeywordTier,
    ProductCategory,
    ProductFormat,
)
from publishing_research.domain.keyword import IdeaCreate, KeywordCreate, keyword_key
from publishing_research.domain.project import MAX_KEYWORD_LENGTH, Project

# Change this whenever a rule changes; it is stored with each research run.
RULES_VERSION = "1"

_PRODUCT_WORDS = re.compile(
    r"\b(colou?ring[\s-]+(books?|pages?)|colou?ring|activity[\s-]+(books?|packs?)"
    r"|e-?books?|printables?)\b"
)
_BRITISH_COUNTRIES = {"GB", "AU", "NZ", "IE", "ZA", "IN"}
_PHYSICAL_FORMATS = {ProductFormat.PAPERBACK, ProductFormat.HARDCOVER, ProductFormat.SPIRAL_BOUND}
_FORMAT_VARIANTS: dict[ProductFormat, tuple[str, ...]] = {
    ProductFormat.PAPERBACK: ("{p} paperback",),
    ProductFormat.HARDCOVER: ("{p} hardcover",),
    ProductFormat.SPIRAL_BOUND: ("spiral bound {p}",),
    ProductFormat.EBOOK_EPUB: ("{p} epub",),
    ProductFormat.EBOOK_PDF: ("{p} pdf", "{p} download"),
    ProductFormat.PRINTABLE_PDF: ("{p} pdf", "{p} instant download"),
    ProductFormat.DIGITAL_BUNDLE: ("{p} bundle", "{p} digital download"),
}
# A word found in the target audience -> the phrase it adds.
_AUDIENCES: tuple[tuple[str, str], ...] = (
    (r"toddlers?", "for toddlers"),
    (r"preschool(ers?)?", "for preschoolers"),
    (r"kids?|child(ren)?", "for kids"),
    (r"teen(s|agers?)?", "for teens"),
    (r"adults?", "for adults"),
    (r"seniors?", "for seniors"),
    (r"beginners?", "for beginners"),
    (r"teachers?", "for teachers"),
    (r"home[\s-]?(school\w*|educat\w+)", "for homeschool"),
)
_AGE_RANGE = re.compile(r"\bage[ds]?\s+(\d{1,2})\s*(?:-|\u2013|to)\s*(\d{1,2})\b")
_FILLER_WORDS = {"a", "an", "and", "for", "of", "the", "to", "with"}

_RELATED_PRODUCTS: dict[ProductCategory, tuple[str, ...]] = {
    ProductCategory.COLORING_BOOK: (
        "{t} activity book",
        "{t} printable {colour} pages",
        "{t} sticker book",
    ),
    ProductCategory.ADULT_COLORING_BOOK: (
        "{t} printable {colour} pages for adults",
        "{t} {colour} journal",
        "{t} printable bookmarks",
    ),
    ProductCategory.CHILDRENS_ACTIVITY_BOOK: (
        "{t} {colour} book",
        "{t} printable worksheets",
        "{t} printable puzzle pack",
    ),
    ProductCategory.EDUCATIONAL_EBOOK: (
        "{t} printable worksheets",
        "{t} activity book",
        "{t} printable flashcards",
    ),
    ProductCategory.PRINTABLE_DIGITAL_PRODUCT: (
        "{t} printable bundle",
        "{t} activity book",
        "{t} ebook",
    ),
}


@dataclass(frozen=True)
class KeywordPlan:
    keywords: tuple[KeywordCreate, ...]
    ideas: tuple[IdeaCreate, ...]
    notes: tuple[str, ...]


def _keyword(text: str, tier: KeywordTier, origin: KeywordOrigin, language: str) -> KeywordCreate:
    intent = classify_intent(text, language)
    return KeywordCreate(
        text=text, tier=tier, intent=intent.intent, intent_signal=intent.signal, origin=origin
    )


def seed_keywords(project: Project) -> tuple[KeywordCreate, ...]:
    """The user's own keywords, recorded as primary and user_entered."""
    return tuple(
        _keyword(text, KeywordTier.PRIMARY, KeywordOrigin.USER_ENTERED, project.language)
        for text in project.research_keywords
    )


def _spelling(project: Project) -> str:
    language, _, region = project.language.partition("-")
    british = (region or project.target_country) in _BRITISH_COUNTRIES
    return "colouring" if language == "en" and british else "coloring"


def topic_of(niche: str, category: ProductCategory) -> str:
    """The subject of a niche, without its product type or trailing purpose."""
    topic = re.split(r"\s+for\s+", niche.casefold())[0]
    topic = _PRODUCT_WORDS.sub(" ", topic)
    if category is ProductCategory.ADULT_COLORING_BOOK:
        topic = re.sub(r"\badults?\b", " ", topic)
    return " ".join(topic.split()).strip(" -,:;.&")


def _repeats_a_word(phrase: str) -> bool:
    words = [w.rstrip("s") for w in phrase.casefold().split() if w not in _FILLER_WORDS]
    return len(words) != len(set(words))


def _usable(phrases: Iterable[str]) -> list[str]:
    """Tidy templates and drop awkward ones, such as 'puzzles puzzle book'."""
    tidy = (" ".join(phrase.split()) for phrase in phrases)
    return [p for p in tidy if p and len(p) <= MAX_KEYWORD_LENGTH and not _repeats_a_word(p)]


def _core_phrases(project: Project, topic: str, colour: str) -> tuple[str, list[str]]:
    """The main phrase for the product, and its variations."""
    match project.category:
        case ProductCategory.COLORING_BOOK:
            return f"{topic} {colour} book", [f"{topic} {colour} pages"]
        case ProductCategory.ADULT_COLORING_BOOK:
            return f"{topic} {colour} book for adults", [
                f"adult {topic} {colour} book",
                f"{topic} {colour} pages for adults",
            ]
        case ProductCategory.CHILDRENS_ACTIVITY_BOOK:
            return f"{topic} activity book", [
                f"{topic} activity pages",
                f"{topic} puzzle book",
            ]
        case ProductCategory.EDUCATIONAL_EBOOK:
            return f"{topic} ebook", [f"{topic} guide"]
        case ProductCategory.PRINTABLE_DIGITAL_PRODUCT:
            return f"printable {topic}", [f"{topic} printable", f"{topic} printable pack"]


def _long_tail(project: Project, primary: str) -> list[str]:
    audience = project.target_audience.casefold()
    modifiers = [
        phrase for pattern, phrase in _AUDIENCES if re.search(rf"\b({pattern})\b", audience)
    ]
    phrases = [f"{primary} {modifier}" for modifier in modifiers]
    ages = _AGE_RANGE.search(audience)
    adult = project.category is ProductCategory.ADULT_COLORING_BOOK
    if ages and not adult and int(ages[1]) < int(ages[2]) <= 17:
        phrases.append(f"{primary} for ages {ages[1]}-{ages[2]}")
    if project.product_format in _PHYSICAL_FORMATS:
        phrases.append(f"{primary} gift idea")
    return phrases


def _seasonal_ideas(project: Project, primary: str) -> list[IdeaCreate]:
    ideas = []
    for occasion in occasions_for(project.target_country, project.category):
        for title in _usable([f"{occasion.phrase} {primary}"]):
            ideas.append(
                IdeaCreate(
                    idea_type=IdeaType.SEASONAL_OPPORTUNITY,
                    title=title,
                    rationale=(
                        f"{occasion.name} is in the {project.target_country} calendar. "
                        "A calendar suggestion only; no demand data supports it."
                    ),
                    occasion=occasion.name,
                    months=occasion.months,
                    country=project.target_country,
                )
            )
    return ideas


def plan_keywords(project: Project) -> KeywordPlan:
    """Return suggestions for a project. The same project gives the same plan."""
    keywords = list(seed_keywords(project))
    if project.language.split("-")[0] != "en":
        note = (
            f"Rule templates exist only for English, not '{project.language}'. "
            "Only your own keywords were recorded."
        )
        return KeywordPlan(tuple(keywords), (), (note,))

    colour = _spelling(project)
    topic = topic_of(project.niche, project.category)
    notes: list[str] = []
    if not topic:
        note = "The niche names no subject beyond the product type, so no phrases were built."
        return KeywordPlan(tuple(keywords), (), (note,))

    primary, variations = _core_phrases(project, topic, colour)
    variations += [v.format(p=primary) for v in _FORMAT_VARIANTS[project.product_format]]
    candidates = [(text, KeywordTier.PRIMARY) for text in _usable([primary])]
    candidates += [(text, KeywordTier.SECONDARY) for text in _usable(variations)]
    candidates += [
        # A short phrase is not long-tail, whichever template made it.
        (text, KeywordTier.LONG_TAIL if len(text.split()) >= 4 else KeywordTier.SECONDARY)
        for text in _usable(_long_tail(project, primary))
    ]

    seen = {keyword_key(k.text) for k in keywords}
    for text, tier in candidates:
        if keyword_key(text) not in seen:
            seen.add(keyword_key(text))
            keywords.append(_keyword(text, tier, KeywordOrigin.RULE_GENERATED, project.language))

    ideas = [
        IdeaCreate(
            idea_type=IdeaType.RELATED_PRODUCT,
            title=title,
            rationale="An adjacent product on the same topic. An idea only; no demand data.",
        )
        for title in _usable(
            t.format(t=topic, colour=colour) for t in _RELATED_PRODUCTS[project.category]
        )
    ]
    ideas += _seasonal_ideas(project, primary)
    if project.target_country not in CALENDARS:
        notes.append(
            f"No seasonal calendar is available for '{project.target_country}' "
            f"(available: {', '.join(sorted(CALENDARS))})."
        )
    return KeywordPlan(tuple(keywords), tuple(ideas), tuple(notes))
