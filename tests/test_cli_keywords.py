import json
from pathlib import Path

import pytest

from publishing_research.cli import main
from publishing_research.cli.common import format_number
from tests.conftest import SAMPLE_FILE
from tests.helpers import SAMPLE_METRICS, SAMPLE_TRENDS, metrics_csv, write_file
from tests.test_cli_and_config import CREATE, run

BANNER = "SYNTHETIC SAMPLE DATA"
Capture = pytest.CaptureFixture[str]


def ok(capsys: Capture, *arguments: str) -> str:
    code, out, err = run(capsys, *arguments)
    assert code == 0, err
    return out


def fail(capsys: Capture, *arguments: str) -> str:
    code, out, err = run(capsys, *arguments)
    assert code == 1, out
    return err


def source_options(title: str = "CLI source") -> list[str]:
    return ["--title", title, "--collected-on", "2026-01-15", "--country", "US"]


def test_source_and_evidence_lifecycle(capsys: Capture) -> None:
    ok(capsys, "init-db")
    ok(capsys, *CREATE)
    added = ok(
        capsys, "source", "add", "1", "--type", "survey", "--reference", "My survey",
        *source_options(), "--llm-permission", "allowed", "--llm-basis", "My own survey",
    )  # fmt: skip
    assert "Added source 1 to project 1" in added
    out = ok(
        capsys, "evidence", "add", "1", "--classification", "estimate", "--excerpt", "Big one",
        "--method-note", "Counted by hand", "--metric-name", "count", "--metric-value",
        "1234567", "--metric-unit", "items", "--period-start", "2025-01-01",
        "--period-end", "2025-02-01",
    )  # fmt: skip
    assert "Added evidence 1" in out
    listed = ok(capsys, "evidence", "list", "1")
    assert "count = 1234567 items" in listed  # never 1.23457e+06
    assert "ESTIMATE" in listed
    assert "Method: Counted by hand" in listed
    assert "Period: 2025-01-01 to 2025-02-01" in listed
    assert "LLM use: allowed" in ok(capsys, "source", "list", "1")

    ok(capsys, "evidence", "retract", "1", "--reason", "Miscounted")
    listed = ok(capsys, "evidence", "list", "1", "--source-id", "1")
    assert "RETRACTED" in listed
    assert "Miscounted" in listed
    assert "Big one" in listed
    assert "1 retracted or withdrawn" in ok(capsys, "project", "show", "1")

    ok(capsys, "evidence", "add", "1", "--classification", "observed", "--excerpt", "Second")
    ok(capsys, "source", "retract", "1", "--reason", "Survey withdrawn")
    shown = ok(capsys, "project", "show", "1")
    assert "** RETRACTED **" in shown
    assert "Survey withdrawn" in shown
    assert "LLM use: blocked (source is retracted)" in shown
    assert "Withdrawn because source S1 is retracted" in shown
    assert "already retracted" in fail(capsys, "source", "retract", "1", "--reason", "again")


def test_source_defaults_to_blocked_and_marks_marketplace_links(capsys: Capture) -> None:
    ok(capsys, "init-db")
    ok(capsys, *CREATE)
    out = ok(
        capsys, "source", "add", "1", "--type", "web_page", "--url",
        "https://www.etsy.com/listing/1", *source_options(),
    )  # fmt: skip
    assert "marked as marketplace content" in out
    assert "blocked (marketplace content is blocked)" in ok(capsys, "source", "list", "1")
    hint = ok(
        capsys, "source", "add", "1", "--type", "google_trends_export", "--reference", "x",
        *source_options(),
    )  # fmt: skip
    assert "import trends" in hint
    listing = ok(capsys, "source", "list", "1")
    assert "permission for LLM use has not been recorded" in listing


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["source", "add", "1", "--type", "web_page", *source_options()], "needs a url"),
        (["source", "add", "1", "--type", "rumour", *source_options()], "source_type"),
        (
            ["source", "add", "1", "--type", "survey", "--reference", "r", "--title", "t",
             "--collected-on", "0", "--country", "US"],
            "YYYY-MM-DD",
        ),
        (
            ["source", "add", "9", "--type", "survey", "--reference", "r", "--title", "t",
             "--collected-on", "2026-01-15", "--country", "US"],
            "does not exist",
        ),
        (["evidence", "add", "9", "--classification", "observed", "--excerpt", "x"],
         "does not exist"),
        (["evidence", "add", "1", "--classification", "assumption", "--excerpt", "x"],
         "classification"),
        (["evidence", "add", "1", "--classification", "estimate", "--excerpt", "x"],
         "method_note"),
        (
            ["evidence", "add", "1", "--classification", "observed", "--excerpt", "x",
             "--metric-name", "m", "--metric-value", "nan", "--metric-unit", "u"],
            "metric_value",
        ),
        (["evidence", "list", "1", "--source-id", "2"], "not part of project 1"),
        (["evidence", "retract", "9", "--reason", "r"], "does not exist"),
        (["source", "retract", "1", "--reason", "  "], "reason"),
        (["keywords", "show", "99"], "does not exist"),
        (["keywords", "research", "99"], "does not exist"),
        (["runs", "list", "99"], "does not exist"),
        (["import", "list", "99"], "does not exist"),
    ],
)  # fmt: skip
def test_expected_errors_are_readable(capsys: Capture, arguments: list[str], message: str) -> None:
    ok(capsys, "init-db")
    ok(capsys, *CREATE)
    Path("other.json").write_text(
        json.dumps(
            {
                "name": "Other", "category": "coloring_book", "niche": "n",
                "target_audience": "a", "target_country": "US", "language": "en",
                "product_format": "paperback", "research_keywords": ["k"],
            }
        )
    )  # fmt: skip
    ok(capsys, "project", "create", "--from-file", "other.json")
    for project_id in ("1", "2"):  # source 1 belongs to project 1, source 2 to project 2
        ok(
            capsys, "source", "add", project_id, "--type", "survey", "--reference", "r",
            *source_options(),
        )  # fmt: skip
    assert message in fail(capsys, *arguments)


def test_keyword_workflow_on_sample_data(capsys: Capture) -> None:
    ok(capsys, "init-db")
    ok(capsys, "samples", "load", "--file", str(SAMPLE_FILE))
    assert "No" not in ok(capsys, "runs", "list", "1")[:2]
    assert "Run 'keywords research 1'" in ok(capsys, "keywords", "ideas", "1")

    researched = ok(capsys, "keywords", "research", "1")
    assert BANNER in researched
    assert "[rule_generated (suggestion); suggested intent:" in researched
    assert "adds no evidence of demand" in researched
    before = ok(capsys, "keywords", "list", "1")
    assert "(0 supported by data)" in before
    assert "status: Suggestion (unverified)" in before
    assert "Supported by data" not in before

    ideas = ok(capsys, "keywords", "ideas", "1")
    assert "All are SUGGESTIONS" in ideas
    assert "not measured demand" in ideas
    assert "(Halloween, US, month(s) 10)  [rule_generated (suggestion)]" in ideas

    trends = ok(capsys, "import", "trends", "1", "--file", str(SAMPLE_TRENDS), *source_options())
    for expected in (BANNER, "Evidence records saved:  4", "Values skipped:          2",
                     "NOT search volume"):  # fmt: skip
        assert expected in trends
    only_trends = ok(capsys, "keywords", "list", "1", "--supported-only")
    assert "relative_interest (Google Trends index, NOT search volume)" in only_trends
    assert "does not say that demand is high" in only_trends
    assert "search_volume" not in only_trends
    assert "searches_per_month" not in only_trends

    metrics = ok(
        capsys, "import", "keywords", "1", "--file", str(SAMPLE_METRICS), "--source-type",
        "data_provider", *source_options("Tool export"),
    )  # fmt: skip
    assert "New imported keywords:   1" in metrics
    listed = ok(capsys, "keywords", "list", "1", "--supported-only")
    assert "search_volume 11 searches_per_month (reported)" in listed
    assert "'Tool export', collected 2026-01-15, data for US" in listed
    imported = ok(capsys, "keywords", "list", "1", "--origin", "imported")
    assert "tier: unassigned" in imported
    assert "status: Suggestion (unverified)" in imported  # its only value is zero
    assert "origin: rule_generated" not in imported
    primary = ok(capsys, "keywords", "list", "1", "--tier", "primary")
    assert "tier: secondary" not in primary

    shown = ok(capsys, "keywords", "show", "1")
    assert "status: Supported by data" in shown
    assert "intent rule matched" in shown
    assert "(counts towards support)" in shown
    ok(capsys, "source", "retract", "5", "--reason", "bad trends export")
    ok(capsys, "source", "retract", "6", "--reason", "bad tool export")
    shown = ok(capsys, "keywords", "show", "1")
    assert "status: Suggestion (unverified)" in shown
    assert "(does not count towards support)" in shown
    assert "bad tool export" in shown
    assert "NOT search volume): " not in shown  # retracted data is not summarised
    assert "SOURCE RETRACTED" in ok(capsys, "import", "list", "1")

    for command in (
        ["runs", "list", "1"], ["keywords", "ideas", "1"], ["source", "list", "1"],
        ["evidence", "list", "1"], ["import", "list", "1"], ["keywords", "list", "1"],
        ["keywords", "show", "1"],
    ):  # fmt: skip
        assert BANNER in ok(capsys, *command), command
    runs = ok(capsys, "runs", "list", "1")
    assert "keyword_research  completed  rules version 1" in runs
    assert "google_trends_import  completed  sample_google_trends.csv" in runs


def test_other_country_data_is_flagged_and_empty_ideas(capsys: Capture, tmp_path: Path) -> None:
    ok(capsys, "init-db")
    ok(capsys, *CREATE)
    path = write_file(tmp_path, metrics_csv("one,5,DE,2025-01-01,2025-12-31"))
    out = ok(
        capsys, "import", "keywords", "1", "--file", str(path), "--source-type",
        "public_report", *source_options(),
    )  # fmt: skip
    assert "the project targets US" in out
    assert BANNER not in out
    assert "(not the target country)" in ok(capsys, "keywords", "list", "1")
    assert "none" not in ok(capsys, "keywords", "research", "1")


def test_rejected_import_lists_rows_and_writes_nothing(capsys: Capture, tmp_path: Path) -> None:
    ok(capsys, "init-db")
    ok(capsys, *CREATE)
    rows = [f"k{n},bad,US,2025-01-01,2025-12-31" for n in range(60)]
    path = write_file(tmp_path, metrics_csv(*rows))
    command = [
        "import", "keywords", "1", "--file", str(path), "--source-type", "data_provider",
        *source_options(),
    ]  # fmt: skip
    err = fail(capsys, *command)
    assert "Import rejected: 60 problem(s). Nothing was written." in err
    assert "row 2, column 'search_volume': must be a whole number" in err
    assert "... and 10 more" in err
    assert "bad," not in err
    assert "Sources for project 1: 0" in ok(capsys, "source", "list", "1")
    assert "Imports for project 1: 0" in ok(capsys, "import", "list", "1")


@pytest.mark.parametrize("source_type", ["nonsense", "survey"])
def test_import_source_type_errors(capsys: Capture, source_type: str) -> None:
    ok(capsys, "init-db")
    ok(capsys, *CREATE)
    err = fail(
        capsys, "import", "keywords", "1", "--file", str(SAMPLE_METRICS), "--source-type",
        source_type, *source_options(),
    )  # fmt: skip
    assert "data_provider" in err


def test_module_entry_point() -> None:
    import runpy
    import sys

    original = sys.argv
    sys.argv = ["pr-assistant", "--help"]
    try:
        with pytest.raises(SystemExit) as stopped:
            runpy.run_module("publishing_research.cli", run_name="__main__")
    finally:
        sys.argv = original
    assert stopped.value.code == 0
    assert main is not None


@pytest.mark.parametrize(
    ("value", "text"), [(0.0, "0"), (1234567.0, "1234567"), (1e10, "10000000000"), (2.5, "2.5")]
)
def test_number_formatting(value: float, text: str) -> None:
    assert format_number(value) == text


def test_unstored_low_values_cannot_make_interest_look_higher(
    capsys: Capture, tmp_path: Path
) -> None:
    ok(capsys, "init-db")
    ok(capsys, *CREATE)
    content = "Week,one: (United States)\n2025-01-05,<1\n2025-01-12,0\n2025-01-19,40\n"
    path = write_file(tmp_path, content)
    ok(capsys, "import", "trends", "1", "--file", str(path), *source_options())
    listed = ok(capsys, "keywords", "list", "1", "--supported-only")
    # "<1" is not stored, so a "lowest" or average figure would overstate interest.
    assert "lowest" not in listed
    assert "highest 40; 2 numeric point(s), 1 above zero" in listed
    assert "'<1' values are not stored" in listed


def test_file_text_cannot_send_terminal_codes(capsys: Capture, tmp_path: Path) -> None:
    ok(capsys, "init-db")
    ok(capsys, *CREATE)
    content = "keyword,search_volume,country,period_start,period_end,\x1b[2Jevil\n1,2,3,4,5,6\n"
    path = write_file(tmp_path, content)
    err = fail(
        capsys, "import", "keywords", "1", "--file", str(path), "--source-type",
        "data_provider", *source_options(),
    )  # fmt: skip
    assert "unknown column '?[2jevil'" in err
    assert "\x1b" not in err


def test_control_character_in_trends_preamble_is_a_rejection(
    capsys: Capture, tmp_path: Path
) -> None:
    ok(capsys, "init-db")
    ok(capsys, *CREATE)
    content = "Category: bad\x01value\n\nWeek,one: (United States)\n2025-01-05,4\n"
    path = write_file(tmp_path, content)
    err = fail(capsys, "import", "trends", "1", "--file", str(path), *source_options())
    assert "row 1: the Category line must not contain control characters" in err


@pytest.mark.parametrize("command", [["keywords", "show"], ["project", "show"], ["source", "list"]])
def test_oversized_ids_are_readable_errors(capsys: Capture, command: list[str]) -> None:
    ok(capsys, "init-db")
    assert "Database operation failed" in fail(capsys, *command, "99999999999999999999")
