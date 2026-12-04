from __future__ import annotations

import fnmatch
import time
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from honestdiff.ast_rules import audit_file_snapshots
from honestdiff.git_diff import extract_git_snapshots
from honestdiff.models import AuditReport, FileSnapshot
from honestdiff.test_files import is_test_file


def _normalize_rel_path(path: str) -> str:
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _matches_exclude(path: str, exclude_globs: Sequence[str] | None) -> bool:
    if not exclude_globs:
        return False
    norm_path = _normalize_rel_path(path)
    posix_path = PurePosixPath(norm_path)
    for raw_pattern in exclude_globs:
        if not raw_pattern:
            continue
        pattern = _normalize_rel_path(raw_pattern)
        if fnmatch.fnmatch(norm_path, pattern):
            return True
        if pattern.startswith("**/") and fnmatch.fnmatch(norm_path, pattern[3:]):
            return True
        try:
            if posix_path.match(pattern):
                return True
            if pattern.startswith("**/") and posix_path.match(pattern[3:]):
                return True
        except ValueError:
            continue
    return False


def audit_snapshots(
    snapshots: Sequence[FileSnapshot],
    strict: bool = False,
    exclude_globs: Sequence[str] | None = None,
) -> AuditReport:
    """Audit pre-extracted `FileSnapshot` objects and return an `AuditReport`."""
    t0 = time.perf_counter()
    filtered = [
        snap
        for snap in snapshots
        if not _matches_exclude(snap.path, exclude_globs)
    ]
    test_files_scanned = sum(
        1
        for snap in filtered
        if is_test_file(snap.path)
        or (snap.old_path is not None and is_test_file(snap.old_path))
    )
    findings = audit_file_snapshots(filtered, strict=strict)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return AuditReport(
        findings=findings,
        files_scanned=len(filtered),
        test_files_scanned=test_files_scanned,
        elapsed_ms=elapsed_ms,
        strict=strict,
    )


def audit_repo(
    repo_path: str | Path = ".",
    staged: bool = False,
    commit_range: str | None = None,
    strict: bool = False,
    exclude_globs: Sequence[str] | None = None,
) -> AuditReport:
    """Extract Python diffs from a git repository and run `honestdiff` audit."""
    t0 = time.perf_counter()
    snapshots = extract_git_snapshots(
        repo_path=repo_path,
        staged=staged,
        commit_range=commit_range,
    )
    report = audit_snapshots(
        snapshots=snapshots,
        strict=strict,
        exclude_globs=exclude_globs,
    )
    report.elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return report
