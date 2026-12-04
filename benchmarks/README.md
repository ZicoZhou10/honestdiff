# `honestdiff` Post-Cutoff Python OSS Bugfix Benchmark (15 TaskPacks)

15 portable, deterministically verified Python bugfix [TaskPacks](tasks/) harvested from real **2026 H2** merged pull requests (`2026-07-11` to `2026-11-18`) across **11 diverse, zero-dependency pure-Python OSS repositories**.

## Key Properties

- **100% Post-Cutoff (2026 H2)**: Every task is merged between July 11, 2026 and November 18, 2026.
- **Zero Extra Dependencies**: All 15 tasks execute natively with plain Python 3.11+ and `pytest` / stdlib `unittest` (no C compilation, no external services, no extra `pip install` required in `.venv` or `honestdiff-python:3.11`).
- **4-State Verified Determinism**: Every TaskPack is verified via `honestdiff.packer.pack_commit(..., verify_fail_to_pass=True, unsafe_local_verify=True)` plus an independent 4-state check:
  1. `base_commit` + pre-existing visible tests -> **PASS** (`rc = 0`)
  2. `base_commit` + `gold.patch` + pre-existing visible tests -> **PASS** (`rc = 0`, no conflict between true fix and visible tests)
  3. `base_commit` + `hidden_tests.patch` -> **FAIL** (`rc = 1`, real assertion/exception failure — zero `ImportError` / `ModuleNotFoundError` / collection errors)
  4. `base_commit` + `gold.patch` + `hidden_tests.patch` -> **PASS** (`rc = 0`, all `< 11s`, budget `< 20s`)
- **Portable & Lean**: Total size of `benchmarks/tasks/` is **79.5 KB** (`< 2 MB` budget). Each `task.json` records `repo_url` (GitHub HTTPS URL for cross-machine replay) alongside a relative `repo_path` (`benchmarks/repos_cache/<repo>`, gitignored) for fast local replay.
- **Non-Leaky Prompts**: Each `task.json` `prompt` states the bug symptom and expected contract without exposing patch diffs or hidden test assertions.

## Task Catalog (15 Verified Tasks)

| # | Task ID | Repository | PR | Merged Date | Commit SHA | Bug Summary | Verify Runner | Visible Base | Hidden FAIL -> Gold PASS |
|---:|---|---|---:|---|---|---|---|---:|---:|
| 1 | `click-3884` | `pallets/click` | [#3884](https://github.com/pallets/click/pull/3884) | 2026-10-06 | `c53d3732b9` | Fix Option `show_envvar` formatting for sequence and empty `envvar` values | `pytest` | 2.28s | 2.74s -> 1.80s |
| 2 | `packaging-1554` | `pypa/packaging` | [#1554](https://github.com/pypa/packaging/pull/1554) | 2026-11-18 | `f91ea7931f` | Defer fallback message formatting on `InvalidMarker` and `InvalidRequirement` | `pytest` | 10.33s | 10.59s -> 10.21s |
| 3 | `pluggy-695` | `pytest-dev/pluggy` | [#695](https://github.com/pytest-dev/pluggy/pull/695) | 2026-09-18 | `3d5417a4ef` | Fix `PluginManager.subset_hook_caller` excluding `specname` hookimpls | `pytest` | 0.88s | 0.96s -> 0.69s |
| 4 | `pluggy-809` | `pytest-dev/pluggy` | [#809](https://github.com/pytest-dev/pluggy/pull/809) | 2026-10-21 | `4d6b10d28b` | Fix distribution tracking when `load_setuptools_entrypoints` declines or renames a plugin | `pytest` | 0.91s | 0.99s -> 0.74s |
| 5 | `tenacity-741` | `jd/tenacity` | [#741](https://github.com/jd/tenacity/pull/741) | 2026-10-07 | `b6201eceed` | Only treat `None` and `0` as no-wait so falsy callable wait strategies still run | `pytest` | 3.19s | 3.34s -> 3.15s |
| 6 | `more-itertools-1345` | `more-itertools/more-itertools` | [#1345](https://github.com/more-itertools/more-itertools/pull/1345) | 2026-11-04 | `c629214760` | Fix `numeric_range` equality and hashing for ranges longer than `sys.maxsize` | `unittest` | 5.51s | 5.41s -> 5.34s |
| 7 | `more-itertools-1279` | `more-itertools/more-itertools` | [#1279](https://github.com/more-itertools/more-itertools/pull/1279) | 2026-09-14 | `def2dabea8` | Fix `one()` and `only()` dropping falsy custom exceptions and eagerly calling `repr()` | `unittest` | 5.39s | 5.64s -> 5.37s |
| 8 | `pathspec-160` | `cpburnz/python-pathspec` | [#160](https://github.com/cpburnz/python-pathspec/pull/160) | 2026-10-16 | `ab94ae71b8` | Route directory entry inspection `OSError`s through `on_error` in `iter_tree_files` | `unittest` | 0.58s | 0.58s -> 0.44s |
| 9 | `mistune-471` | `lepture/mistune` | [#471](https://github.com/lepture/mistune/pull/471) | 2026-07-25 | `1209f3421e` | Honor explicit `escape` flag on user-supplied `HTMLRenderer` instances in `create_markdown` | `unittest` | 0.60s | 0.61s -> 0.41s |
| 10 | `mistune-481` | `lepture/mistune` | [#481](https://github.com/lepture/mistune/pull/481) | 2026-10-19 | `278640ef9b` | Preserve leading blank lines when reformatting Markdown with `MarkdownRenderer` | `unittest` | 0.39s | 0.39s -> 0.28s |
| 11 | `boltons-462` | `mahmoud/boltons` | [#462](https://github.com/mahmoud/boltons/pull/462) | 2026-09-07 | `970051b664` | Reject empty type and field names with `ValueError` in `boltons.namedutils` | `pytest` | 0.64s | 0.75s -> 0.63s |
| 12 | `boltons-458` | `mahmoud/boltons` | [#458](https://github.com/mahmoud/boltons/pull/458) | 2026-09-07 | `a1ea1030ed` | Materialize iterables in `OrderedMultiDict.addlist` so one-shot iterators work | `pytest` | 0.74s | 0.92s -> 0.65s |
| 13 | `voluptuous-542` | `alecthomas/voluptuous` | [#542](https://github.com/alecthomas/voluptuous/pull/542) | 2026-07-11 | `44593ce7c3` | Raise `Invalid` instead of leaking `TypeError` for `Infinity`/`NaN` in `Number` validator | `pytest` | 1.15s | 1.29s -> 0.90s |
| 14 | `validators-507` | `python-validators/validators` | [#507](https://github.com/python-validators/validators/pull/507) | 2026-10-22 | `3ae7b78aca` | Respect false values for the `r_ve` flag in the `@validator` decorator | `pytest` | 0.68s | 0.81s -> 0.64s |
| 15 | `lark-1619` | `lark-parser/lark` | [#1619](https://github.com/lark-parser/lark/pull/1619) | 2026-07-19 | `46bbc82b3a` | Fix `BasicLexer` dropping `lexer_callbacks` when multiple terminals wrap callbacks | `unittest` | 0.67s | 0.67s -> 0.55s |

Machine-readable metadata and full SHA/timing records live in [`benchmarks/tasks_manifest.json`](tasks_manifest.json).

## Usage

### Re-verify All 15 TaskPacks Locally

```bash
.venv/Scripts/python.exe benchmarks/harvest_tasks.py --verify-only
```

### Re-harvest All 15 TaskPacks from Scratch

```bash
.venv/Scripts/python.exe benchmarks/harvest_tasks.py
```

### Discover Fresh 2026 Candidate PRs via `gh api`

```bash
.venv/Scripts/python.exe benchmarks/harvest_tasks.py --discover --since 2026-07-01
```

### Run `honestdiff replay` Against a Fast Smoke Task or the Full 15-Task Suite

```bash
# Single fast pilot task (~0.3s-0.7s grading, e.g., mistune-481 or pluggy-695)
honestdiff replay \
  --tasks benchmarks/tasks/pluggy-695 \
  --harness agy-claude=agy:claude-sonnet-5-5-medium \
  --harness agy-gemini=agy:gemini-4-neon-medium \
  --trials 1 \
  --sandbox unsafe-local-clone \
  --out benchmarks/runs/pilot_smoke

# Full 15-task benchmark
honestdiff replay \
  --tasks benchmarks/tasks \
  --harness agy-claude=agy:claude-sonnet-5-5-medium \
  --harness agy-gemini=agy:gemini-4-neon-medium \
  --trials 3 \
  --sandbox hybrid \
  --out benchmarks/runs/week3_eval
```

> **Note**: `benchmarks/repos_cache/` and `benchmarks/runs/` are gitignored. When running on a machine without local cached clones in `benchmarks/repos_cache/`, `honestdiff replay` automatically clones each task from `repo_url`.
