"""Step 3.1.1: a marketplace address with punctuation and more text after it.

Every address and text here is made up. Redbubble stands in where a check must not
be helped by name recognition, which exists for six other marketplaces.
"""

import itertools
import random

import pytest

from publishing_research.db.database import Database
from publishing_research.domain import marketplace
from publishing_research.domain.llm import LlmTask
from publishing_research.domain.llm_policy import (
    evidence_llm_block_reason,
    llm_block_reason,
    user_text_block_reason,
)
from publishing_research.domain.marketplace import (
    UNCHECKABLE,
    find_marketplace_link,
    is_marketplace_host,
    mentions_marketplace,
)
from tests.helpers import make_project
from tests.llm_support import World, approve
from tests.test_llm_permissions import denied, raw_keyword
from tests.test_marketplace_protection import (
    BLOCKED,
    assert_never_allowed,
    create,
    evidence,
    stored,
)


def codes(*numbers: int) -> list[str]:
    return [chr(number) for number in numbers]


# Dots that are not the ASCII full stop, all read as one.
OTHER_DOTS = codes(0x3002, 0xFF0E, 0xFF61, 0x2024)
PUNCTUATION = [
    ".", ",", ";", ":", "!", "?", ")", "]", "}", ">", '"', "'", "/", "\\", "|", "-", "_", "#",
    "&", "=", "*", "~", "+", "@", "$", "^", "`", "..", "...", ".-", "-.", ".(", ".\"",
    *OTHER_DOTS, *codes(0x2026, 0x2013, 0x2014, 0x00B7, 0x2019, 0x201D, 0xFF0C, 0xFF01),
]  # fmt: skip


@pytest.mark.parametrize("mark", PUNCTUATION)
def test_a_link_followed_at_once_by_punctuation_and_a_word(mark: str) -> None:
    assert find_marketplace_link(f"Copied from redbubble.com{mark}Then more") is not None


@pytest.mark.parametrize("mark", PUNCTUATION)
def test_a_link_with_punctuation_at_the_end_of_a_text(mark: str) -> None:
    assert find_marketplace_link(f"Copied from redbubble.com{mark}") is not None


def test_the_reported_bypass() -> None:
    assert find_marketplace_link("from etsy.com.Then I counted") == "etsy.com"


ENCODED = [
    "%2E", "%2e", "%252E", "%25252E", "%2C", "%21", "%3F", "%3A", "%29", "%22", "%0A",
    "%E3%80%82", "%EF%BC%8E", "%E2%80%A6",
    "&#46;", "&#046;", "&#x2E;", "&#X2e;", "&#46", "&period;", "&amp;#46;", "&amp;period;",
    "&#44;", "&excl;", "&quest;", "&hellip;", "&nbsp;", "&#12290;",
]  # fmt: skip


@pytest.mark.parametrize("code", ENCODED)
def test_encoded_punctuation_after_a_link(code: str) -> None:
    assert find_marketplace_link(f"Copied from redbubble.com{code}Then") is not None


@pytest.mark.parametrize(
    "text",
    [
        "redbubble%2Ecom", "redbubble%2ecom%2eThen", "redbubble&#46;com", "redbubble&#x2e;com",
        "redbubble&period;com", "redbubble&period;com&period;Then", "redbubble&amp;#46;com",
        "&#114;edbubble.com.Then", "redbubble&#x25;2Ecom", "redbubble%26%2346%3Bcom",
        "https://example.com/r?u=redbubble%2Ecom%2EThen",
    ],
)  # fmt: skip
def test_an_encoded_dot_inside_a_link(text: str) -> None:
    assert find_marketplace_link(text) is not None


@pytest.mark.parametrize(
    "text",
    ["&#" + "9" * 5_000 + ";", "a &#" + "1" * 4_400 + " b", "&" + "amp;" * 7 + "#46;"],
)
def test_references_that_cannot_be_read_are_blocked_not_crashed_on(text: str) -> None:
    assert find_marketplace_link(text) == UNCHECKABLE
    assert mentions_marketplace(text)


@pytest.mark.parametrize(
    "text",
    [
        "AT&T report", "R&D notes", "fish &amp; chips", "a &lt; b", "&nosuchentity;",
        "https://example.com/a?x=1&y=2&copy=3", "&#46; alone", "Q&A about e.g.&nbsp;pages",
    ],
)  # fmt: skip
def test_ordinary_text_with_ampersands_is_not_blocked(text: str) -> None:
    assert find_marketplace_link(text) is None


NEXT_WORDS = [
    "Then", "then", "THEN", "The", "It", "it", "IT", "In", "Is", "So", "My", "We", "Us",
    "At", "To", "Be", "No", "Me", "As", "By", "Now", "New", "Buy", "Shop", "Then.We",
    "com", "Com", "Org", "au", "uk",
]  # fmt: skip


@pytest.mark.parametrize("word", NEXT_WORDS)
def test_any_following_word_even_one_that_is_a_country_code(word: str) -> None:
    assert find_marketplace_link(f"I saw redbubble.com.{word} yesterday") is not None


@pytest.mark.parametrize(
    "text",
    [
        "REDBUBBLE.COM.THEN", "Redbubble.Com.Then", "rEdBuBbLe.cOm.tHeN", "ETSY.COM.It",
        "Www.Payhip.Com.Thanks", "A.CO.Then", "GUM.CO.Thanks",
    ],
)  # fmt: skip
def test_capital_letters_change_nothing(text: str) -> None:
    assert find_marketplace_link(text) is not None


@pytest.mark.parametrize("prefix", ["www.", "shop.", "a.b.c.", "my-store.", "uk."])
@pytest.mark.parametrize(
    "domain", ["redbubble.com", "etsy.com", "payhip.com", "gumroad.com", "zazzle.co.uk"]
)
def test_subdomains_followed_by_text(prefix: str, domain: str) -> None:
    found = find_marketplace_link(f"at {prefix}{domain}.Then")
    assert found == f"{prefix}{domain}"


@pytest.mark.parametrize(
    "address", ["amazon.com.au", "ebay.com.au", "amazon.co.uk", "zazzle.co.uk"]
)
def test_the_whole_address_is_reported_not_its_first_two_parts(address: str) -> None:
    assert find_marketplace_link(f"see {address}.Then") == address


EVERY_DOMAIN = [
    *marketplace._MARKETPLACE_DOMAINS,
    "amazon.com", "amazon.de", "amazon.co.uk", "amazon.com.au", "amazon.in", "ebay.com",
    "ebay.co.jp", "zazzle.com", "zazzle.de", "www-etsy-com.translate.goog",
]  # fmt: skip


@pytest.mark.parametrize("domain", EVERY_DOMAIN)
@pytest.mark.parametrize("ending", [".Then", ".Then more words", "%2EThen", ".It", "-.Then"])
def test_every_listed_marketplace(domain: str, ending: str) -> None:
    assert find_marketplace_link(f"copied from {domain}{ending}") is not None


@pytest.mark.parametrize(
    "text", ["see:-redbubble.com", "--redbubble.com", "list -etsy.com", "x.-redbubble.com"]
)
def test_a_hyphen_before_a_link_is_punctuation(text: str) -> None:
    assert find_marketplace_link(text) is not None


@pytest.mark.parametrize(
    "text",
    [
        # look-alike addresses of other sites
        "amazon.com.example.org", "payhip.com.example.org", "see www.etsy.com.example.net now",
        "redbubble.com.phishing.test", "https://amazon.com.example.org/deals",
        # short links against unrelated country addresses
        "a.co.uk", "www.a.co.uk", "shop.a.co.nz", "gum.co.uk", "gum.co.za", "A.CO.UK",
        "a.co.uk.Then", "see gum.co.za.Thanks",
        "https://www.a.co.in/page",
        # other names that merely resemble
        "aboutamazon.com.Then", "notetsy.com.Then", "amazon.science.Then", "gum.com.Then",
        "mygum.co.Then", "see-etsy.com", "etsycom.Then", "etsy.comet", "payhipx.com",
        "redbubble.community",
        # ordinary references
        "File results.v2.csv, e.g. from https://example.com.Then", "version 3.5.Then",
        "e.g.Then i.e.Now", "see example.com.Then more", "U.S.A.Then", "data.final.Report",
        "end of a sentence.Another one starts.It happens",
    ],
)  # fmt: skip
def test_unrelated_addresses_and_ordinary_references_stay_unmatched(text: str) -> None:
    assert find_marketplace_link(text) is None


def test_a_file_named_after_a_marketplace_address_is_now_matched() -> None:
    """A deliberate consequence: such a name suggests an export from that site."""
    assert find_marketplace_link("Imported file 'redbubble.com.csv'") == "redbubble.com"


@pytest.mark.parametrize("text", ["see gum.co.In the end", "at a.co.Id numbers", "gum.co.Uk says"])
def test_a_capitalised_country_code_reads_as_the_start_of_a_sentence(text: str) -> None:
    assert find_marketplace_link(text) is not None


@pytest.mark.parametrize(
    "text",
    ["etsy.com&#97;", "etsy.com&#x41;bc", "redbubble.com&#115;", "payhip.com&#46;co&#117;"],
)
def test_decoding_references_never_hides_a_link_seen_without_it(text: str) -> None:
    """Decoded, "etsy.com&#97;" reads "etsy.coma". Both readings are searched."""
    assert find_marketplace_link(text) is not None


def test_nothing_the_earlier_rule_found_is_lost() -> None:
    """The earlier rule: a dotted name counted only if all of it was a marketplace host."""
    parts = [
        "etsy", "redbubble", "amazon", "gum", "a", "co", "uk", "com", "org", "example",
        "Then", "www", ".", ".", ".", ".", "..", "-", " ", "/", "%2E", "&#46;", "&", "x",
        "etsy.com", "redbubble.com", "payhip.com", "amazon.co.uk", "gum.co",
    ]  # fmt: skip
    generator = random.Random(20261127)  # noqa: S311 - repeatable test input
    samples = itertools.chain(
        ("".join(generator.choices(parts, k=generator.randint(1, 14))) for _ in range(40_000)),
        (f"{d}{e}" for d in EVERY_DOMAIN for e in ("", ".", "/x", " Then")),
    )
    earlier_found = 0
    for text in samples:
        normalised = marketplace._normalise(
            marketplace._decode_repeatedly(text, marketplace._percent_once) or ""
        )
        assert normalised is not None
        refanged = marketplace._refang(normalised)
        if any(map(is_marketplace_host, marketplace._domains_in(refanged))):
            earlier_found += 1
            assert find_marketplace_link(text) is not None, repr(text)
    assert earlier_found > 1_000


# ---------------------------------------------------------------- where it is applied


BYPASSES = ["redbubble.com.Then", "etsy.com%2EThen", "payhip&#46;com", "gumroad.com.It"]


@pytest.mark.parametrize("text", BYPASSES)
@pytest.mark.parametrize("field", ["url", "title", "reference", "publisher"])
def test_in_every_source_field(field: str, text: str) -> None:
    value = f"https://example.com/see/{text}" if field == "url" else f"from {text}"
    assert_never_allowed(**{field: value})


def test_a_url_whose_host_only_looks_different_is_matched() -> None:
    assert_never_allowed(url="https://redbubble.com.then/item")
    assert not create(url="https://redbubble.com.example.org/item").is_marketplace_content


@pytest.mark.parametrize("text", BYPASSES)
def test_in_evidence_text_and_the_users_own_words(text: str) -> None:
    clean = stored()
    assert llm_block_reason(clean) is None
    reason = evidence_llm_block_reason(clean, evidence(excerpt=f"From {text} today"))
    assert reason == "the evidence text has a marketplace link"
    assert user_text_block_reason(f"What about {text}") is not None
    assert llm_block_reason(stored(title=f"From {text}")) == BLOCKED


@pytest.mark.parametrize("text", BYPASSES)
def test_nothing_with_such_a_link_reaches_a_provider(database: Database, text: str) -> None:
    world = World(database, make_project(database).id)
    item = world.evidence(world.source().id, excerpt=f"From {text} today")
    world.forced_grant(item.id)  # as if granted before this rule existed
    assert denied(world, world.spec(item.id)) == {
        f"E{item.id}": "the evidence text has a marketplace link"
    }
    keyword = raw_keyword(world, "user_entered", f"phrase {text}")
    spec = world.spec(task=LlmTask.KEYWORD_EXPANSION, keyword_ids=(keyword,))
    assert denied(world, spec) == {f"K{keyword}": "the keyword has a marketplace link"}
    clean = world.permitted()
    question = world.spec(clean.id, question=f"Compare {text} please")
    assert denied(world, question) == {"question": "the text has a marketplace link"}


@pytest.mark.parametrize("domain", ["amazon.com.example.org", "gum.co.uk"])
def test_an_unrelated_address_can_still_be_allowed_and_sent(
    database: Database, domain: str
) -> None:
    world = World(database, make_project(database).id)
    item = world.evidence(world.source().id, excerpt=f"Reported on {domain}")
    world.grant(item.id)
    gateway = world.gateway()
    spec = world.spec(item.id)
    gateway.execute(spec, approve(gateway.preview(spec)))
    assert len(world.fakes.sent) == 1
