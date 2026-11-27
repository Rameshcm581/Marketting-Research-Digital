"""Marketplace content is never cleared for an LLM, whatever permission is recorded.

Step 3.0 of Milestone 3. Every address and text here is made up.
"""

import sys
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from publishing_research.db.database import Database
from publishing_research.domain.enums import SourceType
from publishing_research.domain.evidence import (
    Evidence,
    EvidenceCreate,
    Source,
    SourceCreate,
    marketplace_signal,
    url_host,
)
from publishing_research.domain.llm_policy import (
    can_send_to_llm,
    evidence_llm_block_reason,
    llm_block_reason,
)
from publishing_research.domain.marketplace import (
    find_marketplace_link,
    find_marketplace_name,
    is_marketplace_host,
)
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.imports import ImportService
from tests.factories import evidence_data, source_data
from tests.helpers import details, dump, make_project, metrics_csv, write_file
from tests.test_cli_and_config import CREATE, run
from tests.test_database_guards import raw_insert, raw_source

BLOCKED = "marketplace content is blocked"
ALLOWED = {"llm_use_permission": "allowed", "llm_permission_basis": "my written basis"}
REQUIRED = {
    "Amazon": "amazon.com",
    "Etsy": "etsy.com",
    "Payhip": "payhip.com",
    "Gumroad": "gumroad.com",
    "Society6": "society6.com",
    "Zazzle": "zazzle.com",
}


def source_values(**overrides: Any) -> dict[str, Any]:
    clean = {
        "source_type": "web_page",
        "title": "A public report",
        "url": "https://example.com/report",
        "reference": None,
        "publisher": None,
    }
    return source_data(**{**clean, **overrides})


def create(**overrides: Any) -> SourceCreate:
    return SourceCreate.model_validate(source_values(**overrides))


def stored(**overrides: Any) -> Source:
    """A record as an older version could have saved it: allowed and not flagged."""
    values = {**source_values(**ALLOWED, **overrides), "is_marketplace_content": False}
    return Source.model_validate(
        {**values, "id": 1, "project_id": 1, "created_at": "2026-01-15T00:00:00+00:00"}
    )


def assert_never_allowed(**overrides: Any) -> None:
    """Refused as new input, and blocked when an older record already holds it."""
    with pytest.raises(ValidationError, match="marketplace content cannot be marked as allowed"):
        create(**overrides, **ALLOWED)
    assert create(**overrides).is_marketplace_content
    assert create(**overrides, is_marketplace_content=False).is_marketplace_content
    old = stored(**overrides)
    assert llm_block_reason(old) == BLOCKED
    assert not can_send_to_llm(old)


def test_the_control_source_is_allowed() -> None:
    # Guards every refusal below against failing for an unrelated reason.
    assert not create(**ALLOWED).is_marketplace_content
    assert llm_block_reason(stored()) is None


# ---------------------------------------------------- the bypasses found in the review

IDENTIFIED = {
    "Payhip link as the source URL": {"url": "https://payhip.com/b/abc"},
    "Payhip link in the reference": {"reference": "copied from payhip.com/b/abc"},
    "Gumroad link as the source URL": {"url": "https://seller.gumroad.com/l/x"},
    "Amazon link in the title": {"title": "From https://www.amazon.com/dp/B000"},
    "Etsy domain in the publisher": {"publisher": "etsy.com"},
    "Amazon named in words only": {"title": "Amazon bestseller list, copied"},
}


@pytest.mark.parametrize("bypass", list(IDENTIFIED))
def test_each_identified_bypass_is_closed(bypass: str) -> None:
    assert_never_allowed(**IDENTIFIED[bypass])


def test_identified_bypass_in_an_evidence_excerpt() -> None:
    old = stored()
    excerpt = "Listing text from https://www.amazon.com/dp/B000: 'great book'"
    assert llm_block_reason(old) is None  # the source itself is clean
    reason = evidence_llm_block_reason(old, evidence(excerpt=excerpt))
    assert reason == "the evidence text has a marketplace link"


# ---------------------------------------------------- the six marketplaces, every field


@pytest.mark.parametrize("domain", list(REQUIRED.values()))
@pytest.mark.parametrize("field", ["url", "title", "reference", "publisher"])
def test_a_link_in_any_field_is_never_allowed(domain: str, field: str) -> None:
    address = f"https://www.{domain}/item/1"
    assert_never_allowed(**{field: address if field == "url" else f"see {address} here"})


@pytest.mark.parametrize("name", list(REQUIRED))
@pytest.mark.parametrize("field", ["title", "reference", "publisher"])
def test_a_name_in_descriptive_fields_is_never_allowed(name: str, field: str) -> None:
    assert_never_allowed(**{field: f"Copied from {name}"})


@pytest.mark.parametrize("domain", list(REQUIRED.values()))
@pytest.mark.parametrize("prefix", ["", "www.", "shop.", "a.b.c.", "my-store."])
def test_domains_and_subdomains(domain: str, prefix: str) -> None:
    assert is_marketplace_host(prefix + domain)
    assert is_marketplace_host((prefix + domain).upper() + ".")


@pytest.mark.parametrize(
    "host",
    [
        "amazon.in", "amazon.co.jp", "amazon.com.br", "zazzle.co.uk", "zazzle.de",
        "zazzle.com.au", "ebay.de", "amzn.to", "amzn.eu", "amzn.asia", "a.co", "gum.co",
        "etsy.me", "i.etsystatic.com", "m.media-amazon.com",
        "www-etsy-com.translate.goog", "my--shop-payhip-com.translate.goog",
    ],
)  # fmt: skip
def test_country_short_image_and_translator_domains(host: str) -> None:
    assert is_marketplace_host(host)


@pytest.mark.parametrize(
    "host",
    [
        "example.com", "aboutamazon.com", "amazon.com.example.org", "notetsy.com",
        "amazon.science", "notpayhip.com", "payhip.com.example.org", "gum.com",
        "mygum.co", "society6.example.org", "zazzled.example.com",
        "www-example-com.translate.goog",
    ],
)  # fmt: skip
def test_lookalike_hosts_are_not_marketplace_hosts(host: str) -> None:
    assert not is_marketplace_host(host)


URL_VARIATIONS = {
    "capitals": "HTTPS://WWW.PAYHIP.COM/b/x",
    "trailing dot": "https://payhip.com./b/x",
    "port": "https://payhip.com:443/b",
    "query and fragment": "https://shop.gumroad.com?a=1#b",
    "encoded dot": "https://payhip%2Ecom/b",
    "encoded letter": "https://%70ayhip.com/b",
    "ideographic full stop": f"https://payhip{chr(0x3002)}com/b",
    "full-width letters": "https://" + "".join(chr(ord(c) + 0xFEE0) for c in "payhip") + ".com/b",
    "invisible character": f"https://pay{chr(0x200B)}hip.com/b",
    "variation selector": f"https://pay{chr(0xFE0F)}hip.com/b",
    "web archive": "https://web.archive.org/web/2026/https://www.etsy.com/listing/1",
    "encoded redirect": "https://example.com/out?to=https%3A%2F%2Fwww.etsy.com%2Flisting%2F1",
    "twice-encoded redirect": "https://example.com/r?u=https%253A%252F%252Fsociety6.com%252Fx",
    "translator query": "https://translate.google.com/translate?u=https://www.zazzle.com/x",
    "translator host": "https://www-etsy-com.translate.goog/listing/1",
    "link in the path": "https://example.com/cache/amazon.de/dp/B000",
}


@pytest.mark.parametrize("variation", list(URL_VARIATIONS))
def test_url_variations_are_never_allowed(variation: str) -> None:
    assert_never_allowed(url=URL_VARIATIONS[variation])


def test_text_scan_ignores_everything_the_url_library_ignores_in_a_host() -> None:
    """A character that vanishes from a web address must not hide one in plain text."""
    missed = []
    for code in range(0x80, sys.maxunicode + 1):
        char = chr(code)
        if unicodedata.category(char) not in {"Mn", "Me", "Cf"}:
            continue
        try:
            host = url_host(f"https://pay{char}hip.com/x")
        except ValueError:
            continue
        if host == "payhip.com" and find_marketplace_link(f"see pay{char}hip.com") is None:
            missed.append(f"U+{code:04X}")
    assert missed == []


@pytest.mark.parametrize("code", [0x180B, 0x180C, 0x180D, 0x180F])
def test_mongolian_selectors_hide_nothing(code: int) -> None:
    assert_never_allowed(title=f"see pay{chr(code)}hip.com")
    assert find_marketplace_name(f"Et{chr(code)}sy listings") == "Etsy"


def test_the_browser_reading_of_the_host_works_on_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second layer: it must still hold if the text scan missed a disguise."""
    monkeypatch.setattr(
        "publishing_research.domain.evidence.source_marketplace_signal", lambda **_: None
    )
    found = marketplace_signal(
        url="https://WWW.PAYHIP%2Ecom./b", title=None, reference=None, publisher=None
    )
    assert found is not None
    assert "payhip.com" in found


def test_a_doubly_encoded_host_is_not_a_valid_address() -> None:
    """It never reaches the marketplace rules, because it cannot be saved at all."""
    with pytest.raises(ValidationError, match="valid URL"):
        create(url="https://payhip%252Ecom/b", **ALLOWED)


@pytest.mark.parametrize(
    "text",
    [
        "see etsy[.]com/listing/1",
        "see etsy (.) com",
        "see payhip [dot] com",
        "see gumroad{DOT}com",
        f"pay{chr(0x200B)}hip.com",
        f"etsy{chr(0x3002)}com",
        f"see pay{chr(0xFE0F)}hip.com",
        f"see et{chr(0x034F)}sy.com",
        f"see gum{chr(0xE0100)}road.com",
        "https%3A%2F%2Fwww.zazzle.com%2Fx",
        "file_etsy.com_copy",
    ],
)
def test_disguised_links_in_text_are_found(text: str) -> None:
    assert find_marketplace_link(text) is not None
    assert_never_allowed(reference=text)


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("ETSY best sellers", "Etsy"),
        ("Etsy's top listings", "Etsy"),
        (f"Etsy{chr(0x2019)}s top listings", "Etsy"),
        ("etsy_keywords_export", "Etsy"),
        ("etsy-research-notes", "Etsy"),
        ("EtsyShop figures", "Etsy"),
        ("MyEtsyShop figures", "Etsy"),  # found only once the joined words are split
        ("TopGumroadSellers", "Gumroad"),
        ("AmazonSales report", "Amazon"),
        ("etsy2026 export", "Etsy"),
        ("PayHip sales page", "Payhip"),
        ("GumRoad product pages", "Gumroad"),
        ("gumroadcreators", "Gumroad"),
        ("Society6 prints", "Society6"),
        ("Society 6 prints", "Society6"),
        ("society6art", "Society6"),
        ("Zazzle designs", "Zazzle"),
        ("Amazon", "Amazon"),
        ("Amazon.com, Inc.", "Amazon"),
        ("Copied from Amazon", "Amazon"),
        ("Amazon's bestsellers", "Amazon"),
        ("Amazon KDP report", "Amazon"),
        ("AmazonBestSellers", "Amazon"),
        ("amazonbestsellers_2026", "Amazon"),
        ("amzn search results", "Amazon"),
        ("Amazon rainforest books on Amazon", "Amazon"),
        ("".join(chr(ord(c) + 0xFEE0) for c in "Etsy") + " listings", "Etsy"),
        (f"Et{chr(0x00AD)}sy listings", "Etsy"),
        (f"Et{chr(0xFE0F)}sy listings", "Etsy"),
    ],
)
def test_marketplace_names_are_found_however_written(text: str, name: str) -> None:
    assert find_marketplace_name(text) == name


@pytest.mark.parametrize(
    "text",
    [
        "Amazon rainforest coloring book survey",
        "Amazon Rainforest Alliance",
        "Amazon rain forest animals",
        "The Amazon's rainforest wildlife",
        f"The Amazon{chr(0x2019)}s river animals",
        "The Amazon River basin",
        "Amazon jungle activity sheets",
        "Amazon animals workbook",
        "Amazonian frogs",
        "AmazonRainforest field notes",
        "Betsy's classroom notes",
        "Historical Society 6th grade worksheets",
        "A society of six",
        "Parents' survey, spring",
        "See aboutamazon",
    ],
)
def test_ordinary_wording_is_not_blocked(text: str) -> None:
    assert find_marketplace_name(text) is None
    source = create(title=text, reference=text, publisher=text, **ALLOWED)
    assert not source.is_marketplace_content
    assert llm_block_reason(stored(title=text)) is None


def test_an_address_that_only_contains_a_name_is_judged_by_other_fields() -> None:
    url = "https://example.com/blog/how-to-price-etsy-printables"
    assert not create(url=url, **ALLOWED).is_marketplace_content
    # With the name in a descriptive field it is blocked.
    assert_never_allowed(url=url, title="How to price Etsy printables")


# ---------------------------------------------------- permission never overrides


def test_a_user_flag_still_blocks_without_any_link_or_name() -> None:
    with pytest.raises(ValidationError, match="marketplace content cannot be marked as allowed"):
        create(is_marketplace_content=True, **ALLOWED)
    flagged = Source.model_validate(
        {
            **create(is_marketplace_content=True).model_dump(),
            "id": 1,
            "project_id": 1,
            "created_at": "2026-01-15T00:00:00+00:00",
        }
    )
    assert llm_block_reason(flagged) == BLOCKED


def test_the_refusal_says_which_field_and_why() -> None:
    with pytest.raises(ValidationError, match=r"the publisher names a marketplace \(Etsy\)"):
        create(publisher="Etsy", **ALLOWED)
    with pytest.raises(ValidationError, match=r"the title has a marketplace link \(payhip.com\)"):
        create(title="payhip.com page", **ALLOWED)
    with pytest.raises(ValidationError, match=r"the URL has a marketplace link"):
        create(url="https://payhip.com/b", **ALLOWED)


@pytest.mark.parametrize("permission", ["allowed", "unknown", "prohibited"])
def test_marketplace_is_reported_ahead_of_every_permission(permission: str) -> None:
    values = {**stored(title="Etsy listings").model_dump(), "llm_use_permission": permission}
    assert llm_block_reason(Source.model_validate(values)) == BLOCKED


# ---------------------------------------------------- older records and retraction


def test_older_records_are_blocked_without_being_changed(database: Database) -> None:
    project = make_project(database).id
    # As the previous version could have stored them: allowed and not flagged.
    for overrides in IDENTIFIED.values():
        values = raw_source(
            project_id=project,
            **{"title": "t", "url": "https://example.com", **overrides},
            llm_use_permission="allowed",
            llm_permission_basis="basis",
            is_marketplace_content=0,
        )
        raw_insert(database, "sources", values)
    before = dump(database)
    records = EvidenceService(database).list_source_records(project)
    assert len(records) == len(IDENTIFIED)
    assert {r.llm_block_reason for r in records} == {BLOCKED}
    assert all(r.is_active and not r.source.is_marketplace_content for r in records)
    assert dump(database) == before


def test_retraction_behaviour_is_unchanged(database: Database) -> None:
    project = make_project(database).id
    service = EvidenceService(database)
    flagged = service.add_source(project, create(title="Etsy listings"))
    clean = service.add_source(project, create(**ALLOWED))
    item = service.add_evidence(EvidenceCreate.model_validate(evidence_data(flagged.id)))
    for source_id in (flagged.id, clean.id):
        service.retract_source(source_id, RetractionCreate(reason="test"))
    assert {r.llm_block_reason for r in service.list_source_records(project)} == {
        "source is retracted"
    }
    [record] = service.list_evidence_records(project)
    assert record.evidence.id == item.id
    assert not record.is_active


# ---------------------------------------------------- evidence text


def evidence(**overrides: Any) -> Evidence:
    values = evidence_data(1, **{"excerpt": "What a public report said", **overrides})
    return Evidence.model_validate(
        {**values, "country": "US", "id": 1, "created_at": "2026-01-15T00:00:00+00:00"}
    )


def test_clean_evidence_is_not_blocked_by_this_check() -> None:
    assert evidence_llm_block_reason(stored(), evidence()) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"excerpt": "from amazon.com/dp/B000"},
        {"excerpt": "from https%3A%2F%2Fpayhip.com%2Fb"},
        {"excerpt": "see etsy[.]com"},
        {
            "excerpt": "x",
            "classification": "estimate",
            "method_note": "scaled from society6.com pages",
        },
        {"metric_name": "views on gumroad.com", "metric_unit": "views", "metric_value": 1},
        {"metric_name": "views", "metric_unit": "zazzle.com views", "metric_value": 1},
    ],
)
def test_a_link_in_any_evidence_text_blocks_it(overrides: dict[str, Any]) -> None:
    reason = evidence_llm_block_reason(stored(), evidence(**overrides))
    assert reason == "the evidence text has a marketplace link"


def test_an_excerpt_may_mention_a_marketplace_by_name() -> None:
    """A documented limit: a survey answer can say where someone shops."""
    item = evidence(excerpt="Parent 4: I usually buy these on Etsy")
    assert evidence_llm_block_reason(stored(), item) is None


def test_the_evidence_check_never_unblocks_a_source() -> None:
    unknown = Source.model_validate(
        {**stored().model_dump(), "llm_use_permission": "unknown", "llm_permission_basis": None}
    )
    assert "not been recorded" in str(evidence_llm_block_reason(unknown, evidence()))
    assert evidence_llm_block_reason(stored(title="Etsy"), evidence()) == BLOCKED


def test_retracted_or_foreign_evidence_is_blocked() -> None:
    old, item = stored(), evidence()
    assert evidence_llm_block_reason(old, item, evidence_retracted=True) == "evidence is retracted"
    assert evidence_llm_block_reason(old, item, source_retracted=True) == "source is retracted"
    other = Source.model_validate({**old.model_dump(), "id": 2})
    assert "does not belong" in str(evidence_llm_block_reason(other, item))


# ---------------------------------------------------- imports and the command line


@pytest.mark.parametrize(
    ("name", "overrides"),
    [
        ("data.csv", {"title": "Etsy keyword export"}),
        ("data.csv", {"publisher": "Payhip"}),
        ("data.csv", {"reference": "from the Zazzle dashboard"}),
        ("amazon_bestsellers.csv", {}),  # the file name is saved in the reference
        ("etsy-export.csv", {}),
    ],
)
def test_imports_cannot_be_allowed_when_they_name_a_marketplace(
    tmp_path: Path, database: Database, name: str, overrides: dict[str, str]
) -> None:
    project = make_project(database).id
    path = write_file(tmp_path, metrics_csv(), name)

    def attempt(**permission: str) -> None:
        ImportService(database).import_keyword_metrics(
            project,
            path,
            source_type=SourceType.DATA_PROVIDER,
            details=details(**overrides, **permission),
        )

    before = dump(database)
    with pytest.raises(ValidationError, match="marketplace content cannot be marked"):
        attempt(**ALLOWED)
    assert dump(database) == before
    # The data can still be imported and used offline; it just stays blocked from LLMs.
    attempt()
    [source] = EvidenceService(database).list_sources(project)
    assert source.is_marketplace_content
    assert llm_block_reason(source) == BLOCKED


def test_marketplace_keywords_do_not_flag_an_import(tmp_path: Path, database: Database) -> None:
    """The rules read source fields, not the keywords inside a file."""
    project = make_project(database).id
    content = metrics_csv("etsy planner,5,US,2025-01-01,2025-12-31")
    ImportService(database).import_keyword_metrics(
        project,
        write_file(tmp_path, content),
        source_type=SourceType.DATA_PROVIDER,
        details=details(**ALLOWED),
    )
    [source] = EvidenceService(database).list_sources(project)
    assert not source.is_marketplace_content


def test_command_line_refuses_and_explains(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init-db")
    run(capsys, *CREATE)
    common = [
        "source", "add", "1", "--type", "public_report", "--reference", "r",
        "--title", "Gumroad creator report", "--collected-on", "2026-01-15", "--country", "US",
    ]  # fmt: skip
    code, _, err = run(capsys, *common, "--llm-permission", "allowed", "--llm-basis", "b")
    assert code == 1
    assert "the title names a marketplace (Gumroad)" in err
    code, out, _ = run(capsys, *common)
    assert code == 0
    assert "(marked as marketplace content: the title names a marketplace (Gumroad))" in out
    assert "blocked (marketplace content is blocked)" in run(capsys, "source", "list", "1")[1]


def test_command_line_note_for_a_user_flag_alone(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init-db")
    run(capsys, *CREATE)
    _, out, _ = run(
        capsys, "source", "add", "1", "--type", "survey", "--reference", "r", "--title", "t",
        "--collected-on", "2026-01-15", "--country", "US", "--marketplace-content",
    )  # fmt: skip
    assert "(marked as marketplace content)" in out


# ---------------------------------------------------- what cannot be recognised


@pytest.mark.parametrize(
    "overrides",
    [
        {"title": "Top 50 listings, copied by hand"},  # no link, no name
        {"title": "Barnes and Noble list"},  # other marketplaces: links only
        {"title": "Redbubble designs"},
        {"title": "E t s y listings"},  # spaced letters
        {"title": f"{chr(0x415)}tsy listings"},  # a Cyrillic look-alike letter
        {"title": "Amazon forest of listings"},  # abuses the nature exception
        {"url": "https://example.com/gumroad-notes"},  # a name only in the address
    ],
)
def test_known_limits(overrides: dict[str, str]) -> None:
    """These pass, and the documentation says so. Permission remains the main protection."""
    assert not create(**overrides, **ALLOWED).is_marketplace_content
