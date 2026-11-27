"""Step 3.1 hardening: matching speed, revocation, approval and the provider policy."""

import itertools
import random
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from publishing_research.db.database import Database
from publishing_research.db.repositories.keywords import KeywordRepository
from publishing_research.domain import marketplace
from publishing_research.domain.enums import MetricKind
from publishing_research.domain.evidence import EvidenceCreate, SourceCreate
from publishing_research.domain.llm import (
    MAX_KEYWORD_MEASUREMENTS_PER_REQUEST,
    LlmTask,
    ProviderKind,
    RevocationCreate,
)
from publishing_research.domain.llm_payload import canonical_json, sha256_text
from publishing_research.domain.marketplace import (
    MAX_CHECKED_LENGTH,
    MAX_NORMALISED_LENGTH,
    UNCHECKABLE,
    find_marketplace_link,
    find_marketplace_name,
    mentions_marketplace,
    source_marketplace_signal,
)
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.errors import (
    ApprovalError,
    DatabaseError,
    InputError,
    LlmConfigurationError,
    NotFoundError,
    PolicyDeniedError,
)
from publishing_research.llm.budget import InMemoryBudget
from publishing_research.llm.config import parse_llm_config
from publishing_research.llm.gateway import LLMGateway
from publishing_research.llm.providers.fake import FakeProvider
from publishing_research.llm.registry import (
    ProviderRegistry,
    default_registry,
    fake_provider_spec,
)
from publishing_research.services.keywords import KeywordService
from publishing_research.services.llm_permissions import EvidencePermissionService
from publishing_research.services.projects import ProjectService
from tests.factories import evidence_data, source_data
from tests.helpers import dump, make_project
from tests.llm_support import (
    ALLOWED,
    CONFIG,
    MODEL,
    TODAY,
    Fakes,
    World,
    approve,
    external_spec,
)
from tests.test_cli_and_config import CREATE, run
from tests.test_database_guards import raw_insert
from tests.test_llm_gateway import can_write
from tests.test_llm_permissions import (
    denied,
    finish_row,
    import_keywords,
    imported_without_measurements,
    keyword_spec,
    link_evidence,
    link_keyword,
    measured_keyword,
    request_row,
    sample_world,
    seed_keyword,
)

REVOKED = "LLM permission for this source has been revoked"
WHY = RevocationCreate(reason="the licence ended")


@pytest.fixture
def world(database: Database) -> World:
    return World(database, make_project(database).id)


def forget() -> None:
    """So that a timing measures matching, not a remembered answer."""
    marketplace._link_in.cache_clear()
    marketplace._name_in.cache_clear()


# ================================================================ 1. performance

# The patterns replaced in this step, kept as the definition of correct results.
OLD_DOMAIN = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", re.IGNORECASE)
OLD_DEFANG = re.compile(r"\s*[\[({]\s*(?:\.|dot)\s*[\])}]\s*", re.IGNORECASE)
# Letters that a case-insensitive [a-z] also matches, and every kind of space.
CASE_ODDITIES = [chr(code) for code in (0x130, 0x131, 0x17F, 0x212A, 0xE9)]
ODD_SPACES = [chr(code) for code in (0x09, 0x0A, 0xA0, 0x2003, 0x1C, 0x3000)]
DOMAIN_PARTS = [
    "a", "b", "Z", "0", "9", "-", ".", ".", ".", "..", " ", "/", "_", "com", "etsy", ".co.uk",
    "%", ":", *CASE_ODDITIES,
]  # fmt: skip
DEFANG_PARTS = [
    "[", "]", "(", ")", "{", "}", ".", ".", "dot", "DOT", " ", " ", "  ", "a", "com", "d",
    "o", "t", *ODD_SPACES,
]  # fmt: skip


def short_and_random(
    letters: list[str], longest: int, parts: list[str], count: int
) -> Iterator[str]:
    for size in range(longest + 1):
        yield from ("".join(c) for c in itertools.product(letters, repeat=size))
    generator = random.Random(20261127)  # noqa: S311 - repeatable test input
    for _ in range(count):
        yield "".join(generator.choices(parts, k=generator.randint(0, 25)))


def test_domains_are_found_exactly_as_the_old_pattern_found_them() -> None:
    for text in short_and_random(list("ab1-. "), 6, DOMAIN_PARTS, 30_000):
        assert list(marketplace._domains_in(text)) == OLD_DOMAIN.findall(text), repr(text)


def test_defanged_dots_are_read_exactly_as_the_old_pattern_read_them() -> None:
    letters = ["[", "]", ".", " ", "dot", "a"]
    for text in short_and_random(letters, 6, DEFANG_PARTS, 30_000):
        assert marketplace._refang(text) == OLD_DEFANG.sub(".", text), repr(text)


def repeated(unit: str, size: int) -> str:
    return (unit * size)[:size]


# Shapes that made the old patterns, or could make careless new ones, slow.
SHAPES: dict[str, Callable[[int], str]] = {
    "dotted, never ending in letters": lambda n: repeated("a.", n - 2) + "11",
    "one long word": lambda n: "a" * n,
    "long run of spaces": lambda n: "x" + " " * (n - 2) + "x",
    "spaces after a bracket": lambda n: "[" + " " * (n - 2) + "x",
    "spaces on both sides of a dot": lambda n: (
        ("[" + " " * (n // 2) + "." + " " * n)[: n - 1] + "x"
    ),
    "many brackets": lambda n: repeated("[ ", n),
    "many defanged dots": lambda n: repeated("[.] ", n),
    "many dots": lambda n: "." * n,
    "many hyphens": lambda n: "-" * n,
    "joined capitals": lambda n: repeated("aB", n),
    "amazon then digits": lambda n: "amazon" + "1" * (n - 7) + "x",
    "many amazons": lambda n: repeated("amazon river ", n),
    "percent bytes": lambda n: repeated("%41", n),
    "nested percent": lambda n: repeated("%25", n),
    "ordinary prose": lambda n: repeated("Parents said the pages were thin. ", n),
}
# Heavier for Unicode normalisation itself, which this project does not implement.
COMBINING_PAIR = chr(0x301) + chr(0x316)  # two accents that must be re-ordered
EXPANDER = chr(0xFDFA)  # one character that normalises to eighteen
UNICODE_SHAPES: dict[str, Callable[[int], str]] = {
    "reordered combining marks": lambda n: "a" + repeated(COMBINING_PAIR, n - 1),
    "characters that expand eighteen times": lambda n: EXPANDER * n,
}


def seconds(action: Callable[[], object], attempts: int = 3) -> float:
    best = float("inf")
    for _ in range(attempts):
        forget()
        started = time.perf_counter()
        action()
        best = min(best, time.perf_counter() - started)
    return best


def check_both(text: str) -> None:
    find_marketplace_link(text)
    find_marketplace_name(text)


@pytest.mark.parametrize("shape", list(SHAPES))
def test_the_longest_checked_text_takes_milliseconds(shape: str) -> None:
    """The limit is far above any field. The generous bound allows for slow machines and
    coverage tracing; the old patterns needed from 0.5 to over 1 second on the
    shapes that caught them."""
    text = SHAPES[shape](MAX_CHECKED_LENGTH)
    assert len(text) == MAX_CHECKED_LENGTH
    assert seconds(lambda: check_both(text)) < 0.25


def test_text_that_normalising_lengthens_too_far_is_blocked_quickly() -> None:
    """One such character becomes eighteen: 10,000 of them would mean 180,000 to match."""
    just_within = EXPANDER * (MAX_NORMALISED_LENGTH // 18)
    assert find_marketplace_link(just_within) is None
    assert find_marketplace_name(just_within) is None
    beyond = EXPANDER * (MAX_NORMALISED_LENGTH // 18 + 1)
    assert len(beyond) < MAX_CHECKED_LENGTH
    assert find_marketplace_link(beyond) == UNCHECKABLE
    assert find_marketplace_name(beyond) == UNCHECKABLE
    # An evidence excerpt is the only field long enough to get there.
    assert mentions_marketplace(EXPANDER * 4_000)
    assert not mentions_marketplace(EXPANDER * 1_000)  # the longest source note


def test_a_name_that_cannot_be_checked_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(marketplace, "find_marketplace_link", lambda _text: None)
    reason = source_marketplace_signal(
        url=None, title=EXPANDER * 2_000, reference=None, publisher=None
    )
    assert reason == "the title cannot be checked: it is too long or encoded too deeply"


def test_text_grown_too_long_is_refused_before_any_work_on_each_character(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looked_at: list[str] = []

    def looking(char: str) -> bool:
        looked_at.append(char)
        return False

    monkeypatch.setattr(marketplace, "_is_invisible", looking)
    forget()
    assert find_marketplace_link(EXPANDER * 4_000) == UNCHECKABLE
    assert find_marketplace_name(EXPANDER * 4_000) == UNCHECKABLE
    forget()
    assert looked_at == []


def test_ordinary_text_barely_grows_when_normalised() -> None:
    wide = "".join(chr(ord(c) + 0xFEE0) for c in "Wide letters") * 300
    normalised = marketplace._normalise(wide)
    assert normalised is not None
    assert len(normalised) <= len(wide) < MAX_NORMALISED_LENGTH
    assert find_marketplace_link(wide) is None


@pytest.mark.parametrize("shape", list(UNICODE_SHAPES))
def test_heavy_unicode_at_the_longest_length_stays_bounded(shape: str) -> None:
    text = UNICODE_SHAPES[shape](MAX_CHECKED_LENGTH)
    assert seconds(lambda: check_both(text)) < 2.0


@pytest.mark.parametrize("shape", list(SHAPES))
def test_time_grows_with_length_not_with_its_square(shape: str) -> None:
    """Eight times the text: linear work takes about 8 times as long, quadratic 64."""
    small = seconds(lambda: check_both(SHAPES[shape](1_200)), attempts=7)
    large = seconds(lambda: check_both(SHAPES[shape](9_600)), attempts=7)
    assert large < 24 * max(small, 0.0002)


@pytest.mark.parametrize("shape", list(SHAPES))
def test_a_source_with_every_field_at_its_limit(shape: str) -> None:
    make = SHAPES[shape]
    elapsed = seconds(
        lambda: source_marketplace_signal(
            url="https://example.com/" + "a" * 1_900,
            title=make(300),
            reference=make(1_000),
            publisher=make(300),
        )
    )
    assert elapsed < 0.1


@pytest.mark.parametrize(
    ("model", "field", "limit"),
    [
        ("source", "url", 2_000),
        ("source", "title", 300),
        ("source", "reference", 1_000),
        ("source", "publisher", 300),
        ("evidence", "excerpt", 4_000),
        ("evidence", "method_note", 1_000),
    ],
)
def test_every_field_limit_is_enforced_and_below_the_checking_limit(
    model: str, field: str, limit: int
) -> None:
    assert limit < MAX_CHECKED_LENGTH
    start = "https://example.com/" if field == "url" else ""

    def build(size: int) -> object:
        value = start + "a" * (size - len(start))
        if model == "source":
            return SourceCreate.model_validate(source_data(**{field: value}))
        return EvidenceCreate.model_validate(evidence_data(1, **{field: value}))

    build(limit)
    with pytest.raises(ValidationError):
        build(limit + 1)


def test_text_over_the_limit_is_blocked_unread_and_not_remembered() -> None:
    forget()
    exactly = "a " * (MAX_CHECKED_LENGTH // 2)
    assert find_marketplace_link(exactly) is None
    assert find_marketplace_name(exactly) is None
    over = exactly + "a"
    assert find_marketplace_link(over) == UNCHECKABLE
    assert find_marketplace_name(over) == UNCHECKABLE
    assert mentions_marketplace(over)
    assert marketplace._link_in.cache_info().currsize == 1  # only the text within the limit
    assert marketplace._name_in.cache_info().currsize == 1
    huge = "a." * 5_000_000
    assert seconds(lambda: mentions_marketplace(huge)) < 0.05
    reason = source_marketplace_signal(url=None, title=over, reference=None, publisher=None)
    assert reason == "the title cannot be checked: it is too long or encoded too deeply"


def encoded(times: int) -> str:
    dot = "%2E"
    for _ in range(times - 1):
        dot = dot.replace("%", "%25")
    return f"https://example.com/r?u=etsy{dot}com"


@pytest.mark.parametrize("times", [1, 2, 5])
def test_nested_encoding_is_followed(times: int) -> None:
    assert find_marketplace_link(encoded(times)) == "etsy.com"


@pytest.mark.parametrize("times", [6, 7, 25])
def test_deeper_encoding_is_blocked_instead_of_passing(times: int) -> None:
    """Before this step, a link encoded six times was not noticed at all."""
    address = encoded(times)
    assert find_marketplace_link(address) == UNCHECKABLE
    with pytest.raises(ValidationError, match="cannot be marked as allowed"):
        SourceCreate.model_validate(source_data(url=address, **ALLOWED))
    assert SourceCreate.model_validate(source_data(url=address)).is_marketplace_content


def test_ordinary_percent_text_is_not_treated_as_deep_encoding() -> None:
    for text in ("100% cotton", "50%25 off", "https://example.com/a%20b%2Fc", "%zz%"):
        assert find_marketplace_link(text) is None


def test_remembered_answers_are_limited_in_number() -> None:
    for cached in (marketplace._link_in, marketplace._name_in):
        assert cached.cache_info().maxsize == 2_048


def test_the_largest_evidence_request_is_quick(world: World) -> None:
    """Forty records of the worst text took about 18 seconds before this step."""
    text = SHAPES["dotted, never ending in letters"](4_000)
    source = world.source()
    ids = []
    for _ in range(40):
        item = world.evidence(source.id, excerpt=text)
        world.grant(item.id)
        ids.append(item.id)
    gateway = world.gateway()
    assert seconds(lambda: gateway.preview(world.spec(*ids)), attempts=1) < 3.0


def many_measurements(world: World, count: int) -> int:
    source = world.source(source_type="data_provider")
    keyword = seed_keyword(world)
    for number in range(count):
        item = world.evidence(
            source.id,
            excerpt=f"row {number}",
            metric_name="search_volume",
            metric_value=1,
            metric_unit="searches_per_month",
        )
        with world.database.transaction(write=True) as connection:
            KeywordRepository(connection).add_metric(keyword, item.id, MetricKind.SEARCH_VOLUME)
    return keyword


def test_a_sources_fields_are_matched_once_however_often_it_is_used(world: World) -> None:
    keyword = many_measurements(world, 60)
    forget()
    world.gateway().preview(keyword_spec(world, keyword))
    links, names = marketplace._link_in.cache_info(), marketplace._name_in.cache_info()
    # 60 different excerpts, plus a handful of texts shared by every measurement.
    assert links.misses < 60 + 15
    assert links.hits > 150
    assert names.misses < 6
    assert names.hits > 50


def test_the_number_of_measurements_in_a_request_is_limited(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    keyword = many_measurements(world, 4)
    limit = "publishing_research.llm.policy.MAX_KEYWORD_MEASUREMENTS_PER_REQUEST"
    monkeypatch.setattr(limit, 4)
    world.gateway().preview(keyword_spec(world, keyword))
    monkeypatch.setattr(limit, 3)
    assert denied(world, keyword_spec(world, keyword)) == {
        "request": "the keywords have too many measurements; send fewer keywords"
    }


def test_the_measurement_limit_allows_one_full_trends_import() -> None:
    assert MAX_KEYWORD_MEASUREMENTS_PER_REQUEST >= 200 * 106


# ================================================================ 3. revocation


def test_revoking_a_source_blocks_its_evidence_and_new_grants(world: World) -> None:
    item = world.permitted()
    ungranted = world.evidence(item.source_id, excerpt="other")
    revocation = world.permissions.revoke_source(item.source_id, WHY)
    assert (revocation.source_id, revocation.reason) == (item.source_id, WHY.reason)
    assert denied(world, world.spec(item.id)) == {f"E{item.id}": REVOKED}
    assert world.permissions.preview(ungranted.id).blocked_reason == REVOKED
    with pytest.raises(InputError, match="has been revoked"):
        world.grant(ungranted.id)


@pytest.mark.parametrize("provenance", ["imported", "measured"])
def test_revoking_a_source_blocks_its_keywords(
    world: World, tmp_path: Any, provenance: str
) -> None:
    if provenance == "imported":
        [keyword] = import_keywords(world, tmp_path, **ALLOWED)
        [source] = world.records.list_sources(world.project_id)
    else:
        source = world.source(source_type="data_provider")
        keyword = measured_keyword(world, source.id)
    world.gateway().preview(keyword_spec(world, keyword))
    world.permissions.revoke_source(source.id, WHY)
    reason = denied(world, keyword_spec(world, keyword))[f"K{keyword}"]
    assert reason == f"associated source S{source.id} is not permitted: {REVOKED}"


def test_revoking_evidence_grants_alone_does_not_stop_keywords(world: World, tmp_path: Any) -> None:
    """Why a source revocation exists: keywords need no grants of their own."""
    [keyword] = import_keywords(world, tmp_path, **ALLOWED)
    [measure] = world.records.list_evidence(world.project_id)
    world.permissions.revoke(world.grant(measure.id), WHY)
    world.gateway().preview(keyword_spec(world, keyword))


@pytest.mark.parametrize("what", ["source permission", "evidence permission"])
def test_an_earlier_approval_cannot_pass_a_new_revocation(world: World, what: str) -> None:
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    approval = approve(gateway.preview(spec))
    if what == "source permission":
        world.permissions.revoke_source(item.source_id, WHY)
    else:
        world.permissions.revoke(1, WHY)
    with pytest.raises(PolicyDeniedError, match=r"revoked|no permission has been granted"):
        gateway.execute(spec, approval)
    assert world.fakes.sent == []
    assert world.count("llm_requests") == 0
    assert world.budget.committed_micro_usd() == 0


def test_an_earlier_keyword_approval_cannot_pass_a_source_revocation(
    world: World, tmp_path: Any
) -> None:
    [keyword] = import_keywords(world, tmp_path, **ALLOWED)
    gateway = world.gateway()
    spec = keyword_spec(world, keyword)
    approval = approve(gateway.preview(spec))
    world.permissions.revoke_source(world.records.list_sources(world.project_id)[0].id, WHY)
    with pytest.raises(PolicyDeniedError, match="has been revoked"):
        gateway.execute(spec, approval)
    assert world.fakes.sent == []


@pytest.mark.parametrize("what", ["source permission", "evidence permission"])
def test_revocation_after_a_successful_send_blocks_the_next_one(world: World, what: str) -> None:
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    gateway.execute(spec, approve(gateway.preview(spec)))
    if what == "source permission":
        world.permissions.revoke_source(item.source_id, WHY)
    else:
        world.permissions.revoke(1, WHY)
    with pytest.raises(PolicyDeniedError):
        gateway.preview(spec)
    assert len(world.fakes.sent) == 1


def test_a_revocation_during_a_call_applies_from_the_next_request(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The documented limit: a request that is transmitting is not stopped."""
    item = world.permitted()
    original = FakeProvider.send

    def revoke_meanwhile(self: FakeProvider, request: Any, *, timeout_seconds: int) -> Any:
        world.permissions.revoke_source(item.source_id, WHY)
        return original(self, request, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(FakeProvider, "send", revoke_meanwhile)
    gateway = world.gateway()
    spec = world.spec(item.id)
    gateway.execute(spec, approve(gateway.preview(spec)))
    with pytest.raises(PolicyDeniedError, match="has been revoked"):
        gateway.preview(spec)


def test_a_revocation_takes_nothing_else_away(
    world: World, tmp_path: Any, database: Database
) -> None:
    [keyword] = import_keywords(world, tmp_path, **ALLOWED)
    service = KeywordService(database)
    before = service.get_keyword(keyword)
    [source] = world.records.list_sources(world.project_id)
    sources_before = dump(database)["sources"]
    world.permissions.revoke_source(source.id, WHY)
    after = service.get_keyword(keyword)
    assert after.status == before.status
    assert after.supporting_metrics
    [record] = world.records.list_source_records(world.project_id)
    assert record.is_active
    assert record.llm_revoked
    assert record.llm_block_reason == REVOKED
    assert all(r.is_active for r in world.records.list_evidence_records(world.project_id))
    assert dump(database)["sources"] == sources_before
    # The keyword's own view of the source carries the revocation too.
    assert after.metrics[0].source_record.llm_block_reason == REVOKED


@pytest.mark.parametrize("standing", ["unknown", "retracted", "archived project"])
def test_permission_can_always_be_taken_away(world: World, standing: str) -> None:
    extra = {}
    if standing == "unknown":
        extra = {"llm_use_permission": "unknown", "llm_permission_basis": None}
    source = world.source(**extra)
    if standing == "retracted":
        world.records.retract_source(source.id, RetractionCreate(reason="r"))
    if standing == "archived project":
        ProjectService(world.database).archive(world.project_id)
    world.permissions.revoke_source(source.id, WHY)


def test_revocation_errors(world: World) -> None:
    with pytest.raises(NotFoundError, match="Source 9"):
        world.permissions.revoke_source(9, WHY)
    source = world.source()
    world.permissions.revoke_source(source.id, WHY)
    with pytest.raises(InputError, match="already revoked"):
        world.permissions.revoke_source(source.id, WHY)


def test_what_is_reported_first(world: World) -> None:
    retracted = world.source()
    marked = world.old_source(title="Etsy report")
    for source in (retracted, marked):
        world.permissions.revoke_source(source.id, WHY)
    world.records.retract_source(retracted.id, RetractionCreate(reason="r"))
    reasons = {
        r.source.id: r.llm_block_reason for r in world.records.list_source_records(world.project_id)
    }
    assert reasons == {
        retracted.id: "source is retracted",
        marked.id: "marketplace content is blocked",
    }


def test_the_source_list_command_shows_a_revocation(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init-db")
    run(capsys, *CREATE)
    run(
        capsys, "source", "add", "1", "--type", "survey", "--reference", "r", "--title", "t",
        "--collected-on", "2026-01-15", "--country", "US", "--llm-permission", "allowed",
        "--llm-basis", "mine",
    )  # fmt: skip
    EvidencePermissionService(Database(Path("data/research.db"))).revoke_source(1, WHY)
    assert f"LLM use: blocked ({REVOKED})" in run(capsys, "source", "list", "1")[1]
    assert f"LLM use: blocked ({REVOKED})" in run(capsys, "project", "show", "1")[1]


def test_no_revocation_can_slip_between_the_check_and_the_record(world: World) -> None:
    item = world.permitted()
    seen: list[bool] = []

    class Watching(InMemoryBudget):
        def reserve(self, call_id: str, amount_micro_usd: int) -> None:
            seen.append(can_write(world.database))  # a revocation is a write
            super().reserve(call_id, amount_micro_usd)

    gateway = world.gateway(budget=Watching(20_000_000))
    spec = world.spec(item.id)
    gateway.execute(spec, approve(gateway.preview(spec)))
    assert seen == [False]


# ---- database backstops


def test_the_database_refuses_a_grant_for_a_revoked_source(world: World) -> None:
    item = world.evidence(world.source().id)
    shown = world.permissions.preview(item.id).text_sha256
    world.permissions.revoke_source(item.source_id, WHY)
    with pytest.raises(DatabaseError, match="has been revoked"):
        world.forced_grant(item.id, shown)


def test_the_database_refuses_to_record_revoked_evidence(world: World) -> None:
    item = world.permitted()
    request = request_row(world)
    world.permissions.revoke_source(item.source_id, WHY)
    with pytest.raises(DatabaseError, match="has been revoked"):
        link_evidence(world, request, item.id)


@pytest.mark.parametrize("provenance", ["imported", "measured"])
def test_the_database_refuses_to_record_revoked_keywords(
    world: World, tmp_path: Any, provenance: str
) -> None:
    if provenance == "imported":
        [keyword] = import_keywords(world, tmp_path, **ALLOWED)
        [source] = world.records.list_sources(world.project_id)
    else:
        source = world.source(source_type="data_provider")
        keyword = measured_keyword(world, source.id)
    link_keyword(world, request_row(world), keyword)  # the control
    request = request_row(world)
    world.permissions.revoke_source(source.id, WHY)
    with pytest.raises(DatabaseError, match="has been revoked"):
        link_keyword(world, request, keyword)
    finish_row(world, request)


def test_the_database_checks_the_import_branch_for_revocation(world: World) -> None:
    """An imported keyword whose import source has no measurement linked to it."""
    keyword, source_id = imported_without_measurements(world, world.source().id)
    world.permissions.revoke_source(source_id, WHY)
    with pytest.raises(DatabaseError, match="has been revoked"):
        link_keyword(world, request_row(world), keyword)
    assert "has been revoked" in denied(world, keyword_spec(world, keyword))[f"K{keyword}"]


@pytest.mark.parametrize("verb", ["update", "delete", "replace"])
def test_source_revocations_are_append_only(world: World, verb: str) -> None:
    world.permissions.revoke_source(world.source().id, WHY)
    statements = {
        "update": "UPDATE llm_source_revocations SET reason = 'other'",
        "delete": "DELETE FROM llm_source_revocations",
        "replace": "INSERT OR REPLACE INTO llm_source_revocations"
        " SELECT * FROM llm_source_revocations",
    }
    before = dump(world.database)
    with (
        pytest.raises(DatabaseError, match="append-only"),
        world.database.transaction(write=True) as connection,
    ):
        connection.execute(statements[verb])
    assert dump(world.database) == before


@pytest.mark.parametrize("reason", ["", "   \n", "x" * 1_001])
def test_a_revocation_needs_a_reason(world: World, reason: str) -> None:
    with pytest.raises(ValidationError):
        RevocationCreate(reason=reason)


# ================================================================ 3. approval


def test_a_change_of_the_same_length_voids_an_approval(world: World) -> None:
    """The estimate is identical, so only the content itself differs."""
    item = world.permitted()
    gateway = world.gateway()
    first = gateway.preview(world.spec(item.id, question="Is it rising?"))
    second_spec = world.spec(item.id, question="Is it rosing?")
    second = gateway.preview(second_spec)
    assert first.estimate == second.estimate
    assert first.evidence == second.evidence
    assert first.plan_id != second.plan_id
    with pytest.raises(ApprovalError, match="does not match"):
        gateway.execute(second_spec, approve(first))
    assert world.fakes.sent == []


def test_what_is_sent_has_the_fingerprint_that_was_approved(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    preview = gateway.preview(spec)
    gateway.execute(spec, approve(preview))
    [sent] = world.fakes.sent
    assert sha256_text(canonical_json(sent.model_dump(mode="json"))) == preview.content_sha256


def test_an_approval_for_one_provider_does_not_serve_another(world: World) -> None:
    other = Fakes()
    second = replace(
        fake_provider_spec(TODAY, factory=other.factory),
        provider_id="fake_two",
        api_key_variable="FAKE_TWO_API_KEY",
    )
    config = CONFIG + "\n[llm.providers.fake_two]\nenabled = true\n"
    item = world.permitted()
    gateway = world.gateway(config, extra=(second,))
    first = gateway.preview(world.spec(item.id))
    elsewhere = world.spec(item.id, provider="fake_two", model=MODEL)
    assert gateway.preview(elsewhere).exact_content == first.exact_content
    with pytest.raises(ApprovalError):
        gateway.execute(elsewhere, approve(first))
    assert world.fakes.sent == other.sent == []


def test_an_approval_stays_used_after_a_restart(world: World) -> None:
    item = world.permitted()
    spec = world.spec(item.id)
    gateway = world.gateway()
    approval = approve(gateway.preview(spec))
    gateway.execute(spec, approval)
    restarted = world.gateway(budget=InMemoryBudget(20_000_000))
    with pytest.raises(ApprovalError, match="already used"):
        restarted.execute(spec, approval)
    assert len(world.fakes.sent) == 1


# ================================================================ 4. fake provider policy


def test_nothing_is_enabled_unless_the_settings_say_so(database: Database) -> None:
    world = World(database, make_project(database).id)
    item = world.permitted()
    gateway = LLMGateway(
        database,
        config=parse_llm_config(""),
        registry=default_registry(TODAY),
        budget=world.budget,
        environment={},
    )
    with pytest.raises(LlmConfigurationError, match="switched off"):
        gateway.preview(world.spec(item.id))


def test_a_response_says_that_it_came_from_the_offline_fake(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    response = gateway.execute(spec, approve(gateway.preview(spec)))
    assert response.provider_kind is ProviderKind.OFFLINE
    assert response.text.startswith("FAKE RESPONSE")


def test_the_registry_builds_no_real_adapter_and_reads_no_key_for_one() -> None:
    read: list[str] = []

    class Watched(dict[str, str]):
        def get(self, name: str, default: Any = None) -> Any:
            read.append(name)
            return super().get(name, default)

    built: list[object] = []
    spec = replace(external_spec([]), factory=lambda key: built.append(key))
    registry = ProviderRegistry([spec])
    with pytest.raises(LlmConfigurationError, match="Real providers are unavailable"):
        registry.create_adapter("stub", Watched(STUB_API_KEY="stub-key-123456"))
    assert read == []
    assert built == []


def test_a_fake_with_a_replaced_send_method_is_refused() -> None:
    """It would still be of the right type, while doing whatever the new method does."""

    def tampered(_key: Any) -> FakeProvider:
        fake = FakeProvider()
        fake.send = lambda *_, **__: None  # type: ignore[method-assign, assignment, return-value]
        return fake

    registry = ProviderRegistry([fake_provider_spec(TODAY, factory=tampered)])
    with pytest.raises(LlmConfigurationError, match="not the built-in fake"):
        registry.create_adapter("fake", {})


def test_keyword_expansion_in_a_sample_project_uses_the_fake(database: Database) -> None:
    world = sample_world(database)
    keyword = seed_keyword(world)
    gateway = world.gateway()
    spec = world.spec(task=LlmTask.KEYWORD_EXPANSION, keyword_ids=(keyword,))
    assert gateway.execute(spec, approve(gateway.preview(spec))).provider == "fake"


@pytest.mark.parametrize(
    ("changes", "message"),
    [({}, "UNIQUE constraint"), ({"reason": "  "}, "CHECK constraint")],
)
def test_the_database_keeps_one_revocation_with_a_reason(
    world: World, changes: dict[str, str], message: str
) -> None:
    first = world.source().id
    world.permissions.revoke_source(first, WHY)
    row = {"source_id": first, "reason": "again", "revoked_at": "t"}
    if changes:
        row = {**row, "source_id": world.source().id, **changes}
    with pytest.raises(DatabaseError, match=message):
        raw_insert(world.database, "llm_source_revocations", row)
