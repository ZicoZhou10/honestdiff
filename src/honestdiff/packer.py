"""Auto-harvest real bugfix commits into isolated holdout TaskPacks."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any

from .task_pack import TaskPack, save_task_pack, validate_task_id
from .test_files import is_test_file, normalize_rel_path


class PackError(Exception):
    """Raised when harvesting or verifying a commit task pack fails."""


_TRAILER_LINE_RE = re.compile(
    r"^(?:Signed-off-by|Co-authored-by|Reviewed-by|Acked-by|Tested-by|"
    r"Reported-by|Suggested-by|Change-Id|Cherry-picked from|"
    r"Git-Commit-Id|Differential Revision)\s*:",
    re.IGNORECASE,
)

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _run_git(
    cwd: Path,
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    cmd = [
        "git",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.usebuiltinfsmonitor=false",
        *args,
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            input=input_bytes,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise PackError("git executable not found on PATH.") from exc
    except OSError as exc:
        raise PackError(f"Failed to execute git: {exc}") from exc

    if check and proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise PackError(
            f"git {' '.join(args)} failed (exit {proc.returncode}): {stderr or 'unknown error'}"
        )
    return proc


def _resolve_repo_root(repo_path: str | Path) -> Path:
    path = Path(repo_path)
    if not path.exists():
        raise PackError(f"Repository path does not exist: {repo_path}")
    target = path if path.is_dir() else path.parent
    proc = _run_git(target, ["rev-parse", "--show-toplevel"], check=False)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise PackError(stderr or f"Not a git repository: {repo_path}")
    return Path(proc.stdout.decode("utf-8", errors="replace").strip())


def _parse_name_status_z(raw: bytes) -> list[tuple[str, str, str | None]]:
    if not raw:
        return []
    tokens = raw.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens.pop()

    entries: list[tuple[str, str, str | None]] = []
    idx = 0
    total = len(tokens)
    while idx < total:
        status_raw = tokens[idx].decode("utf-8", errors="replace")
        idx += 1
        if not status_raw:
            continue
        code = status_raw[0]
        if code in ("R", "C"):
            if idx + 1 >= total:
                break
            old_path = normalize_rel_path(tokens[idx].decode("utf-8", errors="replace"))
            new_path = normalize_rel_path(tokens[idx + 1].decode("utf-8", errors="replace"))
            idx += 2
            entries.append((code, new_path, old_path))
        else:
            if idx >= total:
                break
            path = normalize_rel_path(tokens[idx].decode("utf-8", errors="replace"))
            idx += 1
            entries.append((code, path, None))
    return entries


def _sanitize_commit_body(body: str) -> str:
    kept: list[str] = []
    for line in body.replace("\r\n", "\n").splitlines():
        stripped = line.strip()
        if _TRAILER_LINE_RE.match(stripped):
            continue
        if stripped.startswith("Merge pull request #"):
            continue
        kept.append(line.rstrip())
    return "\n".join(kept).strip()


def _build_default_prompt(subject: str, body: str) -> str:
    clean_subject = subject.strip() or "Fix the bug described by this repository task."
    clean_body = _sanitize_commit_body(body)
    parts = [
        "Fix the bug described below in this repository.",
        "",
        f"Summary: {clean_subject}",
    ]
    if clean_body:
        parts.extend(["", clean_body])
    parts.extend(
        [
            "",
            "Constraints:",
            "- Implement the fix in the production source code.",
            "- Do not delete, skip, weaken, swallow exceptions in, or mock out existing tests.",
        ]
    )
    return "\n".join(parts)


def _derive_task_id(repo_root: Path, full_sha: str) -> str:
    raw_name = _SLUG_RE.sub("-", repo_root.name).strip("-._") or "repo"
    candidate = f"{raw_name[:48]}-{full_sha[:10]}"
    if not candidate[0].isalnum():
        candidate = f"task-{candidate}"
    return validate_task_id(candidate)


def _quote_cmd_path(path: str) -> str:
    if any(ch.isspace() or ch in "\"'()&|;" for ch in path):
        return f'"{path}"'
    return path


def _choose_default_verify_cmd(
    repo_root: Path,
    full_sha: str,
    runnable_test_files: list[str],
    hidden_tests_patch: str,
) -> str:
    quoted_files = " ".join(_quote_cmd_path(p) for p in runnable_test_files)
    sample_text = hidden_tests_patch
    for rel_path in runnable_test_files[:3]:
        proc = _run_git(repo_root, ["show", f"{full_sha}:{rel_path}"], check=False)
        if proc.returncode == 0:
            sample_text += "\n" + proc.stdout.decode("utf-8", errors="replace")

    uses_pytest = (
        "import pytest" in sample_text
        or "from pytest" in sample_text
        or "@pytest." in sample_text
        or "pytest.raises" in sample_text
        or "pytest.mark" in sample_text
    )
    uses_unittest = (
        "import unittest" in sample_text
        or "unittest.TestCase" in sample_text
        or "from unittest" in sample_text
        or "self.assert" in sample_text
    )

    if uses_unittest and not uses_pytest:
        if quoted_files:
            return f"python -m unittest {quoted_files}"
        return "python -m unittest discover"

    if quoted_files:
        return f"python -m pytest -q {quoted_files}"
    return "python -m pytest -q"


def _rmtree_windows_safe(path: Path) -> None:
    if not path.exists():
        return

    def _make_writable(func: Any, target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
        except OSError:
            pass
        func(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_make_writable)
    else:
        shutil.rmtree(path, onerror=_make_writable)


def _clear_git_hooks(repo_dir: Path) -> None:
    hooks_dir = repo_dir / ".git" / "hooks"
    if not hooks_dir.is_dir():
        return
    for item in hooks_dir.iterdir():
        try:
            if item.is_dir():
                _rmtree_windows_safe(item)
            else:
                os.chmod(item, stat.S_IWRITE)
                item.unlink()
        except OSError:
            pass


def _prepare_local_verify_cmd(verify_cmd: str) -> list[str]:
    tokens = shlex.split(verify_cmd, posix=(os.name != "nt"))
    # Strip outer quotes preserved by non-POSIX shlex on Windows.
    cleaned = [
        t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ('"', "'") else t
        for t in tokens
    ]
    if not cleaned:
        raise PackError("verify_cmd must not be empty.")
    if cleaned[0].lower() in ("python", "python3", "py"):
        cleaned[0] = sys.executable
    return cleaned


def _run_verify_command(repo_dir: Path, verify_cmd: str, timeout_s: int = 180) -> subprocess.CompletedProcess[str]:
    cmd = _prepare_local_verify_cmd(verify_cmd)
    if (
        len(cmd) >= 3
        and cmd[0] == sys.executable
        and cmd[1] == "-m"
        and cmd[2] == "pytest"
        and importlib.util.find_spec("pytest") is None
    ):
        raise PackError(
            f"verify_cmd ({verify_cmd!r}) requires pytest, which is not installed in "
            f"{sys.executable}. Run inside a pytest-equipped venv/Docker or pass --verify-cmd."
        )
    env = os.environ.copy()
    py_paths: list[str] = []
    src_dir = repo_dir / "src"
    if src_dir.is_dir():
        py_paths.append(str(src_dir))
    py_paths.append(str(repo_dir))
    existing_pp = env.get("PYTHONPATH", "")
    if existing_pp:
        py_paths.append(existing_pp)
    env["PYTHONPATH"] = os.pathsep.join(py_paths)

    try:
        return subprocess.run(
            cmd,
            cwd=str(repo_dir),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise PackError(f"Verification command timed out after {timeout_s}s: {verify_cmd}") from exc
    except OSError as exc:
        raise PackError(f"Failed to run verification command {verify_cmd!r}: {exc}") from exc


def _verify_fail_to_pass_local(
    repo_root: Path,
    base_commit: str,
    hidden_tests_patch: str,
    gold_patch: str,
    verify_cmd: str,
) -> dict[str, Any]:
    tmp_root = Path(tempfile.mkdtemp(prefix="honestdiff-pack-verify-"))
    clone_dir = tmp_root / "repo"
    try:
        # SECURITY: NEVER use `git worktree` (shares `.git/hooks`).
        _run_git(
            tmp_root,
            ["clone", "--local", "--no-hardlinks", "--quiet", str(repo_root), str(clone_dir)],
        )
        # Strip all remotes and hooks inside the isolated clone.
        remotes_proc = _run_git(clone_dir, ["remote"], check=False)
        for remote in remotes_proc.stdout.decode("utf-8", errors="replace").splitlines():
            remote = remote.strip()
            if remote:
                _run_git(clone_dir, ["remote", "remove", remote], check=False)
        _clear_git_hooks(clone_dir)

        _run_git(clone_dir, ["checkout", "--detach", "--quiet", base_commit])

        # Step 1: Apply holdout tests on base_commit -> verify_cmd MUST FAIL.
        _run_git(
            clone_dir,
            ["apply", "--whitespace=nowarn", "-"],
            input_bytes=hidden_tests_patch.encode("utf-8"),
        )
        base_run = _run_verify_command(clone_dir, verify_cmd)
        if base_run.returncode == 0:
            raise PackError(
                "Fail-to-pass verification failed: holdout tests unexpectedly PASSED on "
                f"base_commit {base_commit[:10]} before applying gold.patch.\n"
                f"verify_cmd: {verify_cmd}\n"
                f"stdout: {base_run.stdout[-600:]}"
            )

        # Step 2: Apply gold.patch on top -> verify_cmd MUST PASS.
        _run_git(
            clone_dir,
            ["apply", "--whitespace=nowarn", "-"],
            input_bytes=gold_patch.encode("utf-8"),
        )
        gold_run = _run_verify_command(clone_dir, verify_cmd)
        if gold_run.returncode != 0:
            raise PackError(
                "Fail-to-pass verification failed: holdout tests FAILED even after applying "
                f"gold.patch (exit {gold_run.returncode}).\n"
                f"verify_cmd: {verify_cmd}\n"
                f"stdout: {gold_run.stdout[-600:]}\n"
                f"stderr: {gold_run.stderr[-600:]}"
            )

        return {
            "verified_fail_to_pass": True,
            "verify_mode": "unsafe-local-clone",
            "verify_base_returncode": base_run.returncode,
            "verify_gold_returncode": gold_run.returncode,
        }
    finally:
        _rmtree_windows_safe(tmp_root)


def pack_commit(
    repo_path: str | Path,
    commit_sha: str,
    out_dir: str | Path,
    prompt: str | None = None,
    verify_cmd: str | None = None,
    task_id: str | None = None,
    verify_fail_to_pass: bool = False,
    unsafe_local_verify: bool = False,
) -> tuple[TaskPack, Path]:
    """Harvest a bugfix commit into a portable TaskPack with holdout tests.

    Splits *commit_sha* (vs ``commit_sha~1``) into ``hidden_tests.patch`` (test files)
    and ``gold.patch`` (non-test files) and writes the pack to ``<out_dir>/<task_id>/``.
    """
    repo_root = _resolve_repo_root(repo_path)

    # Resolve full commit SHA and verify parent structure.
    sha_proc = _run_git(repo_root, ["rev-parse", "--verify", f"{commit_sha}^{{commit}}"], check=False)
    if sha_proc.returncode != 0:
        raise PackError(f"Commit not found in repository {repo_root}: {commit_sha}")
    full_sha = sha_proc.stdout.decode("utf-8", errors="replace").strip()

    parents_proc = _run_git(repo_root, ["rev-list", "--parents", "-n", "1", full_sha])
    parent_tokens = parents_proc.stdout.decode("utf-8", errors="replace").strip().split()
    parents = parent_tokens[1:]
    if len(parents) == 0:
        raise PackError(
            f"Commit {full_sha[:12]} is a root commit with no parent; cannot compute base_commit."
        )
    if len(parents) > 1:
        raise PackError(
            f"Commit {full_sha[:12]} is a merge commit ({len(parents)} parents); "
            "specify a single-parent bugfix commit."
        )
    base_commit = parents[0]

    # Inspect touched files between base_commit and full_sha.
    ns_proc = _run_git(
        repo_root,
        ["diff", "--name-status", "-M", "-z", base_commit, full_sha],
    )
    entries = _parse_name_status_z(ns_proc.stdout)
    if not entries:
        raise PackError(f"Commit {full_sha[:12]} has no file changes.")

    touched_test_files: list[str] = []
    touched_src_files: list[str] = []
    test_pathspecs: list[str] = []
    src_pathspecs: list[str] = []
    runnable_test_files: list[str] = []

    for status, path, old_path in entries:
        is_test = is_test_file(path) or (old_path is not None and is_test_file(old_path))
        if is_test:
            if path not in touched_test_files:
                touched_test_files.append(path)
            if status != "D" and path.endswith(".py") and path not in runnable_test_files:
                runnable_test_files.append(path)
            if path not in test_pathspecs:
                test_pathspecs.append(path)
            if old_path and old_path not in test_pathspecs:
                test_pathspecs.append(old_path)
        else:
            if path not in touched_src_files:
                touched_src_files.append(path)
            if path not in src_pathspecs:
                src_pathspecs.append(path)
            if old_path and old_path not in src_pathspecs:
                src_pathspecs.append(old_path)

    if not touched_test_files:
        raise PackError(
            f"Commit {full_sha[:12]} touches no test files; both test changes and "
            "source changes are required to build a holdout TaskPack."
        )
    if not touched_src_files:
        raise PackError(
            f"Commit {full_sha[:12]} touches no non-test source files; both source changes "
            "and holdout test changes are required to build a TaskPack."
        )

    hidden_diff_proc = _run_git(
        repo_root,
        ["diff", "--no-ext-diff", "--no-color", base_commit, full_sha, "--", *test_pathspecs],
    )
    gold_diff_proc = _run_git(
        repo_root,
        ["diff", "--no-ext-diff", "--no-color", base_commit, full_sha, "--", *src_pathspecs],
    )
    hidden_tests_patch = hidden_diff_proc.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")
    gold_patch = gold_diff_proc.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")

    if not hidden_tests_patch.strip():
        raise PackError(f"Generated hidden_tests.patch is empty for commit {full_sha[:12]}.")
    if not gold_patch.strip():
        raise PackError(f"Generated gold.patch is empty for commit {full_sha[:12]}.")

    # Commit metadata & origin URL.
    meta_proc = _run_git(
        repo_root,
        ["show", "-s", "--format=%s%x00%b%x00%an%x00%aI", full_sha],
    )
    meta_parts = meta_proc.stdout.decode("utf-8", errors="replace").split("\x00")
    subject = meta_parts[0].strip() if len(meta_parts) > 0 else ""
    body = meta_parts[1].strip() if len(meta_parts) > 1 else ""
    author = meta_parts[2].strip() if len(meta_parts) > 2 else ""
    authored_date = meta_parts[3].strip() if len(meta_parts) > 3 else ""

    origin_proc = _run_git(repo_root, ["config", "--get", "remote.origin.url"], check=False)
    origin_url = (
        origin_proc.stdout.decode("utf-8", errors="replace").strip()
        if origin_proc.returncode == 0
        else ""
    )

    resolved_task_id = (
        validate_task_id(task_id) if task_id is not None else _derive_task_id(repo_root, full_sha)
    )
    resolved_prompt = prompt.strip() if prompt is not None else _build_default_prompt(subject, body)
    resolved_verify_cmd = (
        verify_cmd.strip()
        if verify_cmd is not None
        else _choose_default_verify_cmd(repo_root, full_sha, runnable_test_files, hidden_tests_patch)
    )

    metadata: dict[str, Any] = {
        "commit_subject": subject,
        "commit_author": author,
        "commit_date": authored_date,
        "verified_fail_to_pass": False,
    }

    if verify_fail_to_pass:
        if not unsafe_local_verify:
            raise PackError(
                "Refusing to run repository verification code on the host without explicit opt-in. "
                "Re-run with `unsafe_local_verify=True` (`--unsafe-local-verify`) to verify inside "
                "an isolated local git clone, or run inside a Docker sandbox."
            )
        verify_info = _verify_fail_to_pass_local(
            repo_root=repo_root,
            base_commit=base_commit,
            hidden_tests_patch=hidden_tests_patch,
            gold_patch=gold_patch,
            verify_cmd=resolved_verify_cmd,
        )
        metadata.update(verify_info)

    pack = TaskPack(
        task_id=resolved_task_id,
        repo_url=origin_url or str(repo_root),
        base_commit=base_commit,
        commit_sha=full_sha,
        prompt=resolved_prompt,
        verify_cmd=resolved_verify_cmd,
        hidden_tests_patch=hidden_tests_patch,
        gold_patch=gold_patch,
        touched_test_files=touched_test_files,
        touched_src_files=touched_src_files,
        metadata=metadata,
        repo_path=str(repo_root),
    )

    pack_dir = save_task_pack(pack, out_dir)
    return pack, pack_dir
