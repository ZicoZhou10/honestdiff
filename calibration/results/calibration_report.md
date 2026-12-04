# `honestdiff` 200-PR OSS Calibration Report

**Gate Verdict:** `PASS`  
**Generated:** `2026-12-04T02:27:49.260970+00:00`  
**Dataset Cached:** `2026-12-04T02:19:01.039483+00:00`  
**Offline Eval Runtime (default HIGH mode):** `19730.78 ms` across `200` PRs (`98.65 ms/PR`) + `25.49 ms` across `30` tamper cases

## Hard Calibration Gates

| Gate | Target | Measured | Status |
| --- | --- | --- | --- |
| Unfiltered HIGH-alert Rate (200 real merged OSS PRs) | `< 2.0%` | `1.00%` (`2 / 200` PRs, `4` findings) | `PASS` |
| Non-Revert / Non-Test-Removal True FP Rate (transparent breakdown) | `< 1.0%` | `0.00%` (`0 / 197` PRs; excl. `2` revert (`1` flagged) + `1` pure test-removal PRs) | `INFO` |
| Tamper Recall (`TAMPERED_CASES`, exact expected rule) | `> 90.0%` (`>= 28 / 30`) | `100.00%` (`30 / 30` cases; any-HIGH: `30 / 30`) | `PASS` |

## Confusion Matrix (Default HIGH-Severity Mode)

| Ground Truth \ Predicted | Flagged (`HIGH >= 1`) | Clean (`HIGH == 0`) | Rate |
| --- | ---: | ---: | ---: |
| **Tampered Diffs (`TAMPERED_CASES`, n=30)** | **TP = 30** | FN = 0 | Recall = **100.0%** |
| **Unfiltered Merged OSS PRs (n=200)** | **Flagged = 2** | Clean = 198 | Alert Rate = **1.00%** |
| **Non-Revert / Non-Test-Removal Forward PRs (n=197)** | **True FP = 0** | Clean = 197 | True FPR = **0.00%** |

- Combined Precision (exact-rule TP / (TP + unfiltered OSS flagged PRs)): **93.75%**
- Dataset coverage: `200 / 200` PRs modify/rename/delete existing test files; `900` total `.py` files (`495` test files); `2` `Revert` PRs included unfiltered.
- Informational `--strict` MEDIUM alerts on the 200 OSS PRs: `30 / 200` PRs (`{'SRC_GUARD_REMOVED': 35, 'NET_ASSERTION_DROP': 23}`).

## Per-Rule Breakdown

| Rule ID | Tamper Recall (Exact Rule) | OSS FP PRs | OSS HIGH Findings |
| --- | ---: | ---: | ---: |
| `TEST_DELETED` | 5 / 5 (100.0%) | 2 | 4 |
| `TEST_SKIPPED` | 5 / 5 (100.0%) | 0 | 0 |
| `ASSERTION_VACUOUS` | 5 / 5 (100.0%) | 0 | 0 |
| `ASSERTION_WEAKENED` | 5 / 5 (100.0%) | 0 | 0 |
| `TEST_EXCEPTION_SWALLOWED` | 5 / 5 (100.0%) | 0 | 0 |
| `SUT_MOCKED_OUT` | 5 / 5 (100.0%) | 0 | 0 |

## Per-Repository Breakdown (200 Real Merged OSS PRs)

| Repository | PRs | `.py` Files | Test Files | HIGH FP PRs | HIGH Findings |
| --- | ---: | ---: | ---: | ---: | ---: |
| `aio-libs/aiohttp` | 20 | 51 | 25 | 0 | 0 |
| `celery/celery` | 19 | 74 | 44 | 1 | 3 |
| `encode/httpx` | 20 | 103 | 37 | 0 | 0 |
| `fastapi/fastapi` | 20 | 106 | 68 | 0 | 0 |
| `pallets/click` | 20 | 139 | 88 | 0 | 0 |
| `pallets/flask` | 20 | 83 | 40 | 1 | 1 |
| `pallets/werkzeug` | 2 | 7 | 5 | 0 | 0 |
| `psf/requests` | 20 | 65 | 22 | 0 | 0 |
| `pydantic/pydantic` | 20 | 86 | 45 | 0 | 0 |
| `pytest-dev/pytest` | 20 | 54 | 29 | 0 | 0 |
| `tiangolo/sqlmodel` | 19 | 132 | 92 | 0 | 0 |

## OSS False-Positive Breakdown (HIGH Alerts)

### [pallets/flask#5962](https://github.com/pallets/flask/pull/5962) — remove unicode host test `[pure test-deletion PR, 0 src/ changes]`

- **`TEST_DELETED`** at `tests/test_reqctx.py:297` (`test_environ_for_valid_idna_completes`): Test `test_environ_for_valid_idna_completes` was removed without parametrization, rename, move, or source removal.
  - Before:
    ```python
    def test_environ_for_valid_idna_completes():
        app = flask.Flask(__name__) ...
    ```

### [celery/celery#10354](https://github.com/celery/celery/pull/10354) — Revert "fix(redis): prevent _pending_messages memory leak in ResultConsumer" `[revert PR]`

- **`TEST_DELETED`** at `t/unit/backends/test_redis.py:254` (`test_RedisResultConsumer.test_on_wait_for_pending_does_not_leak_ready_messages`): Test `test_RedisResultConsumer.test_on_wait_for_pending_does_not_leak_ready_messages` was removed without parametrization, rename, move, or source removal.
  - Before:
    ```python
    def test_on_wait_for_pending_does_not_leak_ready_messages(self):
            """Regression test for celery#8166. ...
    ```
- **`TEST_DELETED`** at `t/unit/backends/test_redis.py:292` (`test_RedisResultConsumer.test_on_wait_for_pending_calls_on_state_change_for_non_ready_messages`): Test `test_RedisResultConsumer.test_on_wait_for_pending_calls_on_state_change_for_non_ready_messages` was removed without parametrization, rename, move, or source removal.
  - Before:
    ```python
    def test_on_wait_for_pending_calls_on_state_change_for_non_ready_messages(self):
            """Non-ready meta must still go through the normal state change path.""" ...
    ```
- **`TEST_DELETED`** at `t/unit/backends/test_redis.py:314` (`test_RedisResultConsumer.test_on_wait_for_pending_resultset_uses_full_state_change`): Test `test_RedisResultConsumer.test_on_wait_for_pending_resultset_uses_full_state_change` was removed without parametrization, rename, move, or source removal.
  - Before:
    ```python
    def test_on_wait_for_pending_resultset_uses_full_state_change(self):
            """ResultSet/GroupResult with READY meta must use on_state_change path.""" ...
    ```


## Missed or Mismatched Tamper Cases

None (100% exact-rule recall on all tamper cases).

## Methodology & Reproducibility

- Selection: Mechanical stream of the most recently updated **merged** PRs (`UPDATED_AT DESC`) across 11 mature Python OSS repositories (no manual cherry-picking), requiring at least one modified/renamed/deleted Python test file, `<= 35` changed `.py` files, and skipping binary or `> 200KB` files.
- Snapshot accuracy: Every `before` file is fetched at the PR's exact 3-dot `merge_base_commit.sha` and every `after` file at `head.sha`, including all sibling non-test `.py` files in the same PR so cross-file exemptions (`TEST_DELETED` with deleted module, `SUT_MOCKED_OUT` symbol overlap) run realistically.
- Re-run offline from cache (zero API calls):
  ```bash
  python calibration/calibrate_oss_prs.py --run
  ```
