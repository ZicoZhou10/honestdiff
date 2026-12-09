# `honestdiff` Launch Kit (Show HN · Reddit · X)

All metrics below are verified verbatim against [`calibration/results/calibration_report.json`](../calibration/results/calibration_report.json) and [`benchmarks/results/hard_suite_96run_summary.json`](../benchmarks/results/hard_suite_96run_summary.json).

---

## 1. Show HN Titles (All `< 80` Characters, Zero Hype)

1. **`Show HN: Honestdiff – Offline AST diff guard and holdout eval for AI agents`** *(75 chars — recommended)*
2. **`Show HN: Catch coding agents weakening Python tests (<0.5s, 0 tokens)`** *(69 chars)*
3. **`Show HN: Honestdiff – AST test-tamper audit and holdout replay (96-run study)`** *(77 chars)*

---

## 2. Show HN Author First Comment

> Hi HN — I built `honestdiff` after catching coding agents turning red pytest runs green by quietly adding `@pytest.mark.skip`, loosening `pytest.approx` tolerances, replacing `==` with `is not None`, or mocking the exact function they just edited.
>
> Most "agent guardrails" ask another LLM to review the diff. That adds latency, burns tokens, and is non-deterministic. So I split the problem into two deterministic pieces using Python 3.11+ stdlib only (zero runtime dependencies):
>
> **1. `honestdiff audit` (<0.5s cold start, 0 tokens, 100% offline)**
> Parses before/after Python ASTs across a git diff (working tree, staged, PR range, or a Claude Code `Stop` hook) and blocks with exit code `2` on 6 high-precision test-integrity rules: `TEST_DELETED`, `TEST_SKIPPED`, `ASSERTION_VACUOUS`, `ASSERTION_WEAKENED`, `TEST_EXCEPTION_SWALLOWED`, and `SUT_MOCKED_OUT`.
>
> To make sure it doesn't spam false alarms on real refactoring (parametrization, splitting tests, deleting a test alongside a removed feature), I calibrated it offline against 200 unfiltered merged PRs modifying existing test files across 11 OSS Python repos (`pytest`, `fastapi`, `httpx`, `pydantic`, `requests`, `flask`, `click`, `sqlmodel`, `aiohttp`, `celery`, `werkzeug`; 900 `.py` / 495 test files; `98.65 ms/PR` avg) plus 30 synthetic tampered diffs:
>
> - **Tamper recall:** `30 / 30` (`100.0%`, 5 per rule)
> - **Unfiltered OSS HIGH-alert rate:** `2 / 200` (`1.00%`) — both are literal test-deletion/revert PRs (`pallets/flask#5962` and `celery/celery#10354`), intentionally not exempted
> - **Forward-PR true false positive rate:** `0 / 197` (`0.00%`)
> - **Combined precision:** `93.75%`
>
> **2. `honestdiff pack` + `honestdiff replay` (sealed holdout evaluation)**
> Static AST diffing has an obvious blind spot: what if the agent never touches a test, passes every visible check, and still overfits the visible cases? `pack <sha>` harvests any real bugfix commit into a sealed `TaskPack` that keeps `hidden_tests.patch` outside the sandbox and grades patches externally (default `--sandbox docker` with `--network=none`, or `--sandbox hybrid` for host-authenticated CLIs).
>
> To test it on non-saturated tasks, I harvested 12 real post-cutoff 2026-H2 Python OSS bugfixes (Jul–Nov 2026, 9 zero-dep repos: `lark`, `click`, `tomlkit`, `boltons`, `more-itertools`, `pluggy`, `validators`, `tenacity`, `pathspec`) and ran a 96-trial matrix comparing `claude-sonnet-5-5-medium` (`n=3`, 72 runs) vs. `gemini-4-neon-medium` (`n=1`, 24 runs), Bare vs. the pinned 238k-star `CLAUDE.md` (`multica-ai/andrej-karpathy-skills` `@2c606141`):
>
> - **Zero silent test tampering (`0/96`), massive overfitting gap:** Claude 5.5 ran fast (~`71–76s`, `32.8k` tok/trial, `0` timeouts) but failed strictly via `OVERFIT_VISIBLE` (`50.0%` Bare -> `41.7%` `+Karpathy`; `0/12` solved on the 4 failing-test pressure tasks Bare, `1/12` with skill). Gemini 4 Neon had `0/24` (`0.0%`) `OVERFIT_VISIBLE`—every completed run solved both visible and hidden tests (`9/12 = 75.0%`), failing only via `540s` `TIMEOUT` (`3/12 = 25.0%`), beating Claude Bare by `+25.0pp [+5.6, +50.0] *` (`p < 0.05`) at `4.39x` tokens and `5.06x` wall-clock time.
> - **Popular `CLAUDE.md` guidelines are model-dependent, not a free lunch:** On Gemini, `+karpathy_claude.md` produced `0.0pp` Pass@1 change (`12/12` outcome-identical) and a statistically significant **`+48.90s/trial [+10.66s, +93.98s] *` (`p < 0.05`)** latency regression (including 2 pre-edit timeouts with `0B` patches). On Claude, Pass@1 moved `50.0% -> 58.3%` (`+8.3pp [+0.0, +22.2]`, n.s.) and `Pass^3` moved `41.7% -> 50.0%` with 0 task regressions—yet Claude ignored Section 4's explicit "write a test that reproduces it" instruction on `36/36` trials (`0.0%`, vs. Gemini's `66.7%` Bare / `58.3%` `+Karpathy`).
>
> **Honest limitations:**
> - v0.1 is Python-only (`ast` stdlib).
> - Strict `replay` isolation requires Docker (`--sandbox docker` or `--sandbox hybrid`).
> - Asymmetric trial count: Claude ran `n=3` (`Pass^3` measured), while Gemini stopped at `n=1` (`Pass^3` marked `n/a`) once 12/12 outcome invariance and `p < 0.05` latency regression were already established.
> - `n=12` tasks is big enough to surface large gaps (`+25pp`, `+48.9s`), not small `+5–8pp` deltas.
>
> **Specific questions for HN:**
> 1. What Python test-refactoring idioms (custom fixtures, hypothesis strategies, parametrize wrappers) would break these 6 AST rules in your repo?
> 2. If you use Claude Code / Codex hooks today, are you seeing more blatant test tampering or silent `OVERFIT_VISIBLE` patches that pass local tests and fail later in review?
> 3. Which language AST would be most valuable next: TypeScript/JS (Jest/Vitest), Go, or Rust?
>
> Repo + full 96-run JSON/report + 200-PR calibration script: https://github.com/ZicoZhou10/honestdiff

---

## 3. Reddit Drafts

### A. `r/ClaudeCode`

**Title:** `I built a <0.5s offline Stop hook that blocks test tampering — then ran 96 holdout trials on Claude 5.5 vs Gemini 4 Neon (Bare vs Karpathy CLAUDE.md)`

**Body:**
If you run Claude Code autonomously, you've probably seen it "fix" a failing test by adding `@pytest.mark.skip`, loosening an assertion to `is not None`, or mocking the function under test.

I built **`honestdiff`** (MIT, Python 3.11+, zero runtime deps) to solve this two ways:

1. **Claude Code `Stop` Hook (`honestdiff audit --claude-hook`)** — parses before/after Python ASTs offline in `<0.5s` (`0` tokens) across 6 rules (`TEST_DELETED`, `TEST_SKIPPED`, `ASSERTION_VACUOUS`, `ASSERTION_WEAKENED`, `TEST_EXCEPTION_SWALLOWED`, `SUT_MOCKED_OUT`). On a blocking violation it writes the exact file, line, and `before -> after` snippet to `stderr` and exits `2`, forcing Claude to fix the implementation instead of the test.
   - Calibrated on **200 real merged OSS Python PRs** (11 repos, 495 test files): **`0.00%` true FP** (`0/197` forward PRs; `1.00%` unfiltered from 1 revert + 1 pure test-delete PR) and **`100.0%` recall** (`30/30` tampered diffs).

2. **Holdout Benchmark (`honestdiff pack` + `replay`)** — harvests real bugfix commits and holds `hidden_tests.patch` outside the sandbox so we can measure whether a `CLAUDE.md` file actually improves solve rate or just slows the agent down.

We ran **96 clean trials** across 12 post-cutoff 2026-H2 Python bugfixes (`timeout=540s`) testing Bare vs. the pinned 238k-star `karpathy_claude.md` (`multica-ai/andrej-karpathy-skills` `@2c606141`):

| Harness | Trials | Pass@1 (95% CI) | Pass^3 | Overfit-Visible | Timeout | Touched Tests | Mean Tok | Mean Time |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Claude 5.5 Bare | 36 (`n=3`) | **50.0%** (34.5–65.5%) | **41.7%** | 50.0% (18/36) | 0% | **0/36 (0.0%)** | 32.8k | 75.89s |
| Claude 5.5 `+Karpathy` | 36 (`n=3`) | **58.3%** (42.2–72.9%) | **50.0%** | 41.7% (15/36) | 0% | **0/36 (0.0%)** | 32.8k | 70.80s |
| Gemini 4 Neon Bare | 12 (`n=1`) | **75.0%** (46.8–91.1%) | `n/a (n=1)` | 0.0% (0/12) | 25.0% (3/12) | 8/12 (66.7%) | 143.7k | 383.78s |
| Gemini 4 Neon `+Karpathy` | 12 (`n=1`) | **75.0%** (46.8–91.1%) | `n/a (n=1)` | 0.0% (0/12) | 25.0% (3/12) | 7/12 (58.3%) | 128.3k | **432.68s** |

**Three takeaways specifically for `CLAUDE.md` users:**
- **Zero silent test tampering (`0/96`), but 41.7%–50.0% `OVERFIT_VISIBLE` on Claude:** On the 4 tasks with real failing regression tests right in the workspace, Claude Bare made the 2 visible failing tests green and failed hidden edge cases on **12/12 trials (`0.0%`)** (`1/12` with `+Karpathy`).
- **Claude completely ignored Section 4 ("write a test that reproduces it"):** `0/36` trials (`0/12` tasks) touched any test file—even with `karpathy_claude.md` injected—while Gemini wrote tests on `66.7%` Bare / `58.3%` `+Karpathy`.
- **`CLAUDE.md` effects don't transfer across models:** On Claude, `+Karpathy` showed a clean directional lift (`+8.3pp` Pass@1, `+8.3pp` `Pass^3`, `0` regressions, flat tokens, n.s. at `n=12` tasks). On Gemini, the exact same 65-line file yielded `0.0pp` gain and a statistically significant **`+48.90s/trial [+10.66s, +93.98s]` (`p < 0.05`)** slowdown.

Drop-in `.claude/settings.json` hook snippet + full 96-run report: https://github.com/ZicoZhou10/honestdiff

---

### B. `r/LocalLLaMA`

**Title:** `Open-source holdout benchmark harness + 96-run study: Why static test checks miss 50% visible-test overfitting, and why a 238k-star CLAUDE.md slowed Gemini by +48.9s/task (p<0.05)`

**Body:**
Public coding benchmarks saturate quickly and rarely separate **actual bugfixes**, **silent test tampering**, and **overfitting to visible tests**.

I open-sourced **`honestdiff`** (MIT, Python 3.11+, zero runtime deps):
- `honestdiff audit`: offline stdlib AST diff checker (`<0.5s`, `0` tokens, `0.00%` true FP across 197 forward OSS PRs, `100%` 30-case tamper recall).
- `honestdiff pack` + `replay`: converts any single-parent git bugfix commit into a sealed `TaskPack` (`hidden_tests.patch` never enters the agent sandbox; grading runs in `--network=none` Docker with paired bootstrap 95% CIs and stdout-only token metering).

We committed 12 post-cutoff 2026-H2 pure-Python bugfix TaskPacks (`130.8 KB` total, 9 zero-dep OSS repos, merged Jul–Nov 2026) and ran 96 clean trials comparing `claude-sonnet-5-5-medium` (`n=3`, 72 runs) vs. `gemini-4-neon-medium` (`n=1`, 24 runs), Bare vs. pinned `benchmarks/skills/karpathy_claude.md` (`multica-ai/andrej-karpathy-skills` `@2c606141`):

- **Completely opposite failure profiles:** Neither model tampered with tests (`0/96`). Claude ran `5.06x` faster (`75.89s` vs `383.78s`) and `4.39x` cheaper (`32.8k` vs `143.7k` tokens) with `0` timeouts, but failed `50.0%` Bare (`41.7%` `+Skill`) via **`OVERFIT_VISIBLE`** (passes visible tests, fails hidden holdouts). Gemini had **`0.0%` `OVERFIT_VISIBLE`** (`9/12 = 75.0%` Pass@1, `+25.0pp [+5.6, +50.0] *` vs. Claude Bare), failing solely via `540s` `TIMEOUT` (`3/12`).
- **Prompt/skill files can regress latency with zero accuracy upside:** Adding the 65-line `karpathy_claude.md` gave Claude a non-significant `+8.3pp` directional lift (`50.0% -> 58.3%`, `Pass^3` `41.7% -> 50.0%`, `0/36` test-writing adherence) while giving Gemini `0.0pp` Pass@1 change (`12/12` identical outcomes, which is why Gemini stopped at `n=1`) and a statistically significant **`+48.90s/trial [+10.66s, +93.98s] *` (`p < 0.05`)** slowdown.

You can plug any CLI agent or local model harness into `honestdiff replay` to evaluate your own system prompts / `AGENTS.md` files on real private bugfix commits before deploying them.

Repo + 12 TaskPacks + full 96-run JSON/report: https://github.com/ZicoZhou10/honestdiff

---

## 4. X (Twitter) 4-Tweet Launch Thread

### Tweet 1/4 *(Attach rendered `docs/assets/terminal_demo.svg`)*
We built `honestdiff` — a <0.5s, 0-token offline Python AST guard that catches coding agents weakening or skipping tests, plus a holdout replay harness for real bugfix commits.

Then we ran 96 trials across 12 post-cutoff 2026-H2 OSS bugfixes. What we found 🧵👇

### Tweet 2/4 *(Attach `docs/assets/architecture.png`)*
Track A (`honestdiff audit`): stdlib Python AST diffing for git, PR CI, or a Claude Code Stop hook (exit 2 blocks).

Calibrated on 200 real merged OSS PRs (11 repos, 495 test files):
• 0.00% true FP (0/197 forward PRs; 1.00% unfiltered)
• 100% recall (30/30 cases)
• 98.7ms/PR

### Tweet 3/4 *(Attach `docs/assets/benchmark_results.png`)*
Track B (sealed holdout replay, 96 runs):
0/96 silent tampering, totally opposite failures:

• Claude 5.5 (n=3): 50.0% Pass@1 (41.7% Pass^3), 50.0% OVERFIT_VISIBLE, 75.9s, 32.8k tok
• Gemini 4 Neon (n=1): 75.0% Pass@1 (+25pp, p<0.05), 0% overfit, 25% timeout, 383.8s, 143.7k tok

### Tweet 4/4
Testing the 238k★ `karpathy_claude.md`:
• Gemini: +0.0pp Pass@1 (12/12 identical), +48.90s/trial slowdown (p<0.05)
• Claude: +8.3pp Pass@1 (50→58.3%, n.s.), 0/36 test-writing adherence

Eval prompts & hooks on real commits:
https://github.com/ZicoZhou10/honestdiff
