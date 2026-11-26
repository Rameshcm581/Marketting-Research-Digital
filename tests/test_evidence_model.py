from datetime import date, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from publishing_research.domain.enums import LlmUsePermission
from publishing_research.domain.evidence import EvidenceCreate, SourceBase, SourceCreate
from publishing_research.domain.llm_policy import can_send_to_llm, llm_block_reason
from publishing_research.domain.marketplace import is_marketplace_host
from tests.factories import evidence_data, source_data

ALLOWED = {"llm_use_permission": "allowed", "llm_permission_basis": "My own survey"}


def make_source(**overrides: Any) -> SourceCreate:
    return SourceCreate.model_validate(source_data(**overrides))


def test_reference_is_enough_for_a_non_web_source() -> None:
    source = make_source(source_type="user_observation", url="  ", reference="Seen at a fair")
    assert source.url is None


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"source_type": "survey", "url": None}, "url or a written reference"),
        ({"source_type": "survey", "url": "", "reference": " "}, "url or a written reference"),
        ({"url": None, "reference": "a note"}, "web_page source needs a url"),
        ({"title": " "}, "title"),
        ({"country": "XX"}, "country"),
        ({"url": "ftp://example.com/file"}, "url"),
        ({"url": "https:example.com"}, "url"),
        ({"url": "https://exa mple.com"}, "url"),
        ({"url": "https://user:secret@example.com"}, "username or password"),
        ({"url": "https://example.com/" + "a" * 2000}, "2000"),
        ({"llm_use_permission": "allowed"}, "llm_permission_basis"),
        ({"is_synthetic": True}, "sample_data"),
        ({"collection_method": "sample_data"}, "sample_data"),
    ],
)
def test_untraceable_or_inconsistent_sources_are_rejected(
    overrides: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        make_source(**overrides)


@pytest.mark.parametrize("field", ["collected_on", "country"])
def test_collection_date_and_country_are_required(field: str) -> None:
    data = source_data()
    del data[field]
    with pytest.raises(ValidationError, match=field):
        SourceCreate.model_validate(data)


def test_future_collection_date_is_rejected_for_new_sources_only() -> None:
    tomorrow = date.today() + timedelta(days=1)  # noqa: DTZ011
    with pytest.raises(ValidationError, match="future"):
        make_source(collected_on=tomorrow)
    assert SourceBase.model_validate(source_data(collected_on=tomorrow))


@pytest.mark.parametrize(
    "host",
    [
        "amazon.com",
        "www.amazon.co.uk",
        "AMAZON.de.",
        "amazon.com.au",
        "amzn.to",
        "a.co",
        "www.etsy.com",
        "ebay.co.uk",
        "teacherspayteachers.com",
    ],
)
def test_marketplace_hosts_are_recognised(host: str) -> None:
    assert is_marketplace_host(host)


@pytest.mark.parametrize(
    "host",
    ["example.com", "aboutamazon.com", "amazon.com.example.org", "notetsy.com", "amazon.science"],
)
def test_lookalike_hosts_are_not_marketplaces(host: str) -> None:
    assert not is_marketplace_host(host)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.amazon.com/dp/TEST",
        "HTTPS://WWW.ETSY.COM/listing/1",
        "https://www.etsy%2Ecom/listing/1",
        "https://amazon.com:443/x",
    ],
)
def test_marketplace_urls_are_flagged_even_if_the_caller_says_otherwise(url: str) -> None:
    assert make_source(url=url).is_marketplace_content
    assert make_source(url=url, is_marketplace_content=False).is_marketplace_content


@pytest.mark.parametrize(
    "reference",
    [
        "Seen at https://www.etsy.com/listing/1",
        "Notes from AMAZON.CO.UK, page 2.",
        "(amzn.to/abc)",
    ],
)
def test_marketplace_links_in_the_reference_are_flagged_and_blocked(reference: str) -> None:
    data = {"source_type": "user_observation", "url": None, "reference": reference}
    assert make_source(**data).is_marketplace_content
    with pytest.raises(ValidationError, match="marketplace"):
        make_source(**data, **ALLOWED)
    stored = SourceBase.model_validate(source_data(**data, **ALLOWED))
    assert llm_block_reason(stored) == "marketplace content is blocked"


def test_ordinary_references_are_not_flagged() -> None:
    reference = "File results.v2.csv, e.g. from https://example.com; see aboutamazon.com"
    assert not make_source(reference=reference).is_marketplace_content


@pytest.mark.parametrize(
    "overrides",
    [{"url": "https://www.etsy.com/listing/1"}, {"is_marketplace_content": True}],
)
def test_marketplace_content_cannot_be_allowed(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="marketplace"):
        make_source(**overrides, **ALLOWED)


def test_llm_use_is_blocked_by_default() -> None:
    source = make_source()
    assert source.llm_use_permission is LlmUsePermission.UNKNOWN
    assert llm_block_reason(source) == "permission for LLM use has not been recorded"
    assert not can_send_to_llm(source)


def test_prohibited_is_blocked_and_documented_permission_is_allowed() -> None:
    assert "prohibited" in str(llm_block_reason(make_source(llm_use_permission="prohibited")))
    assert can_send_to_llm(make_source(**ALLOWED))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"is_marketplace_content": True}, "marketplace"),
        # A record stored before its domain was listed as a marketplace.
        ({"url": "https://www.etsy.com/x"}, "marketplace"),
        ({"llm_permission_basis": None}, "no basis"),
    ],
)
def test_policy_rechecks_records_that_skipped_validation(
    changes: dict[str, Any], message: str
) -> None:
    record = make_source(**ALLOWED).model_copy(update=changes)
    assert message in str(llm_block_reason(record))


def test_evidence_requires_a_source_and_support() -> None:
    for field in ("source_id", "excerpt", "classification"):
        data = evidence_data()
        del data[field]
        with pytest.raises(ValidationError, match=field):
            EvidenceCreate.model_validate(data)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"excerpt": " \n "}, "excerpt"),
        ({"excerpt": "x" * 4001}, "excerpt"),
        ({"excerpt": "bad\x00text"}, "control characters"),
        ({"classification": "assumption"}, "classification"),
        ({"classification": "estimate"}, "method_note"),
        ({"classification": "estimate", "method_note": "  "}, "method_note"),
        ({"metric_name": "price"}, "together"),
        ({"metric_value": 1, "metric_unit": "USD"}, "together"),
        ({"metric_name": "p", "metric_value": float("nan"), "metric_unit": "u"}, "metric_value"),
        ({"metric_name": "p", "metric_value": float("inf"), "metric_unit": "u"}, "metric_value"),
        ({"metric_name": "p", "metric_value": True, "metric_unit": "u"}, "not true or false"),
        ({"period_start": "2026-02-01", "period_end": "2026-01-01"}, "period_end"),
        ({"source_id": 0}, "source_id"),
    ],
)
def test_invalid_evidence_is_rejected(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        EvidenceCreate.model_validate({**evidence_data(), **overrides})


def test_zero_is_a_valid_measurement() -> None:
    record = EvidenceCreate.model_validate(
        evidence_data(metric_name="count", metric_value=0, metric_unit="items")
    )
    assert record.metric_value == 0
