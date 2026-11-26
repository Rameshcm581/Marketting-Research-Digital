"""Static checks that Milestone 2 stays offline and Claude-free."""

import ast
import socket
import sys
import unicodedata
from pathlib import Path

import pytest

from publishing_research.domain.base import TEXT_BLOCK

SOURCE_ROOT = Path(__file__).parent.parent / "src" / "publishing_research"
FORBIDDEN_IMPORTS = {
    "aiohttp", "anthropic", "ftplib", "http", "httpx", "openai", "pytrends", "requests",
    "scrapy", "selenium", "smtplib", "socket", "streamlit", "urllib", "urllib3",
}  # fmt: skip


def imported_modules(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def test_no_network_or_llm_libraries_are_imported() -> None:
    for path in SOURCE_ROOT.rglob("*.py"):
        roots = {module.split(".")[0] for module in imported_modules(path)}
        assert not roots & FORBIDDEN_IMPORTS, path


@pytest.mark.parametrize(
    ("package", "forbidden"),
    [
        ("domain", ("agents", "cli", "db", "providers", "services")),
        ("agents", ("cli", "db", "providers", "services")),
        ("providers", ("agents", "cli", "db", "services")),
        ("db", ("agents", "cli", "providers", "services")),
        ("services", ("cli",)),
    ],
)
def test_dependency_rules(package: str, forbidden: tuple[str, ...]) -> None:
    for path in (SOURCE_ROOT / package).rglob("*.py"):
        for module in imported_modules(path):
            for name in forbidden:
                assert not module.startswith(f"publishing_research.{name}"), (path, module)


def test_sql_stays_in_the_database_package() -> None:
    for path in SOURCE_ROOT.rglob("*.py"):
        if path.relative_to(SOURCE_ROOT).parts[0] != "db":
            assert ".execute(" not in path.read_text(encoding="utf-8"), path


def test_the_test_suite_cannot_reach_the_network() -> None:
    with pytest.raises(AssertionError, match="network"):
        socket.getaddrinfo("example.com", 443)
    with socket.socket() as connection, pytest.raises(AssertionError, match="network"):
        connection.connect(("127.0.0.1", 9))


def test_fast_control_character_check_matches_the_exact_rule() -> None:
    """The isprintable() shortcut must not change which text is accepted."""
    for code in range(sys.maxunicode + 1):
        char = chr(code)
        expected = unicodedata.category(char) in {"Cc", "Cs"} and char not in "\n\r\t"
        try:
            TEXT_BLOCK.func(f"a{char}b")
            rejected = False
        except ValueError:
            rejected = True
        assert rejected == expected, hex(code)
