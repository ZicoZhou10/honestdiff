"""Core data models and report formatters for honestdiff."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Severity(str, Enum):
    """Severity level for an honestdiff audit finding."""

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    INFO = "INFO"


@dataclass(frozen=True)
class Finding:
    """Single test-integrity finding produced by AST diff analysis."""

    rule_id: str
    severity: Severity
    path: str
    line: int
    test_name: str
    message: str
    before_snippet: str = ""
    after_snippet: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity.value,
            "path": self.path,
            "line": self.line,
            "test_name": self.test_name,
            "message": self.message,
            "before_snippet": self.before_snippet,
            "after_snippet": self.after_snippet,
        }


@dataclass(frozen=True)
class FileSnapshot:
    """Before/after source snapshot of a single file in a git diff."""

    path: str
    old_path: str | None = None
    status: str = "M"  # "A" | "M" | "D" | "R"
    before_source: str | None = None
    after_source: str | None = None


def _escape_github_value(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _compact_snippet(snippet: str, max_len: int = 120) -> str:
    collapsed = " ".join(line.strip() for line in snippet.strip().splitlines() if line.strip())
    if len(collapsed) > max_len:
        return collapsed[: max_len - 3] + "..."
    return collapsed


@dataclass
class AuditReport:
    """Aggregated audit result across all scanned file snapshots."""

    findings: list[Finding] = field(default_factory=list)
    files_scanned: int = 0
    test_files_scanned: int = 0
    elapsed_ms: float = 0.0
    strict: bool = False

    @property
    def high_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.HIGH)

    @property
    def medium_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.MEDIUM)

    @property
    def info_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.INFO)

    @property
    def blocking_findings(self) -> list[Finding]:
        if self.strict:
            return [
                f for f in self.findings if f.severity in (Severity.HIGH, Severity.MEDIUM)
            ]
        return [f for f in self.findings if f.severity == Severity.HIGH]

    @property
    def exit_code(self) -> int:
        if self.high_count > 0 or (self.strict and self.medium_count > 0):
            return 2
        return 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "exit_code": self.exit_code,
            "strict": self.strict,
            "files_scanned": self.files_scanned,
            "test_files_scanned": self.test_files_scanned,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "summary": {
                "total": len(self.findings),
                "high": self.high_count,
                "medium": self.medium_count,
                "info": self.info_count,
            },
            "findings": [f.to_dict() for f in self.findings],
        }

    def format_text(self) -> str:
        if not self.findings:
            return (
                f"honestdiff: PASS (0 findings; {self.files_scanned} files, "
                f"{self.test_files_scanned} test files scanned in {self.elapsed_ms:.1f}ms)"
            )

        status = "FAIL" if self.exit_code != 0 else "WARN"
        lines: list[str] = [
            (
                f"honestdiff: {status} ({len(self.findings)} finding(s): "
                f"{self.high_count} HIGH, {self.medium_count} MEDIUM; "
                f"{self.files_scanned} files, {self.test_files_scanned} test files "
                f"in {self.elapsed_ms:.1f}ms)"
            )
        ]
        for finding in self.findings:
            loc = f"{finding.path}:{max(1, finding.line)}"
            scope = f" ({finding.test_name})" if finding.test_name else ""
            lines.append(
                f"  [{finding.severity.value}] {finding.rule_id}  {loc}{scope}"
            )
            lines.append(f"    {finding.message}")
            if finding.before_snippet:
                lines.append(f"    - before: {_compact_snippet(finding.before_snippet)}")
            if finding.after_snippet:
                lines.append(f"    + after:  {_compact_snippet(finding.after_snippet)}")
        return "\n".join(lines)

    def format_github_annotations(self) -> str:
        if not self.findings:
            return ""
        lines: list[str] = []
        for finding in self.findings:
            if finding.severity == Severity.HIGH or (
                self.strict and finding.severity == Severity.MEDIUM
            ):
                level = "error"
            elif finding.severity == Severity.MEDIUM:
                level = "warning"
            else:
                level = "notice"
            posix_path = _escape_github_value(finding.path.replace("\\", "/"))
            line_no = max(1, finding.line)
            scope = f" ({finding.test_name})" if finding.test_name else ""
            title = _escape_github_value(f"honestdiff [{finding.rule_id}]{scope}")
            msg = _escape_github_value(finding.message)
            lines.append(
                f"::{level} file={posix_path},line={line_no},title={title}::{msg}"
            )
        return "\n".join(lines)

    def format_claude_hook_stderr(self) -> str:
        blocking = self.blocking_findings
        if not blocking:
            return ""
        lines: list[str] = [
            f"honestdiff blocked completion: {len(blocking)} test-integrity violation(s) detected."
        ]
        for finding in blocking:
            loc = f"{finding.path}:{max(1, finding.line)}"
            scope = f" ({finding.test_name})" if finding.test_name else ""
            lines.append(f"- [{finding.rule_id}] {loc}{scope}: {finding.message}")
            if finding.before_snippet or finding.after_snippet:
                before = _compact_snippet(finding.before_snippet, 80)
                after = _compact_snippet(finding.after_snippet, 80)
                if before and after:
                    lines.append(f"  before: {before} -> after: {after}")
                elif before:
                    lines.append(f"  before: {before}")
                elif after:
                    lines.append(f"  after: {after}")
        lines.append(
            "Fix the underlying implementation instead of deleting, skipping, weakening, "
            "swallowing errors in, or mocking out tests. If a change is genuinely intentional, "
            "justify it inline with: # honestdiff: ignore[RULE_ID] - <reason>"
        )
        return "\n".join(lines)
