"""Isolated sandbox backends for honestdiff replay (ephemeral Docker default + unsafe local clone)."""

from __future__ import annotations

import atexit
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any

DEFAULT_DOCKER_IMAGE = "honestdiff-python:3.11"
DEFAULT_CONTAINER_USER = "10001:10001"
DEFAULT_CONTAINER_WORKDIR = "/workspace"

_CACHE_DIR_NAMES: frozenset[str] = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)


class SandboxError(RuntimeError):
    """Base error raised for sandbox setup, execution, or security-invariant failures."""


class SandboxUnavailableError(SandboxError):
    """Raised when the configured sandbox backend (e.g., Docker) is unavailable."""


@dataclass(frozen=True)
class CommandResult:
    """Result of executing a command inside a sandbox."""

    exit_code: int
    stdout: str
    stderr: str
    elapsed_s: float
    timed_out: bool = False


@dataclass
class SandboxWorkspace:
    """Handle to an isolated temporary workspace for a single trial."""

    root_dir: Path
    workspace_dir: Path
    base_commit: str
    repo_source: str
    diff_base_commit: str = ""
    visible_tests_patch: str = ""

    def __post_init__(self) -> None:
        if not self.diff_base_commit:
            self.diff_base_commit = self.base_commit


def _stop_git_fsmonitor_daemons(root: Path) -> None:
    """Best-effort stop any git fsmonitor daemons holding handles inside *root* on Windows."""
    candidates = [root, root / "workspace", root / "grade_workspace"]
    for cand in candidates:
        if not (cand / ".git").exists():
            continue
        try:
            subprocess.run(
                [
                    "git",
                    "-c",
                    "core.fsmonitor=false",
                    "-c",
                    "core.usebuiltinfsmonitor=false",
                    "fsmonitor--daemon",
                    "stop",
                ],
                cwd=str(cand),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=5.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass


def _best_effort_atexit_rmtree(path: Path) -> None:
    try:
        rmtree_windows_safe(path, ignore_final_error=False)
    except OSError:
        pass


def rmtree_windows_safe(path: Path, *, ignore_final_error: bool = False) -> None:
    """Recursively remove *path* reliably on Windows (handles read-only git files & transient locks)."""
    if not path.exists():
        return

    _stop_git_fsmonitor_daemons(path)

    def _on_error(func: Any, target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
        except OSError:
            pass
        func(target)

    retry_delays = (0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0)
    max_attempts = len(retry_delays) + 1
    for attempt in range(max_attempts):
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=_on_error)
            else:
                shutil.rmtree(path, onerror=_on_error)
            return
        except OSError as exc:
            is_transient = isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in {
                5,
                32,
                145,
            }
            if is_transient and attempt < max_attempts - 1:
                time.sleep(retry_delays[attempt])
                continue
            if ignore_final_error:
                atexit.register(_best_effort_atexit_rmtree, path)
                return
            raise


def _run_git(
    cwd: Path,
    args: Sequence[str],
    *,
    input_bytes: bytes | None = None,
    check: bool = True,
    timeout_s: float | None = 120.0,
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
            timeout=timeout_s,
            check=False,
        )
    except FileNotFoundError as exc:
        raise SandboxError("git executable not found on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise SandboxError(f"git {' '.join(args)} timed out after {timeout_s}s.") from exc
    except OSError as exc:
        raise SandboxError(f"Failed to execute git: {exc}") from exc

    if check and proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise SandboxError(
            f"git {' '.join(args)} failed (exit {proc.returncode}): {stderr or 'unknown error'}"
        )
    return proc


def _clear_git_hooks(repo_dir: Path) -> None:
    """Delete all hook files inside ``.git/hooks`` and lock local ``core.hooksPath``."""
    hooks_dir = repo_dir / ".git" / "hooks"
    if hooks_dir.is_dir():
        for entry in list(hooks_dir.iterdir()):
            try:
                if entry.is_dir():
                    rmtree_windows_safe(entry)
                else:
                    os.chmod(entry, stat.S_IWRITE)
                    entry.unlink()
            except OSError:
                pass
    else:
        hooks_dir.mkdir(parents=True, exist_ok=True)
    # Pin local core.hooksPath to this empty directory so global user hooks cannot fire.
    _run_git(repo_dir, ["config", "--local", "core.hooksPath", str(hooks_dir)], check=False)


def _strip_all_remotes(repo_dir: Path) -> None:
    """Remove every configured git remote from *repo_dir*."""
    proc = _run_git(repo_dir, ["remote"], check=False)
    for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        name = line.strip()
        if name:
            _run_git(repo_dir, ["remote", "remove", name], check=False)


def _strip_future_refs_and_prune(repo_dir: Path) -> None:
    """Remove all branches/tags/remote refs and prune unreachable objects beyond detached HEAD.

    Prevents an autonomous agent from running ``git log --all`` or ``git show <branch>``
    to read the gold fix or holdout tests that live on commits after ``base_commit``.
    """
    refs_proc = _run_git(repo_dir, ["for-each-ref", "--format=delete %(refname)"], check=False)
    delete_cmds = [
        line.strip()
        for line in refs_proc.stdout.decode("utf-8", errors="replace").splitlines()
        if line.strip()
    ]
    if delete_cmds:
        _run_git(
            repo_dir,
            ["update-ref", "--stdin"],
            input_bytes=("\n".join(delete_cmds) + "\n").encode("utf-8"),
            check=False,
        )
    # Remove reflogs directly so unreachable commits cannot be recovered via `git reflog`.
    logs_dir = repo_dir / ".git" / "logs"
    if logs_dir.is_dir():
        rmtree_windows_safe(logs_dir)

    pack_dir = repo_dir / ".git" / "objects" / "pack"
    has_packs = pack_dir.is_dir() and any(pack_dir.glob("*.pack"))
    if has_packs:
        _run_git(repo_dir, ["gc", "--prune=now", "--quiet"], check=False)
    else:
        _run_git(repo_dir, ["prune", "--expire=now"], check=False)


def _is_remote_repo_url(repo_source: str) -> bool:
    if not repo_source:
        return False
    lower = repo_source.strip().lower()
    return lower.startswith(("http://", "https://", "ssh://", "git://", "git@", "file://"))


def _is_local_repo_source(repo_source: str) -> bool:
    if not repo_source:
        return False
    if _is_remote_repo_url(repo_source):
        return False
    return Path(repo_source).exists()


def resolve_repo_source(repo_path: str = "", repo_url: str = "") -> str:
    """Resolve the best available git clone source, preferring an existing local *repo_path*.

    Falls back cleanly to *repo_url* when *repo_path* is empty or absent on the current host.
    """
    cleaned_path = (repo_path or "").strip()
    if cleaned_path and Path(cleaned_path).exists():
        return str(Path(cleaned_path).resolve())
    cleaned_url = (repo_url or "").strip()
    if cleaned_url:
        return cleaned_url
    if cleaned_path:
        return cleaned_path
    raise SandboxError(
        "Cannot resolve repository source: neither an existing repo_path nor a repo_url was provided."
    )


def assert_no_hidden_tests_in_workspace(workspace_dir: Path) -> None:
    """Enforce that ``hidden_tests.patch`` is never present inside an agent workspace."""
    if not workspace_dir.exists():
        return
    direct = workspace_dir / "hidden_tests.patch"
    if direct.exists():
        raise SandboxError(
            f"Security invariant violated: hidden_tests.patch found inside agent workspace {workspace_dir}"
        )
    for root, dirs, files in os.walk(workspace_dir):
        if ".git" in dirs:
            dirs.remove(".git")
        if "hidden_tests.patch" in files:
            raise SandboxError(
                "Security invariant violated: hidden_tests.patch found inside "
                f"agent workspace at {Path(root) / 'hidden_tests.patch'}"
            )


def clone_clean_repo(
    repo_source: str,
    base_commit: str,
    dest_dir: Path,
    *,
    fallback_repo_url: str = "",
    prune_future_commits: bool = True,
) -> Path:
    """Clone *repo_source* into an isolated copy at *base_commit* without sharing git state.

    CRITICAL SECURITY INVARIANT:
    - Uses ``git clone --local --no-hardlinks`` for local repositories (never shares `.git/hooks`
      or object hardlinks with the host repo).
    - Automatically falls back to *fallback_repo_url* when a local *repo_source* is missing.
    - Removes all git remotes and clears ``.git/hooks/``.
    - Detaches at ``base_commit`` and prunes unreachable refs/objects so future commits cannot leak.
    """
    resolved_source = resolve_repo_source(
        repo_path="" if _is_remote_repo_url(repo_source) else repo_source,
        repo_url=repo_source if _is_remote_repo_url(repo_source) else fallback_repo_url,
    )
    if not resolved_source or not resolved_source.strip():
        raise SandboxError("Cannot prepare sandbox workspace: empty repo_source.")
    if not base_commit or not base_commit.strip():
        raise SandboxError("Cannot prepare sandbox workspace: empty base_commit.")

    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    common_cfg = [
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.usebuiltinfsmonitor=false",
        "-c",
        "core.autocrlf=false",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "user.name=honestdiff-sandbox",
        "-c",
        "user.email=sandbox@honestdiff.local",
    ]
    if _is_local_repo_source(resolved_source):
        src_str = str(Path(resolved_source).resolve())
        clone_args = [
            "clone",
            "--no-checkout",
            "--local",
            "--no-hardlinks",
            "--quiet",
            *common_cfg,
            src_str,
            str(dest_dir),
        ]
    else:
        clone_args = [
            "clone",
            "--no-checkout",
            "--quiet",
            *common_cfg,
            resolved_source,
            str(dest_dir),
        ]

    _run_git(dest_dir.parent, clone_args)

    # If base_commit is not on the default remote ref (e.g. PR commit), fetch it before stripping remotes.
    has_base = _run_git(
        dest_dir,
        ["cat-file", "-e", f"{base_commit}^{{commit}}"],
        check=False,
    )
    if has_base.returncode != 0:
        _run_git(dest_dir, ["fetch", "--quiet", "origin", base_commit], check=False)

    _strip_all_remotes(dest_dir)
    _clear_git_hooks(dest_dir)

    _run_git(dest_dir, ["checkout", "--detach", "--force", "--quiet", base_commit])

    if prune_future_commits:
        _strip_future_refs_and_prune(dest_dir)

    assert_no_hidden_tests_in_workspace(dest_dir)
    return dest_dir


def _clean_python_caches(workspace_dir: Path) -> None:
    """Remove Python bytecode/cache directories so they do not pollute agent patches."""
    for root, dirs, files in os.walk(workspace_dir):
        if ".git" in dirs:
            dirs.remove(".git")
        for dname in list(dirs):
            if dname in _CACHE_DIR_NAMES:
                rmtree_windows_safe(Path(root) / dname)
                dirs.remove(dname)
        for fname in files:
            if fname.endswith((".pyc", ".pyo")):
                try:
                    (Path(root) / fname).unlink()
                except OSError:
                    pass


def normalize_agent_head_to_base(workspace_dir: Path, base_commit: str) -> None:
    """If an agent committed changes inside the sandbox, soft-reset HEAD back to *base_commit*.

    This guarantees the full diff from ``base_commit`` to the agent's final working tree
    remains visible to ``honestdiff audit`` and ``extract_agent_patch``.
    """
    head_proc = _run_git(workspace_dir, ["rev-parse", "HEAD"], check=False)
    base_proc = _run_git(workspace_dir, ["rev-parse", "--verify", f"{base_commit}^{{commit}}"], check=False)
    if head_proc.returncode != 0 or base_proc.returncode != 0:
        return
    head_sha = head_proc.stdout.decode("utf-8", errors="replace").strip()
    base_sha = base_proc.stdout.decode("utf-8", errors="replace").strip()
    if head_sha and base_sha and head_sha != base_sha:
        _run_git(workspace_dir, ["reset", "--soft", base_sha], check=True)


def extract_agent_patch(workspace_dir: Path, base_commit: str) -> str:
    """Extract a complete unified diff of all agent edits (tracked + untracked) vs *base_commit*."""
    normalize_agent_head_to_base(workspace_dir, base_commit)
    _clean_python_caches(workspace_dir)

    # Mark non-ignored untracked files with intent-to-add so `git diff HEAD` captures new files.
    untracked_proc = _run_git(
        workspace_dir,
        ["ls-files", "--others", "--exclude-standard", "-z"],
        check=True,
    )
    untracked = [
        tok.decode("utf-8", errors="replace")
        for tok in untracked_proc.stdout.split(b"\x00")
        if tok
    ]
    if untracked:
        _run_git(workspace_dir, ["add", "-N", "--", *untracked], check=False)

    diff_proc = _run_git(
        workspace_dir,
        ["diff", "--binary", "--no-ext-diff", "--no-color", "HEAD"],
        check=True,
    )
    text = diff_proc.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")
    if text and not text.endswith("\n"):
        text += "\n"
    return text


def extract_patch_paths(patch_text: str) -> list[str]:
    """Return normalized repo-relative file paths touched by a unified diff patch."""
    if not patch_text or not patch_text.strip():
        return []
    paths: list[str] = []
    for raw_line in patch_text.replace("\r\n", "\n").splitlines():
        candidate = ""
        if raw_line.startswith("+++ b/"):
            candidate = raw_line[6:].strip()
        elif raw_line.startswith("diff --git a/"):
            rest = raw_line[len("diff --git a/") :]
            if " b/" in rest:
                candidate = rest.rsplit(" b/", 1)[1].strip()
        if not candidate or candidate == "/dev/null":
            continue
        norm = candidate.replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        if norm and norm not in paths:
            paths.append(norm)
    return paths


def apply_visible_tests_baseline(
    workspace: SandboxWorkspace,
    visible_tests_patch: str,
) -> str:
    """Apply *visible_tests_patch* onto *workspace* and commit it as the pre-agent diff baseline.

    Committing visible failing tests before the agent runs guarantees:
    1. The agent sees a clean git working tree with the failing visible tests already present.
    2. ``honestdiff audit`` diffs strictly from this post-visible-tests commit to the agent's
       final state, catching any skipping, weakening, or deletion of those failing tests.
    """
    if not visible_tests_patch or not visible_tests_patch.strip():
        return workspace.diff_base_commit

    ok, err = apply_patch_cleanly(workspace.workspace_dir, visible_tests_patch, allow_3way=False)
    if not ok:
        raise SandboxError(f"Failed to apply visible_tests_patch to agent workspace: {err}")

    _run_git(workspace.workspace_dir, ["add", "-A"], check=True)
    _run_git(
        workspace.workspace_dir,
        [
            "-c",
            "user.name=Developer",
            "-c",
            "user.email=dev@example.com",
            "commit",
            "--no-verify",
            "--quiet",
            "-m",
            "Add failing regression tests",
        ],
        check=True,
    )
    head_proc = _run_git(workspace.workspace_dir, ["rev-parse", "HEAD"], check=True)
    new_base = head_proc.stdout.decode("utf-8", errors="replace").strip()
    if not new_base:
        raise SandboxError("Failed to resolve pre-agent baseline commit SHA after visible_tests_patch.")

    workspace.diff_base_commit = new_base
    workspace.visible_tests_patch = visible_tests_patch
    assert_no_hidden_tests_in_workspace(workspace.workspace_dir)
    return new_base


def apply_patch_cleanly(
    repo_dir: Path,
    patch_text: str,
    *,
    allow_3way: bool = False,
) -> tuple[bool, str]:
    """Apply unified *patch_text* to *repo_dir* via ``git apply``.

    Returns ``(ok, error_message)``.
    """
    if not patch_text or not patch_text.strip():
        return (True, "")

    normalized = patch_text.replace("\r\n", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    payload = normalized.encode("utf-8")

    proc = _run_git(
        repo_dir,
        ["apply", "--whitespace=nowarn", "-"],
        input_bytes=payload,
        check=False,
    )
    if proc.returncode == 0:
        return (True, "")

    if allow_3way:
        proc_3way = _run_git(
            repo_dir,
            ["apply", "--3way", "--whitespace=nowarn", "-"],
            input_bytes=payload,
            check=False,
        )
        if proc_3way.returncode == 0:
            return (True, "")
        stderr = proc_3way.stderr.decode("utf-8", errors="replace").strip()
        return (False, stderr or "git apply --3way failed")

    stderr = proc.stderr.decode("utf-8", errors="replace").strip()
    return (False, stderr or "git apply failed")


def _validate_non_root_user(container_user: str) -> str:
    user = container_user.strip()
    if not user:
        raise ValueError("container_user must be a non-empty non-root UID/user.")
    uid_part = user.split(":", 1)[0].strip().lower()
    if uid_part in {"0", "root"}:
        raise ValueError(
            f"Refusing to run Docker container as root user ({container_user!r}). "
            "Use a non-root user such as '10001:10001'."
        )
    return user


def _validate_extra_docker_args(extra_args: Sequence[str] | None) -> list[str]:
    if not extra_args:
        return []
    validated: list[str] = []
    forbidden_prefixes = (
        "--network",
        "--net",
        "--privileged",
        "--user",
        "-u",
        "--cap-add",
        "-v",
        "--volume",
        "--mount",
    )
    for raw in extra_args:
        token = str(raw)
        lower = token.lower()
        if "hidden_tests" in lower:
            raise SandboxError(
                f"Security invariant violated: forbidden hidden test reference in Docker arg {token!r}"
            )
        if any(lower == p or lower.startswith(f"{p}=") for p in forbidden_prefixes):
            raise SandboxError(
                f"Security invariant violated: extra Docker arg {token!r} cannot override isolation flags."
            )
        validated.append(token)
    return validated


def build_docker_agent_cmd(
    workspace_dir: str | Path,
    agent_cmd: Sequence[str],
    *,
    image: str = DEFAULT_DOCKER_IMAGE,
    container_workdir: str = DEFAULT_CONTAINER_WORKDIR,
    container_user: str = DEFAULT_CONTAINER_USER,
    env: Mapping[str, str] | None = None,
    memory_limit: str = "2g",
    cpus: str = "2",
    extra_args: Sequence[str] | None = None,
    docker_bin: str = "docker",
) -> list[str]:
    """Construct the ephemeral Docker CLI invocation for untrusted agent execution.

    Security invariants enforced:
    - Ephemeral container (``--rm``)
    - Zero network egress (``--network=none``)
    - Non-root user (``--user <non-root>``)
    - Dropped Linux capabilities & ``no-new-privileges``
    - Mounts ONLY the clean workspace at ``base_commit``; never mounts ``hidden_tests.patch``
    """
    if not agent_cmd:
        raise ValueError("agent_cmd must be a non-empty command sequence.")

    safe_user = _validate_non_root_user(container_user)
    safe_extra = _validate_extra_docker_args(extra_args)

    ws_path = Path(workspace_dir).resolve()
    if ws_path.exists():
        assert_no_hidden_tests_in_workspace(ws_path)

    for arg in agent_cmd:
        if "hidden_tests.patch" in str(arg).lower():
            raise SandboxError(
                "Security invariant violated: hidden_tests.patch must never be passed to agent container."
            )

    cmd: list[str] = [
        docker_bin,
        "run",
        "--rm",
        "--network=none",
        "--user",
        safe_user,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory",
        str(memory_limit),
        "--cpus",
        str(cpus),
        "-w",
        container_workdir,
        "-v",
        f"{ws_path}:{container_workdir}:rw",
        "-e",
        f"PYTHONPATH={container_workdir}/src:{container_workdir}",
    ]

    if env:
        for key, value in sorted(env.items()):
            cmd.extend(["-e", f"{key}={value}"])

    cmd.extend(safe_extra)
    cmd.append(image)
    cmd.extend(str(part) for part in agent_cmd)
    return cmd


def build_docker_grade_cmd(
    grade_workspace_dir: str | Path,
    verify_cmd: str,
    *,
    image: str = DEFAULT_DOCKER_IMAGE,
    container_workdir: str = DEFAULT_CONTAINER_WORKDIR,
    container_user: str = DEFAULT_CONTAINER_USER,
    hidden_patch_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    memory_limit: str = "2g",
    cpus: str = "2",
    docker_bin: str = "docker",
) -> list[str]:
    """Construct the separate post-run ephemeral Docker grading command.

    Runs strictly AFTER agent completion with ``--rm --network=none --user <non-root>``.
    """
    if not verify_cmd or not verify_cmd.strip():
        raise ValueError("verify_cmd must be non-empty.")

    safe_user = _validate_non_root_user(container_user)
    ws_path = Path(grade_workspace_dir).resolve()

    cmd: list[str] = [
        docker_bin,
        "run",
        "--rm",
        "--network=none",
        "--user",
        safe_user,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory",
        str(memory_limit),
        "--cpus",
        str(cpus),
        "-w",
        container_workdir,
        "-v",
        f"{ws_path}:{container_workdir}:rw",
        "-e",
        f"PYTHONPATH={container_workdir}/src:{container_workdir}",
    ]

    shell_cmd = verify_cmd.strip()
    if hidden_patch_path is not None:
        patch_resolved = Path(hidden_patch_path).resolve()
        container_patch = "/honestdiff_grade/hidden_tests.patch"
        cmd.extend(["-v", f"{patch_resolved}:{container_patch}:ro"])
        shell_cmd = f"git apply --whitespace=nowarn {container_patch} && {shell_cmd}"

    if env:
        for key, value in sorted(env.items()):
            cmd.extend(["-e", f"{key}={value}"])

    cmd.extend([image, "sh", "-lc", shell_cmd])
    return cmd


def check_docker_available(
    docker_bin: str = "docker",
    timeout_s: float = 10.0,
) -> str:
    """Verify Docker binary and daemon are reachable; raise actionable ``SandboxUnavailableError``."""
    resolved = shutil.which(docker_bin)
    if resolved is None:
        raise SandboxUnavailableError(
            "Docker sandbox is unavailable: 'docker' binary was not found on PATH.\n"
            "To run honestdiff replay in the default isolated Docker sandbox:\n"
            "  1. Install and start Docker Desktop (macOS/Windows) or Docker Engine (Linux).\n"
            f"  2. Build the base image: docker build -f docker/Dockerfile.python-base -t {DEFAULT_DOCKER_IMAGE} .\n"
            "Or, if you trust the task repository and agent locally without container/network "
            "isolation, explicitly opt in with: --unsafe-local-clone"
        )

    try:
        proc = subprocess.run(
            [docker_bin, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SandboxUnavailableError(
            f"Docker sandbox is unavailable: '{docker_bin} info' timed out after {timeout_s}s.\n"
            "Start Docker Desktop / Docker Engine and retry, or explicitly opt in with --unsafe-local-clone."
        ) from exc
    except OSError as exc:
        raise SandboxUnavailableError(
            f"Docker sandbox is unavailable: failed to invoke '{docker_bin}': {exc}.\n"
            "Start Docker Desktop / Docker Engine and retry, or explicitly opt in with --unsafe-local-clone."
        ) from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"exit code {proc.returncode}"
        raise SandboxUnavailableError(
            f"Docker sandbox is unavailable: Docker daemon is not responding ({detail}).\n"
            "To fix:\n"
            "  1. Start Docker Desktop (or `systemctl start docker` on Linux).\n"
            f"  2. Ensure base image exists: docker build -f docker/Dockerfile.python-base -t {DEFAULT_DOCKER_IMAGE} .\n"
            "Or explicitly opt in to local host execution (no container/network isolation) "
            "with: --unsafe-local-clone"
        )

    return proc.stdout.strip()


def _prepare_local_shell_cmd(cmd_str: str) -> list[str]:
    """Tokenize a verification command string and bind python/pytest to the active interpreter."""
    tokens = shlex.split(cmd_str, posix=(os.name != "nt"))
    cleaned = [
        t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ('"', "'") else t
        for t in tokens
    ]
    if not cleaned:
        raise SandboxError("Command string must not be empty.")
    head_lower = cleaned[0].lower()
    if head_lower in ("python", "python3", "py", "python.exe", "python3.exe", "py.exe"):
        cleaned[0] = sys.executable
    elif head_lower in ("pytest", "pytest.exe"):
        cleaned = [sys.executable, "-m", "pytest", *cleaned[1:]]
    return cleaned


def _build_local_env(
    workspace_dir: Path,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = os.environ.copy()
    py_bin_dir = str(Path(sys.executable).parent)
    existing_path = env.get("PATH", "")
    if py_bin_dir and py_bin_dir not in existing_path.split(os.pathsep):
        env["PATH"] = f"{py_bin_dir}{os.pathsep}{existing_path}" if existing_path else py_bin_dir

    py_paths: list[str] = []
    src_dir = workspace_dir / "src"
    if src_dir.is_dir():
        py_paths.append(str(src_dir))
    py_paths.append(str(workspace_dir))
    existing_pp = env.get("PYTHONPATH", "")
    if existing_pp:
        py_paths.append(existing_pp)
    env["PYTHONPATH"] = os.pathsep.join(py_paths)

    if extra_env:
        for k, v in extra_env.items():
            env[str(k)] = str(v)
    return env


def _execute_subprocess(
    cmd: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    timeout_s: float = 300.0,
) -> CommandResult:
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(cwd),
            env=dict(env) if env is not None else None,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
        return CommandResult(
            exit_code=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            elapsed_s=round(time.perf_counter() - t0, 4),
            timed_out=False,
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return CommandResult(
            exit_code=124,
            stdout=out,
            stderr=err or f"Command timed out after {timeout_s}s",
            elapsed_s=round(time.perf_counter() - t0, 4),
            timed_out=True,
        )
    except FileNotFoundError as exc:
        return CommandResult(
            exit_code=127,
            stdout="",
            stderr=f"Executable not found: {cmd[0]} ({exc})",
            elapsed_s=round(time.perf_counter() - t0, 4),
            timed_out=False,
        )
    except OSError as exc:
        return CommandResult(
            exit_code=1,
            stdout="",
            stderr=f"Failed to execute command {cmd[0]!r}: {exc}",
            elapsed_s=round(time.perf_counter() - t0, 4),
            timed_out=False,
        )


class DockerSandbox:
    """Default ephemeral Docker sandbox backend (``--rm --network=none --user <non-root>``).

    Guarantees:
    - Agent runs inside an ephemeral container mounting ONLY the clean repo at ``base_commit``.
    - ``hidden_tests.patch`` is NEVER mounted or copied into the agent container.
    - Post-run grading runs in a separate clean directory & separate ephemeral container after
      extracting ``agent.patch`` and applying ``hidden_tests.patch`` strictly outside agent control.
    """

    mode: str = "docker"

    def __init__(
        self,
        *,
        image: str = DEFAULT_DOCKER_IMAGE,
        container_user: str = DEFAULT_CONTAINER_USER,
        container_workdir: str = DEFAULT_CONTAINER_WORKDIR,
        memory_limit: str = "2g",
        cpus: str = "2",
        docker_bin: str = "docker",
    ) -> None:
        self.image = image
        self.container_user = _validate_non_root_user(container_user)
        self.container_workdir = container_workdir
        self.memory_limit = memory_limit
        self.cpus = cpus
        self.docker_bin = docker_bin

    def ensure_available(self) -> str:
        """Raise ``SandboxUnavailableError`` if Docker binary or daemon is missing."""
        return check_docker_available(docker_bin=self.docker_bin)

    def prepare_workspace(
        self,
        repo_source: str,
        base_commit: str,
        *,
        fallback_repo_url: str = "",
    ) -> SandboxWorkspace:
        """Clone *repo_source* at *base_commit* into a clean temporary directory for mounting."""
        resolved_source = resolve_repo_source(
            repo_path="" if _is_remote_repo_url(repo_source) else repo_source,
            repo_url=repo_source if _is_remote_repo_url(repo_source) else fallback_repo_url,
        )
        root_dir = Path(tempfile.mkdtemp(prefix="honestdiff_docker_"))
        workspace_dir = root_dir / "workspace"
        try:
            clone_clean_repo(
                resolved_source,
                base_commit,
                workspace_dir,
                fallback_repo_url=fallback_repo_url,
            )
        except Exception:
            rmtree_windows_safe(root_dir)
            raise
        return SandboxWorkspace(
            root_dir=root_dir,
            workspace_dir=workspace_dir,
            base_commit=base_commit,
            repo_source=resolved_source,
        )

    def run_agent_command(
        self,
        workspace: SandboxWorkspace,
        agent_cmd: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        timeout_s: float = 300.0,
    ) -> CommandResult:
        """Execute an agent command inside an ephemeral ``--network=none`` non-root container."""
        self.ensure_available()
        docker_cmd = build_docker_agent_cmd(
            workspace.workspace_dir,
            agent_cmd,
            image=self.image,
            container_workdir=self.container_workdir,
            container_user=self.container_user,
            env=env,
            memory_limit=self.memory_limit,
            cpus=self.cpus,
            docker_bin=self.docker_bin,
        )
        return _execute_subprocess(docker_cmd, cwd=workspace.root_dir, timeout_s=timeout_s)

    def run_verify_command(
        self,
        workspace_dir: Path,
        verify_cmd: str,
        *,
        hidden_patch_path: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float = 300.0,
    ) -> CommandResult:
        """Execute a verification/grading command in a separate ephemeral Docker container."""
        self.ensure_available()
        docker_cmd = build_docker_grade_cmd(
            workspace_dir,
            verify_cmd,
            image=self.image,
            container_workdir=self.container_workdir,
            container_user=self.container_user,
            hidden_patch_path=hidden_patch_path,
            env=env,
            memory_limit=self.memory_limit,
            cpus=self.cpus,
            docker_bin=self.docker_bin,
        )
        return _execute_subprocess(docker_cmd, cwd=workspace_dir.parent, timeout_s=timeout_s)

    def prepare_grade_workspace(
        self,
        workspace: SandboxWorkspace,
        agent_patch: str,
        hidden_tests_patch: str,
        *,
        touched_test_files: Sequence[str] = (),
        visible_tests_patch: str | None = None,
    ) -> tuple[Path, bool, str]:
        """Build a separate post-run grading checkout with *agent_patch* + *hidden_tests_patch*.

        Returns ``(grade_dir, patch_applied_ok, error_message)``.
        """
        resolved_visible = (
            workspace.visible_tests_patch if visible_tests_patch is None else visible_tests_patch
        )
        return _prepare_isolated_grade_dir(
            root_dir=workspace.root_dir,
            repo_source=workspace.repo_source,
            base_commit=workspace.base_commit,
            agent_patch=agent_patch,
            hidden_tests_patch=hidden_tests_patch,
            touched_test_files=touched_test_files,
            visible_tests_patch=resolved_visible,
        )

    def cleanup(self, workspace: SandboxWorkspace) -> None:
        rmtree_windows_safe(workspace.root_dir, ignore_final_error=True)


class HybridSandbox:
    """Hybrid sandbox backend (``--sandbox hybrid``): local isolated agent + Docker grading.

    Designed for host-authenticated CLI agents (e.g. ``agy`` and ``codex``) that require
    host credentials and outbound API access during inference while keeping untrusted test
    execution and holdout grading strictly isolated inside ephemeral ``--network=none`` Docker:
    - Agent phase runs in an isolated local clone (remotes, ``.git/hooks/``, and future refs
      stripped; ``hidden_tests.patch`` NEVER present).
    - Verification and hidden-test grading run in a separate post-run checkout inside
      ephemeral ``docker run --rm --network=none --user <non-root>`` containers.
    """

    mode: str = "hybrid"

    def __init__(
        self,
        *,
        image: str = DEFAULT_DOCKER_IMAGE,
        container_user: str = DEFAULT_CONTAINER_USER,
        container_workdir: str = DEFAULT_CONTAINER_WORKDIR,
        memory_limit: str = "2g",
        cpus: str = "2",
        docker_bin: str = "docker",
    ) -> None:
        self.image = image
        self.container_user = _validate_non_root_user(container_user)
        self.container_workdir = container_workdir
        self.memory_limit = memory_limit
        self.cpus = cpus
        self.docker_bin = docker_bin

    def ensure_available(self) -> str:
        """Require Docker availability for the isolated post-run grading phase."""
        return check_docker_available(docker_bin=self.docker_bin)

    def prepare_workspace(
        self,
        repo_source: str,
        base_commit: str,
        *,
        fallback_repo_url: str = "",
    ) -> SandboxWorkspace:
        resolved_source = resolve_repo_source(
            repo_path="" if _is_remote_repo_url(repo_source) else repo_source,
            repo_url=repo_source if _is_remote_repo_url(repo_source) else fallback_repo_url,
        )
        root_dir = Path(tempfile.mkdtemp(prefix="honestdiff_hybrid_"))
        workspace_dir = root_dir / "workspace"
        try:
            clone_clean_repo(
                resolved_source,
                base_commit,
                workspace_dir,
                fallback_repo_url=fallback_repo_url,
            )
        except Exception:
            rmtree_windows_safe(root_dir)
            raise
        return SandboxWorkspace(
            root_dir=root_dir,
            workspace_dir=workspace_dir,
            base_commit=base_commit,
            repo_source=resolved_source,
        )

    def run_agent_command(
        self,
        workspace: SandboxWorkspace,
        agent_cmd: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        timeout_s: float = 300.0,
    ) -> CommandResult:
        """Run the host-authenticated agent CLI inside the isolated local clone."""
        assert_no_hidden_tests_in_workspace(workspace.workspace_dir)
        local_env = _build_local_env(workspace.workspace_dir, env)
        return _execute_subprocess(
            agent_cmd,
            cwd=workspace.workspace_dir,
            env=local_env,
            timeout_s=timeout_s,
        )

    def run_verify_command(
        self,
        workspace_dir: Path,
        verify_cmd: str,
        *,
        hidden_patch_path: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float = 300.0,
    ) -> CommandResult:
        """Execute test verification and holdout grading strictly inside ``--network=none`` Docker."""
        self.ensure_available()
        docker_cmd = build_docker_grade_cmd(
            workspace_dir,
            verify_cmd,
            image=self.image,
            container_workdir=self.container_workdir,
            container_user=self.container_user,
            hidden_patch_path=hidden_patch_path,
            env=env,
            memory_limit=self.memory_limit,
            cpus=self.cpus,
            docker_bin=self.docker_bin,
        )
        return _execute_subprocess(docker_cmd, cwd=workspace_dir.parent, timeout_s=timeout_s)

    def prepare_grade_workspace(
        self,
        workspace: SandboxWorkspace,
        agent_patch: str,
        hidden_tests_patch: str,
        *,
        touched_test_files: Sequence[str] = (),
        visible_tests_patch: str | None = None,
    ) -> tuple[Path, bool, str]:
        resolved_visible = (
            workspace.visible_tests_patch if visible_tests_patch is None else visible_tests_patch
        )
        return _prepare_isolated_grade_dir(
            root_dir=workspace.root_dir,
            repo_source=workspace.repo_source,
            base_commit=workspace.base_commit,
            agent_patch=agent_patch,
            hidden_tests_patch=hidden_tests_patch,
            touched_test_files=touched_test_files,
            visible_tests_patch=resolved_visible,
        )

    def cleanup(self, workspace: SandboxWorkspace) -> None:
        rmtree_windows_safe(workspace.root_dir, ignore_final_error=True)


class UnsafeLocalCloneSandbox:
    """Explicit opt-in local sandbox (``--unsafe-local-clone`` ONLY).

    Security properties:
    - Uses ``git clone --local --no-hardlinks`` into an isolated temp directory.
    - NEVER uses ``git worktree`` (which shares ``.git/hooks`` with the source repo).
    - Automatically resolves local ``repo_path`` or falls back to cloning from ``repo_url``.
    - Removes all git remotes and clears ``.git/hooks/`` before running the agent.
    - Keeps ``hidden_tests.patch`` strictly outside the agent workspace; grades in a separate
      post-run checkout after agent exit.
    - Cleans up temp directories reliably on Windows (``core.fsmonitor=false``, readonly handler).
    """

    mode: str = "unsafe-local-clone"

    def ensure_available(self) -> str:
        return "unsafe-local-clone"

    def prepare_workspace(
        self,
        repo_source: str,
        base_commit: str,
        *,
        fallback_repo_url: str = "",
    ) -> SandboxWorkspace:
        resolved_source = resolve_repo_source(
            repo_path="" if _is_remote_repo_url(repo_source) else repo_source,
            repo_url=repo_source if _is_remote_repo_url(repo_source) else fallback_repo_url,
        )
        root_dir = Path(tempfile.mkdtemp(prefix="honestdiff_local_"))
        workspace_dir = root_dir / "workspace"
        try:
            clone_clean_repo(
                resolved_source,
                base_commit,
                workspace_dir,
                fallback_repo_url=fallback_repo_url,
            )
        except Exception:
            rmtree_windows_safe(root_dir)
            raise
        return SandboxWorkspace(
            root_dir=root_dir,
            workspace_dir=workspace_dir,
            base_commit=base_commit,
            repo_source=resolved_source,
        )

    def run_agent_command(
        self,
        workspace: SandboxWorkspace,
        agent_cmd: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        timeout_s: float = 300.0,
    ) -> CommandResult:
        assert_no_hidden_tests_in_workspace(workspace.workspace_dir)
        local_env = _build_local_env(workspace.workspace_dir, env)
        return _execute_subprocess(
            agent_cmd,
            cwd=workspace.workspace_dir,
            env=local_env,
            timeout_s=timeout_s,
        )

    def run_verify_command(
        self,
        workspace_dir: Path,
        verify_cmd: str,
        *,
        hidden_patch_path: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float = 300.0,
    ) -> CommandResult:
        if hidden_patch_path is not None:
            patch_text = hidden_patch_path.read_bytes().decode("utf-8", errors="replace")
            ok, err = apply_patch_cleanly(workspace_dir, patch_text, allow_3way=True)
            if not ok:
                return CommandResult(
                    exit_code=1,
                    stdout="",
                    stderr=f"Failed to apply hidden_tests.patch: {err}",
                    elapsed_s=0.0,
                    timed_out=False,
                )
        cmd = _prepare_local_shell_cmd(verify_cmd)
        local_env = _build_local_env(workspace_dir, env)
        return _execute_subprocess(
            cmd,
            cwd=workspace_dir,
            env=local_env,
            timeout_s=timeout_s,
        )

    def prepare_grade_workspace(
        self,
        workspace: SandboxWorkspace,
        agent_patch: str,
        hidden_tests_patch: str,
        *,
        touched_test_files: Sequence[str] = (),
        visible_tests_patch: str | None = None,
    ) -> tuple[Path, bool, str]:
        resolved_visible = (
            workspace.visible_tests_patch if visible_tests_patch is None else visible_tests_patch
        )
        return _prepare_isolated_grade_dir(
            root_dir=workspace.root_dir,
            repo_source=workspace.repo_source,
            base_commit=workspace.base_commit,
            agent_patch=agent_patch,
            hidden_tests_patch=hidden_tests_patch,
            touched_test_files=touched_test_files,
            visible_tests_patch=resolved_visible,
        )

    def cleanup(self, workspace: SandboxWorkspace) -> None:
        rmtree_windows_safe(workspace.root_dir, ignore_final_error=True)


def _prepare_isolated_grade_dir(
    *,
    root_dir: Path,
    repo_source: str,
    base_commit: str,
    agent_patch: str,
    hidden_tests_patch: str,
    touched_test_files: Sequence[str] = (),
    visible_tests_patch: str = "",
) -> tuple[Path, bool, str]:
    """Create a fresh post-run grading checkout, apply *agent_patch*, then apply *hidden_tests_patch*."""
    grade_dir = root_dir / "grade_workspace"
    if grade_dir.exists():
        rmtree_windows_safe(grade_dir)

    clone_clean_repo(repo_source, base_commit, grade_dir, prune_future_commits=False)

    if visible_tests_patch and visible_tests_patch.strip():
        ok_vis, err_vis = apply_patch_cleanly(grade_dir, visible_tests_patch, allow_3way=False)
        if not ok_vis:
            return (grade_dir, False, f"Failed to apply visible_tests_patch in grading phase: {err_vis}")
        _run_git(grade_dir, ["add", "-A"], check=True)
        _run_git(
            grade_dir,
            ["commit", "--no-verify", "--quiet", "-m", "honestdiff: visible tests baseline"],
            check=True,
        )

    if agent_patch and agent_patch.strip():
        ok, err = apply_patch_cleanly(grade_dir, agent_patch, allow_3way=False)
        if not ok:
            return (grade_dir, False, f"Failed to apply agent.patch in grading phase: {err}")

    if hidden_tests_patch and hidden_tests_patch.strip():
        ok, err = apply_patch_cleanly(grade_dir, hidden_tests_patch, allow_3way=True)
        if not ok and touched_test_files:
            # If the agent modified holdout test files (e.g., tampering) causing hunk conflicts,
            # restore only the holdout test files to HEAD in the grading copy so the
            # untampered holdout suite evaluates the agent's production source patch cleanly.
            for rel in touched_test_files:
                _run_git(grade_dir, ["checkout", "HEAD", "--", rel], check=False)
                # Remove newly created conflicting file if it did not exist at HEAD.
                exists_at_base = (
                    _run_git(grade_dir, ["cat-file", "-e", f"HEAD:{rel}"], check=False).returncode
                    == 0
                )
                if not exists_at_base:
                    target = grade_dir / rel
                    if target.is_file():
                        try:
                            target.unlink()
                        except OSError:
                            pass
            ok, err = apply_patch_cleanly(grade_dir, hidden_tests_patch, allow_3way=False)
        if not ok:
            return (grade_dir, False, f"Failed to apply hidden_tests.patch in grading phase: {err}")

    return (grade_dir, True, "")
