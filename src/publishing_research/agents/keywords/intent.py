"""Rule-based search intent. It reads the words only, so it is a suggestion.

The first matching group wins: navigational, informational, transactional,
commercial, then a bare product word (treated as commercial).
"""

import re
from typing import NamedTuple

from publishing_research.domain.enums import SearchIntent


class IntentResult(NamedTuple):
    intent: SearchIntent
    signal: str | None


_RULES: tuple[tuple[SearchIntent, tuple[str, ...]], ...] = (
    (
        SearchIntent.NAVIGATIONAL,
        ("amazon", "etsy", "ebay", "walmart", "kdp", "pinterest", "youtube", "tpt",
         "teachers pay teachers"),
    ),
    (
        SearchIntent.INFORMATIONAL,
        ("how", "what", "why", "when", "guide", "tutorial", "tips", "learn", "meaning", "free"),
    ),
    (
        SearchIntent.TRANSACTIONAL,
        ("buy", "order", "purchase", "shop", "price", "cheap", "deal", "coupon", "download",
         "for sale"),
    ),
    (
        SearchIntent.COMMERCIAL,
        ("best", "top", "review", "reviews", "vs", "versus", "compare", "comparison", "gift",
         "gifts", "set", "bundle"),
    ),
    (
        SearchIntent.COMMERCIAL,
        ("book", "books", "ebook", "ebooks", "workbook", "workbooks", "pages", "printable",
         "printables", "worksheet", "worksheets", "planner", "planners", "pack", "paperback",
         "hardcover"),
    ),
)  # fmt: skip


def classify_intent(text: str, language: str) -> IntentResult:
    """The word lists are English. Other languages are left unclassified."""
    if language.split("-")[0] != "en":
        return IntentResult(SearchIntent.UNCLASSIFIED, None)
    words = f" {' '.join(re.findall(r'[a-z0-9]+', text.casefold()))} "
    for intent, signals in _RULES:
        for signal in signals:
            if f" {signal} " in words:
                return IntentResult(intent, signal)
    return IntentResult(SearchIntent.UNCLASSIFIED, None)
