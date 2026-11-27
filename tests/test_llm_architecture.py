"""The structure that keeps the gateway the only way out, and migration 0005."""

import ast
import hashlib
import shutil
import tomllib
from pathlib import Path

import pytest

from publishing_research.db.database import Database
from publishing_research.db.migrator import MIGRATIONS_DIR
from publishing_research.errors import DatabaseError
from publishing_research.services.samples import load_samples
from tests.conftest import SAMPLE_FILE
from tests.helpers import dump, make_project
from tests.test_offline_and_security import FORBIDDEN_IMPORTS, SOURCE_ROOT, imported_modules
from tests.test_sample_policy import RELEASED, schema

PACKAGE = "publishing_research"
LLM = SOURCE_ROOT / "llm"
# Beyond the existing list: other ways to reach a network, load code or run programs.
ALSO_FORBIDDEN = {
    "google", "httpx2", "httpcore", "websockets", "grpc", "boto3", "mistralai", "cohere",
    "ollama", "litellm", "langchain", "subprocess", "importlib", "asyncio",
}  # fmt: skip


def modules() -> dict[str, Path]:
    found = {}
    for path in SOURCE_ROOT.rglob("*.py"):
        parts = path.relative_to(SOURCE_ROOT).with_suffix("").parts
        found[".".join(p for p in parts if p != "__init__")] = path
    return found


def importers_of(target: str) -> set[str]:
    full = f"{PACKAGE}.{target}"
    found = set()
    for name, path in modules().items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = set(imported_modules(path))
        for node in ast.walk(tree):  # also "from package import module"
            if isinstance(node, ast.ImportFrom) and node.module:
                names |= {f"{node.module}.{alias.name}" for alias in node.names}
        if any(m == full or m.startswith(f"{full}.") for m in names):
            found.add(name)
    return found


def test_only_the_gateway_uses_the_registry() -> None:
    assert importers_of("llm.registry") == {"llm.gateway"}


def test_only_the_registry_builds_the_fake() -> None:
    assert importers_of("llm.providers.fake") == {"llm.registry"}


def test_only_the_gateway_and_the_registry_know_about_adapters() -> None:
    outside = {
        name for name in importers_of("llm.providers") if not name.startswith("llm.providers")
    }
    assert outside == {"llm.gateway", "llm.registry"}


@pytest.mark.parametrize("method", ["send", "create_adapter"])
def test_only_the_gateway_calls_a_provider(method: str) -> None:
    callers = set()
    for name, path in modules().items():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == method
            ):
                callers.add(name)
    assert callers == {"llm.gateway"}


def test_adapters_see_nothing_but_the_contract() -> None:
    """No database, services, gateway, policy or record access."""
    allowed = (f"{PACKAGE}.domain.llm", f"{PACKAGE}.llm.providers")
    for path in (LLM / "providers").rglob("*.py"):
        for module in imported_modules(path):
            if module.startswith(PACKAGE):
                assert module.startswith(allowed), (path.name, module)
            assert module.split(".")[0] not in {"sqlite3", "os", "pathlib"}, (path.name, module)


def test_nothing_in_the_application_reaches_the_llm_package_yet() -> None:
    """No command can start a model request in this step."""
    outside = {name for name in importers_of("llm") if not name.startswith("llm")}
    assert outside == set()


def test_no_provider_library_or_network_module_is_used() -> None:
    for name, path in modules().items():
        roots = {module.split(".")[0] for module in imported_modules(path)}
        assert not roots & (FORBIDDEN_IMPORTS | ALSO_FORBIDDEN), name


def test_no_dependency_was_added() -> None:
    project = tomllib.loads((SOURCE_ROOT.parent.parent / "pyproject.toml").read_text())
    names = sorted(d.split(">")[0] for d in project["project"]["dependencies"])
    assert names == ["pandas", "pycountry", "pydantic", "pydantic-settings"]
    assert "optional-dependencies" not in project["project"]


def test_the_llm_package_can_be_imported() -> None:
    assert "llm.gateway" in modules()
    assert importers_of("llm.policy") == {"llm.gateway"}


# ---------------------------------------------------------------- migration 0005

RELEASED_NOW = {
    **RELEASED,
    "0004_sample_history_override.sql": "a34a0b11ed09b806",
}


@pytest.mark.parametrize("name", list(RELEASED_NOW))
def test_released_migrations_are_unchanged(name: str) -> None:
    digest = hashlib.sha256((MIGRATIONS_DIR / name).read_bytes()).hexdigest()
    assert digest.startswith(RELEASED_NOW[name])


def test_0005_only_adds_and_changes_no_existing_row(tmp_path: Path) -> None:
    earlier = tmp_path / "scripts"
    earlier.mkdir()
    for name in RELEASED_NOW:
        shutil.copy(MIGRATIONS_DIR / name, earlier)
    path = tmp_path / "upgrade.db"
    old = Database(path, earlier)
    assert old.migrate() == [1, 2, 3, 4]
    load_samples(old, SAMPLE_FILE)
    make_project(old, name="Real")
    before_schema, before_rows = schema(old), dump(old)

    # Only up to 0005, so that this shows what 0005 itself does.
    five = tmp_path / "up-to-0005"
    shutil.copytree(earlier, five)
    shutil.copy(MIGRATIONS_DIR / "0005_llm_governance.sql", five)
    new = Database(path, five)
    with pytest.raises(DatabaseError, match="not up to date"):
        new.check_ready()
    assert new.migrate() == [5]
    assert new.migrate() == []
    new.check_ready()
    after_schema, after_rows = schema(new), dump(new)

    for key, sql in before_schema.items():
        assert after_schema[key] == sql, key
    added = set(after_schema) - set(before_schema)
    assert {name for kind, name in added if kind == "table"} == {
        "llm_evidence_grants", "llm_grant_revocations", "llm_requests",
        "llm_request_evidence", "llm_request_keywords", "llm_request_outcomes",
    }  # fmt: skip
    assert all(name.startswith(("llm_", "idx_llm_")) for _, name in added)
    assert sum(kind == "trigger" for kind, _ in added) == 17
    for table, rows in before_rows.items():
        if table not in ("schema_migrations", "sqlite_sequence"):
            assert after_rows[table] == rows, table
    with new.transaction() as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # Every existing record starts with no permission to be sent.
        assert connection.execute("SELECT count(*) FROM llm_evidence_grants").fetchone()[0] == 0
    # Code from before 0005 refuses the upgraded database.
    with pytest.raises(DatabaseError, match="newer"):
        Database(path, earlier).check_ready()


def test_the_llm_tables_have_no_place_for_a_key(database: Database) -> None:
    with database.transaction() as connection:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'llm_%' AND type = 'table'"
            )
        ]
        columns = {
            row[1] for table in tables for row in connection.execute(f"PRAGMA table_info({table})")
        }
    assert not [c for c in columns if "key" in c and c != "keyword_id"]
    assert not [c for c in columns if "secret" in c or c == "token"]
