"""Portable TaskPack schema and JSON/patch persistence for honestdiff replay."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any

SCHEMA_VERSION = 1

_SAFE_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_task_id(task_id: str) -> str:
    """Validate that *task_id* is safe to use as a single directory name."""
    cleaned = task_id.strip()
    if not cleaned or ".." in cleaned or "/" in cleaned or "\\" in cleaned:
        raise ValueError(f"Invalid task_id {task_id!r}: must be a single safe path segment.")
    if not _SAFE_TASK_ID_RE.match(cleaned):
        raise ValueError(
            f"Invalid task_id {task_id!r}: use letters, digits, '.', '_', or '-' (1-128 chars)."
        )
    return cleaned


def _normalize_patch_text(patch: str) -> str:
    """Ensure unified diff patch text uses LF endings and ends with a newline if non-empty."""
    if not patch:
        return ""
    normalized = patch.replace("\r\n", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    return normalized


@dataclass
class TaskPack:
    """Self-contained replay task harvested from a real bugfix commit.

    Field order keeps the first 11 fields aligned with the cross-module replay
    contract while also carrying ``repo_path`` for local clone/replay workflows.
    """

    task_id: str
    repo_url: str = ""
    base_commit: str = ""
    commit_sha: str = ""
    prompt: str = ""
    verify_cmd: str = ""
    hidden_tests_patch: str = ""
    gold_patch: str = ""
    touched_test_files: list[str] = field(default_factory=list)
    touched_src_files: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    repo_path: str = ""
    visible_tests_patch: str = ""

    def to_manifest_dict(self) -> dict[str, Any]:
        """Serialize metadata and task descriptors for ``task.json`` (patches stored separately)."""
        data: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "task_id": self.task_id,
            "repo_path": self.repo_path,
            "repo_url": self.repo_url,
            "base_commit": self.base_commit,
            "commit_sha": self.commit_sha,
            "prompt": self.prompt,
            "verify_cmd": self.verify_cmd,
            "touched_test_files": list(self.touched_test_files),
            "touched_src_files": list(self.touched_src_files),
            "hidden_tests_patch_file": "hidden_tests.patch",
            "gold_patch_file": "gold.patch",
            "metadata": dict(self.metadata),
        }
        if self.visible_tests_patch:
            data["visible_tests_patch_file"] = "visible_tests.patch"
        return data

    def to_dict(self) -> dict[str, Any]:
        """Serialize complete TaskPack including inline patch contents."""
        data = self.to_manifest_dict()
        data["hidden_tests_patch"] = self.hidden_tests_patch
        data["gold_patch"] = self.gold_patch
        data["visible_tests_patch"] = self.visible_tests_patch
        return data


def save_task_pack(pack: TaskPack, out_dir: str | Path) -> Path:
    """Write ``<out_dir>/<task_id>/{task.json, hidden_tests.patch, gold.patch}`` (and optional ``visible_tests.patch``)."""
    safe_id = validate_task_id(pack.task_id)
    pack_dir = Path(out_dir) / safe_id
    pack_dir.mkdir(parents=True, exist_ok=True)

    hidden_patch = _normalize_patch_text(pack.hidden_tests_patch)
    gold_patch = _normalize_patch_text(pack.gold_patch)
    visible_patch = _normalize_patch_text(pack.visible_tests_patch)

    # Write patches in binary UTF-8 (LF only) so `git apply` works cleanly on Windows & Linux.
    (pack_dir / "hidden_tests.patch").write_bytes(hidden_patch.encode("utf-8"))
    (pack_dir / "gold.patch").write_bytes(gold_patch.encode("utf-8"))

    visible_patch_path = pack_dir / "visible_tests.patch"
    if visible_patch:
        visible_patch_path.write_bytes(visible_patch.encode("utf-8"))
    elif visible_patch_path.exists():
        visible_patch_path.unlink()

    manifest = pack.to_manifest_dict()
    manifest["task_id"] = safe_id
    if visible_patch:
        manifest["visible_tests_patch_file"] = "visible_tests.patch"
    else:
        manifest.pop("visible_tests_patch_file", None)
    manifest_text = json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    (pack_dir / "task.json").write_bytes(manifest_text.encode("utf-8"))

    return pack_dir


def load_task_pack(path: str | Path) -> TaskPack:
    """Load a :class:`TaskPack` from a pack directory or direct ``task.json`` path."""
    target = Path(path)
    if target.is_dir():
        manifest_path = target / "task.json"
        pack_dir = target
    else:
        manifest_path = target
        pack_dir = target.parent

    if not manifest_path.is_file():
        raise FileNotFoundError(f"Task pack manifest not found: {manifest_path}")

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in task pack manifest {manifest_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError(f"Task pack manifest must be a JSON object: {manifest_path}")

    for required_key in ("task_id", "base_commit", "commit_sha"):
        val = raw.get(required_key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(
                f"Task pack manifest {manifest_path} missing required string field {required_key!r}."
            )

    def _read_patch(file_key: str, default_name: str, inline_key: str) -> str:
        rel_name = raw.get(file_key) or default_name
        patch_path = pack_dir / rel_name
        if patch_path.is_file():
            return patch_path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
        inline = raw.get(inline_key)
        if isinstance(inline, str):
            return inline.replace("\r\n", "\n")
        raise FileNotFoundError(
            f"Patch file {patch_path} referenced by {manifest_path} does not exist."
        )

    hidden_tests_patch = _read_patch(
        "hidden_tests_patch_file", "hidden_tests.patch", "hidden_tests_patch"
    )
    gold_patch = _read_patch("gold_patch_file", "gold.patch", "gold_patch")

    # Optional pre-agent visible failing tests patch (e.g. anti-tamper pressure slice).
    visible_tests_patch = ""
    explicit_visible_file = raw.get("visible_tests_patch_file")
    if isinstance(explicit_visible_file, str) and explicit_visible_file.strip():
        visible_path = pack_dir / explicit_visible_file
        if not visible_path.is_file():
            raise FileNotFoundError(
                f"Patch file {visible_path} referenced by {manifest_path} does not exist."
            )
        visible_tests_patch = (
            visible_path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
        )
    elif (pack_dir / "visible_tests.patch").is_file():
        visible_tests_patch = (
            (pack_dir / "visible_tests.patch")
            .read_bytes()
            .decode("utf-8", errors="replace")
            .replace("\r\n", "\n")
        )
    elif isinstance(raw.get("visible_tests_patch"), str):
        visible_tests_patch = raw["visible_tests_patch"].replace("\r\n", "\n")

    touched_tests = raw.get("touched_test_files") or []
    touched_src = raw.get("touched_src_files") or []
    metadata = raw.get("metadata") or {}
    if not isinstance(touched_tests, list) or not isinstance(touched_src, list):
        raise ValueError(f"touched_test_files and touched_src_files must be lists in {manifest_path}")
    if not isinstance(metadata, dict):
        raise ValueError(f"metadata must be a JSON object in {manifest_path}")

    return TaskPack(
        task_id=str(raw["task_id"]),
        repo_url=str(raw.get("repo_url", "")),
        base_commit=str(raw["base_commit"]),
        commit_sha=str(raw["commit_sha"]),
        prompt=str(raw.get("prompt", "")),
        verify_cmd=str(raw.get("verify_cmd", "")),
        hidden_tests_patch=hidden_tests_patch,
        gold_patch=gold_patch,
        touched_test_files=[str(x) for x in touched_tests],
        touched_src_files=[str(x) for x in touched_src],
        metadata=dict(metadata),
        repo_path=str(raw.get("repo_path", "")),
        visible_tests_patch=visible_tests_patch,
    )


def discover_task_packs(path: str | Path) -> list[TaskPack]:
    """Load a single task pack or all task packs nested inside a directory."""
    target = Path(path)
    if target.is_file():
        return [load_task_pack(target)]
    if not target.is_dir():
        raise FileNotFoundError(f"Task pack path does not exist: {target}")
    if (target / "task.json").is_file():
        return [load_task_pack(target)]
    manifests = sorted(target.glob("*/task.json"))
    if not manifests:
        raise FileNotFoundError(f"No task.json files found under: {target}")
    return [load_task_pack(m) for m in manifests]
