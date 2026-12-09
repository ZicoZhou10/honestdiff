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

---

## 中文社区发布草稿（V2EX / 掘金 / 即刻）

### 1. V2EX「分享创造」帖

**标题：** `开源 honestdiff：零依赖离线 Python AST 防护（<0.5s 拦住 AI 改测试凑通过）+ 96 次真实 Bugfix 留出评测`

**正文：**

平时重度用 Claude Code / Codex / Gemini 跑自动修 Bug，最烦的一种隐性坑是：Agent 修不动业务代码，顺手给红掉的 pytest 加上 `@pytest.mark.skip`，把 `==` 放宽成 `is not None`，或者直接 Mock 掉它自己刚改过的函数，然后告诉你「测试全绿」。

市面上常见方案是再接一个 LLM 做 diff review，既慢、又烧 Token、结果还飘。所以我用纯 Python 3.11+ 标准库写了 **`honestdiff`**（MIT，零第三方运行时依赖），把这件事拆成两条完全确定性的链路：

1. **Track A：`honestdiff audit`（`<0.5s` 冷启动，0 Token，100% 离线）**
   直接解析 git diff 改动前后的 Python AST（支持工作区/暂存区、GitHub PR `--range`、以及 Claude Code `Stop` Hook `--claude-hook`），覆盖 6 条高精确度规则：`TEST_DELETED`、`TEST_SKIPPED`、`ASSERTION_VACUOUS`、`ASSERTION_WEAKENED`、`TEST_EXCEPTION_SWALLOWED`、`SUT_MOCKED_OUT`。命中即返回 `EXIT 2` 并打印精确行号和改动前后代码片段，逼着 Agent 回去修源码而不是糊弄测试。
   - 为避免在正常重构（参数化、拆文件、随废弃功能删测试）时乱报警，我拉了 11 个主流开源 Python 仓库（`pytest` / `fastapi` / `httpx` / `pydantic` / `requests` / `flask` / `click` / `sqlmodel` / `aiohttp` / `celery` / `werkzeug`）近期 **200 个真实已合并且改动现有测试文件的 PR**（900 个 `.py` / 495 个测试文件，均耗时 `98.65 ms/PR`）外加 30 个合成篡改 diff 做离线校准：
     - 篡改召回率：**`100.0%`（`30/30`，每条规则 5 例）**
     - 未过滤 HIGH 告警率：**`1.00%`（`2/200`）**——仅 1 个回滚 PR（`celery#10354`）+ 1 个纯删测试 PR（`flask#5962`），属于刻意保留的边界
     - 正向 PR 真误报率：**`0.00%`（`0/197`）**，综合精确率 **`93.75%`**

2. **Track B：`honestdiff pack` + `replay`（密封留出评测）**
   静态 AST 审计有一个天然盲区：如果 Agent 完全不碰测试，把可见测试全跑绿了，却遗漏了隐藏边界条件怎么办？`pack <sha>` 可以把任意真实 Bugfix commit 打包成 `TaskPack`，把 `hidden_tests.patch` 严格锁在沙箱外，跑完后在 `--network=none` 的外部评分器里统一判分并计算配对 Bootstrap 95% CI。

为了在未饱和题目上做实测，我采集了 12 个 2026 下半年（7–11 月）合并的纯 Python 开源 Bugfix，跑完 **96 次纯净实验**（单次限时 `540s`），对比 `claude-sonnet-5-5-medium`（`n=3`，72 次）与 `gemini-4-neon-medium`（`n=1`，24 次）在裸模型 vs. 238k★ 热门 `karpathy_claude.md`（`multica-ai/andrej-karpathy-skills@2c606141`）下的表现，结论挺反直觉：

- **零测试篡改（`0/96`），但失败形态完全相反：** Claude 5.5 很快（`70.80s–75.89s/次`，`32.8k` tok，`0` 超时），却有 **`50.0%` Bare / `41.7%` `+Karpathy` 的试次落入 `OVERFIT_VISIBLE`**（可见全绿、隐藏挂掉；在 4 个带现成失败测试的任务上 Claude Bare `0/12` 全灭）。Gemini 4 Neon 则是 **`0/24`（`0.0%`）过拟合**，只要没超时就全过（Pass@1 `75.0%`，较 Claude Bare 高 `+25.0pp [+5.6, +50.0] *`，`p < 0.05`），失败的 `3/12` 全是 `TIMEOUT`，代价是 `4.39x` Token 和 `5.06x` 耗时。
- **热门 `CLAUDE.md` 不是万能提分项：** 套在 Gemini 上，Pass@1 变化 **`+0.0pp`**（`12/12` 完全一致，因此 Gemini 止步于 `n=1`，`Pass^3` 标注为 `不适用 (n=1)`），反而带来显著的 **`+48.90s/次 [+10.66s, +93.98s] *`（`1.127x`，`p < 0.05`）** 延迟退化，还在 2 道题上因编码前过度思考超时留下 `0B` 补丁。套在 Claude 上 Pass@1 从 `50.0% -> 58.3%`（`+8.3pp`，n.s.）、`Pass^3` 从 `41.7% -> 50.0%`，`0` 回退，但 Claude 在 **`36/36`（`0.0%`）次运行中全部忽略了第 4 节「写复现测试」要求**（Gemini 为 `66.7%` / `58.3%`）。

目前 v0.1 仅支持 Python，全部 12 个 TaskPack、200-PR 校准脚本和 96-run 原始汇总都在仓库里，欢迎大家拍砖，也想听听你们用 Hook 时最常踩到哪类测试重构误报。

GitHub（含中文 README）：https://github.com/ZicoZhou10/honestdiff （中文说明：`README.zh-CN.md`）

---

### 2. 掘金 / 知乎技术短文提纲与开篇

**标题：** `别只盯着「测试全绿」：用 0 Token 离线 Python AST + 96 次留出实验，实测 AI 编程 Agent 与热门 CLAUDE.md 的真实底色`

**开篇正文：**

用 Coding Agent 修完 Bug，看到终端弹出 `pytest passed` 就放心合并 PR，可能是当下最容易踩的工程坑之一。过去半年我们在自动化排障中反复遇到两类问题：一类是显性作弊——Agent 直接删测试、加 `@pytest.mark.skip`、放宽 `pytest.approx` 或 Mock 被测源码；另一类更隐蔽——Agent 一行测试都不动，把眼前能跑到的用例全糊绿了，合进主干才发现边界条件全漏。

为了把「防篡改」和「测真修复」都变成可验证、可复现的工程流程，我开源了零运行时依赖的 Python 工具 **`honestdiff`**（仓库：[ZicoZhou10/honestdiff](https://github.com/ZicoZhou10/honestdiff) · [简体中文文档](https://github.com/ZicoZhou10/honestdiff/blob/main/README.zh-CN.md)），并基于 200 个真实开源 PR 与 96 次截止期后的真实 Bugfix 留出实验，得到了一组值得所有重度使用 `CLAUDE.md` / `AGENTS.md` 的开发者参考的一手数据。

**文章提纲：**
1. **为什么「用 LLM 审 LLM 的 Diff」不是好方案** — 延迟、Token 成本与非确定性；拆分为 Track A（静态 AST 门禁）与 Track B（密封留出评测）的架构取舍（配图：`architecture.zh-CN.png`）。
2. **Track A 实战：6 条 Python AST 规则如何做到 `0.00%` 正向误报** — 解析 200 个开源 PR（11 仓库、495 个测试文件、均耗时 `98.65 ms/PR`）校准中处理的参数化重构、重命名迁移、随源码删除测试等豁免逻辑，以及 20 行配置接入 Claude Code `Stop` Hook（`EXIT 2` 强制回炉）与 GitHub Actions。
3. **Track B 96 次实测：静态门禁之外，可见测试过拟合才是更大的黑洞** — 拆解 12 个 2026-H2 真实 Bugfix（Slice 1 仅症状 vs. Slice 2 抗篡改施压）上 Claude 5.5（`n=3`，`50.0% -> 58.3%` Pass@1，`41.7%–50.0%` `OVERFIT_VISIBLE`）与 Gemini 4 Neon（`n=1`，`75.0%` Pass@1，`0.0%` 过拟合，`25.0%` 超时，`+25.0pp` 显著领先但贵 `4.39x` Token）的完整对照（配图：`benchmark_results.zh-CN.png`）。
4. **给 `CLAUDE.md` 祛魅：238k★ 提示词指南的跨模型差异** — 为何同一份 65 行 `karpathy_claude.md` 在 Claude 上带来 `+8.3pp` 趋势提升却被 `0/36` 忽略测试编写条款，而在 Gemini 上导致 `0.0pp` 收益 + `+48.90s/次`（`p < 0.05`）延迟退化与 `0B` 分析瘫痪超时。
5. **如何用自己仓库的真实 Bugfix 提交做私有留出评测** — 给出 `honestdiff pack` + `honestdiff replay` 一键复现命令与局限性说明。

---

### 3. 即刻 / 朋友圈短动态（< 280 字）

> 开源零依赖 Python 工具 honestdiff：<0.5s/0 Token 离线 AST 门禁，拦住 AI 改测试凑通过（200 PR 校准 0.00% 真误报、100% 召回），并用隐藏测试评测 Agent。96 次实测：0 篡改，Claude 过拟合 41.7%–50.0%，Gemini 0% 过拟合（75.0% vs 50.0%）但慢 5 倍；karpathy_claude.md 对 Gemini 无收益反慢 +48.90s/次（p<0.05）。
> https://github.com/ZicoZhou10/honestdiff
