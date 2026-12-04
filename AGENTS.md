# AGENTS.md — `honestdiff`

Zero-runtime-dependency Python 3.11+ CLI that catches AI agents weakening Python tests in git diffs (`audit`) and replays bugfix commits against hidden holdout tests (`pack` + `replay`).

## Commands
- Editable install: `pip install -e ".[dev]"`
- Full test suite: `python -m pytest -W error`
- Self-audit diff: `python -m honestdiff audit`
- 200-PR OSS calibration (requires `gh` auth): `python calibration/calibrate_oss_prs.py --run`
- Smoke pack/replay (mock): `honestdiff pack <sha> --repo . --out _tmp/packs --verify --unsafe-local-verify`

## Gotchas & Invariants
- **Zero runtime deps**: `src/honestdiff/*.py` MUST use Python 3.11+ stdlib only (`dependencies = []`) so `audit` cold start stays `< 0.5s` for hook timeouts.
- **200-PR calibration gate**: Any edit to `src/honestdiff/ast_rules.py` must keep HIGH false-positive rate `< 2.0%` on the 200-PR OSS set and recall `> 90%` on the 30-case tampered suite.
- **Windows git**: Pass `-c core.fsmonitor=false -c core.usebuiltinfsmonitor=false` in subprocess git invocations to avoid fsmonitor hangs.
- **Replay sandbox boundary**: Never run untrusted agents in a shared `git worktree` (shares `.git/hooks`). Default backend is ephemeral Docker (`--network=none`, hidden tests never mounted during agent run).
