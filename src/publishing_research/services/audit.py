"""Audit stored records on a temporary copy. Nothing is ever written to the original."""

import tempfile
from dataclasses import dataclass
from pathlib import Path

from publishing_research.db.audit import read_audit_data
from publishing_research.db.snapshot import copy_database
from publishing_research.domain.audit import Finding, audit, is_claimed_search_volume


@dataclass(frozen=True)
class AuditReport:
    schema_versions: tuple[int, ...]
    real_projects: int
    sample_projects: int
    metric_records: int
    search_volume_records: int
    import_batches: int
    findings: tuple[Finding, ...]


def audit_database(path: Path) -> AuditReport:
    # The folder is readable by this user only, and is removed afterwards.
    with tempfile.TemporaryDirectory(prefix="pr-audit-") as folder:
        data = read_audit_data(copy_database(path, Path(folder)))
    samples = sum(p.is_sample for p in data.projects.values())
    return AuditReport(
        data.schema_versions,
        len(data.projects) - samples,
        samples,
        len(data.metrics),
        sum(is_claimed_search_volume(m) for m in data.metrics),
        len(data.batches),
        audit(data),
    )
