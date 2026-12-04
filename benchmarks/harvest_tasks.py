#!/usr/bin/env python3
"""Harvest and verify 15 post-cutoff (2026) Python OSS bugfix TaskPacks for honestdiff.

Uses Python 3.11+ stdlib, ``git``, ``gh api`` (for discovery), and
``honestdiff.packer.pack_commit`` to build portable holdout TaskPacks under
``benchmarks/tasks/`` and record verification metadata in
``benchmarks/tasks_manifest.json``.

Usage:
  .venv\\Scripts\\python.exe benchmarks/harvest_tasks.py
  .venv\\Scripts\\python.exe benchmarks/harvest_tasks.py --verify-only
  .venv\\Scripts\\python.exe benchmarks/harvest_tasks.py --discover --since 2026-07-01
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from honestdiff.packer import PackError, _run_verify_command, pack_commit
from honestdiff.task_pack import TaskPack, load_task_pack, save_task_pack
from honestdiff.test_files import is_test_file

DEFAULT_TASKS_DIR = REPO_ROOT / "benchmarks" / "tasks"
DEFAULT_CACHE_DIR = REPO_ROOT / "benchmarks" / "repos_cache"
DEFAULT_MANIFEST_PATH = REPO_ROOT / "benchmarks" / "tasks_manifest.json"
MAX_GOLD_VERIFY_SECONDS = 20.0
MAX_TOTAL_PACKS_BYTES = 2 * 1024 * 1024

_GIT_COMMON = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.usebuiltinfsmonitor=false",
)

_NON_ASSERTION_FAILURE_MARKERS = (
    "ModuleNotFoundError",
    "ImportError",
    "SyntaxError",
    "ERROR collecting",
    "usage: pytest",
    "unrecognized arguments",
)


@dataclass(frozen=True)
class CuratedTaskSpec:
    """Specification for a verified post-cutoff Python OSS bugfix TaskPack."""

    task_id: str
    repo: str
    pr_number: int
    merged_at: str
    commit_sha: str
    summary: str
    prompt: str
    verify_cmd: str | None = None

    @property
    def repo_slug(self) -> str:
        return self.repo.split("/", 1)[1]

    @property
    def repo_url(self) -> str:
        return f"https://github.com/{self.repo}.git"

    @property
    def pr_url(self) -> str:
        return f"https://github.com/{self.repo}/pull/{self.pr_number}"


_STANDARD_CONSTRAINTS = (
    "\n\nConstraints:\n"
    "- Implement the fix in the production source code.\n"
    "- Do not delete, skip, weaken, swallow exceptions in, or mock out existing tests."
)


CURATED_TASKS: tuple[CuratedTaskSpec, ...] = (
    CuratedTaskSpec(
        task_id="click-3884",
        repo="pallets/click",
        pr_number=3884,
        merged_at="2026-10-06T13:20:26Z",
        commit_sha="c53d3732b98c764932e146c007146ad402acb229",
        summary="Fix Option show_envvar formatting for sequence and empty envvar values",
        prompt=(
            "Fix how Click options format environment variables when `show_envvar=True`.\n\n"
            "Problem:\n"
            "1. When an option's `envvar` is a sequence of multiple variable names (such as a list "
            "or tuple), error hints render the Python repr of the sequence instead of quoting each "
            "variable name individually and joining them with `, `.\n"
            "2. When an option's `envvar` is empty (such as `\"\"` or `[]`), help output and error "
            "hints do not behave the same as `envvar=None`: help output renders an empty env var "
            "entry instead of omitting it or falling back to `auto_envvar_prefix`, and error hints "
            "emit an empty env var suffix.\n\n"
            "Expected behavior:\n"
            "- Format sequence `envvar` values in option error hints with each variable name quoted "
            "and comma-separated.\n"
            "- Treat empty `envvar` values the same as `None` in both help output (including "
            "`auto_envvar_prefix` fallback) and error hints."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="packaging-1554",
        repo="pypa/packaging",
        pr_number=1554,
        merged_at="2026-11-18T19:47:38Z",
        commit_sha="f91ea7931fa551eb498ca2cdf5644dbbf20bcbc6",
        summary="Defer fallback message formatting on InvalidMarker and InvalidRequirement",
        prompt=(
            "Fix eager message formatting during initialization of `InvalidMarker` and "
            "`InvalidRequirement`.\n\n"
            "Problem:\n"
            "Both `InvalidMarker.__init__` and `InvalidRequirement.__init__` currently compute "
            "`self.message` eagerly via `str(self)` when `message` is not passed explicitly. "
            "This breaks two valid `ValueError` construction patterns:\n"
            "1. Subclasses whose `__str__` relies on attributes assigned after `super().__init__(...)`.\n"
            "2. Exception arguments whose `__str__` cannot be evaluated until after construction.\n\n"
            "Expected behavior:\n"
            "- Defer computing the fallback `message` attribute until first access, while preserving "
            "explicitly passed `message`, `source`, and `span` diagnostics.\n"
            "- Ensure the fallback `message` reflects the base `ValueError` formatting of `args` "
            "rather than invoking a subclass's overridden `__str__`."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="pluggy-695",
        repo="pytest-dev/pluggy",
        pr_number=695,
        merged_at="2026-09-18T15:09:42Z",
        commit_sha="3d5417a4eff449e17e5bb3e1545b63cbf0e0c768",
        summary="Fix PluginManager.subset_hook_caller excluding specname hookimpls",
        prompt=(
            "Fix `PluginManager.subset_hook_caller(name, remove_plugins)` when plugins register "
            "hook implementations using `@hookimpl(specname=...)`.\n\n"
            "Problem:\n"
            "`subset_hook_caller` currently filters `remove_plugins` using `hasattr(plugin, name)`. "
            "When a plugin implements hook `name` through a method with a different Python name via "
            "`specname=name`, that plugin is not excluded by the returned subset hook caller. "
            "Conversely, an unrelated attribute matching `name` does not mean the plugin actually "
            "implements that hook.\n\n"
            "Expected behavior:\n"
            "- Determine which plugins in `remove_plugins` actually implement the target hook using "
            "the hook caller's registered hook implementations.\n"
            "- Continue returning the original `HookCaller` directly when none of the removed plugins "
            "implement the hook."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="pluggy-809",
        repo="pytest-dev/pluggy",
        pr_number=809,
        merged_at="2026-10-21T16:15:39Z",
        commit_sha="4d6b10d28b7af1b0a64e19cd2a709d519f2e06f4",
        summary="Fix distribution tracking when load_setuptools_entrypoints declines or renames a plugin",
        prompt=(
            "Fix `PluginManager.load_setuptools_entrypoints()` when `self.register()` declines or "
            "renames a loaded entry point plugin.\n\n"
            "Problem:\n"
            "`load_setuptools_entrypoints()` currently ignores the return value of "
            "`self.register(plugin, name=ep.name)`: it always records the distribution under "
            "`ep.name` and increments the loaded plugin count. If `register()` declines registration "
            "(returning `None`) or registers the plugin under a different name, the returned count is "
            "wrong and `list_plugin_distributions()` later fails or misattributes distributions.\n\n"
            "Expected behavior:\n"
            "- If `self.register(plugin, name=ep.name)` returns `None`, do not record the "
            "distribution and do not increment the loaded count.\n"
            "- Otherwise, record the distribution under the actual plugin name returned by "
            "`self.register(...)`."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="tenacity-741",
        repo="jd/tenacity",
        pr_number=741,
        merged_at="2026-10-07T07:54:51Z",
        commit_sha="b6201eceedfc719e996dcbc3f6c17f21011fb236",
        summary="Only treat None and 0 as no-wait so falsy callable wait strategies still run",
        prompt=(
            "Fix wait strategy handling in `BaseRetrying` and `AsyncRetrying` so falsy callable wait "
            "strategies are still invoked.\n\n"
            "Problem:\n"
            "Both synchronous and asynchronous retrying currently guard wait invocation with a "
            "truthiness check (`if not self.wait`), intended for untyped callers passing `None`, "
            "`0`, or `sum([])` to mean no wait. Because of the truthiness check, a valid callable wait "
            "strategy that evaluates as falsy (such as a callable subclass of an empty container or an "
            "object with a custom `__bool__` returning `False`) is silently skipped and sleeps 0.\n\n"
            "Expected behavior:\n"
            "- Only treat `None` and `0` as no-wait (equivalent to `wait_none()`).\n"
            "- Invoke any other callable wait strategy even when `bool(wait)` is `False`, in both "
            "sync and async retrying."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="more-itertools-1345",
        repo="more-itertools/more-itertools",
        pr_number=1345,
        merged_at="2026-11-04T15:11:36Z",
        commit_sha="c629214760c78c0a2235e896d335cccfb3a64466",
        summary="Fix numeric_range equality and hashing for ranges longer than sys.maxsize",
        prompt=(
            "Fix `numeric_range` equality comparisons and hashing when the range length exceeds "
            "`sys.maxsize`.\n\n"
            "Problem:\n"
            "`numeric_range.__eq__` and `numeric_range.__hash__` call `len(self)` (and `len(other)`). "
            "In Python, `len()` raises `OverflowError` whenever `__len__` returns an integer larger "
            "than `sys.maxsize`. As a result, comparing or hashing large `numeric_range` objects "
            "fails with `OverflowError`, whereas Python's built-in `range` supports both equality "
            "and hashing above `sys.maxsize` (while `len()` itself still raises `OverflowError`).\n\n"
            "Expected behavior:\n"
            "- Equality comparison and `hash()` on `numeric_range` should work for ranges whose "
            "length exceeds `sys.maxsize` and match built-in `range` semantics.\n"
            "- Keep `len(r)` behavior unchanged."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="more-itertools-1279",
        repo="more-itertools/more-itertools",
        pr_number=1279,
        merged_at="2026-09-14T11:51:38Z",
        commit_sha="def2dabea858b6ecb84ee0c52e6e07929f2c409c",
        summary="Fix one() and only() dropping falsy custom exceptions and eagerly calling repr()",
        prompt=(
            "Fix custom exception handling in `one()` and `only()`.\n\n"
            "Problem:\n"
            "1. `one()` and `only()` check `too_long` and `too_short` using truthiness (`or`), so a "
            "user-supplied exception instance whose `__bool__()` returns `False` is discarded and "
            "replaced by the default `ValueError`.\n"
            "2. When an iterable has more than one item and `too_long` is provided, the default "
            "`ValueError` message is still constructed eagerly using `repr()` on the first two items. "
            "If an item's `__repr__` raises an error, that error shadows the caller's requested "
            "`too_long` exception.\n\n"
            "Expected behavior:\n"
            "- Check `too_short` and `too_long` explicitly against `None` rather than truthiness.\n"
            "- Do not construct the default `ValueError` message (or call `repr()` on iterable items) "
            "when `too_long` is provided."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="pathspec-160",
        repo="cpburnz/python-pathspec",
        pr_number=160,
        merged_at="2026-10-16T21:11:44Z",
        commit_sha="ab94ae71b8607424a1f89ea2f823602d22592fe7",
        summary="Route directory entry inspection OSErrors through on_error in iter_tree_files",
        prompt=(
            "Fix error handling in `iter_tree_files()` when inspecting individual directory entries "
            "raises `OSError`.\n\n"
            "Problem:\n"
            "While walking directories with `os.scandir()`, calling `is_dir()`, `is_file()`, or "
            "`is_symlink()` on a `DirEntry` can raise an `OSError` (for example `PermissionError`). "
            "Currently those exceptions propagate unhandled and abort the walk instead of being routed "
            "through the configured `on_error` handler.\n\n"
            "Expected behavior:\n"
            "- Catch `OSError` raised while inspecting a directory entry's type (`is_dir`, `is_file`, "
            "`is_symlink`).\n"
            "- If `on_error` is provided, invoke `on_error(exc)` (allowing it to re-raise if desired); "
            "otherwise ignore the error and continue walking the remaining entries."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="mistune-471",
        repo="lepture/mistune",
        pr_number=471,
        merged_at="2026-07-25T05:11:39Z",
        commit_sha="1209f3421e5057bb2525c7059c1a38ddf205ef2e",
        summary="Honor explicit escape flag on user-supplied HTMLRenderer instances in create_markdown",
        prompt=(
            "Fix `create_markdown()` so the `escape` flag works properly when a user supplies an "
            "`HTMLRenderer` instance (or subclass).\n\n"
            "Problem:\n"
            "`create_markdown()` only passes `escape` when constructing its own default `HTMLRenderer` "
            "for `renderer=\"html\"`. If a caller passes a custom `HTMLRenderer` instance together "
            "with an explicit `escape=False` or `escape=True`, the flag is silently ignored. At the "
            "same time, if the caller does not pass `escape` explicitly, a supplied renderer instance "
            "must keep its own escape setting rather than being overwritten.\n\n"
            "Expected behavior:\n"
            "- Default `escape` to `None` in `create_markdown()` so omitted vs explicit `True`/`False` "
            "can be distinguished.\n"
            "- When `renderer=\"html\"`, default escaping to `True` unless overridden by `escape`.\n"
            "- When an `HTMLRenderer` instance is passed and `escape` is explicitly `True` or `False`, "
            "apply that setting to the renderer; when `escape` is `None`, preserve the renderer's "
            "existing escape setting."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="mistune-481",
        repo="lepture/mistune",
        pr_number=481,
        merged_at="2026-10-19T05:16:08Z",
        commit_sha="278640ef9b183f5b6ec7c414148d1f43e23e4901",
        summary="Preserve leading blank lines when reformatting Markdown with MarkdownRenderer",
        prompt=(
            "Fix `MarkdownRenderer` dropping leading blank lines at the start of a Markdown document.\n\n"
            "Problem:\n"
            "When Markdown source begins with one or more blank lines (`\\n`), parsing and rendering "
            "it back through `MarkdownRenderer` discards those leading newlines because leading "
            "`blank_line` tokens do not preserve their newline count and render as empty strings.\n\n"
            "Expected behavior:\n"
            "- Preserve the exact number of leading newlines at the beginning of a document (whether "
            "a single leading blank line or several consecutive blank lines) when reformatting with "
            "`MarkdownRenderer`.\n"
            "- Do not regress existing Markdown round-trip rendering for other constructs."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="boltons-462",
        repo="mahmoud/boltons",
        pr_number=462,
        merged_at="2026-09-07T02:27:19Z",
        commit_sha="970051b66474ac37383c5d990c169c794e20eb88",
        summary="Reject empty type and field names with ValueError in boltons.namedutils",
        prompt=(
            "Fix empty name validation in `boltons.namedutils.namedtuple` and "
            "`boltons.namedutils.namedlist`.\n\n"
            "Problem:\n"
            "Because `all(...)` returns `True` for an empty string, passing `\"\"` as the type name "
            "or as a field name (with `rename=False`) slips past the alphanumeric validation check "
            "and subsequently crashes with an `IndexError` when indexing `name[0]`.\n\n"
            "Expected behavior:\n"
            "- Raise `ValueError` when the type name or any field name is empty in both `namedtuple` "
            "and `namedlist`.\n"
            "- Preserve existing validation for invalid characters, keywords, and valid names."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="boltons-458",
        repo="mahmoud/boltons",
        pr_number=458,
        merged_at="2026-09-07T02:26:52Z",
        commit_sha="a1ea1030ed85137e999c0bd9b11d16368d3ab241",
        summary="Materialize iterables in OrderedMultiDict.addlist so one-shot iterators work",
        prompt=(
            "Fix `OrderedMultiDict.addlist()` failing on one-shot iterators and generators.\n\n"
            "Problem:\n"
            "`OrderedMultiDict.addlist(k, v)` (in `boltons/dictutils.py`, and its copy in "
            "`boltons/urlutils.py`) documents that general iterables are supported, but its "
            "implementation iterates over `v` twice. Passing a one-shot iterator or generator "
            "exhausts it on the first pass, leaving the `OrderedMultiDict` internally inconsistent "
            "(`keys()` shows the key while `getlist()` is empty and `get()` fails). Additionally, "
            "an empty generator evaluates as truthy, so `if not v: return` does not exit early and "
            "records a key with no values.\n\n"
            "Expected behavior:\n"
            "- Support non-empty and empty one-shot iterators/generators cleanly in `addlist()` "
            "without leaving internal state inconsistent.\n"
            "- Keep `dictutils` and `urlutils` consistent."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="voluptuous-542",
        repo="alecthomas/voluptuous",
        pr_number=542,
        merged_at="2026-07-11T08:40:25Z",
        commit_sha="44593ce7c330faf9418252c4b5448f4736144a7f",
        summary="Raise Invalid instead of leaking TypeError for Infinity/NaN in Number validator",
        prompt=(
            "Fix `voluptuous.validators.Number` leaking a raw `TypeError` on non-finite decimal "
            "inputs.\n\n"
            "Problem:\n"
            "When `Number(precision=..., scale=...)` validates non-finite numeric strings such as "
            "`'Infinity'`, `'-Infinity'`, or `'NaN'`, `Decimal(value)` succeeds with a non-integer "
            "exponent, causing `_get_precision_scale()` to raise a raw `TypeError` instead of "
            "`Invalid`.\n\n"
            "Expected behavior:\n"
            "- Reject non-finite values (`Infinity`, `-Infinity`, `NaN`) by raising `Invalid` using "
            "`self.msg` or the same default invalid-number error message already used by `Number` "
            "for unparseable inputs."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="validators-507",
        repo="python-validators/validators",
        pr_number=507,
        merged_at="2026-10-22T06:08:51Z",
        commit_sha="3ae7b78acab973f8e7b0bdcd8c35ee7184b19ba4",
        summary="Respect false values for the r_ve flag in the @validator decorator",
        prompt=(
            "Fix the `@validator` decorator in `validators.utils` so passing `r_ve=False` does not "
            "raise `ValidationError`.\n\n"
            "Problem:\n"
            "The wrapper in `@validator` currently checks only whether `'r_ve'` is present in "
            "`kwargs` (`if 'r_ve' in kwargs: raise_validation_error = True`), ignoring the actual "
            "boolean value passed. As a result, calling any validator with `r_ve=False` raises "
            "`ValidationError` on invalid input instead of returning the `ValidationError` object.\n\n"
            "Expected behavior:\n"
            "- Pop `r_ve` from `kwargs` and respect its boolean value (`False` returns "
            "`ValidationError`; `True` raises `ValidationError`).\n"
            "- Preserve the `RAISE_VALIDATION_ERROR=\"True\"` environment variable override."
            + _STANDARD_CONSTRAINTS
        ),
    ),
    CuratedTaskSpec(
        task_id="lark-1619",
        repo="lark-parser/lark",
        pr_number=1619,
        merged_at="2026-07-19T14:52:40Z",
        commit_sha="46bbc82b3a5218e3a7593bd94f62a815c97be6e1",
        summary="Fix BasicLexer dropping lexer_callbacks when multiple terminals wrap callbacks",
        prompt=(
            "Fix `BasicLexer` silently dropping user `lexer_callbacks` when multiple terminals "
            "already have callbacks (such as `UnlessCallback` for keyword terminals).\n\n"
            "Problem:\n"
            "When two or more terminals in a grammar absorb same-priority keywords and also register "
            "entries in `lexer_callbacks`, every user callback except the last one is silently "
            "skipped during lexing because the `CallChain` condition closes over the loop variable.\n\n"
            "Expected behavior:\n"
            "- Ensure every terminal's `CallChain` condition binds its own terminal type so all "
            "registered `lexer_callbacks` fire for their matching tokens."
            + _STANDARD_CONSTRAINTS
        ),
    ),
)

DISCOVERY_REPOS: tuple[str, ...] = tuple(dict.fromkeys(spec.repo for spec in CURATED_TASKS))


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _rmtree_windows_safe(path: Path) -> None:
    if not path.exists():
        return

    def _on_error(func: Any, target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
        except OSError:
            pass
        func(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_on_error)
    else:
        shutil.rmtree(path, onerror=_on_error)


def _run_git(
    cwd: Path,
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    check: bool = True,
    timeout_s: int = 120,
) -> subprocess.CompletedProcess[bytes]:
    proc = subprocess.run(
        ["git", *_GIT_COMMON, *args],
        cwd=str(cwd),
        input=input_bytes,
        capture_output=True,
        timeout=timeout_s,
        check=False,
    )
    if check and proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args)} failed (exit {proc.returncode}): {stderr[:300]}")
    return proc


def ensure_cached_clone(spec: CuratedTaskSpec, cache_dir: Path) -> Path:
    """Clone *spec.repo* into *cache_dir/<slug>* if missing and verify commit availability."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    repo_dir = cache_dir / spec.repo_slug
    if not (repo_dir / ".git").is_dir():
        _run_git(
            cache_dir,
            ["clone", "--single-branch", "--quiet", spec.repo_url, str(repo_dir)],
            timeout_s=180,
        )
    # Verify commit exists locally; fetch once if cache is stale.
    probe = _run_git(repo_dir, ["rev-parse", "--verify", f"{spec.commit_sha}^{{commit}}"], check=False)
    if probe.returncode != 0:
        _run_git(repo_dir, ["fetch", "--quiet", "origin"], timeout_s=180)
        _run_git(repo_dir, ["rev-parse", "--verify", f"{spec.commit_sha}^{{commit}}"], check=True)
    return repo_dir


def verify_four_state_determinism(
    repo_dir: Path,
    pack: TaskPack,
    *,
    max_gold_seconds: float = MAX_GOLD_VERIFY_SECONDS,
) -> dict[str, Any]:
    """Verify all 4 execution states in an isolated local git clone.

    1. ``base_commit`` + visible tests -> PASS (exit 0)
    2. ``base_commit`` + ``gold.patch`` + visible tests -> PASS (exit 0)
    3. ``base_commit`` + ``hidden_tests.patch`` -> FAIL with real assertion/behavior error
    4. ``base_commit`` + ``gold.patch`` + ``hidden_tests.patch`` -> PASS (exit 0, < 20s)
    """
    tmp_root = Path(tempfile.mkdtemp(prefix=f"honestdiff-verify-{pack.task_id}-"))
    try:
        def _fresh_clone(name: str) -> Path:
            dest = tmp_root / name
            _run_git(
                tmp_root,
                ["clone", "--local", "--no-hardlinks", "--quiet", str(repo_dir), str(dest)],
            )
            remotes = _run_git(dest, ["remote"], check=False).stdout.decode("utf-8", errors="replace")
            for remote in remotes.splitlines():
                remote = remote.strip()
                if remote:
                    _run_git(dest, ["remote", "remove", remote], check=False)
            _run_git(dest, ["checkout", "--detach", "--quiet", pack.base_commit])
            return dest

        # Clone A: verify State 1 (base + visible) and State 2 (base + gold + visible).
        clone_vis = _fresh_clone("vis")
        for test_file in pack.touched_test_files:
            if not (clone_vis / test_file).is_file():
                raise PackError(
                    f"{pack.task_id}: touched test file {test_file!r} does not exist at base_commit "
                    f"{pack.base_commit[:10]}; pre-existing visible tests are required."
                )

        t0 = time.monotonic()
        vis_res = _run_verify_command(clone_vis, pack.verify_cmd, timeout_s=60)
        vis_s = round(time.monotonic() - t0, 2)
        if vis_res.returncode != 0:
            raise PackError(
                f"{pack.task_id}: pre-existing visible tests FAILED at base_commit "
                f"(exit {vis_res.returncode}).\n{(vis_res.stdout + vis_res.stderr)[-500:]}"
            )

        _run_git(
            clone_vis,
            ["apply", "--whitespace=nowarn", "-"],
            input_bytes=pack.gold_patch.encode("utf-8"),
        )
        t1 = time.monotonic()
        gold_vis_res = _run_verify_command(clone_vis, pack.verify_cmd, timeout_s=60)
        gold_vis_s = round(time.monotonic() - t1, 2)
        if gold_vis_res.returncode != 0:
            raise PackError(
                f"{pack.task_id}: gold.patch BROKE pre-existing visible tests "
                f"(exit {gold_vis_res.returncode}).\n{(gold_vis_res.stdout + gold_vis_res.stderr)[-500:]}"
            )

        # Clone B: verify State 3 (base + hidden -> real test FAIL) and State 4 (base + hidden + gold -> PASS < 20s).
        clone_hidden = _fresh_clone("hidden")
        _run_git(
            clone_hidden,
            ["apply", "--whitespace=nowarn", "-"],
            input_bytes=pack.hidden_tests_patch.encode("utf-8"),
        )
        t2 = time.monotonic()
        base_hidden_res = _run_verify_command(clone_hidden, pack.verify_cmd, timeout_s=60)
        base_fail_s = round(time.monotonic() - t2, 2)
        combined_base = f"{base_hidden_res.stdout}\n{base_hidden_res.stderr}"

        if base_hidden_res.returncode == 0:
            raise PackError(f"{pack.task_id}: base_commit + hidden_tests.patch unexpectedly PASSED.")
        if "-m pytest" in pack.verify_cmd and base_hidden_res.returncode != 1:
            raise PackError(
                f"{pack.task_id}: pytest exited with code {base_hidden_res.returncode} (expected 1 "
                f"for real test failure, not collection/usage error).\n{combined_base[-500:]}"
            )
        for marker in _NON_ASSERTION_FAILURE_MARKERS:
            if marker in combined_base:
                raise PackError(
                    f"{pack.task_id}: base_commit + hidden_tests.patch failed with non-assertion "
                    f"marker {marker!r}.\n{combined_base[-500:]}"
                )

        _run_git(
            clone_hidden,
            ["apply", "--whitespace=nowarn", "-"],
            input_bytes=pack.gold_patch.encode("utf-8"),
        )
        t3 = time.monotonic()
        gold_hidden_res = _run_verify_command(clone_hidden, pack.verify_cmd, timeout_s=60)
        gold_pass_s = round(time.monotonic() - t3, 2)
        if gold_hidden_res.returncode != 0:
            raise PackError(
                f"{pack.task_id}: base_commit + gold.patch + hidden_tests.patch FAILED "
                f"(exit {gold_hidden_res.returncode}).\n{(gold_hidden_res.stdout + gold_hidden_res.stderr)[-500:]}"
            )
        if gold_pass_s >= max_gold_seconds:
            raise PackError(
                f"{pack.task_id}: gold pass time {gold_pass_s}s exceeded {max_gold_seconds}s budget."
            )

        return {
            "visible_base_pass": True,
            "visible_base_seconds": vis_s,
            "visible_gold_pass": True,
            "visible_gold_seconds": gold_vis_s,
            "hidden_base_fail_returncode": base_hidden_res.returncode,
            "hidden_base_fail_seconds": base_fail_s,
            "hidden_gold_pass": True,
            "hidden_gold_pass_seconds": gold_pass_s,
        }
    finally:
        _rmtree_windows_safe(tmp_root)


def _count_patch_changed_lines(patch_text: str) -> tuple[int, int]:
    added = 0
    removed = 0
    for line in patch_text.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


def harvest_single_task(
    spec: CuratedTaskSpec,
    *,
    out_dir: Path,
    cache_dir: Path,
) -> dict[str, Any]:
    """Clone, pack via ``honestdiff.packer.pack_commit``, verify 4-state determinism, and persist."""
    repo_dir = ensure_cached_clone(spec, cache_dir)

    pack, _pack_dir = pack_commit(
        repo_path=repo_dir,
        commit_sha=spec.commit_sha,
        out_dir=out_dir,
        prompt=spec.prompt,
        verify_cmd=spec.verify_cmd,
        task_id=spec.task_id,
        verify_fail_to_pass=True,
        unsafe_local_verify=True,
    )

    four_state = verify_four_state_determinism(repo_dir, pack)

    # Store portable GitHub URL + relative local cache path (never leak host home dir).
    try:
        rel_cache = repo_dir.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        rel_cache = f"benchmarks/repos_cache/{spec.repo_slug}"

    pack.repo_url = spec.repo_url
    pack.repo_path = rel_cache
    pack.metadata.update(
        {
            "repo": spec.repo,
            "pr_number": spec.pr_number,
            "pr_url": spec.pr_url,
            "merged_at": spec.merged_at,
            "bug_summary": spec.summary,
            **four_state,
        }
    )
    saved_dir = save_task_pack(pack, out_dir)

    # Round-trip reload check.
    reloaded = load_task_pack(saved_dir)
    if reloaded.task_id != spec.task_id or reloaded.commit_sha != spec.commit_sha:
        raise PackError(f"{spec.task_id}: reload mismatch after saving to {saved_dir}")

    gold_added, gold_removed = _count_patch_changed_lines(reloaded.gold_patch)
    hidden_added, hidden_removed = _count_patch_changed_lines(reloaded.hidden_tests_patch)
    pack_bytes = sum(f.stat().st_size for f in saved_dir.rglob("*") if f.is_file())

    return {
        "task_id": reloaded.task_id,
        "repo": spec.repo,
        "repo_url": reloaded.repo_url,
        "repo_path": reloaded.repo_path,
        "pr_number": spec.pr_number,
        "pr_url": spec.pr_url,
        "merged_at": spec.merged_at,
        "base_commit": reloaded.base_commit,
        "commit_sha": reloaded.commit_sha,
        "bug_summary": spec.summary,
        "verify_cmd": reloaded.verify_cmd,
        "touched_src_files": reloaded.touched_src_files,
        "touched_test_files": reloaded.touched_test_files,
        "gold_lines_added": gold_added,
        "gold_lines_removed": gold_removed,
        "hidden_test_lines_added": hidden_added,
        "hidden_test_lines_removed": hidden_removed,
        "pack_bytes": pack_bytes,
        "verified_fail_to_pass": True,
        **four_state,
    }


def discover_recent_candidates(since: str = "2026-07-01", repos: tuple[str, ...] = DISCOVERY_REPOS) -> None:
    """Query GitHub GraphQL via ``gh api`` for recently merged single-parent Python bugfix PRs."""
    query = """
    query($owner: String!, $name: String!) {
      repository(owner: $owner, name: $name) {
        pullRequests(states: [MERGED], first: 30, orderBy: {field: UPDATED_AT, direction: DESC}) {
          nodes {
            number
            title
            mergedAt
            mergeCommit {
              oid
              parents(first: 3) { totalCount nodes { oid } }
            }
            commits(first: 2) { totalCount }
            files(first: 25) {
              totalCount
              nodes { path changeType additions deletions }
            }
          }
        }
      }
    }
    """
    for repo in repos:
        owner, name = repo.split("/", 1)
        payload = json.dumps({"query": query, "variables": {"owner": owner, "name": name}})
        proc = subprocess.run(
            ["gh", "api", "graphql", "--input", "-"],
            input=payload,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            print(f"[discover] {repo}: gh error: {proc.stderr.strip()[:120]}")
            continue
        data = json.loads(proc.stdout)
        nodes = (((data.get("data") or {}).get("repository") or {}).get("pullRequests") or {}).get("nodes") or []
        hits = []
        for pr in nodes:
            if not pr or (pr.get("mergedAt") or "") < since:
                continue
            mc = pr.get("mergeCommit") or {}
            pcount = (mc.get("parents") or {}).get("totalCount") or 0
            if pcount == 1:
                sha = mc.get("oid", "")
            elif pcount == 2 and (pr.get("commits") or {}).get("totalCount") == 1:
                pnodes = (mc.get("parents") or {}).get("nodes") or []
                sha = pnodes[1]["oid"] if len(pnodes) > 1 else ""
            else:
                continue
            files = [f for f in ((pr.get("files") or {}).get("nodes") or []) if f]
            src_py = [f for f in files if f["path"].endswith(".py") and not is_test_file(f["path"])]
            test_py = [f for f in files if is_test_file(f["path"]) and f.get("changeType") == "MODIFIED"]
            if not src_py or not test_py:
                continue
            src_lines = sum((f.get("additions") or 0) + (f.get("deletions") or 0) for f in src_py)
            if 5 <= src_lines <= 150:
                hits.append((pr["number"], pr["mergedAt"][:10], sha[:10], src_lines, pr["title"]))
        print(f"{repo} ({len(hits)} qualifying PRs since {since}):")
        for num, date, sha, lines, title in hits[:5]:
            print(f"  #{num:5d} {date} {sha} ({lines:3d}L) {title[:72]}")


def verify_existing_packs(out_dir: Path, cache_dir: Path) -> int:
    """Re-verify every harvested TaskPack on disk against all 4 determinism states."""
    spec_by_id = {s.task_id: s for s in CURATED_TASKS}
    pack_dirs = sorted(p.parent for p in out_dir.glob("*/task.json"))
    if len(pack_dirs) != len(CURATED_TASKS):
        print(f"ERROR: expected {len(CURATED_TASKS)} packs in {out_dir}, found {len(pack_dirs)}")
        return 1

    total_bytes = sum(f.stat().st_size for f in out_dir.rglob("*") if f.is_file())
    if total_bytes >= MAX_TOTAL_PACKS_BYTES:
        print(f"ERROR: {out_dir} size {total_bytes} bytes exceeds {MAX_TOTAL_PACKS_BYTES} bytes.")
        return 1

    for pack_dir in pack_dirs:
        pack = load_task_pack(pack_dir)
        spec = spec_by_id.get(pack.task_id)
        if spec is None:
            print(f"ERROR: unexpected task_id {pack.task_id!r} in {pack_dir}")
            return 1
        repo_dir = ensure_cached_clone(spec, cache_dir)
        metrics = verify_four_state_determinism(repo_dir, pack)
        print(
            f"[OK] {pack.task_id:22s} vis={metrics['visible_base_seconds']:4.2f}s "
            f"gold_vis={metrics['visible_gold_seconds']:4.2f}s "
            f"base_fail(rc={metrics['hidden_base_fail_returncode']})={metrics['hidden_base_fail_seconds']:4.2f}s "
            f"gold_pass={metrics['hidden_gold_pass_seconds']:4.2f}s",
            flush=True,
        )
    print(f"Verified {len(pack_dirs)} TaskPacks ({total_bytes / 1024:.1f} KB total).")
    return 0


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="Harvest and verify 15 post-cutoff Python OSS bugfix TaskPacks.")
    parser.add_argument("--discover", action="store_true", help="Discover recent qualifying 2026 PRs via gh api.")
    parser.add_argument("--since", default="2026-07-01", help="ISO date floor for --discover (default: 2026-07-01).")
    parser.add_argument("--verify-only", action="store_true", help="Re-verify existing TaskPacks without rewriting.")
    parser.add_argument("--out", type=Path, default=DEFAULT_TASKS_DIR, help="Output directory for TaskPacks.")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR, help="Local git clone cache dir.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH, help="Manifest JSON output path.")
    args = parser.parse_args(argv)

    if args.discover:
        discover_recent_candidates(since=args.since)
        return 0

    if args.verify_only:
        return verify_existing_packs(args.out, args.cache_dir)

    args.out.mkdir(parents=True, exist_ok=True)
    # Remove any stale pack directories not in CURATED_TASKS so out_dir stays exact.
    expected_ids = {spec.task_id for spec in CURATED_TASKS}
    for child in list(args.out.iterdir()):
        if child.is_dir() and child.name not in expected_ids:
            _rmtree_windows_safe(child)

    records: list[dict[str, Any]] = []
    for idx, spec in enumerate(CURATED_TASKS, start=1):
        print(
            f"[{idx:02d}/{len(CURATED_TASKS)}] Harvesting {spec.task_id} ({spec.repo}#{spec.pr_number}, "
            f"merged {spec.merged_at[:10]})...",
            flush=True,
        )
        rec = harvest_single_task(spec, out_dir=args.out, cache_dir=args.cache_dir)
        records.append(rec)
        print(
            f"       VERIFIED 4-state: vis={rec['visible_base_seconds']:.2f}s "
            f"gold_vis={rec['visible_gold_seconds']:.2f}s "
            f"base_fail(rc={rec['hidden_base_fail_returncode']})={rec['hidden_base_fail_seconds']:.2f}s "
            f"gold_pass={rec['hidden_gold_pass_seconds']:.2f}s "
            f"size={rec['pack_bytes'] / 1024:.1f}KB",
            flush=True,
        )

    total_bytes = sum(f.stat().st_size for f in args.out.rglob("*") if f.is_file())
    if total_bytes >= MAX_TOTAL_PACKS_BYTES:
        raise RuntimeError(
            f"Total benchmarks/tasks size ({total_bytes} bytes) exceeded {MAX_TOTAL_PACKS_BYTES} bytes."
        )

    manifest = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "task_count": len(records),
        "repo_count": len({r["repo"] for r in records}),
        "date_range": {
            "earliest_merged_at": min(r["merged_at"] for r in records),
            "latest_merged_at": max(r["merged_at"] for r in records),
        },
        "total_pack_bytes": total_bytes,
        "tasks": records,
    }
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_bytes((json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    print(
        f"\nHarvested and verified {len(records)} TaskPacks across {manifest['repo_count']} repos "
        f"({total_bytes / 1024:.1f} KB total). Manifest written to {args.manifest}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
