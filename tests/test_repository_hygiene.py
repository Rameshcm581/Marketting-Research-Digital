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
APPROVED_REPORTS = [
    "docs/milestones/MS3_STEP_3_1_COMPLETION_REPORT.md",
    "docs/milestones/MS3_STEP_3_1_HARDENING_REPORT.md",
    "docs/milestones/MS3_STEP_3_1_1_SECURITY_CLOSEOUT_REPORT.md",
]

APPROVED_EXCEPTIONS = [
    "!data/samples/",
    "!.env.example",
    "!src/publishing_research/db/migrations/[0-9][0-9][0-9][0-9]_*.sql",
    *(f"!{name}" for name in SAMPLES),
    f"!{FIXTURE}",
    *(f"!/{name}" for name in APPROVED_REPORTS),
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


def ignored_among(tmp_path: Path, candidates: list[str], *, ignore_case: bool = False) -> set[str]:
    """Ask Git, in a scratch repository holding only this project's .gitignore."""
    assert GIT is not None
    repository = tmp_path / "scratch"
    repository.mkdir()
    shutil.copy(ROOT / ".gitignore", repository)
    environment = {"HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    subprocess.run([GIT, "init", "-q"], cwd=repository, check=True, env=environment)  # noqa: S603
    result = subprocess.run(  # noqa: S603
        [
            GIT,
            "-c",
            f"core.ignorecase={str(ignore_case).lower()}",
            "check-ignore",
            "--no-index",
            "--stdin",
        ],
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


@pytest.mark.parametrize("ignore_case", [False, True], ids=["linux", "macos-windows"])
def test_project_files_stay_trackable(tmp_path: Path, ignore_case: bool) -> None:
    files = project_files()
    assert any(name.endswith("0004_sample_history_override.sql") for name in files)
    assert FIXTURE in files
    names = [*TRACKED, *files]
    assert sorted(ignored_among(tmp_path, names, ignore_case=ignore_case)) == []


@pytest.mark.parametrize("ignore_case", [False, True], ids=["linux", "macos-windows"])
def test_approved_reports_can_be_tracked_on_every_system(tmp_path: Path, ignore_case: bool) -> None:
    assert ignored_among(tmp_path, APPROVED_REPORTS, ignore_case=ignore_case) == set()


# Names that must stay hidden, also right beside the approved reports.
OTHER_REPORTS = [
    "report.pdf", "weekly_report.md", "niche-report.md", "sales_report.md",
    "docs/milestones/customer_report.md", "docs/milestones/research-report.md",
    "docs/milestones/MS3_STEP_3_1_COMPLETION_REPORT_private_report.md",
    "docs/milestones/MS3_UNAPPROVED_report.md", "docs/MS3_STEP_3_1_HARDENING_report.md",
    "docs/milestones/private/MS3_STEP_3_1_HARDENING_report.md",
    "elsewhere/docs/milestones/MS3_STEP_3_1_HARDENING_report.md",
    "reports/MS3_STEP_3_1_COMPLETION_report.md",
]  # fmt: skip


@pytest.mark.parametrize("ignore_case", [False, True], ids=["linux", "macos-windows"])
def test_other_reports_stay_hidden(tmp_path: Path, ignore_case: bool) -> None:
    assert (
        sorted(set(OTHER_REPORTS) - ignored_among(tmp_path, OTHER_REPORTS, ignore_case=ignore_case))
        == []
    )


# The Markdown report rules and the root reports folder, in every kind of lettering.
LETTERING = [
    # lower case
    "client_report.md", "client-report.md", "docs/q3_report.md", "reports/summary.md",
    # upper case
    "CLIENT_REPORT.MD", "CLIENT-REPORT.md", "client_report.MD", "docs/Q3_REPORT.md",
    "REPORTS/summary.md", "REPORTS/notes.bin",
    # mixed case
    "My_Report.md", "Niche-Report.Md", "weekly_rEpOrT.mD", "docs/milestones/Client_Report.md",
    "docs/milestones/MS3_UNAPPROVED_REPORT.md", "docs/milestones/MS3_STEP_3_2_REPORT.md",
    "src/publishing_research/Export-REPORT.md", "Reports/summary.md", "rePORts/deep/er/x.md",
    # the other report formats, which already ignored case
    "Report.PDF", "REPORT.Docx", "report.XLSX", "Page.Html",
]  # fmt: skip


@pytest.mark.parametrize("ignore_case", [False, True], ids=["linux", "macos-windows"])
def test_reports_are_hidden_in_any_lettering(tmp_path: Path, ignore_case: bool) -> None:
    hidden = ignored_among(tmp_path, LETTERING, ignore_case=ignore_case)
    assert sorted(set(LETTERING) - hidden) == []


# Only report files are meant: these merely have "report" in their names.
NOT_REPORTS = [
    "REPORTING.md", "docs/Reporting_Rules.md", "docs/report_format.md", "src/report.py",
    "src/publishing_research/Reports/markdown.py", "src/publishing_research/sales_report.py",
    "docs/REPORTS/index.md", "docs/milestones/MS3_ARCHITECTURE_REVIEW.md",
]  # fmt: skip


@pytest.mark.parametrize("ignore_case", [False, True], ids=["linux", "macos-windows"])
def test_the_report_rules_hide_nothing_else(tmp_path: Path, ignore_case: bool) -> None:
    assert ignored_among(tmp_path, NOT_REPORTS, ignore_case=ignore_case) == set()


def test_an_exception_approves_only_the_exact_name(tmp_path: Path) -> None:
    """Where capital letters matter, a differently lettered copy is another file."""
    copies = [name.lower() for name in APPROVED_REPORTS]
    assert ignored_among(tmp_path, copies) == set(copies)


MILESTONE_DOCUMENTS = [
    "docs/milestones/MS3_ARCHITECTURE_REVIEW.md",
    "docs/milestones/MS3_IMPLEMENTATION_PLAN.md",
    *APPROVED_REPORTS,
]


@pytest.mark.parametrize("ignore_case", [False, True], ids=["linux", "macos-windows"])
def test_the_milestone_documents_exist_and_can_be_tracked(
    tmp_path: Path, ignore_case: bool
) -> None:
    assert [name for name in MILESTONE_DOCUMENTS if not (ROOT / name).is_file()] == []
    assert ignored_among(tmp_path, MILESTONE_DOCUMENTS, ignore_case=ignore_case) == set()


def test_every_report_in_the_milestones_folder_is_approved() -> None:
    found = sorted(
        str(p.relative_to(ROOT))
        for p in (ROOT / "docs" / "milestones").glob("*")
        if p.name.lower().endswith(("_report.md", "-report.md"))
    )
    assert set(found) <= set(APPROVED_REPORTS)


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
