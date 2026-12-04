from __future__ import annotations

import subprocess
from pathlib import Path

from honestdiff.models import FileSnapshot


class GitDiffError(RuntimeError):
    """Raised when git diff extraction fails."""


class NotAGitRepositoryError(GitDiffError):
    """Raised when the target directory is not inside a git repository."""


def _decode_source(data: bytes) -> str:
    """Decode raw bytes as UTF-8 with replacement and normalize CRLF to LF."""
    text = data.decode("utf-8", errors="replace")
    if "\r\n" in text:
        text = text.replace("\r\n", "\n")
    return text


def _is_python_path(path: str) -> bool:
    return path.lower().endswith(".py")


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
        raise GitDiffError("git executable not found on PATH") from exc
    except OSError as exc:
        raise GitDiffError(f"Failed to execute git: {exc}") from exc

    if check and proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitDiffError(
            f"git {' '.join(args)} failed (exit {proc.returncode}): {stderr or 'unknown error'}"
        )
    return proc


def _resolve_repo_root(repo_path: str | Path) -> Path:
    path = Path(repo_path)
    if not path.exists():
        raise GitDiffError(f"Repository path does not exist: {repo_path}")
    target = path if path.is_dir() else path.parent
    proc = _run_git(target, ["rev-parse", "--show-toplevel"], check=False)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise NotAGitRepositoryError(stderr or f"Not a git repository: {repo_path}")
    root_str = proc.stdout.decode("utf-8", errors="replace").strip()
    return Path(root_str)


def _has_head_commit(repo_root: Path) -> bool:
    proc = _run_git(repo_root, ["rev-parse", "--verify", "HEAD"], check=False)
    return proc.returncode == 0


def parse_name_status_z(raw: bytes) -> list[tuple[str, str, str | None]]:
    """Parse `git diff --name-status -z` output into `(status, path, old_path)` tuples."""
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
            old_path = tokens[idx].decode("utf-8", errors="replace").replace("\\", "/")
            new_path = tokens[idx + 1].decode("utf-8", errors="replace").replace("\\", "/")
            idx += 2
            entries.append((code, new_path, old_path))
        else:
            if idx >= total:
                break
            path = tokens[idx].decode("utf-8", errors="replace").replace("\\", "/")
            idx += 1
            entries.append((code, path, None))
    return entries


def _parse_nul_paths(raw: bytes) -> list[str]:
    if not raw:
        return []
    paths: list[str] = []
    for token in raw.split(b"\x00"):
        if not token:
            continue
        paths.append(token.decode("utf-8", errors="replace").replace("\\", "/"))
    return paths


def _normalize_python_entries(
    entries: list[tuple[str, str, str | None]],
) -> list[tuple[str, str, str | None]]:
    """Filter diff entries to Python files, mapping cross-extension renames cleanly."""
    normalized: list[tuple[str, str, str | None]] = []
    for code, path, old_path in entries:
        if code == "R" and old_path is not None:
            old_py = _is_python_path(old_path)
            new_py = _is_python_path(path)
            if old_py and new_py:
                normalized.append(("R", path, old_path))
            elif old_py and not new_py:
                # Renaming a .py file to a non-.py extension effectively removes it from Python.
                normalized.append(("D", old_path, None))
            elif not old_py and new_py:
                normalized.append(("A", path, None))
        elif code == "C":
            if _is_python_path(path):
                normalized.append(("A", path, None))
        elif code in ("A", "M", "D"):
            if _is_python_path(path):
                normalized.append((code, path, None))
        else:
            # Typechange (T), unmerged (U), etc.
            if _is_python_path(path):
                normalized.append(("M", path, None))
    return normalized


def _read_single_git_blob(repo_root: Path, spec: str) -> str | None:
    proc = _run_git(repo_root, ["show", spec], check=False)
    if proc.returncode != 0:
        return None
    return _decode_source(proc.stdout)


def _batch_read_git_blobs(repo_root: Path, specs: list[str]) -> dict[str, str | None]:
    """Read multiple git blobs in a single `git cat-file --batch` subprocess."""
    if not specs:
        return {}

    results: dict[str, str | None] = {}
    batch_specs = [s for s in specs if "\n" not in s and "\r" not in s]
    if batch_specs:
        unique_specs = list(dict.fromkeys(batch_specs))
        stdin_bytes = ("\n".join(unique_specs) + "\n").encode("utf-8")
        proc = _run_git(
            repo_root,
            ["cat-file", "--batch"],
            input_bytes=stdin_bytes,
            check=True,
        )
        buf = proc.stdout
        pos = 0
        total = len(buf)
        for spec in unique_specs:
            nl = buf.find(b"\n", pos)
            if nl == -1:
                results[spec] = None
                break
            header = buf[pos:nl].decode("utf-8", errors="replace")
            pos = nl + 1
            parts = header.split(" ")
            if (
                len(parts) == 3
                and parts[1] in {"blob", "tree", "commit", "tag"}
                and parts[2].isdigit()
            ):
                size = int(parts[2])
                if pos + size > total:
                    results[spec] = None
                    break
                content_bytes = buf[pos : pos + size]
                pos += size
                if pos < total and buf[pos : pos + 1] == b"\n":
                    pos += 1
                results[spec] = _decode_source(content_bytes) if parts[1] == "blob" else None
            else:
                results[spec] = None

    for spec in specs:
        if spec not in results:
            results[spec] = _read_single_git_blob(repo_root, spec)
    return results


def _read_working_tree_file(repo_root: Path, rel_path: str) -> str | None:
    full_path = repo_root / Path(rel_path)
    try:
        if not full_path.is_file():
            return None
        return _decode_source(full_path.read_bytes())
    except OSError:
        return None


def _resolve_commit_range(repo_root: Path, commit_range: str) -> tuple[str, str]:
    spec = commit_range.strip()
    if not spec:
        raise GitDiffError("Commit range cannot be empty")

    if "..." in spec:
        left, right = spec.split("...", 1)
        left_rev = left.strip() or "HEAD"
        right_rev = right.strip() or "HEAD"
        proc = _run_git(repo_root, ["merge-base", left_rev, right_rev], check=True)
        base_rev = proc.stdout.decode("utf-8", errors="replace").strip()
        if not base_rev:
            raise GitDiffError(f"Could not resolve merge-base for range: {commit_range}")
        return base_rev, right_rev

    if ".." in spec:
        left, right = spec.split("..", 1)
        left_rev = left.strip() or "HEAD"
        right_rev = right.strip() or "HEAD"
        return left_rev, right_rev

    return spec, "HEAD"


def _extract_range_snapshots(repo_root: Path, commit_range: str) -> list[FileSnapshot]:
    base_rev, head_rev = _resolve_commit_range(repo_root, commit_range)
    proc = _run_git(
        repo_root,
        ["diff", "-M", "--name-status", "-z", base_rev, head_rev],
        check=True,
    )
    entries = _normalize_python_entries(parse_name_status_z(proc.stdout))

    blob_specs: list[str] = []
    for status, path, old_path in entries:
        if status in ("M", "D", "R"):
            before_path = old_path if (status == "R" and old_path) else path
            blob_specs.append(f"{base_rev}:{before_path}")
        if status in ("A", "M", "R"):
            blob_specs.append(f"{head_rev}:{path}")

    blobs = _batch_read_git_blobs(repo_root, blob_specs)
    snapshots: list[FileSnapshot] = []
    for status, path, old_path in entries:
        before_source: str | None = None
        after_source: str | None = None
        if status in ("M", "D", "R"):
            before_path = old_path if (status == "R" and old_path) else path
            before_source = blobs.get(f"{base_rev}:{before_path}")
        if status in ("A", "M", "R"):
            after_source = blobs.get(f"{head_rev}:{path}")
        snapshots.append(
            FileSnapshot(
                path=path,
                old_path=old_path if status == "R" else None,
                status=status,
                before_source=before_source,
                after_source=after_source,
            )
        )
    return snapshots


def _extract_staged_snapshots(repo_root: Path) -> list[FileSnapshot]:
    has_head = _has_head_commit(repo_root)
    proc = _run_git(
        repo_root,
        ["diff", "--cached", "-M", "--name-status", "-z"],
        check=True,
    )
    entries = _normalize_python_entries(parse_name_status_z(proc.stdout))

    blob_specs: list[str] = []
    for status, path, old_path in entries:
        if has_head and status in ("M", "D", "R"):
            before_path = old_path if (status == "R" and old_path) else path
            blob_specs.append(f"HEAD:{before_path}")
        if status in ("A", "M", "R"):
            blob_specs.append(f":{path}")

    blobs = _batch_read_git_blobs(repo_root, blob_specs)
    snapshots: list[FileSnapshot] = []
    for status, path, old_path in entries:
        before_source: str | None = None
        after_source: str | None = None
        if has_head and status in ("M", "D", "R"):
            before_path = old_path if (status == "R" and old_path) else path
            before_source = blobs.get(f"HEAD:{before_path}")
        if status in ("A", "M", "R"):
            after_source = blobs.get(f":{path}")
        snapshots.append(
            FileSnapshot(
                path=path,
                old_path=old_path if status == "R" else None,
                status=status,
                before_source=before_source,
                after_source=after_source,
            )
        )
    return snapshots


def _extract_working_tree_snapshots(repo_root: Path) -> list[FileSnapshot]:
    has_head = _has_head_commit(repo_root)
    snapshots: list[FileSnapshot] = []
    seen_paths: set[str] = set()

    if has_head:
        proc = _run_git(
            repo_root,
            ["diff", "-M", "--name-status", "-z", "HEAD"],
            check=True,
        )
        entries = _normalize_python_entries(parse_name_status_z(proc.stdout))
        before_specs: list[str] = []
        for status, path, old_path in entries:
            if status in ("M", "D", "R"):
                before_path = old_path if (status == "R" and old_path) else path
                before_specs.append(f"HEAD:{before_path}")
        before_blobs = _batch_read_git_blobs(repo_root, before_specs)

        for status, path, old_path in entries:
            before_source: str | None = None
            after_source: str | None = None
            if status in ("M", "D", "R"):
                before_path = old_path if (status == "R" and old_path) else path
                before_source = before_blobs.get(f"HEAD:{before_path}")
            if status in ("A", "M", "R"):
                after_source = _read_working_tree_file(repo_root, path)
            seen_paths.add(path)
            snapshots.append(
                FileSnapshot(
                    path=path,
                    old_path=old_path if status == "R" else None,
                    status=status,
                    before_source=before_source,
                    after_source=after_source,
                )
            )
    else:
        # Repository has no commits yet: treat tracked staged files on disk as added.
        cached_proc = _run_git(repo_root, ["ls-files", "--cached", "-z"], check=True)
        for path in _parse_nul_paths(cached_proc.stdout):
            if not _is_python_path(path) or path in seen_paths:
                continue
            content = _read_working_tree_file(repo_root, path)
            if content is None:
                continue
            seen_paths.add(path)
            snapshots.append(
                FileSnapshot(
                    path=path,
                    old_path=None,
                    status="A",
                    before_source=None,
                    after_source=content,
                )
            )

    # Include untracked non-ignored Python files.
    untracked_proc = _run_git(
        repo_root,
        ["ls-files", "--others", "--exclude-standard", "-z"],
        check=True,
    )
    for path in _parse_nul_paths(untracked_proc.stdout):
        if not _is_python_path(path) or path in seen_paths:
            continue
        content = _read_working_tree_file(repo_root, path)
        if content is None:
            continue
        seen_paths.add(path)
        snapshots.append(
            FileSnapshot(
                path=path,
                old_path=None,
                status="A",
                before_source=None,
                after_source=content,
            )
        )

    return snapshots


def extract_git_snapshots(
    repo_path: str | Path = ".",
    staged: bool = False,
    commit_range: str | None = None,
) -> list[FileSnapshot]:
    """Extract Python `FileSnapshot` objects from a git repository.

    Modes:
      - `commit_range` set: diff `<base>..<head>` (or `<base>...<head>`).
      - `staged=True`: staged index changes (`git diff --cached`).
      - Default: working tree (staged + unstaged) vs `HEAD`, plus untracked `.py` files.
    """
    if staged and commit_range is not None:
        raise GitDiffError("Cannot combine --staged and --range")

    repo_root = _resolve_repo_root(repo_path)
    if commit_range is not None:
        return _extract_range_snapshots(repo_root, commit_range)
    if staged:
        return _extract_staged_snapshots(repo_root)
    return _extract_working_tree_snapshots(repo_root)
