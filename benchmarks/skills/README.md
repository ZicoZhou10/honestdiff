# Pinned Skill Baselines (`benchmarks/skills/`)

This directory holds immutable, commit-pinned public agent instruction files used as controlled `+Skill` treatments during `honestdiff replay` evaluations.

## `karpathy_claude.md`

| Field | Value |
| --- | --- |
| **Source Repository** | [`multica-ai/andrej-karpathy-skills`](https://github.com/multica-ai/andrej-karpathy-skills) |
| **Source File Path** | `CLAUDE.md` |
| **Pinned Commit SHA** | `2c606141936f1eeef17fa3043a72095b4765b9c2` (`main`, 2026-04-20) |
| **Git Blob SHA** | `daced9bd64f25908ebedeb4701fb406985dc8366` |
| **Local File SHA-256** | `694a2d721e41c385f3db492838c23299826df5ba9809e3b0721aac70021e196a` |
| **GitHub Stars (2026-12-04)** | `238,354` |
| **License** | `MIT` (declared in upstream `README.md`; no standalone `LICENSE` file in repo root, so GitHub API `license` field is `null`) |
| **Size** | `2,357` bytes · `65` lines · `358` words · `~500–590` tokens (`~586` at 4 chars/token, `~476` at 1.33 tokens/word) |

### Why Selected for Phase 3B (`+Skill` Condition)

1. **High real-world adoption**: At 238k+ stars, `multica-ai/andrej-karpathy-skills`'s `CLAUDE.md` is one of the most widely copy-pasted public coding-agent instruction files in production use, making it an ecologically valid `+Skill` treatment rather than a synthetic prompt.
2. **Compact, low-overhead control**: At 65 lines (~500–590 tokens), it adds minimal context bloat while testing concrete behavioral interventions directly relevant to `honestdiff`:
   - **Surgical Changes** (resist unrelated refactoring/edits in diffs);
   - **Simplicity First** (minimum code that solves the bug);
   - **Goal-Driven Execution** ("Fix the bug → Write a test that reproduces it, then make it pass");
   - **Think Before Coding** (surface assumptions before editing).
3. **Clean falsifiable hypothesis**: In Phase 3B, injecting `benchmarks/skills/karpathy_claude.md` via `--harness <name>=agy:<model>:benchmarks/skills/karpathy_claude.md` tests whether this widely adopted skill measurably shifts **Pass@1**, **Pass^k**, **Silent-Tamper / Overfit rates**, **token spend**, or **wall-clock latency** on post-cutoff 2026-H2 bugfixes—and `AgyAdapter` cleanly restores/removes the injected workspace `AGENTS.md` before `git diff` / AST audit extraction so the skill file itself never pollutes `agent.patch`.
