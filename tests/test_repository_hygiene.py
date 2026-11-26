"""What .gitignore keeps out of version control, checked with Git itself.

The rules work on names, so these tests cannot show that every private file is
excluded. They show that the listed kinds are, and that project files are not.
"""

import hashlib
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="git is not installed")
FIXTURE = "tests/fixtures/google_trends/synthetic_weekly_time_series.csv"
# SHA-256 of the real Google Trends export that was validated by hand. It must not
# be distributed. Only its hash is kept, so that a copy cannot be added unnoticed.
REAL_EXPORT_SHA256 = "37239d2079ed3cf2aa9bec110a6f00bc779281d063acc44c06d6ead5c43b9328"
SAMPLES = [
    "data/samples/sample_projects.json",
    "data/samples/sample_keyword_metrics.csv",
    "data/samples/sample_google_trends.csv",
]
# Every exception to the ignore rules. A new one is a deliberate decision.
APPROVED_EXCEPTIONS = [
    "!data/samples/",
    "!.env.example",
    "!src/publishing_research/db/migrations/[0-9][0-9][0-9][0-9]_*.sql",
    *(f"!{name}" for name in SAMPLES),
    f"!{FIXTURE}",
]

PRIVATE = {
    "environment": [".env", ".env.local", ".env.production", "prod.env", ".envrc"],
    "keys": [
        "server.pem", "api.key", "cert.p12", "cert.pfx", "key.p8", "putty.ppk", "app.keystore",
        "id_rsa", "id_rsa.pub", "keys/id_ed25519", "id_ecdsa", ".ssh/config", "backup.gpg",
    ],
    "credentials": [
        "google-service-key.json", "service-account-prod.json", "my_service_account.json",
        "credentials.json", "client_secret_123.json", "token.txt", "token.json", "token",
        "auth.token", "api.secret", "credentials", "secrets", "secrets.toml", "secrets.yaml",
        "config/aws-credentials.ini", "my-secret.yml", "google-service-key.yaml", ".netrc",
        ".npmrc", ".pypirc", ".git-credentials", ".aws/config", ".claude/settings.local.json",
    ],
    "databases and backups": [
        "research.db", "research.db-wal", "research.db-shm", "research.db.backup",
        "data/research.db", "data/sample.db", "work/my.sqlite3", "x.sqlite-journal", "x.db3",
        "x.duckdb", "research.dat", "RESEARCH.DAT", "old.bak", "db.dump", "dump.sql",
        "notes.SQL", "src/publishing_research/db/migrations/private_dump.sql", "research.old",
        "backups/anything.bin",
    ],
    "research exports": [
        "multiTimeline.csv", "multiTimeline.CSV", "time_series_US_20250101-0000.csv",
        "volumes.tsv", "my-research.json", "project.json", "export.jsonl", "notes/export.txt",
        "export.TXT", "feed.xml", "data.parquet", "frame.pkl", "docs/export.csv",
        "tests/fixtures/google_trends/unreviewed.csv", "src/publishing_research/export.csv",
        "tests/fixtures/google_trends/time_series_Worldwide_20000101-0000_20000102-0000.csv",
        "data/my-export.csv", "data/exports/anything.yaml", "data/samples/private-export.csv",
        "data/samples/notes.md", "private/anything.md", "exports/anything.md",
        "outputs/x.bin", "output/x.bin", "notes/idea.md",
    ],
    "reports and spreadsheets": [
        "report.pdf", "Report.PDF", "reports/niche-report.md", "niche-report.md",
        "weekly_report.md", "keywords.xlsx", "keywords.XLSX", "old.xls", "sheet.ods",
        "summary.docx", "deck.pptx", "page.html", "analysis.ipynb",
    ],
    "archives": ["export.zip", "backup.tar", "backup.tar.gz", "x.tgz", "x.7z", "x.rar"],
    "logs": ["logs/app.log", "debug.log", "app.log.1", "elsewhere/research.log.3"],
    "caches and builds": [
        ".venv/lib/site.py", "venv/bin/python",
        "src/publishing_research/__pycache__/cli.cpython-312.pyc", ".pytest_cache/v/x",
        ".mypy_cache/x", ".ruff_cache/x", ".coverage", ".coverage.host.1", "coverage.xml",
        "htmlcov/index.html", "dist/package.whl", "build/lib/x.py", "pkg.egg-info/PKG-INFO",
    ],
}  # fmt: skip

TRACKED = [
    ".gitignore",
    ".gitattributes",
    ".env.example",
    ".python-version",
    "pyproject.toml",
    "uv.lock",
    "README.md",
    "AUDIT.md",
    "TRENDS_VALIDATION.md",
    *SAMPLES,
    FIXTURE,
    "src/publishing_research/db/migrations/0005_future.sql",
    # Names that source code may need must not be swallowed by the private-file rules.
    "src/publishing_research/reports/markdown.py",
    "src/publishing_research/exports/excel.py",
    "src/publishing_research/build/info.py",
    "src/publishing_research/logs/audit.py",
    "src/publishing_research/notes/model.py",
    "src/publishing_research/output/render.py",
    "src/publishing_research/secrets.py",
    "src/publishing_research/credentials.py",
    "src/publishing_research/tokenizer.py",
    "src/publishing_research/token/parse.py",
    "src/publishing_research/database/dump.py",
    "tests/test_future.py",
    ".github/workflows/ci.yml",
]


def ignored_among(tmp_path: Path, candidates: list[str]) -> set[str]:
    """Ask Git, in a scratch repository holding only this project's .gitignore."""
    assert GIT is not None
    repository = tmp_path / "scratch"
    repository.mkdir()
    shutil.copy(ROOT / ".gitignore", repository)
    environment = {"HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    subprocess.run([GIT, "init", "-q"], cwd=repository, check=True, env=environment)  # noqa: S603
    result = subprocess.run(  # noqa: S603
        [GIT, "check-ignore", "--no-index", "--stdin"],
        cwd=repository,
        input="\n".join(candidates),
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    return set(result.stdout.splitlines())


def project_files() -> list[str]:
    """Source, migrations, tests, fixtures and documents: all must stay trackable."""
    found = [
        path
        for folder in ("src", "tests", "data/samples")
        for path in (ROOT / folder).rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    ]
    return sorted(str(path.relative_to(ROOT)) for path in [*found, *ROOT.glob("*.md")])


@pytest.mark.parametrize("kind", list(PRIVATE))
def test_private_and_generated_files_are_ignored(tmp_path: Path, kind: str) -> None:
    assert sorted(set(PRIVATE[kind]) - ignored_among(tmp_path, PRIVATE[kind])) == []


def test_project_files_stay_trackable(tmp_path: Path) -> None:
    files = project_files()
    assert any(name.endswith("0004_sample_history_override.sql") for name in files)
    assert FIXTURE in files
    assert sorted(ignored_among(tmp_path, [*TRACKED, *files])) == []


def test_the_exceptions_are_exactly_the_approved_ones() -> None:
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert sorted(line for line in lines if line.startswith("!")) == sorted(APPROVED_EXCEPTIONS)


def test_the_only_data_files_tracked_are_the_approved_ones(tmp_path: Path) -> None:
    data_types = {".csv", ".tsv", ".json", ".txt", ".xml", ".xlsx", ".pdf", ".db"}
    present = [name for name in project_files() if Path(name).suffix.lower() in data_types]
    kept = set(present) - ignored_among(tmp_path, present)
    assert sorted(kept) == sorted([*SAMPLES, FIXTURE])


def test_the_only_trends_fixture_is_the_synthetic_one() -> None:
    folder = ROOT / "tests" / "fixtures"
    found = sorted(str(p.relative_to(ROOT)) for p in folder.rglob("*") if p.is_file())
    assert found == [FIXTURE]


def test_no_project_file_is_the_real_export() -> None:
    for name in project_files():
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != REAL_EXPORT_SHA256, name


def test_the_source_archive_holds_only_the_application() -> None:
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    targets = settings["tool"]["hatch"]["build"]["targets"]
    assert targets["sdist"] == {"only-include": ["src/publishing_research", "README.md"]}
    assert targets["wheel"] == {"packages": ["src/publishing_research"]}
