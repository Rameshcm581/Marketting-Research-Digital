"""Calendar occasions by country.

`months` are the months in which an occasion falls. They are not measured demand,
peak search periods or advice on when to publish. Only the countries listed here
have a calendar; others get no seasonal ideas rather than a borrowed one.
"""

from typing import NamedTuple

from publishing_research.domain.enums import ProductCategory


class Occasion(NamedTuple):
    name: str
    phrase: str  # placed before the main keyword
    months: tuple[int, ...]
    audience: str = "all"  # all, school or festive


_SCHOOL_CATEGORIES = {
    ProductCategory.COLORING_BOOK,
    ProductCategory.CHILDRENS_ACTIVITY_BOOK,
    ProductCategory.EDUCATIONAL_EBOOK,
    ProductCategory.PRINTABLE_DIGITAL_PRODUCT,
}


def _common(mothers_day: tuple[int, ...], fathers_day: tuple[int, ...]) -> list[Occasion]:
    return [
        Occasion("New Year", "new year", (1,)),
        Occasion("Valentine's Day", "valentines day", (2,), "festive"),
        Occasion("Easter", "easter", (3, 4), "festive"),
        Occasion("Mother's Day", "mothers day", mothers_day, "festive"),
        Occasion("Father's Day", "fathers day", fathers_day, "festive"),
        Occasion("Christmas", "christmas", (12,), "festive"),
    ]


_HALLOWEEN = Occasion("Halloween", "halloween", (10,), "festive")

CALENDARS: dict[str, tuple[Occasion, ...]] = {
    "US": (
        *_common((5,), (6,)),
        Occasion("Summer break", "summer", (6, 7, 8), "school"),
        Occasion("Back to school", "back to school", (8, 9), "school"),
        _HALLOWEEN,
        Occasion("Thanksgiving", "thanksgiving", (11,), "festive"),
    ),
    "CA": (
        *_common((5,), (6,)),
        Occasion("Summer break", "summer", (7, 8), "school"),
        Occasion("Back to school", "back to school", (8, 9), "school"),
        Occasion("Thanksgiving", "thanksgiving", (10,), "festive"),
        _HALLOWEEN,
    ),
    "GB": (
        *_common((3, 4), (6,)),
        Occasion("Summer holidays", "summer holiday", (7, 8), "school"),
        Occasion("Back to school", "back to school", (8, 9), "school"),
        _HALLOWEEN,
        Occasion("Bonfire Night", "bonfire night", (11,), "festive"),
    ),
    "AU": (
        *_common((5,), (9,)),
        Occasion("Summer holidays", "summer holiday", (12, 1), "school"),
        Occasion("Back to school", "back to school", (1, 2), "school"),
        Occasion("Winter school holidays", "winter holiday", (6, 7), "school"),
    ),
    "IN": (
        Occasion("New Year", "new year", (1,)),
        Occasion("Holi", "holi", (2, 3), "festive"),
        Occasion("Diwali", "diwali", (10, 11), "festive"),
        Occasion("Children's Day", "childrens day", (11,), "school"),
        Occasion("Christmas", "christmas", (12,), "festive"),
    ),
}


def occasions_for(country: str, category: ProductCategory) -> tuple[Occasion, ...]:
    relevant = []
    for occasion in CALENDARS.get(country, ()):
        if occasion.audience == "school" and category not in _SCHOOL_CATEGORIES:
            continue
        if occasion.audience == "festive" and category is ProductCategory.EDUCATIONAL_EBOOK:
            continue
        relevant.append(occasion)
    return tuple(relevant)
