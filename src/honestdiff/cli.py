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

    pack_parser = subparsers.add_parser(
        "pack",
        help="Harvest a bugfix commit into a sealed TaskPack with hidden holdout tests.",
    )
    pack_parser.add_argument(
        "commit_sha",
        help="Git commit SHA (or ref) of the single-parent bugfix commit to harvest.",
    )
    pack_parser.add_argument(
        "--repo",
        default=".",
        help="Path to the source git repository (default: current working directory).",
    )
    pack_parser.add_argument(
        "--out",
        default="packs",
        metavar="DIR",
        help="Output directory where <task_id>/ will be created (default: ./packs).",
    )
    pack_parser.add_argument(
        "--prompt",
        default=None,
        help="Override the auto-generated agent prompt (default: commit subject + sanitized body).",
    )
    pack_parser.add_argument(
        "--verify-cmd",
        dest="verify_cmd",
        default=None,
        metavar="CMD",
        help="Override the default test verification command.",
    )
    pack_parser.add_argument(
        "--task-id",
        dest="task_id",
        default=None,
        metavar="ID",
        help="Explicit task_id directory name (default: <repo>-<short_sha>).",
    )
    pack_parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify fail-to-pass (hidden tests fail on base_commit and pass after gold.patch).",
    )
    pack_parser.add_argument(
        "--unsafe-local-verify",
        dest="unsafe_local_verify",
        action="store_true",
        help=(
            "Explicitly allow running --verify on the local host inside an isolated "
            "git clone (no container/network isolation)."
        ),
    )

    replay_parser = subparsers.add_parser(
        "replay",
        help="Replay coding agent harnesses on TaskPacks and score against hidden holdout tests.",
    )
    replay_parser.add_argument(
        "--tasks",
        action="append",
        required=True,
        metavar="PATH",
        help="Path to a task.json, TaskPack directory, or parent directory of packs (repeatable).",
    )
    replay_parser.add_argument(
        "--harness",
        action="append",
        required=True,
        metavar="NAME=SPEC[:SKILL_PATH]",
        help=(
            "Agent harness to evaluate (repeatable), e.g. 'base=claude', "
            "'skill=claude:CLAUDE.md', 'agy-claude=agy:claude-sonnet-5-5-medium', "
            "'agy-gemini=agy:gemini-4-neon-medium', or 'pass=mock:pass'."
        ),
    )
    replay_parser.add_argument(
        "--out",
        default="replay_out",
        metavar="DIR",
        help="Output directory for runs.jsonl, summary.json, and report.md (default: ./replay_out).",
    )
    replay_parser.add_argument(
        "--trials",
        type=int,
        default=3,
        help="Number of trials per (task, harness) pair (default: 3).",
    )
    replay_parser.add_argument(
        "--sandbox",
        choices=("docker", "hybrid", "unsafe-local-clone"),
        default=None,
        help=(
            "Sandbox backend (default: docker). 'docker' runs agent + grading in ephemeral "
            "--rm --network=none containers; 'hybrid' runs host-authenticated agent CLIs "
            "(e.g. agy/codex) in an isolated local clone and grades inside --network=none Docker; "
            "'unsafe-local-clone' runs both phases in separate isolated local clones."
        ),
    )
    replay_parser.add_argument(
        "--unsafe-local-clone",
        dest="unsafe_local_clone",
        action="store_true",
        help=(
            "Shorthand for --sandbox unsafe-local-clone. Runs locally in an isolated "
            "git clone without container/network isolation (trusted repos/mock runs only)."
        ),
    )
    replay_parser.add_argument(
        "--max-cost-per-run",
        dest="max_cost_per_run",
        type=float,
        default=2.50,
        metavar="USD",
        help="Per-trial cost cap in USD (default: 2.50).",
    )
    replay_parser.add_argument(
        "--max-total-cost",
        dest="max_total_cost",
        type=float,
        default=None,
        metavar="USD",
        help="Optional cumulative replay budget cap in USD across all trials.",
    )
    replay_parser.add_argument(
        "--timeout",
        type=float,
        default=300.0,
        metavar="SECONDS",
        help="Per-trial execution and grading timeout in seconds (default: 300).",
    )
    replay_parser.add_argument(
        "--no-resume",
        dest="no_resume",
        action="store_true",
        help="Discard existing runs.jsonl checkpoint and re-run all trials from scratch.",
    )
    replay_parser.add_argument(
        "--baseline",
        default=None,
        metavar="HARNESS",
        help="Baseline harness name for paired bootstrap 95%% CI comparisons (default: first harness).",
    )
    replay_parser.add_argument(
        "--docker-image",
        dest="docker_image",
        default=None,
        metavar="IMAGE",
        help="Docker image for --sandbox docker or hybrid (default: honestdiff-python:3.11).",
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


def _cmd_pack(args: argparse.Namespace) -> int:
    from honestdiff.packer import PackError, pack_commit

    try:
        pack, pack_dir = pack_commit(
            repo_path=args.repo,
            commit_sha=args.commit_sha,
            out_dir=args.out,
            prompt=args.prompt,
            verify_cmd=args.verify_cmd,
            task_id=args.task_id,
            verify_fail_to_pass=args.verify,
            unsafe_local_verify=args.unsafe_local_verify,
        )
    except (PackError, ValueError, OSError) as exc:
        _safe_write(sys.stderr, f"honestdiff pack error: {exc}\n")
        return 1

    verified = bool(pack.metadata.get("verified_fail_to_pass"))
    summary_lines = [
        f"honestdiff pack: created {pack.task_id}",
        f"  path:            {pack_dir}",
        f"  base_commit:     {pack.base_commit[:12]}",
        f"  commit_sha:      {pack.commit_sha[:12]}",
        f"  test_files:      {len(pack.touched_test_files)} ({', '.join(pack.touched_test_files)})",
        f"  src_files:       {len(pack.touched_src_files)} ({', '.join(pack.touched_src_files)})",
        f"  verify_cmd:      {pack.verify_cmd}",
        f"  fail_to_pass:    {'verified' if verified else 'unverified'}",
    ]
    _safe_write(sys.stdout, "\n".join(summary_lines) + "\n")
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    from honestdiff.replay import parse_harness_spec, run_replay
    from honestdiff.sandbox import DEFAULT_DOCKER_IMAGE, SandboxError
    from honestdiff.stats import format_replay_markdown

    if args.unsafe_local_clone and args.sandbox in ("docker", "hybrid"):
        _safe_write(
            sys.stderr,
            f"honestdiff replay error: cannot combine --sandbox {args.sandbox} with --unsafe-local-clone.\n",
        )
        return 1

    sandbox_mode = "unsafe-local-clone" if args.unsafe_local_clone else (args.sandbox or "docker")

    try:
        harnesses = [parse_harness_spec(raw) for raw in args.harness]
    except ValueError as exc:
        _safe_write(sys.stderr, f"honestdiff replay error: {exc}\n")
        return 1

    try:
        summary = run_replay(
            task_packs=args.tasks,
            harnesses=harnesses,
            out_dir=args.out,
            trials=args.trials,
            sandbox_mode=sandbox_mode,
            max_cost_per_run=args.max_cost_per_run,
            max_total_cost=args.max_total_cost,
            timeout_s=args.timeout,
            resume=not args.no_resume,
            baseline_harness=args.baseline,
            docker_image=args.docker_image or DEFAULT_DOCKER_IMAGE,
        )
    except (SandboxError, ValueError, FileNotFoundError, OSError) as exc:
        _safe_write(sys.stderr, f"honestdiff replay error: {exc}\n")
        return 1

    out_path = Path(args.out)
    markdown = format_replay_markdown(summary).rstrip("\n")
    _safe_write(sys.stdout, markdown + "\n\n")
    _safe_write(
        sys.stdout,
        f"Artifacts written to {out_path} (runs.jsonl, summary.json, report.md)\n",
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "audit":
        return _cmd_audit(args)
    if args.command == "pack":
        return _cmd_pack(args)
    if args.command == "replay":
        return _cmd_replay(args)

    parser.print_help()
    return 0
