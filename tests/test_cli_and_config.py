import json
import logging
from pathlib import Path

import pytest

from publishing_research.cli import main
from publishing_research.config import load_settings
from publishing_research.errors import ConfigurationError
from publishing_research.logging_setup import configure_logging
from tests.conftest import SAMPLE_FILE
from tests.factories import project_data

CREATE = [
    "project", "create", "--name", "CLI project", "--category", "coloring_book",
    "--niche", "n", "--audience", "a", "--country", "US", "--language", "en",
    "--format", "paperback", "--keyword", "one", "--keyword", "two",
]  # fmt: skip


def run(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, str, str]:
    code = main(list(arguments))
    output = capsys.readouterr()
    assert "Traceback" not in output.err
    return code, output.out, output.err


def test_full_project_lifecycle(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(capsys, "init-db")[0] == 0
    assert "up to date" in run(capsys, "init-db")[1]
    assert "No projects" in run(capsys, "project", "list")[1]
    assert "Created project 1" in run(capsys, *CREATE)[1]
    assert "CLI project" in run(capsys, "project", "list")[1]
    shown = run(capsys, "project", "show", "1")[1]
    assert "Keywords (user input): one; two" in shown
    assert "SYNTHETIC" not in shown
    assert "archived" in run(capsys, "project", "archive", "1")[1]
    assert "No projects" in run(capsys, "project", "list")[1]
    assert "CLI project" in run(capsys, "project", "list", "--all")[1]
    assert "active" in run(capsys, "project", "restore", "1")[1]
    assert Path("data/research.db").is_file()


def test_samples_show_banner_provenance_and_llm_status(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(capsys, "--db", "s.db", "init-db")
    code, out, _ = run(capsys, "--db", "s.db", "samples", "load", "--file", str(SAMPLE_FILE))
    assert code == 0
    assert "SYNTHETIC SAMPLE DATA" in out
    assert "[SAMPLE]" in run(capsys, "--db", "s.db", "project", "list")[1]
    shown = run(capsys, "--db", "s.db", "project", "show", "1")[1]
    assert shown.startswith("*** SYNTHETIC SAMPLE DATA")
    assert "LLM use: allowed" in shown
    assert "LLM use: blocked (marketplace content is blocked)" in shown
    assert "relative_interest = 11" in shown
    other = run(capsys, "--db", "s.db", "project", "show", "2")[1]
    assert "ESTIMATE" in other
    assert "Method:" in other
    assert "URL: https://example.com/sample/phonics" in other


def test_create_from_file(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init-db")
    Path("p.json").write_text(json.dumps(project_data()))
    assert run(capsys, "project", "create", "--from-file", "p.json")[0] == 0


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["project", "show", "42"], "does not exist"),
        (["project", "create", "--name", "only a name"], "category: Field required"),
        (["project", "create", "--from-file", "missing.json"], "Cannot read"),
        (["project", "create", "--from-file", "list.json"], "Invalid input"),
        (["project", "create", "--from-file", "list.json", "--name", "x"], "not both"),
        (["samples", "load", "--file", "missing.json"], "Cannot read"),
    ],
)
def test_expected_errors_are_readable(
    capsys: pytest.CaptureFixture[str], arguments: list[str], message: str
) -> None:
    run(capsys, "init-db")
    Path("list.json").write_text("[]")
    code, _, err = run(capsys, *arguments)
    assert code == 1
    assert message in err


def test_duplicate_project_is_readable(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init-db")
    run(capsys, *CREATE)
    code, _, err = run(capsys, *CREATE)
    assert code == 1
    assert "already exists" in err


def test_commands_require_initialisation(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(capsys, "project", "list")
    assert code == 1
    assert "init-db" in err
    assert not Path("data").exists()


def test_unexpected_errors_are_logged_with_exit_code_70(
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def explode(*_: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("publishing_research.cli._run", explode)
    assert main(["init-db"]) == 70
    assert "Unexpected error" in caplog.text
    assert "boom" in capsys.readouterr().err


def test_settings_come_from_environment_and_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_settings().database_path == Path("data/research.db")
    Path(".env").write_text("PR_DATABASE_PATH=from-dotenv.db\nPR_LOG_FILE=\nUNRELATED=1\n")
    assert load_settings().database_path == Path("from-dotenv.db")
    assert load_settings().log_file is None
    monkeypatch.setenv("PR_DATABASE_PATH", "from-env.db")
    monkeypatch.setenv("PR_LOG_LEVEL", " debug ")
    settings = load_settings()
    assert settings.database_path == Path("from-env.db")
    assert settings.log_level == "DEBUG"


def test_invalid_setting_is_reported(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PR_LOG_LEVEL", "LOUD")
    with pytest.raises(ConfigurationError, match="PR_LOG_LEVEL"):
        load_settings()
    code, _, err = run(capsys, "init-db")
    assert code == 1
    assert "PR_LOG_LEVEL" in err


def test_log_file_is_written_once_without_user_content(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PR_LOG_LEVEL", "INFO")
    monkeypatch.setenv("PR_LOG_FILE", "logs/app.log")
    run(capsys, "init-db")
    run(capsys, *CREATE)
    configure_logging(load_settings())  # reconfiguring must not duplicate handlers
    assert len(logging.getLogger("publishing_research").handlers) == 2
    text = Path("logs/app.log").read_text()
    assert text.count("Created project 1") == 1
    assert "CLI project" not in text


def test_unusable_log_file_is_a_configuration_error(monkeypatch: pytest.MonkeyPatch) -> None:
    Path("occupied").write_text("a file, not a directory")
    monkeypatch.setenv("PR_LOG_FILE", "occupied/app.log")
    with pytest.raises(ConfigurationError, match="log file"):
        configure_logging(load_settings())
