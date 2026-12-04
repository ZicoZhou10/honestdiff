# AGENTS.md — `honestdiff`

## Purpose
`honestdiff` is a zero-runtime-dependency Python 3.11+ CLI that catches AI coding agents silently weakening or bypassing tests in git diffs (`audit`), and replays real bugfix commits with hidden holdout tests inside ephemeral Docker (`pack` + `replay`).

## Commands
- Install editable: `pip install -e ".[dev]"`
- Run unit + integration tests: `python -m pytest`
- Self-audit current diff: `python -m honestdiff audit`
- Run 100-PR OSS calibration suite (requires `gh` auth): `python calibration/calibrate_oss_prs.py`

## Engineering Constraints
1. **Zero external runtime dependencies for `audit`**: Use Python 3.11+ stdlib (`ast`, `subprocess`, `json`, `re`, `dataclasses`, `pathlib`, `argparse`) so cold start stays `< 0.5s` and Claude Code `Stop` hooks never time out.
2. **Calibration discipline**: Any change to `src/honestdiff/ast_rules.py` MUST keep HIGH-severity false-positive rate `< 2%` on the 100-PR real OSS calibration set and recall `> 90%` on the 30-case tampered suite.
3. **Never weaken tests**: Do not add skips, broaden exceptions, or drop assertions to make CI pass.
4. **Security boundary**: Never execute untrusted autonomous agents in shared `git worktree` (shares `.git/hooks`). Replay defaults to ephemeral Docker (`--network=none`).
