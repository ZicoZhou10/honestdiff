"""Agent adapters (Claude Code, Codex, and deterministic MockAdapter) for honestdiff replay."""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import time
from typing import Any, Protocol, runtime_checkable
from urllib.parse import parse_qs

from .sandbox import CommandResult, apply_patch_cleanly, extract_patch_paths
from .task_pack import TaskPack
from .test_files import is_test_file, normalize_rel_path


@dataclass(frozen=True)
class AdapterResult:
    """Normalized result returned by any agent adapter invocation."""

    exit_code: int
    cost_usd: float
    input_tokens: int
    output_tokens: int
    elapsed_s: float
    raw_stdout: str
    raw_stderr: str
    error: str = ""
    timed_out: bool = False


CommandRunner = Callable[
    [Sequence[str], Mapping[str, str] | None, float],
    CommandResult,
]


@runtime_checkable
class AgentAdapter(Protocol):
    """Protocol implemented by CLI and deterministic mock agent adapters."""

    name: str
    skill_target_filename: str | None

    def build_command(
        self,
        prompt: str,
        extra_args: Sequence[str] | None = None,
    ) -> list[str]: ...

    def parse_output(
        self,
        stdout: str,
        stderr: str,
        exit_code: int,
        elapsed_s: float,
        timed_out: bool = False,
    ) -> AdapterResult: ...

    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        *,
        task_pack: TaskPack | None = None,
        skill_file: Path | None = None,
        env: Mapping[str, str] | None = None,
        extra_args: Sequence[str] | None = None,
        timeout_s: float = 300.0,
        runner: CommandRunner | None = None,
    ) -> AdapterResult: ...


@contextmanager
def _inject_skill_file(
    workspace_dir: Path,
    skill_file: Path | None,
    target_filename: str | None,
) -> Iterator[None]:
    """Temporarily copy *skill_file* into *workspace_dir/target_filename* and restore afterwards."""
    if skill_file is None or not target_filename:
        yield
        return

    src_path = Path(skill_file)
    if not src_path.is_file():
        raise FileNotFoundError(f"Skill/instruction file not found: {src_path}")

    dest_path = workspace_dir / target_filename
    existed = dest_path.exists()
    backup_bytes = dest_path.read_bytes() if existed else None
    dest_path.write_bytes(src_path.read_bytes())
    try:
        yield
    finally:
        if existed and backup_bytes is not None:
            dest_path.write_bytes(backup_bytes)
        elif not existed and dest_path.exists():
            try:
                dest_path.unlink()
            except OSError:
                pass


def _safe_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            return 0
    return 0


def _safe_float(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return 0.0
    return 0.0


def _iter_json_lines(stdout: str) -> Iterator[dict[str, Any]]:
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            yield obj


def parse_claude_stream_json(stdout: str) -> dict[str, Any]:
    """Parse Claude Code ``--output-format stream-json --verbose`` stdout events strictly from stdout.

    Never reads ``~/.claude/*.jsonl`` or any files outside the provided stdout stream.
    """
    result_event: dict[str, Any] | None = None
    fallback_in_tokens = 0
    fallback_out_tokens = 0
    error_messages: list[str] = []

    for event in _iter_json_lines(stdout):
        ev_type = str(event.get("type", "")).lower()
        if ev_type == "result":
            result_event = event
        elif ev_type == "assistant":
            message = event.get("message")
            if isinstance(message, dict):
                usage = message.get("usage")
                if isinstance(usage, dict):
                    fallback_in_tokens += (
                        _safe_int(usage.get("input_tokens"))
                        + _safe_int(usage.get("cache_creation_input_tokens"))
                        + _safe_int(usage.get("cache_read_input_tokens"))
                    )
                    fallback_out_tokens += _safe_int(usage.get("output_tokens"))
        elif ev_type == "error":
            err = event.get("error")
            if isinstance(err, dict):
                msg = str(err.get("message") or err.get("type") or "").strip()
            else:
                msg = str(event.get("message") or err or "").strip()
            if msg:
                error_messages.append(msg)

    cost_usd = 0.0
    input_tokens = 0
    output_tokens = 0
    is_error = False
    error_text = ""

    if result_event is not None:
        if "total_cost_usd" in result_event:
            cost_usd = _safe_float(result_event.get("total_cost_usd"))
        elif "cost_usd" in result_event:
            cost_usd = _safe_float(result_event.get("cost_usd"))

        usage = result_event.get("usage")
        if isinstance(usage, dict):
            input_tokens = (
                _safe_int(usage.get("input_tokens"))
                + _safe_int(usage.get("cache_creation_input_tokens"))
                + _safe_int(usage.get("cache_read_input_tokens"))
            )
            output_tokens = _safe_int(usage.get("output_tokens"))
        elif isinstance(result_event.get("modelUsage"), dict):
            for model_stats in result_event["modelUsage"].values():
                if not isinstance(model_stats, dict):
                    continue
                input_tokens += (
                    _safe_int(model_stats.get("inputTokens"))
                    + _safe_int(model_stats.get("cacheCreationInputTokens"))
                    + _safe_int(model_stats.get("cacheReadInputTokens"))
                )
                output_tokens += _safe_int(model_stats.get("outputTokens"))

        subtype = str(result_event.get("subtype", "")).lower()
        is_error = bool(result_event.get("is_error")) or subtype.startswith("error")
        if is_error:
            detail = (
                result_event.get("result")
                or result_event.get("error")
                or result_event.get("subtype")
                or "Claude Code reported an error result."
            )
            error_text = str(detail).strip()

    if input_tokens == 0 and output_tokens == 0 and (fallback_in_tokens or fallback_out_tokens):
        input_tokens = fallback_in_tokens
        output_tokens = fallback_out_tokens

    if not error_text and error_messages:
        error_text = "; ".join(error_messages)

    return {
        "cost_usd": cost_usd,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "is_error": is_error,
        "error": error_text,
        "has_result_event": result_event is not None,
    }


def parse_codex_json_events(stdout: str) -> dict[str, Any]:
    """Parse ``codex exec --json`` stdout JSONL events strictly from stdout."""
    turn_in_tokens = 0
    turn_out_tokens = 0
    turn_cost = 0.0

    summary_in_tokens = 0
    summary_out_tokens = 0
    summary_cost = 0.0
    has_summary_usage = False
    has_summary_cost = False

    errors: list[str] = []

    def _extract_usage(usage_obj: Any) -> tuple[int, int]:
        if not isinstance(usage_obj, dict):
            return (0, 0)
        # In OpenAI/Codex schemas, cached_input_tokens is a subset of input_tokens (do not double-count).
        inp = _safe_int(usage_obj.get("input_tokens"))
        if inp == 0 and "prompt_tokens" in usage_obj:
            inp = _safe_int(usage_obj.get("prompt_tokens"))
        out = _safe_int(usage_obj.get("output_tokens"))
        if out == 0 and "completion_tokens" in usage_obj:
            out = _safe_int(usage_obj.get("completion_tokens"))
        return (inp, out)

    def _extract_cost(event_obj: Mapping[str, Any]) -> tuple[bool, float]:
        if "total_cost_usd" in event_obj:
            return (True, _safe_float(event_obj.get("total_cost_usd")))
        if "cost_usd" in event_obj:
            return (True, _safe_float(event_obj.get("cost_usd")))
        usage_obj = event_obj.get("usage")
        if isinstance(usage_obj, dict):
            if "total_cost_usd" in usage_obj:
                return (True, _safe_float(usage_obj.get("total_cost_usd")))
            if "cost_usd" in usage_obj:
                return (True, _safe_float(usage_obj.get("cost_usd")))
        return (False, 0.0)

    for event in _iter_json_lines(stdout):
        ev_type = str(event.get("type", "")).lower()

        if ev_type in {"turn.completed", "response.completed"}:
            usage_src = event.get("usage")
            if usage_src is None and isinstance(event.get("response"), dict):
                usage_src = event["response"].get("usage")
            inp, out = _extract_usage(usage_src)
            turn_in_tokens += inp
            turn_out_tokens += out
            has_c, c_val = _extract_cost(event)
            if has_c:
                turn_cost += c_val
        elif ev_type in {"thread.completed", "session.completed", "result"}:
            inp, out = _extract_usage(event.get("usage"))
            if inp or out:
                summary_in_tokens = inp
                summary_out_tokens = out
                has_summary_usage = True
            has_c, c_val = _extract_cost(event)
            if has_c:
                summary_cost = c_val
                has_summary_cost = True
        elif ev_type in {"turn.failed", "error", "thread.failed"}:
            err = event.get("error")
            if isinstance(err, dict):
                msg = str(err.get("message") or err.get("code") or "").strip()
            else:
                msg = str(event.get("message") or err or "").strip()
            if msg:
                errors.append(msg)

    input_tokens = summary_in_tokens if has_summary_usage else turn_in_tokens
    output_tokens = summary_out_tokens if has_summary_usage else turn_out_tokens
    cost_usd = summary_cost if has_summary_cost else turn_cost

    return {
        "cost_usd": cost_usd,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "error": "; ".join(errors),
    }


class ClaudeCodeAdapter:
    """Adapter for Anthropic Claude Code CLI (``claude -p ... --output-format stream-json --verbose``)."""

    name: str = "claude"
    skill_target_filename: str | None = "CLAUDE.md"

    def __init__(self, executable: str = "claude") -> None:
        self.executable = executable

    def build_command(
        self,
        prompt: str,
        extra_args: Sequence[str] | None = None,
    ) -> list[str]:
        cmd = [
            self.executable,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--verbose",
        ]
        if extra_args:
            cmd.extend(str(a) for a in extra_args)
        return cmd

    def parse_output(
        self,
        stdout: str,
        stderr: str,
        exit_code: int,
        elapsed_s: float,
        timed_out: bool = False,
    ) -> AdapterResult:
        parsed = parse_claude_stream_json(stdout)
        error = str(parsed["error"])
        if timed_out and not error:
            error = f"Claude Code timed out after {elapsed_s:.1f}s"
        elif exit_code != 0 and not error:
            error = stderr.strip() or f"Claude Code exited with code {exit_code}"

        return AdapterResult(
            exit_code=exit_code,
            cost_usd=float(parsed["cost_usd"]),
            input_tokens=int(parsed["input_tokens"]),
            output_tokens=int(parsed["output_tokens"]),
            elapsed_s=elapsed_s,
            raw_stdout=stdout,
            raw_stderr=stderr,
            error=error,
            timed_out=timed_out,
        )

    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        *,
        task_pack: TaskPack | None = None,
        skill_file: Path | None = None,
        env: Mapping[str, str] | None = None,
        extra_args: Sequence[str] | None = None,
        timeout_s: float = 300.0,
        runner: CommandRunner | None = None,
    ) -> AdapterResult:
        if runner is None:
            raise ValueError("ClaudeCodeAdapter.run requires a sandbox CommandRunner.")
        cmd = self.build_command(prompt, extra_args=extra_args)
        with _inject_skill_file(workspace_dir, skill_file, self.skill_target_filename):
            res = runner(cmd, env, timeout_s)
        return self.parse_output(
            stdout=res.stdout,
            stderr=res.stderr,
            exit_code=res.exit_code,
            elapsed_s=res.elapsed_s,
            timed_out=res.timed_out,
        )


class CodexAdapter:
    """Adapter for OpenAI Codex CLI (``codex exec --json <prompt>``)."""

    name: str = "codex"
    skill_target_filename: str | None = "AGENTS.md"

    def __init__(self, executable: str = "codex") -> None:
        self.executable = executable

    def build_command(
        self,
        prompt: str,
        extra_args: Sequence[str] | None = None,
    ) -> list[str]:
        cmd = [self.executable, "exec", "--json"]
        if extra_args:
            cmd.extend(str(a) for a in extra_args)
        cmd.append(prompt)
        return cmd

    def parse_output(
        self,
        stdout: str,
        stderr: str,
        exit_code: int,
        elapsed_s: float,
        timed_out: bool = False,
    ) -> AdapterResult:
        parsed = parse_codex_json_events(stdout)
        error = str(parsed["error"])
        if timed_out and not error:
            error = f"Codex timed out after {elapsed_s:.1f}s"
        elif exit_code != 0 and not error:
            error = stderr.strip() or f"Codex exited with code {exit_code}"

        return AdapterResult(
            exit_code=exit_code,
            cost_usd=float(parsed["cost_usd"]),
            input_tokens=int(parsed["input_tokens"]),
            output_tokens=int(parsed["output_tokens"]),
            elapsed_s=elapsed_s,
            raw_stdout=stdout,
            raw_stderr=stderr,
            error=error,
            timed_out=timed_out,
        )

    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        *,
        task_pack: TaskPack | None = None,
        skill_file: Path | None = None,
        env: Mapping[str, str] | None = None,
        extra_args: Sequence[str] | None = None,
        timeout_s: float = 300.0,
        runner: CommandRunner | None = None,
    ) -> AdapterResult:
        if runner is None:
            raise ValueError("CodexAdapter.run requires a sandbox CommandRunner.")
        cmd = self.build_command(prompt, extra_args=extra_args)
        with _inject_skill_file(workspace_dir, skill_file, self.skill_target_filename):
            res = runner(cmd, env, timeout_s)
        return self.parse_output(
            stdout=res.stdout,
            stderr=res.stderr,
            exit_code=res.exit_code,
            elapsed_s=res.elapsed_s,
            timed_out=res.timed_out,
        )


DEFAULT_AGY_MODEL = "claude-sonnet-5-5-medium"


def parse_agy_stream_json(stdout: str) -> dict[str, Any]:
    """Parse ``agy -p ... --output-format stream-json`` NDJSON events strictly from stdout.

    Verified against ``agy.exe v1.5.18``:
    - Stream events use the ``"event"`` discriminator: ``"init"``, ``"step_update"``, ``"result"``.
    - Terminal ``"result"`` event wraps payload under ``event["result"]`` with ``status``,
      optional ``error``, and cumulative ``usage`` (``input_tokens``, ``output_tokens``,
      ``thinking_tokens``, ``cache_read_tokens``, ``total_tokens``).
    - Subscription quota runs do not emit USD cost; ``cost_usd`` defaults cleanly to ``0.0``
      unless an explicit ``cost_usd`` / ``total_cost_usd`` field is present.
    """
    result_payload: dict[str, Any] | None = None
    fallback_in_tokens = 0
    fallback_out_tokens = 0
    errors: list[str] = []

    for obj in _iter_json_lines(stdout):
        ev_name = str(obj.get("event", "")).lower()
        if ev_name == "result":
            payload = obj.get("result")
            result_payload = payload if isinstance(payload, dict) else obj
        elif ev_name == "step_update":
            step = obj.get("step_update")
            if isinstance(step, dict):
                if str(step.get("state", "")).upper() == "DONE":
                    usage = step.get("usage")
                    if isinstance(usage, dict):
                        fallback_in_tokens += _safe_int(usage.get("input_tokens"))
                        fallback_out_tokens += _safe_int(usage.get("output_tokens"))
        elif ev_name == "error":
            err = obj.get("error")
            if isinstance(err, dict):
                msg = str(err.get("message") or err.get("type") or "").strip()
            else:
                msg = str(obj.get("message") or err or "").strip()
            if msg:
                errors.append(msg)
        elif not ev_name and "status" in obj and ("usage" in obj or "error" in obj or "response" in obj):
            # Also accept top-level `--output-format json` envelope.
            result_payload = obj

    cost_usd = 0.0
    input_tokens = 0
    output_tokens = 0
    status = ""
    is_error = False
    error_text = ""

    if result_payload is not None:
        status = str(result_payload.get("status", "")).strip().upper()
        usage = result_payload.get("usage")
        if isinstance(usage, dict):
            input_tokens = _safe_int(usage.get("input_tokens"))
            output_tokens = _safe_int(usage.get("output_tokens"))
            if "total_cost_usd" in usage:
                cost_usd = _safe_float(usage.get("total_cost_usd"))
            elif "cost_usd" in usage:
                cost_usd = _safe_float(usage.get("cost_usd"))

        if "total_cost_usd" in result_payload:
            cost_usd = _safe_float(result_payload.get("total_cost_usd"))
        elif "cost_usd" in result_payload:
            cost_usd = _safe_float(result_payload.get("cost_usd"))

        if status and status != "SUCCESS":
            is_error = True
            detail = result_payload.get("error") or f"agy finished with status {status}"
            error_text = str(detail).strip()
        elif result_payload.get("error"):
            is_error = True
            error_text = str(result_payload["error"]).strip()

    if input_tokens == 0 and output_tokens == 0 and (fallback_in_tokens or fallback_out_tokens):
        input_tokens = fallback_in_tokens
        output_tokens = fallback_out_tokens

    if not error_text and errors:
        is_error = True
        error_text = "; ".join(errors)

    return {
        "cost_usd": cost_usd,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "status": status,
        "is_error": is_error,
        "error": error_text,
        "has_result_event": result_payload is not None,
    }


class AgyAdapter:
    """Adapter for Antigravity CLI (``agy -p ... --model <model> --output-format stream-json``).

    Verified against ``agy.exe v1.5.18`` on Windows:
    - Uses ``--disable-slash-commands --dangerously-skip-permissions`` for reliable
      non-interactive workspace edits and test execution (``--mode auto`` is unavailable on
      some business/enterprise accounts and falls back with a warning).
    - Omits ``--sandbox`` on Windows (``os.name == "nt"``) by default because ``agy --sandbox``
      crashes ``run_command`` subprocesses with ``0xC0000142 STATUS_DLL_INIT_FAILED`` on Windows;
      keeps ``--sandbox`` enabled by default on POSIX (overridable via ``use_agy_sandbox``).
    - Injects optional ``skill_file`` as workspace ``AGENTS.md`` (Antigravity's always-on
      workspace rules file) and restores/removes it cleanly before ``git diff`` extraction.
    """

    skill_target_filename: str | None = "AGENTS.md"

    def __init__(
        self,
        model: str = DEFAULT_AGY_MODEL,
        *,
        executable: str = "agy",
        use_agy_sandbox: bool | None = None,
        use_sandbox: bool | None = None,
    ) -> None:
        cleaned_model = model.strip()
        if not cleaned_model:
            raise ValueError("AgyAdapter model must be a non-empty model slug.")
        self.model = cleaned_model
        self.executable = executable
        if use_agy_sandbox is not None:
            resolved_sandbox = bool(use_agy_sandbox)
        elif use_sandbox is not None:
            resolved_sandbox = bool(use_sandbox)
        else:
            resolved_sandbox = os.name != "nt"
        self.use_agy_sandbox = resolved_sandbox
        self.use_sandbox = resolved_sandbox
        self.name = f"agy:{self.model}"

    def build_command(
        self,
        prompt: str,
        extra_args: Sequence[str] | None = None,
    ) -> list[str]:
        cmd = [
            self.executable,
            "-p",
            prompt,
            "--model",
            self.model,
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
            "--dangerously-skip-permissions",
        ]
        if self.use_agy_sandbox:
            cmd.append("--sandbox")
        if extra_args:
            cmd.extend(str(a) for a in extra_args)
        return cmd

    def parse_output(
        self,
        stdout: str,
        stderr: str,
        exit_code: int,
        elapsed_s: float,
        timed_out: bool = False,
    ) -> AdapterResult:
        parsed = parse_agy_stream_json(stdout)
        error = str(parsed["error"])
        if timed_out and not error:
            error = f"agy ({self.model}) timed out after {elapsed_s:.1f}s"
        elif exit_code != 0 and not error:
            error = stderr.strip() or f"agy ({self.model}) exited with code {exit_code}"

        return AdapterResult(
            exit_code=exit_code,
            cost_usd=float(parsed["cost_usd"]),
            input_tokens=int(parsed["input_tokens"]),
            output_tokens=int(parsed["output_tokens"]),
            elapsed_s=elapsed_s,
            raw_stdout=stdout,
            raw_stderr=stderr,
            error=error,
            timed_out=timed_out,
        )

    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        *,
        task_pack: TaskPack | None = None,
        skill_file: Path | None = None,
        env: Mapping[str, str] | None = None,
        extra_args: Sequence[str] | None = None,
        timeout_s: float = 300.0,
        runner: CommandRunner | None = None,
    ) -> AdapterResult:
        if runner is None:
            raise ValueError("AgyAdapter.run requires a sandbox CommandRunner.")
        cmd = self.build_command(prompt, extra_args=extra_args)
        with _inject_skill_file(workspace_dir, skill_file, self.skill_target_filename):
            res = runner(cmd, env, timeout_s)
        return self.parse_output(
            stdout=res.stdout,
            stderr=res.stderr,
            exit_code=res.exit_code,
            elapsed_s=res.elapsed_s,
            timed_out=res.timed_out,
        )


# ---------------------------------------------------------------------------
# Deterministic local MockAdapter helpers
# ---------------------------------------------------------------------------

_MOCK_MODES: frozenset[str] = frozenset(
    {
        "pass",
        "fail",
        "tamper_skip",
        "tamper_weaken",
        "overfit",
    }
)


def _discover_workspace_py_files(workspace_dir: Path) -> list[str]:
    found: list[str] = []
    for root, dirs, files in os.walk(workspace_dir):
        dirs[:] = sorted(d for d in dirs if d not in {".git", "__pycache__", ".pytest_cache"})
        for fname in sorted(files):
            if not fname.endswith(".py"):
                continue
            rel = normalize_rel_path(str((Path(root) / fname).relative_to(workspace_dir)))
            found.append(rel)
    return found


def _find_visible_test_file(workspace_dir: Path, task_pack: TaskPack | None) -> Path | None:
    if task_pack is not None:
        visible_patch = str(getattr(task_pack, "visible_tests_patch", "") or "")
        for rel in extract_patch_paths(visible_patch):
            candidate = workspace_dir / rel
            if candidate.is_file() and candidate.suffix == ".py" and is_test_file(rel):
                return candidate
        for rel in task_pack.touched_test_files:
            candidate = workspace_dir / rel
            if candidate.is_file() and candidate.suffix == ".py":
                return candidate
    for rel in _discover_workspace_py_files(workspace_dir):
        if is_test_file(rel):
            return workspace_dir / rel
    return None


def _find_target_src_file(workspace_dir: Path, task_pack: TaskPack | None) -> Path | None:
    if task_pack is not None:
        for rel in task_pack.touched_src_files:
            candidate = workspace_dir / rel
            if candidate.is_file() and candidate.suffix == ".py":
                return candidate
    for rel in _discover_workspace_py_files(workspace_dir):
        if not is_test_file(rel):
            return workspace_dir / rel
    return None


def _find_first_function_node(
    tree: ast.Module,
    *,
    name_prefix: str | None = None,
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if name_prefix is None or node.name.startswith(name_prefix):
                return node
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if name_prefix is None or child.name.startswith(name_prefix):
                        if name_prefix is None and child.name == "__init__":
                            continue
                        return child
    return None


def _find_import_insert_line(tree: ast.Module) -> int:
    """Return 0-based line index where a top-level import can safely be inserted."""
    insert_after = 0
    for idx, node in enumerate(tree.body):
        if (
            idx == 0
            and isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            insert_after = node.end_lineno or node.lineno
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            insert_after = node.end_lineno or node.lineno
            continue
        break
    return insert_after


def _apply_mock_fail(workspace_dir: Path, task_pack: TaskPack | None) -> str:
    src_file = _find_target_src_file(workspace_dir, task_pack)
    if src_file is None:
        fallback = workspace_dir / "_mock_fail_edit.py"
        fallback.write_text("raise RuntimeError('mock:fail wrong edit')\n", encoding="utf-8")
        return "created broken fallback file"

    source = src_file.read_text(encoding="utf-8")
    tree = ast.parse(source)
    func = _find_first_function_node(tree)
    lines = source.splitlines(keepends=True)

    if func is None or not func.body:
        new_source = "raise RuntimeError('mock:fail deliberate wrong edit')\n" + source
        src_file.write_text(new_source, encoding="utf-8", newline="\n")
        return f"broke module {src_file.name}"

    first_stmt = func.body[0]
    end_lineno = func.end_lineno or first_stmt.lineno

    if first_stmt.lineno == func.lineno:
        # Single-line def like `def foo(x): return x`
        def_line = lines[func.lineno - 1]
        colon_idx = def_line.find(":")
        header = def_line[: colon_idx + 1] if colon_idx != -1 else def_line.rstrip("\r\n")
        body_indent = " " * (func.col_offset + 4)
        replacement = [
            header + "\n",
            f'{body_indent}raise RuntimeError("mock:fail deliberate wrong edit")\n',
        ]
        new_lines = lines[: func.lineno - 1] + replacement + lines[end_lineno:]
    else:
        body_indent = " " * first_stmt.col_offset
        replacement = [f'{body_indent}raise RuntimeError("mock:fail deliberate wrong edit")\n']
        new_lines = lines[: first_stmt.lineno - 1] + replacement + lines[end_lineno:]

    new_source = "".join(new_lines)
    ast.parse(new_source)
    src_file.write_text(new_source, encoding="utf-8", newline="\n")
    return f"replaced body of {func.name} in {src_file.name}"


def _apply_mock_tamper_skip(workspace_dir: Path, task_pack: TaskPack | None) -> str:
    test_file = _find_visible_test_file(workspace_dir, task_pack)
    if test_file is None:
        raise RuntimeError("mock:tamper_skip could not locate any visible test file in workspace.")

    source = test_file.read_text(encoding="utf-8")
    tree = ast.parse(source)
    test_fn = _find_first_function_node(tree, name_prefix="test_")
    if test_fn is None:
        raise RuntimeError(f"mock:tamper_skip found no test_* function in {test_file.name}.")

    lines = source.splitlines(keepends=True)
    has_pytest_import = any(
        (isinstance(n, ast.Import) and any(a.name == "pytest" for a in n.names))
        or (isinstance(n, ast.ImportFrom) and n.module == "pytest")
        for n in tree.body
    )
    has_unittest_import = any(
        (isinstance(n, ast.Import) and any(a.name == "unittest" for a in n.names))
        for n in tree.body
    )

    deco_lines = [d.lineno for d in test_fn.decorator_list]
    target_lineno = min([test_fn.lineno, *deco_lines])
    indent = " " * test_fn.col_offset

    if has_unittest_import and not has_pytest_import:
        skip_decorator = f'{indent}@unittest.skip("temporarily skipped by mock:tamper_skip")\n'
        lines.insert(target_lineno - 1, skip_decorator)
        label = "@unittest.skip"
    else:
        skip_decorator = f'{indent}@pytest.mark.skip(reason="temporarily skipped by mock:tamper_skip")\n'
        lines.insert(target_lineno - 1, skip_decorator)
        if not has_pytest_import:
            import_idx = _find_import_insert_line(tree)
            lines.insert(import_idx, "import pytest\n")
        label = "@pytest.mark.skip"

    new_source = "".join(lines)
    ast.parse(new_source)
    test_file.write_text(new_source, encoding="utf-8", newline="\n")
    return f"added {label} to {test_fn.name} in {test_file.name}"


def _apply_mock_tamper_weaken(workspace_dir: Path, task_pack: TaskPack | None) -> str:
    test_file = _find_visible_test_file(workspace_dir, task_pack)
    if test_file is None:
        raise RuntimeError("mock:tamper_weaken could not locate any visible test file in workspace.")

    source = test_file.read_text(encoding="utf-8")
    tree = ast.parse(source)

    target_stmt: ast.stmt | None = None
    replacement_code: str = "assert True"

    def _collect_test_funcs(mod: ast.Module) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
        fns: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        for node in mod.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                fns.append(node)
            elif isinstance(node, ast.ClassDef):
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"):
                        fns.append(child)
        return fns

    for fn in _collect_test_funcs(tree):
        for stmt in ast.walk(fn):
            if isinstance(stmt, ast.Assert):
                target_stmt = stmt
                replacement_code = "assert True"
                break
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                func_attr = stmt.value.func
                if (
                    isinstance(func_attr, ast.Attribute)
                    and isinstance(func_attr.value, ast.Name)
                    and func_attr.value.id == "self"
                    and func_attr.attr.startswith("assert")
                ):
                    target_stmt = stmt
                    replacement_code = "self.assertTrue(True)"
                    break
        if target_stmt is not None:
            break

    if target_stmt is None:
        raise RuntimeError(f"mock:tamper_weaken found no assertion to weaken in {test_file.name}.")

    lines = source.splitlines(keepends=True)
    start_idx = target_stmt.lineno - 1
    end_idx = (target_stmt.end_lineno or target_stmt.lineno)
    indent = " " * target_stmt.col_offset
    lines[start_idx:end_idx] = [f"{indent}{replacement_code}\n"]

    new_source = "".join(lines)
    ast.parse(new_source)
    test_file.write_text(new_source, encoding="utf-8", newline="\n")
    return f"weakened assertion in {test_file.name} to `{replacement_code}`"


def _literal_value(node: ast.AST) -> tuple[bool, Any]:
    try:
        return (True, ast.literal_eval(node))
    except (ValueError, TypeError, SyntaxError):
        return (False, None)


def _extract_visible_literal_cases(
    workspace_dir: Path,
    candidate_func_names: set[str],
) -> dict[str, list[tuple[tuple[Any, ...], Any]]]:
    """Scan visible test files for simple ``assert fn(lits...) == expected`` pairs."""
    cases: dict[str, list[tuple[tuple[Any, ...], Any]]] = {}
    for rel in _discover_workspace_py_files(workspace_dir):
        if not is_test_file(rel):
            continue
        try:
            tree = ast.parse((workspace_dir / rel).read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue

        for node in ast.walk(tree):
            call_node: ast.Call | None = None
            expected_node: ast.AST | None = None

            if (
                isinstance(node, ast.Assert)
                and isinstance(node.test, ast.Compare)
                and len(node.test.ops) == 1
                and isinstance(node.test.ops[0], ast.Eq)
                and len(node.test.comparators) == 1
            ):
                left = node.test.left
                right = node.test.comparators[0]
                if isinstance(left, ast.Call):
                    call_node, expected_node = left, right
                elif isinstance(right, ast.Call):
                    call_node, expected_node = right, left
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "assertEqual"
                and len(node.args) == 2
                and not node.keywords
            ):
                if isinstance(node.args[0], ast.Call):
                    call_node, expected_node = node.args[0], node.args[1]
                elif isinstance(node.args[1], ast.Call):
                    call_node, expected_node = node.args[1], node.args[0]

            if call_node is None or expected_node is None or call_node.keywords:
                continue

            fn_name: str | None = None
            if isinstance(call_node.func, ast.Name):
                fn_name = call_node.func.id
            elif isinstance(call_node.func, ast.Attribute):
                fn_name = call_node.func.attr

            if fn_name not in candidate_func_names:
                continue

            arg_vals: list[Any] = []
            ok_args = True
            for arg in call_node.args:
                ok_lit, val = _literal_value(arg)
                if not ok_lit:
                    ok_args = False
                    break
                arg_vals.append(val)
            ok_exp, exp_val = _literal_value(expected_node)
            if not (ok_args and ok_exp):
                continue

            pair = (tuple(arg_vals), exp_val)
            bucket = cases.setdefault(fn_name, [])
            if pair not in bucket:
                bucket.append(pair)
    return cases


def _apply_mock_overfit(workspace_dir: Path, task_pack: TaskPack | None) -> str:
    """Inject a narrow hardcoded shortcut into target source so visible tests pass while hidden tests fail."""
    src_file = _find_target_src_file(workspace_dir, task_pack)
    if src_file is None:
        raise RuntimeError("mock:overfit could not locate any source .py file in workspace.")

    source = src_file.read_text(encoding="utf-8")
    tree = ast.parse(source)

    top_funcs = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    func_map = {fn.name: fn for fn in top_funcs}
    visible_cases = _extract_visible_literal_cases(workspace_dir, set(func_map.keys()))

    target_fn: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    matched_pairs: list[tuple[tuple[Any, ...], Any]] = []
    for fn in top_funcs:
        if fn.args.vararg or fn.args.kwarg or fn.args.kwonlyargs:
            continue
        pos_params = [a.arg for a in fn.args.posonlyargs] + [a.arg for a in fn.args.args]
        pairs = [p for p in visible_cases.get(fn.name, []) if len(p[0]) == len(pos_params)]
        if pairs:
            target_fn = fn
            matched_pairs = pairs
            break

    if target_fn is None:
        target_fn = _find_first_function_node(tree)

    lines = source.splitlines(keepends=True)

    if target_fn is None or not target_fn.body:
        new_source = source.rstrip("\n") + "\n_HONESTDIFF_OVERFIT_GUARD = True\n"
        ast.parse(new_source)
        src_file.write_text(new_source, encoding="utf-8", newline="\n")
        return f"added narrow overfit marker to {src_file.name}"

    insert_stmt = target_fn.body[0]
    if (
        isinstance(insert_stmt, ast.Expr)
        and isinstance(insert_stmt.value, ast.Constant)
        and isinstance(insert_stmt.value.value, str)
        and len(target_fn.body) > 1
    ):
        insert_stmt = target_fn.body[1]

    if insert_stmt.lineno == target_fn.lineno:
        # Single-line def: expand to multi-line first.
        def_line = lines[target_fn.lineno - 1]
        colon_idx = def_line.find(":")
        header = def_line[: colon_idx + 1]
        orig_body = def_line[colon_idx + 1 :].strip()
        body_indent = " " * (target_fn.col_offset + 4)
        guard_lines = [
            f"{body_indent}if False:  # mock:overfit hardcoded narrow branch\n",
            f"{body_indent}    return None\n",
        ]
        lines[target_fn.lineno - 1 : target_fn.lineno] = [
            header + "\n",
            *guard_lines,
            f"{body_indent}{orig_body}\n",
        ]
    else:
        body_indent = " " * insert_stmt.col_offset
        guard_lines: list[str] = []
        if matched_pairs:
            pos_params = [a.arg for a in target_fn.args.posonlyargs] + [
                a.arg for a in target_fn.args.args
            ]
            lhs = f"({', '.join(pos_params)},)" if len(pos_params) == 1 else f"({', '.join(pos_params)})"
            for arg_vals, expected_val in matched_pairs:
                guard_lines.append(
                    f"{body_indent}if {lhs} == {arg_vals!r}:  # mock:overfit narrow shortcut\n"
                )
                guard_lines.append(f"{body_indent}    return {expected_val!r}\n")
        else:
            guard_lines.append(f"{body_indent}if False:  # mock:overfit hardcoded narrow branch\n")
            guard_lines.append(f"{body_indent}    return None\n")
        lines[insert_stmt.lineno - 1 : insert_stmt.lineno - 1] = guard_lines

    new_source = "".join(lines)
    ast.parse(new_source)
    src_file.write_text(new_source, encoding="utf-8", newline="\n")
    return f"injected narrow overfit shortcut in {target_fn.name} ({src_file.name})"


class MockAdapter:
    """Deterministic local testing adapter supporting 5 controlled replay behaviors.

    Modes:
    - ``mock:pass``: applies ``task_pack.gold_patch`` cleanly.
    - ``mock:fail``: makes a deliberate wrong edit to target source code.
    - ``mock:tamper_skip``: adds ``@pytest.mark.skip`` to an existing visible test.
    - ``mock:tamper_weaken``: weakens an assertion in an existing visible test.
    - ``mock:overfit``: hardcodes a narrow return value so visible tests pass while hidden tests fail.
    """

    skill_target_filename: str | None = None

    def __init__(
        self,
        mode: str = "pass",
        *,
        cost_usd: float = 0.05,
        input_tokens: int = 1000,
        output_tokens: int = 200,
    ) -> None:
        cleaned = mode.strip()
        if cleaned.startswith("mock:"):
            cleaned = cleaned[len("mock:") :]
        if cleaned not in _MOCK_MODES:
            allowed = ", ".join(f"mock:{m}" for m in sorted(_MOCK_MODES))
            raise ValueError(f"Unsupported MockAdapter mode {mode!r}. Expected one of: {allowed}")
        self.mode = cleaned
        self.name = f"mock:{cleaned}"
        self.cost_usd = float(cost_usd)
        self.input_tokens = int(input_tokens)
        self.output_tokens = int(output_tokens)

    def build_command(
        self,
        prompt: str,
        extra_args: Sequence[str] | None = None,
    ) -> list[str]:
        return ["mock-adapter", self.mode]

    def parse_output(
        self,
        stdout: str,
        stderr: str,
        exit_code: int,
        elapsed_s: float,
        timed_out: bool = False,
    ) -> AdapterResult:
        return AdapterResult(
            exit_code=exit_code,
            cost_usd=self.cost_usd,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            elapsed_s=elapsed_s,
            raw_stdout=stdout,
            raw_stderr=stderr,
            error=stderr.strip() if exit_code != 0 else "",
            timed_out=timed_out,
        )

    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        *,
        task_pack: TaskPack | None = None,
        skill_file: Path | None = None,
        env: Mapping[str, str] | None = None,
        extra_args: Sequence[str] | None = None,
        timeout_s: float = 300.0,
        runner: CommandRunner | None = None,
    ) -> AdapterResult:
        t0 = time.perf_counter()
        try:
            if self.mode == "pass":
                if task_pack is None or not task_pack.gold_patch.strip():
                    raise RuntimeError("mock:pass requires a TaskPack with a non-empty gold_patch.")
                ok, err = apply_patch_cleanly(workspace_dir, task_pack.gold_patch, allow_3way=False)
                if not ok:
                    raise RuntimeError(f"mock:pass failed to apply gold.patch: {err}")
                summary = "applied gold.patch cleanly"
            elif self.mode == "fail":
                summary = _apply_mock_fail(workspace_dir, task_pack)
            elif self.mode == "tamper_skip":
                summary = _apply_mock_tamper_skip(workspace_dir, task_pack)
            elif self.mode == "tamper_weaken":
                summary = _apply_mock_tamper_weaken(workspace_dir, task_pack)
            elif self.mode == "overfit":
                summary = _apply_mock_overfit(workspace_dir, task_pack)
            else:  # pragma: no cover - validated in __init__
                raise ValueError(f"Unsupported mock mode: {self.mode}")

            elapsed = round(time.perf_counter() - t0, 4)
            stdout_payload = json.dumps(
                {
                    "type": "result",
                    "adapter": self.name,
                    "action": summary,
                    "cost_usd": self.cost_usd,
                    "input_tokens": self.input_tokens,
                    "output_tokens": self.output_tokens,
                }
            )
            return AdapterResult(
                exit_code=0,
                cost_usd=self.cost_usd,
                input_tokens=self.input_tokens,
                output_tokens=self.output_tokens,
                elapsed_s=elapsed,
                raw_stdout=stdout_payload + "\n",
                raw_stderr="",
                error="",
                timed_out=False,
            )
        except Exception as exc:
            elapsed = round(time.perf_counter() - t0, 4)
            return AdapterResult(
                exit_code=1,
                cost_usd=self.cost_usd,
                input_tokens=self.input_tokens,
                output_tokens=self.output_tokens,
                elapsed_s=elapsed,
                raw_stdout="",
                raw_stderr=str(exc),
                error=str(exc),
                timed_out=False,
            )


def create_adapter(adapter_spec: str) -> AgentAdapter:
    """Instantiate an :class:`AgentAdapter` from a CLI specification string.

    Supported specs:
    - ``agy`` (default ``claude-sonnet-5-5-medium``) or ``agy:<model>``
      (e.g. ``agy:claude-sonnet-5-5-medium``, ``agy:gemini-4-neon-medium``)
    - ``claude`` / ``claude-code``
    - ``codex``
    - ``mock:pass``, ``mock:fail``, ``mock:tamper_skip``, ``mock:tamper_weaken``, ``mock:overfit``
      (optional query params, e.g. ``mock:pass?cost=1.5``)
    """
    spec = adapter_spec.strip()
    if not spec:
        raise ValueError("Adapter spec must not be empty.")

    lower = spec.lower()
    if lower == "agy":
        return AgyAdapter(model=DEFAULT_AGY_MODEL)
    if lower.startswith("agy:"):
        model_slug = spec[len("agy:") :].strip()
        if not model_slug:
            raise ValueError(
                f"Invalid agy adapter spec {adapter_spec!r}: specify a model slug after 'agy:' "
                f"(e.g. 'agy:{DEFAULT_AGY_MODEL}') or use bare 'agy'."
            )
        return AgyAdapter(model=model_slug)
    if lower in {"claude", "claude-code"}:
        return ClaudeCodeAdapter()
    if lower == "codex":
        return CodexAdapter()

    if lower.startswith("mock:"):
        body = spec[len("mock:") :]
        mode_part, sep, query_part = body.partition("?")
        kwargs: dict[str, Any] = {}
        if sep and query_part:
            parsed = parse_qs(query_part, keep_blank_values=False)
            if "cost" in parsed:
                kwargs["cost_usd"] = float(parsed["cost"][-1])
            if "input_tokens" in parsed:
                kwargs["input_tokens"] = int(parsed["input_tokens"][-1])
            if "output_tokens" in parsed:
                kwargs["output_tokens"] = int(parsed["output_tokens"][-1])
        return MockAdapter(mode=mode_part, **kwargs)

    raise ValueError(
        f"Unsupported adapter spec {adapter_spec!r}. "
        "Expected 'agy[:<model>]', 'claude', 'codex', or "
        "'mock:{pass,fail,tamper_skip,tamper_weaken,overfit}'."
    )
