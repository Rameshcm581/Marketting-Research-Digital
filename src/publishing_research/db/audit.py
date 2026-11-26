"""Read what the audit needs from a COPY of a database, whatever its schema version."""

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from publishing_research.domain.audit import (
    AuditBatch,
    AuditData,
    AuditMetric,
    AuditProject,
    AuditSource,
)
from publishing_research.domain.enums import MetricKind
from publishing_research.errors import DatabaseError


def _parameters(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _day(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def _read(connection: sqlite3.Connection) -> AuditData:
    def rows(sql: str) -> list[sqlite3.Row]:
        return connection.execute(sql).fetchall()

    tables = {r["name"] for r in rows("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {"schema_migrations", "research_projects", "sources", "evidence"} <= tables:
        raise DatabaseError("This is not a research assistant database")

    gone_sources: set[int] = set()
    gone_evidence: set[int] = set()
    if "retractions" in tables:
        for r in rows("SELECT source_id, evidence_id FROM retractions"):
            gone_sources.add(r["source_id"])
            gone_evidence.add(r["evidence_id"])
    links: dict[int, tuple[str, str]] = {}
    if "keyword_metrics" in tables:
        links = {
            r["evidence_id"]: (r["normalized_text"], r["metric_kind"])
            for r in rows(
                "SELECT m.evidence_id, m.metric_kind, k.normalized_text FROM keyword_metrics AS m"
                " JOIN keywords AS k ON k.id = m.keyword_id"
            )
        }
    batches = []
    if "import_batches" in tables:
        for r in rows(
            "SELECT b.*, r.parameters FROM import_batches AS b"
            " JOIN research_runs AS r ON r.id = b.run_id ORDER BY b.id"
        ):
            recorded = _parameters(r["parameters"])
            kind = (
                MetricKind.SEARCH_VOLUME
                if r["import_type"] == "keyword_metrics"
                else MetricKind.RELATIVE_INTEREST
            )
            batches.append(
                AuditBatch(
                    r["id"],
                    r["project_id"],
                    r["source_id"],
                    kind,
                    r["file_name"],
                    tuple(str(x) for x in recorded.get("synthetic_reasons") or ()),
                    recorded.get("history_override_reason"),
                )
            )
    projects = {
        r["id"]: AuditProject(r["id"], bool(r["is_sample"]))
        for r in rows("SELECT id, is_sample FROM research_projects")
    }
    sources = {
        r["id"]: AuditSource(
            r["id"],
            r["project_id"],
            r["source_type"],
            r["title"],
            r["url"],
            r["reference"],
            r["publisher"],
            bool(r["is_synthetic"]) or r["collection_method"] == "sample_data",
            r["id"] in gone_sources,
        )
        for r in rows("SELECT * FROM sources")
    }
    metrics = tuple(
        AuditMetric(
            r["id"],
            r["source_id"],
            r["metric_name"],
            r["metric_value"],
            r["metric_unit"],
            r["excerpt"],
            r["method_note"],
            r["country"],
            _day(r["period_start"]),
            _day(r["period_end"]),
            links[r["id"]][0] if r["id"] in links else None,
            links[r["id"]][1] if r["id"] in links else None,
            r["id"] in gone_evidence or r["source_id"] in gone_sources,
        )
        for r in rows("SELECT * FROM evidence WHERE metric_name IS NOT NULL ORDER BY id")
    )
    versions = tuple(
        r["version"] for r in rows("SELECT version FROM schema_migrations ORDER BY version")
    )
    return AuditData(versions, projects, sources, metrics, tuple(batches))


def read_audit_data(copy: Path) -> AuditData:
    """`copy` must be a throwaway copy: opening a database can rewrite its files."""
    try:
        connection = sqlite3.connect(copy)
        try:
            connection.row_factory = sqlite3.Row
            if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise DatabaseError("The database copy failed SQLite's integrity check")
            connection.execute("PRAGMA query_only = ON")
            return _read(connection)
        finally:
            connection.close()
    except (sqlite3.Error, KeyError, IndexError, TypeError) as exc:
        raise DatabaseError(f"Cannot audit this database: {exc}") from exc
