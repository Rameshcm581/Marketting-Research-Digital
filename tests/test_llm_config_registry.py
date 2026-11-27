"""Settings, the provider registry and money."""

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from publishing_research.db.database import Database
from publishing_research.domain.llm import LlmTask, ProviderKind
from publishing_research.domain.money import (
    PriceEntry,
    format_usd,
    input_token_bound,
    parse_usd,
    select_price,
    token_cost,
    worst_case,
)
from publishing_research.errors import LlmConfigurationError, PricingError
from publishing_research.llm.budget import InMemoryBudget
from publishing_research.llm.config import LlmConfig, load_llm_config, parse_llm_config
from publishing_research.llm.gateway import LLMGateway
from publishing_research.llm.providers.fake import FakeProvider
from publishing_research.llm.registry import ProviderRegistry, fake_provider_spec
from tests.llm_support import CONFIG, TODAY, everything_about, external_spec

# ---------------------------------------------------------------- settings


@pytest.mark.parametrize("text", ["", "[llm]\n"])
def test_everything_is_off_by_default(text: str) -> None:
    config = parse_llm_config(text)
    assert config == LlmConfig()
    assert not config.enabled
    assert config.providers == {}
    assert config.tasks == {}
    assert not config.fallback.enabled
    assert config.budget.require_approval
    assert config.budget.monthly_micro_usd == 20_000_000


def test_a_complete_configuration_is_read(tmp_path: Path) -> None:
    path = tmp_path / "llm.toml"
    path.write_text(
        CONFIG
        + '[llm.budget]\nmonthly_usd = "5.50"\nrequire_approval = true\n'
        + "[llm.fallback]\nenabled = false\n"
    )
    config = load_llm_config(path)
    assert config.enabled
    assert config.providers["fake"].enabled
    assert config.tasks[LlmTask.RESEARCH_SUMMARY].model == "fake-model-1"
    assert config.budget.monthly_micro_usd == 5_500_000


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[llm.fallback]\nenabled = true\n", "fallback is not supported"),
        ("[llm.budget]\nrequire_approval = false\n", "approval cannot be switched off"),
        ("[llm]\nretries = 2\n", "llm.retries"),
        ("[llm.providers.fake]\nbase_url = 'http://x'\n", "base_url"),
        ("[llm.providers.fake]\nkey_variable = 'X_API_KEY'\n", "key_variable"),
        ("[llm]\nenabled = 'yes'\n", "llm.enabled"),
        ("[llm]\nenabled = 1\n", "llm.enabled"),
        ("[llm.budget]\nmonthly_usd = 20.0\n", "llm.budget.monthly_usd"),
        ("[llm.budget]\nmonthly_usd = '-1'\n", "amount in US dollars"),
        ("[llm.budget]\nmonthly_usd = '20,00'\n", "amount in US dollars"),
        ("[llm.budget]\nmonthly_usd = '1e3'\n", "amount in US dollars"),
        ("[llm.tasks.opportunity_scoring]\nprovider='fake'\nmodel='m'\n", "llm.tasks"),
        ("[llm.tasks.research_summary]\nprovider='fake'\n", "model"),
        ("[llm.limits]\ntimeout_seconds = 0\n", "timeout_seconds"),
        ("[llm.limits]\ntimeout_seconds = 601\n", "timeout_seconds"),
        ("[llm.limits]\nmax_output_tokens = 0\n", "max_output_tokens"),
        ("[other]\nx = 1\n", "only an \\[llm\\] table"),
        ("[llm\n", "not valid TOML \\(at line 1"),
    ],
)  # fmt: skip
def test_unsafe_or_invalid_settings_are_refused(text: str, message: str) -> None:
    with pytest.raises(LlmConfigurationError, match=message):
        parse_llm_config(text)


@pytest.mark.parametrize(
    "template",
    [
        "[llm]\napi_key = '{secret}'\n",
        "[llm.providers.fake]\napi_key = '{secret}'\n",
        "[llm.budget]\nmonthly_usd = '{secret}'\n",
        "[llm.tasks.research_summary]\nprovider = '{secret} x'\nmodel = 'm'\n",
        "[llm]\nenabled = '{secret}'\n",
        "[llm]\nkey = {secret}\n",  # not valid TOML
        "token = '{secret}'\n",
    ],
)
def test_a_key_pasted_into_settings_is_never_repeated(template: str) -> None:
    secret = "-".join(["sk", "PASTED", "SENTINEL", "77ac19"])
    with pytest.raises(LlmConfigurationError) as caught:
        parse_llm_config(template.format(secret=secret))
    assert "PASTED" not in everything_about(caught.value)


def test_a_key_field_explains_where_keys_belong() -> None:
    with pytest.raises(LlmConfigurationError, match="environment variables only"):
        parse_llm_config("[llm]\napi_key = 'abc'\n")


@pytest.mark.parametrize("kind", ["missing", "directory", "binary"])
def test_an_unreadable_settings_file(tmp_path: Path, kind: str) -> None:
    path = tmp_path / "llm.toml"
    if kind == "directory":
        path.mkdir()
    elif kind == "binary":
        path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(LlmConfigurationError, match="Cannot read"):
        load_llm_config(path)


@pytest.mark.parametrize(
    ("addition", "message"),
    [
        ("[llm.providers.openai]\nenabled = true\n", "unregistered provider"),
        ("[llm.tasks.demand_interpretation]\nprovider='claude'\nmodel='m'\n", "not registered"),
        ("[llm.tasks.demand_interpretation]\nprovider='fake'\nmodel='gpt'\n",
         "not registered for fake"),
    ],
)  # fmt: skip
def test_the_gateway_refuses_settings_that_do_not_match_the_registry(
    database: Database, addition: str, message: str
) -> None:
    with pytest.raises(LlmConfigurationError, match=message):
        LLMGateway(
            database,
            config=parse_llm_config(CONFIG + addition),
            registry=ProviderRegistry([fake_provider_spec(TODAY)]),
            budget=InMemoryBudget(0),
        )


def test_a_task_route_must_be_capable(database: Database) -> None:
    spec = fake_provider_spec(TODAY)
    model = replace(spec.models[0], tasks=frozenset({LlmTask.RESEARCH_SUMMARY}))
    with pytest.raises(LlmConfigurationError, match="not registered for the task"):
        LLMGateway(
            database,
            config=parse_llm_config(CONFIG),
            registry=ProviderRegistry([replace(spec, models=(model,))]),
            budget=InMemoryBudget(0),
        )


# ---------------------------------------------------------------- registry


def changed(**changes: Any) -> Any:
    return replace(fake_provider_spec(TODAY), **changes)


def changed_model(**changes: Any) -> Any:
    spec = fake_provider_spec(TODAY)
    return replace(spec, models=(replace(spec.models[0], **changes),))


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        (changed(provider_id="Fake!"), "lower-case name"),
        (changed(kind="offline"), "unknown kind"),
        (changed(models=()), "no models"),
        (changed(models=fake_provider_spec(TODAY).models * 2), "twice"),
        (changed_model(model_id="Bad Model"), "invalid model ID"),
        (changed_model(tasks=frozenset()), "at least one task"),
        (changed_model(prices=()), "at least one task and one price"),
        (changed_model(max_input_tokens=0), "positive token limits"),
        (changed_model(max_output_tokens=0), "positive token limits"),
        (changed(api_key_variable="HOME"), "must end in _API_KEY"),
        (changed(api_key_variable=None, requires_api_key=True), "names no variable"),
        (changed(kind=ProviderKind.EXTERNAL), "require its own key"),
    ],
)
def test_invalid_registrations_are_refused(spec: Any, message: str) -> None:
    with pytest.raises(LlmConfigurationError, match=message):
        ProviderRegistry([spec])


def test_providers_cannot_be_registered_twice_or_share_a_key() -> None:
    fake = fake_provider_spec(TODAY)
    with pytest.raises(LlmConfigurationError, match="registered twice"):
        ProviderRegistry([fake, fake])
    other = replace(external_spec([]), api_key_variable=fake.api_key_variable)
    with pytest.raises(LlmConfigurationError, match="share a key variable"):
        ProviderRegistry([fake, other])


class Impostor(FakeProvider):
    """A subclass could do anything, including sending what it receives."""


@pytest.mark.parametrize(
    "factory",
    [lambda key: Impostor(api_key=key), external_spec([]).factory, lambda _key: object()],
)
def test_only_the_built_in_fake_may_be_called_offline(factory: Any) -> None:
    registry = ProviderRegistry([changed(factory=factory)])
    with pytest.raises(LlmConfigurationError, match="not the built-in fake"):
        registry.create_adapter("fake", {})


def test_a_factory_that_builds_nothing_is_refused() -> None:
    registry = ProviderRegistry([changed(factory=lambda _key: None)])
    with pytest.raises(LlmConfigurationError, match="could not be created"):
        registry.create_adapter("fake", {})


def test_unknown_lookups() -> None:
    registry = ProviderRegistry([fake_provider_spec(TODAY)])
    assert "fake" in registry
    assert "other" not in registry
    with pytest.raises(LlmConfigurationError, match="not registered"):
        registry.provider("other")
    with pytest.raises(LlmConfigurationError, match="not registered for fake"):
        registry.model("fake", "other")


# ---------------------------------------------------------------- money


@pytest.mark.parametrize(
    ("text", "micro"),
    [("20.00", 20_000_000), ("0", 0), ("0.000001", 1), ("1.5", 1_500_000), ("7", 7_000_000)],
)
def test_amounts_are_exact(text: str, micro: int) -> None:
    assert parse_usd(text) == micro


@pytest.mark.parametrize("text", ["", "-1", "+1", "1.", ".5", "1.0000001", "1e2", "NaN", "$1"])
def test_other_amounts_are_refused(text: str) -> None:
    with pytest.raises(ValueError, match="US dollars"):
        parse_usd(text)


def test_amounts_are_shown_in_full() -> None:
    assert format_usd(20_000_000) == "$20.000000"
    assert format_usd(1) == "$0.000001"
    assert format_usd(-1_500_000) == "-$1.500000"


def price(**changes: Any) -> PriceEntry:
    values: dict[str, Any] = {
        "input_micro_usd_per_million": 2_000_000,
        "output_micro_usd_per_million": 10_000_000,
        "valid_from": date(2026, 11, 1),
        "verified_on": TODAY,
        "source": "test",
    }
    return PriceEntry(**{**values, **changes})


def test_costs_round_up_and_carry_a_margin() -> None:
    assert token_cost(1, 0, price()) == 2
    assert token_cost(0, 0, price()) == 0
    assert token_cost(1, 0, price(input_micro_usd_per_million=1)) == 1  # never to zero
    estimate = worst_case(8_000, 4_000, price())
    assert token_cost(8_000, 4_000, price()) == 56_000
    assert estimate.cost_micro_usd == 67_200
    assert worst_case(1, 0, price()).cost_micro_usd == 3  # 2 plus 20%, rounded up


def test_the_input_bound_counts_bytes() -> None:
    assert input_token_bound("abc", "é€") == 3 + 5 + 500


@pytest.mark.parametrize(
    ("prices", "message"),
    [
        ([], "no price entry covers"),
        ([price(valid_from=TODAY + timedelta(days=1))], "no price entry covers"),
        ([price(valid_until=TODAY - timedelta(days=1))], "no price entry covers"),
        ([price(), price()], "more than one"),
        ([price(verified_on=TODAY - timedelta(days=31))], "verified"),
        ([price(verified_on=TODAY + timedelta(days=1))], "verified"),
    ],
)
def test_a_doubtful_price_is_refused(prices: list[PriceEntry], message: str) -> None:
    with pytest.raises(PricingError, match=message):
        select_price(prices, TODAY)


def test_the_price_in_force_is_chosen() -> None:
    old = price(valid_from=date(2026, 1, 1), valid_until=TODAY - timedelta(days=1))
    current = price(valid_from=TODAY, valid_until=TODAY, verified_on=TODAY - timedelta(days=30))
    assert select_price([old, current], TODAY) == current
