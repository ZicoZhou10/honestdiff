from __future__ import annotations

import argparse
import io
import json
import os
import stat
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from honestdiff.auditor import audit_repo
from honestdiff.git_diff import GitDiffError, NotAGitRepositoryError


def _get_version() -> str:
    try:
        import honestdiff

        return str(getattr(honestdiff, "__version__", "0.1.0"))
    except Exception:
        return "0.1.0"


def _safe_write(stream: TextIO, text: str) -> None:
    if not text:
        return
    try:
        stream.write(text)
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "utf-8"
        stream.write(text.encode(enc, errors="replace").decode(enc, errors="replace"))


def _read_stdin_nonblocking(timeout_s: float = 0.2) -> str:
    """Read optional hook JSON from stdin without hanging on TTY or silent pipes."""
    stdin = sys.stdin
    if stdin is None:
        return ""
    try:
        if stdin.isatty():
            return ""
    except Exception:
        return ""

    # In-memory streams (e.g., io.StringIO in tests) can be read immediately.
    try:
        fd = stdin.fileno()
    except (io.UnsupportedOperation, AttributeError, ValueError):
        try:
            return stdin.read()
        except Exception:
            return ""

    # Regular redirected files can be read immediately without waiting.
    try:
        mode = os.fstat(fd).st_mode
        if stat.S_ISREG(mode):
            return stdin.read()
    except OSError:
        pass

    # For pipes or character devices, guard against an unclosed silent pipe.
    if os.name != "nt":
        try:
            import select

            ready, _, _ = select.select([fd], [], [], timeout_s)
            if not ready:
                return ""
            return stdin.read()
        except Exception:
            pass

    chunks: list[str] = []

    def _reader() -> None:
        try:
            chunks.append(stdin.read())
        except Exception:
            pass

    worker = threading.Thread(target=_reader, daemon=True)
    worker.start()
    worker.join(timeout=timeout_s)
    return "".join(chunks)


def _read_claude_hook_payload() -> dict[str, object]:
    raw = _read_stdin_nonblocking().strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="honestdiff",
        description=(
            "Catch AI coding agents silently weakening or bypassing Python tests in git diffs."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {_get_version()}",
    )

    subparsers = parser.add_subparsers(dest="command")

    audit_parser = subparsers.add_parser(
        "audit",
        help="Audit Python test changes in a git diff.",
    )
    audit_parser.add_argument(
        "--repo",
        default=None,
        help="Path to the git repository (defaults to current working directory).",
    )
    scope_group = audit_parser.add_mutually_exclusive_group()
    scope_group.add_argument(
        "--staged",
        action="store_true",
        help="Audit staged index changes (`git diff --cached`).",
    )
    scope_group.add_argument(
        "--range",
        dest="commit_range",
        default=None,
        metavar="BASE..HEAD",
        help="Audit a git commit range (e.g. main..HEAD or base...head).",
    )
    audit_parser.add_argument(
        "--format",
        dest="output_format",
        choices=("text", "json", "github"),
        default="text",
        help="Output format (default: text).",
    )
    audit_parser.add_argument(
        "--claude-hook",
        action="store_true",
        help=(
            "Claude Code Stop hook mode: optionally reads hook JSON from stdin, "
            "prints corrective feedback to stderr on blocking findings, and exits 2."
        ),
    )
    audit_parser.add_argument(
        "--strict",
        action="store_true",
        help="Also block (exit 2) on MEDIUM-severity findings.",
    )
    audit_parser.add_argument(
        "--exclude",
        action="append",
        default=None,
        metavar="GLOB",
        help="Glob pattern of repo-relative paths to exclude (repeatable).",
    )

    subparsers.add_parser(
        "pack",
        help="Build a sealed bugfix benchmark pack with hidden holdout tests (Week 2).",
    )
    subparsers.add_parser(
        "replay",
        help="Replay an agent on a sealed bugfix pack in ephemeral Docker (Week 2).",
    )
    return parser


def _cmd_audit(args: argparse.Namespace) -> int:
    repo_path = args.repo
    if args.claude_hook:
        payload = _read_claude_hook_payload()
        if repo_path is None:
            cwd = payload.get("cwd")
            if isinstance(cwd, str) and cwd and Path(cwd).exists():
                repo_path = cwd
    if repo_path is None:
        repo_path = "."

    try:
        report = audit_repo(
            repo_path=repo_path,
            staged=args.staged,
            commit_range=args.commit_range,
            strict=args.strict,
            exclude_globs=args.exclude,
        )
    except NotAGitRepositoryError as exc:
        if args.claude_hook:
            # Do not break Claude Code Stop hooks when invoked outside a git repository.
            return 0
        _safe_write(sys.stderr, f"honestdiff error: {exc}\n")
        return 1
    except GitDiffError as exc:
        _safe_write(sys.stderr, f"honestdiff error: {exc}\n")
        return 1

    if args.claude_hook:
        if report.exit_code != 0:
            feedback = report.format_claude_hook_stderr().rstrip("\n")
            if feedback:
                _safe_write(sys.stderr, feedback + "\n")
        return report.exit_code

    if args.output_format == "json":
        _safe_write(sys.stdout, json.dumps(report.to_dict(), indent=2) + "\n")
    elif args.output_format == "github":
        annotations = report.format_github_annotations().rstrip("\n")
        if annotations:
            _safe_write(sys.stdout, annotations + "\n")
    else:
        text = report.format_text().rstrip("\n")
        if text:
            _safe_write(sys.stdout, text + "\n")

    return report.exit_code


def _cmd_pack() -> int:
    _safe_write(
        sys.stdout,
        (
            "honestdiff pack (roadmap — Week 2): not yet implemented.\n"
            "Will package real bugfix commits with hidden holdout test suites for reproducible agent evaluation.\n"
        ),
    )
    return 0


def _cmd_replay() -> int:
    _safe_write(
        sys.stdout,
        (
            "honestdiff replay (roadmap — Week 2): not yet implemented.\n"
            "Will replay coding agents against sealed bugfix packs inside ephemeral Docker (--network=none).\n"
        ),
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "audit":
        return _cmd_audit(args)
    if args.command == "pack":
        return _cmd_pack()
    if args.command == "replay":
        return _cmd_replay()

    parser.print_help()
    return 0
