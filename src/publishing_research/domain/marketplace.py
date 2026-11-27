"""Recognise marketplace content. Every marketplace rule lives in this module.

Two kinds of signal:

- a **link** to a marketplace, wherever it appears, including inside another link
  (an archive, redirect or translation page);
- a marketplace **name** in a source's descriptive fields.

This is a safety net, not a complete test. Text copied from a marketplace with no
link and no name cannot be recognised, and the lists are not exhaustive. The main
protection is that nothing is sent to an LLM unless permission was recorded.
When in doubt these rules block, which only ever stops content being sent.

**Matching time must stay proportional to the length of the text.** A pattern that
can restart inside a long run of characters it has already read, such as
``(?:label\\.)+suffix`` or one beginning ``\\s*``, takes quadratic time. Text that
cannot be checked, because it is too long or encoded too deeply, is blocked.
"""

import html
import re
import unicodedata
from collections.abc import Callable, Iterator
from functools import lru_cache

_MARKETPLACE_DOMAINS = (
    # Amazon short links and content servers; country sites are matched below.
    "a.co",
    "amzn.asia",
    "amzn.com",
    "amzn.eu",
    "amzn.to",
    "images-amazon.com",
    "media-amazon.com",
    "ssl-images-amazon.com",
    "barnesandnoble.com",
    "creativefabrica.com",
    "creativemarket.com",
    "etsy.com",
    "etsy.me",
    "etsystatic.com",
    "gum.co",
    "gumroad.com",
    "payhip.com",
    "redbubble.com",
    "society6.com",
    "teacherspayteachers.com",
    "walmart.com",
)
# Marketplaces that operate under many country domains, e.g. amazon.de or zazzle.co.uk.
_COUNTRY_DOMAINS = re.compile(r"(^|\.)(amazon|ebay|zazzle)\.(com|[a-z]{2}|(com|co)\.[a-z]{2})$")
_DOMAIN_SET = frozenset(_MARKETPLACE_DOMAINS)
_SUBDOMAIN_ENDINGS = tuple(f".{domain}" for domain in _MARKETPLACE_DOMAINS)

# "etsy.com.Then" is a marketplace address with text run on after it. A longer dotted
# name is taken to be a different site only in the two cases below. Everything else
# counts as the marketplace.
#
# 1. At least two more labels follow, ending as a separate address would, as in the
#    look-alike "amazon.com.example.org". Country endings are not listed: many are
#    also words that start sentences ("It", "In", "Is").
_SEPARATE_SITE_ENDINGS = frozenset(
    {"com", "org", "net", "edu", "gov", "info", "biz", "example", "test", "invalid"}
)
# 2. "a.co" and "gum.co" are short links, but "a.co.uk" is an unrelated British
#    address, whatever follows it. A country code written with a capital, as a
#    sentence would be, still counts as the short link.
_COUNTRIES_UNDER_CO = frozenset(
    {"cr", "id", "il", "in", "jp", "ke", "kr", "nz", "th", "tz", "ug", "uk", "ve", "za", "zm", "zw"}
)
# Google's page translator turns "www.etsy.com" into "www-etsy-com.translate.goog".
_TRANSLATE_PROXY = ".translate.goog"
# A web address in text is found by splitting runs of these characters at the dots.
_ADDRESS_RUN = re.compile(r"[a-z0-9.-]+", re.IGNORECASE)
_DOMAIN_ENDING = re.compile(r"[a-z]{2,}", re.IGNORECASE)

# Far above every field limit (the longest field is 4,000 characters), so that no
# caller can make matching expensive. Longer text is not read: it is blocked.
MAX_CHECKED_LENGTH = 10_000
# Normalising can lengthen text: one character can become eighteen. Real text barely
# grows, so a text that grows past this is blocked too.
MAX_NORMALISED_LENGTH = 20_000
_MAX_DECODING_ROUNDS = 5
UNCHECKABLE = "text that cannot be checked"
# One request checks the same source fields once for every record that uses them.
# The two matchers depend on nothing but the text and the fixed rules here, so their
# answers are remembered, for a limited number of texts, while the program runs.
_REMEMBERED_TEXTS = 2_048

# Names with no ordinary meaning. A word that begins with one counts, so "Etsy's",
# "etsy_export" and "EtsyShop" are found, while "Betsy" is not.
_DISTINCTIVE_NAMES = {
    "etsy": "Etsy",
    "gumroad": "Gumroad",
    "payhip": "Payhip",
    "society6": "Society6",
    "zazzle": "Zazzle",
}
_DISTINCTIVE_PREFIXES = tuple(_DISTINCTIVE_NAMES)
# "Amazon" is also a river and a forest. It counts unless one of these follows it.
_AMAZON_NATURE_WORDS = frozenset(
    {
        "animal",
        "animals",
        "basin",
        "delta",
        "forest",
        "forests",
        "jungle",
        "rainforest",
        "rainforests",
        "region",
        "river",
        "wildlife",
    }
)
_AMAZON_JOINED = re.compile(
    r"amazon(\d+$|best|kdp|kindle|listing|market|product|review|seller|shop|store)"
)

# "[.]" or "(dot)". Space around it is removed separately: see _refang.
_DEFANGED_DOT = re.compile(r"[\[({]\s*(?:\.|dot)\s*[\])}]", re.IGNORECASE)
_PERCENT_BYTES = re.compile(r"(?:%[0-9a-fA-F]{2})+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z])(?=[A-Z])")
_POSSESSIVE = re.compile(r"(?:'|\u2019)s\b", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+")


def _percent_once(text: str) -> str:
    return _PERCENT_BYTES.sub(
        lambda match: bytes.fromhex(match[0].replace("%", "")).decode("utf-8", "replace"),
        text,
    )


def _entities_once(text: str) -> str:
    """Percent-encoding, and also HTML references such as "&#46;" or "&period;"."""
    return html.unescape(_percent_once(text))


def _decode_repeatedly(text: str, decode_once: Callable[[str], str]) -> str | None:
    """Undo encoding, including encoding applied more than once.

    None if it is nested more deeply than is ever needed, or cannot be read.
    """
    try:
        for _ in range(_MAX_DECODING_ROUNDS):
            decoded = decode_once(text)
            if decoded == text:
                return text
            text = decoded
        return text if decode_once(text) == text else None
    except (ValueError, OverflowError):  # a numeric reference thousands of digits long
        return None


def _readings(text: str) -> tuple[str, ...] | None:
    """The ways a text may be read: percent-decoded, and also with HTML references
    decoded. Both are searched, so that decoding one can never hide the other's link.
    """
    plain = _decode_repeatedly(text, _percent_once)
    if plain is None:
        return None
    if "&" not in plain:
        return (plain,)
    marked_up = _decode_repeatedly(text, _entities_once)
    if marked_up is None:
        return None
    return (plain,) if marked_up == plain else (plain, marked_up)


def _is_invisible(char: str) -> bool:
    """Format characters, variation selectors and the combining grapheme joiner."""
    code = ord(char)
    return (
        unicodedata.category(char) == "Cf"
        or code == 0x034F
        or 0x180B <= code <= 0x180F  # Mongolian variation selectors and vowel separator
        or 0xFE00 <= code <= 0xFE0F
        or 0xE0100 <= code <= 0xE01EF
    )


def _normalise(text: str) -> str | None:
    """Remove disguises: look-alike widths, invisible characters and unusual dots.

    None if normalising makes the text too long to check.
    """
    if text.isascii():  # plain ASCII has none of them, and most text is plain ASCII
        return text  # and is never longer than it was
    text = unicodedata.normalize("NFKC", text)
    if len(text) > MAX_NORMALISED_LENGTH:  # before any work done character by character
        return None
    text = "".join(char for char in text if not _is_invisible(char))
    return text.replace(chr(0x3002), ".")


def is_marketplace_host(host: str) -> bool:
    host = host.strip().lower().rstrip(".")
    if host.endswith(_TRANSLATE_PROXY):
        # A single hyphen stands for a dot, a double hyphen for a hyphen.
        label = host.removesuffix(_TRANSLATE_PROXY)
        host = "-".join(part.replace("-", ".") for part in label.split("--"))
    if _COUNTRY_DOMAINS.search(host):
        return True
    return host in _DOMAIN_SET or host.endswith(_SUBDOMAIN_ENDINGS)


def _is_separate_site(labels: list[str], end: int) -> bool:
    """Whether the first `end` labels are only the start of an unrelated address."""
    if len(labels) - end >= 2 and labels[-1].lower() in _SEPARATE_SITE_ENDINGS:
        return True
    country = labels[end]
    return (
        labels[end - 1].lower() == "co"
        and country.lower() in _COUNTRIES_UNDER_CO
        and not country.istitle()
    )


def _marketplace_in(domain: str) -> str | None:
    """The marketplace address that a dotted name is, or begins with, or None."""
    # No part of a web address starts or ends with a hyphen; one there is punctuation.
    labels = [label.strip("-") for label in domain.split(".")]
    whole = ".".join(labels)
    if is_marketplace_host(whole):
        return whole
    for end in range(len(labels) - 1, 1, -1):  # the longest address first
        # Every rule reads at most the last three labels, so this stays one pass.
        start_of_it = ".".join(labels[max(0, end - 3) : end])
        if is_marketplace_host(start_of_it) and not _is_separate_site(labels, end):
            return ".".join(labels[:end])
    return None


def _refang(text: str) -> str:
    """Turn "etsy [.] com" into "etsy.com", with any space around the brackets."""
    pieces = _DEFANGED_DOT.split(text)
    last = len(pieces) - 1
    for index, piece in enumerate(pieces):
        if index:
            piece = piece.lstrip()
        if index < last:
            piece = piece.rstrip()
        pieces[index] = piece
    return ".".join(pieces)


def _domains_in(text: str) -> Iterator[str]:
    """Each domain name in a text, in one pass.

    A domain is two or more non-empty labels joined by single dots, where the last
    one starts with at least two letters. It ends with those letters. Within one
    unbroken chain of labels the longest such name is the only one.
    """
    for run in _ADDRESS_RUN.findall(text):
        chain: list[str] = []
        for label in (*run.split("."), ""):  # an empty label ends a chain
            if label:
                chain.append(label)
                continue
            for last in range(len(chain) - 1, 0, -1):
                ending = _DOMAIN_ENDING.match(chain[last])
                if ending:
                    yield ".".join((*chain[:last], ending[0]))
                    break
            chain = []


def find_marketplace_link(text: str | None) -> str | None:
    """The first marketplace address in a URL or free text, or None.

    UNCHECKABLE, which counts as found, if the text cannot be checked.
    """
    if not text:
        return None
    if len(text) > MAX_CHECKED_LENGTH:  # before the cache, which must not hold it
        return UNCHECKABLE
    return _link_in(text)


@lru_cache(maxsize=_REMEMBERED_TEXTS)
def _link_in(text: str) -> str | None:
    readings = _readings(text)
    if readings is None:
        return UNCHECKABLE
    for reading in readings:
        normalised = _normalise(reading)
        if normalised is None:
            return UNCHECKABLE
        for domain in _domains_in(_refang(normalised)):
            found = _marketplace_in(domain)
            if found is not None:
                return found.lower()
    return None


def mentions_marketplace(text: str) -> bool:
    """True if free text contains a marketplace link or domain name."""
    return find_marketplace_link(text) is not None


def _name_among(words: list[str]) -> str | None:
    for position, word in enumerate(words):
        following = words[position + 1 : position + 3]
        if word.startswith(_DISTINCTIVE_PREFIXES):  # one test for all, as most words fail
            return next(n for p, n in _DISTINCTIVE_NAMES.items() if word.startswith(p))
        if word == "society" and following[:1] == ["6"]:
            return "Society6"
        if _AMAZON_JOINED.match(word):
            return "Amazon"
        if word in ("amazon", "amzn"):
            natural = following[:1] and following[0] in _AMAZON_NATURE_WORDS
            if not natural and following not in (["rain", "forest"], ["rain", "forests"]):
                return "Amazon"
    return None


def find_marketplace_name(text: str | None) -> str | None:
    """The marketplace a descriptive text names, or None.

    Only the marketplaces listed above are recognised by name. Others are
    recognised by their links.
    """
    if not text:
        return None
    if len(text) > MAX_CHECKED_LENGTH:
        return UNCHECKABLE
    return _name_in(text)


@lru_cache(maxsize=_REMEMBERED_TEXTS)
def _name_in(text: str) -> str | None:
    normalised = _normalise(text)
    if normalised is None:
        return UNCHECKABLE
    readable = _POSSESSIVE.sub("", normalised)
    # Checked as written and with joined capitals split: "PayHip", "AmazonListings".
    for variant in (readable, _CAMEL_BOUNDARY.sub(" ", readable)):
        name = _name_among(_WORD.findall(variant.casefold()))
        if name is not None:
            return name
    return None


def source_marketplace_signal(
    *, url: str | None, title: str | None, reference: str | None, publisher: str | None
) -> str | None:
    """Why a source's own fields show marketplace content, or None.

    The URL is checked for links only: a web address that merely contains a
    marketplace's name, such as an article about it, is judged by its other fields.
    """
    fields = {"URL": url, "title": title, "reference": reference, "publisher": publisher}
    for field, text in fields.items():
        link = find_marketplace_link(text)
        if link == UNCHECKABLE:
            return f"the {field} cannot be checked: it is too long or encoded too deeply"
        if link is not None:
            return f"the {field} has a marketplace link ({link})"
    for field, text in fields.items():
        if field != "URL":
            name = find_marketplace_name(text)
            if name == UNCHECKABLE:
                return f"the {field} cannot be checked: it is too long or encoded too deeply"
            if name is not None:
                return f"the {field} names a marketplace ({name})"
    return None
