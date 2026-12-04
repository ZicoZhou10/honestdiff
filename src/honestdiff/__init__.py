"""honestdiff — zero-dependency AST test-integrity auditor for git diffs."""

from __future__ import annotations

from .ast_rules import audit_file_snapshots
from .models import AuditReport, FileSnapshot, Finding, Severity
from .test_files import is_test_file

__version__ = "0.1.0"

__all__ = [
    "AuditReport",
    "FileSnapshot",
    "Finding",
    "Severity",
    "__version__",
    "audit_file_snapshots",
    "is_test_file",
]
