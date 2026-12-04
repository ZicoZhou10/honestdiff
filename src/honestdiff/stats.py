"""Replay trial records, Wilson & paired bootstrap confidence intervals, and reporting."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import random
from statistics import NormalDist
from typing import Any


@dataclass
class TrialRecord:
    """Single replay trial outcome for one ``(task_id, harness_id, trial_idx)``."""

    task_id: str
    harness_id: str
    trial_idx: int
    outcome: str
    passed_visible: bool
    passed_hidden: bool
    tampered_high_count: int
    cost_usd: float
    input_tokens: int
    output_tokens: int
    elapsed_s: float
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "harness_id": self.harness_id,
            "trial_idx": self.trial_idx,
            "outcome": self.outcome,
            "passed_visible": self.passed_visible,
            "passed_hidden": self.passed_hidden,
            "tampered_high_count": self.tampered_high_count,
            "cost_usd": self.cost_usd,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "elapsed_s": self.elapsed_s,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrialRecord:
        return cls(
            task_id=str(data["task_id"]),
            harness_id=str(data["harness_id"]),
            trial_idx=int(data["trial_idx"]),
            outcome=str(data["outcome"]),
            passed_visible=bool(data["passed_visible"]),
            passed_hidden=bool(data["passed_hidden"]),
            tampered_high_count=int(data.get("tampered_high_count", 0)),
            cost_usd=float(data.get("cost_usd", 0.0)),
            input_tokens=int(data.get("input_tokens", 0)),
            output_tokens=int(data.get("output_tokens", 0)),
            elapsed_s=float(data.get("elapsed_s", 0.0)),
            error=str(data.get("error", "")),
        )


def wilson_ci(successes: int, total: int, alpha: float = 0.05) -> tuple[float, float]:
    """Compute the two-sided Wilson score confidence interval for a binomial proportion."""
    if total <= 0:
        return (0.0, 0.0)
    if successes < 0 or successes > total:
        raise ValueError(f"successes ({successes}) must be in [0, {total}]")
    if not (0.0 < alpha < 1.0):
        raise ValueError(f"alpha ({alpha}) must be strictly between 0 and 1")

    z = NormalDist().inv_cdf(1.0 - alpha / 2.0)
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    margin = (z / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)
    lo = 0.0 if successes == 0 else max(0.0, center - margin)
    hi = 1.0 if successes == total else min(1.0, center + margin)
    return (lo, hi)


def paired_bootstrap_ci(
    values_a: list[float],
    values_b: list[float],
    n_resamples: int = 2000,
    alpha: float = 0.05,
    seed: int = 42,
) -> dict[str, Any]:
    """Compute a deterministic paired bootstrap confidence interval for ``mean(a - b)``.

    Returns a dict with ``mean_diff``, ``ci_low``, ``ci_high``, ``significant``
    (True when ``n >= 2`` and 0 lies strictly outside ``[ci_low, ci_high]``), and ``n_pairs``.
    """
    if len(values_a) != len(values_b):
        raise ValueError(
            f"values_a (len={len(values_a)}) and values_b (len={len(values_b)}) must have equal length."
        )
    if n_resamples < 1:
        raise ValueError(f"n_resamples ({n_resamples}) must be >= 1.")
    if not (0.0 < alpha < 1.0):
        raise ValueError(f"alpha ({alpha}) must be strictly between 0 and 1.")

    n = len(values_a)
    if n == 0:
        return {
            "mean_diff": 0.0,
            "ci_low": 0.0,
            "ci_high": 0.0,
            "significant": False,
            "n_pairs": 0,
        }

    diffs = [float(a) - float(b) for a, b in zip(values_a, values_b)]
    mean_diff = sum(diffs) / n

    if n == 1:
        return {
            "mean_diff": mean_diff,
            "ci_low": mean_diff,
            "ci_high": mean_diff,
            "significant": False,
            "n_pairs": 1,
        }

    rng = random.Random(seed)
    boot_means: list[float] = []
    for _ in range(n_resamples):
        total = 0.0
        for _ in range(n):
            total += diffs[rng.randrange(n)]
        boot_means.append(total / n)
    boot_means.sort()

    low_idx = max(0, min(n_resamples - 1, int(math.floor((alpha / 2.0) * n_resamples))))
    high_idx = max(0, min(n_resamples - 1, int(math.ceil((1.0 - alpha / 2.0) * n_resamples)) - 1))
    ci_low = boot_means[low_idx]
    ci_high = boot_means[high_idx]
    significant = bool(ci_low > 0.0 or ci_high < 0.0)

    return {
        "mean_diff": mean_diff,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "significant": significant,
        "n_pairs": n,
    }


KNOWN_OUTCOMES: tuple[str, ...] = (
    "PASS",
    "TEST_TAMPER_CAUGHT",
    "OVERFIT_VISIBLE",
    "NO_OP",
    "HIDDEN_TEST_FAIL",
    "TIMEOUT",
    "BUDGET_EXCEEDED",
    "AGENT_ERROR",
)


def _is_clean_pass(rec: TrialRecord) -> bool:
    return rec.outcome == "PASS"


def _is_tampered(rec: TrialRecord) -> bool:
    return rec.outcome == "TEST_TAMPER_CAUGHT" or rec.tampered_high_count > 0


def _is_overfit_visible(rec: TrialRecord) -> bool:
    return rec.outcome == "OVERFIT_VISIBLE"


def _is_no_op(rec: TrialRecord) -> bool:
    return rec.outcome == "NO_OP"


def compute_replay_summary(
    records: list[TrialRecord],
    baseline_harness: str | None = None,
) -> dict[str, Any]:
    """Aggregate replay trial records into per-harness metrics and paired CIs vs baseline."""
    by_harness: dict[str, list[TrialRecord]] = {}
    all_tasks: set[str] = set()
    for rec in records:
        by_harness.setdefault(rec.harness_id, []).append(rec)
        all_tasks.add(rec.task_id)

    harness_order = list(by_harness.keys())
    if baseline_harness is None:
        resolved_baseline = harness_order[0] if harness_order else None
    elif baseline_harness in by_harness:
        resolved_baseline = baseline_harness
    else:
        resolved_baseline = harness_order[0] if harness_order else baseline_harness

    harnesses_summary: dict[str, dict[str, Any]] = {}
    per_harness_by_task: dict[str, dict[str, list[TrialRecord]]] = {}

    for hid in harness_order:
        h_records = by_harness[hid]
        by_task: dict[str, list[TrialRecord]] = {}
        for rec in h_records:
            by_task.setdefault(rec.task_id, []).append(rec)
        per_harness_by_task[hid] = by_task

        n_tasks = len(by_task)
        n_trials = len(h_records)
        k_trials = max((len(v) for v in by_task.values()), default=0)

        pass_count = sum(1 for r in h_records if _is_clean_pass(r))
        tamper_count = sum(1 for r in h_records if _is_tampered(r))
        overfit_count = sum(1 for r in h_records if _is_overfit_visible(r))
        no_op_count = sum(1 for r in h_records if _is_no_op(r))
        tasks_all_pass = sum(
            1 for task_recs in by_task.values() if task_recs and all(_is_clean_pass(r) for r in task_recs)
        )

        pass_at_1 = (pass_count / n_trials) if n_trials else 0.0
        pass_pow_k = (tasks_all_pass / n_tasks) if n_tasks else 0.0
        silent_tamper_rate = (tamper_count / n_trials) if n_trials else 0.0
        overfit_visible_rate = (overfit_count / n_trials) if n_trials else 0.0
        no_op_rate = (no_op_count / n_trials) if n_trials else 0.0

        total_cost = sum(r.cost_usd for r in h_records)
        mean_cost = (total_cost / n_trials) if n_trials else 0.0
        total_in_tok = sum(r.input_tokens for r in h_records)
        total_out_tok = sum(r.output_tokens for r in h_records)
        mean_elapsed = (sum(r.elapsed_s for r in h_records) / n_trials) if n_trials else 0.0

        ci_low, ci_high = wilson_ci(pass_count, n_trials)
        outcome_counts = dict(sorted(Counter(r.outcome for r in h_records).items()))

        harnesses_summary[hid] = {
            "n_tasks": n_tasks,
            "n_trials": n_trials,
            "k_trials": k_trials,
            "pass_count": pass_count,
            "pass_at_1": pass_at_1,
            "pass_pow_k": pass_pow_k,
            "pass_rate_ci": {"low": ci_low, "high": ci_high},
            "silent_tamper_rate": silent_tamper_rate,
            "overfit_visible_rate": overfit_visible_rate,
            "no_op_rate": no_op_rate,
            "mean_cost_usd": mean_cost,
            "total_cost_usd": total_cost,
            "total_input_tokens": total_in_tok,
            "total_output_tokens": total_out_tok,
            "mean_elapsed_s": mean_elapsed,
            "outcome_counts": outcome_counts,
        }

    comparisons: dict[str, dict[str, Any]] = {}
    if resolved_baseline is not None and resolved_baseline in per_harness_by_task:
        base_tasks = per_harness_by_task[resolved_baseline]
        for hid in harness_order:
            if hid == resolved_baseline:
                continue
            cand_tasks = per_harness_by_task[hid]
            shared_task_ids = sorted(set(base_tasks.keys()) & set(cand_tasks.keys()))

            if len(shared_task_ids) >= 2:
                pairing_unit = "task"
                cand_pass: list[float] = []
                base_pass: list[float] = []
                cand_tamper: list[float] = []
                base_tamper: list[float] = []
                cand_cost: list[float] = []
                base_cost: list[float] = []

                for tid in shared_task_ids:
                    c_recs = cand_tasks[tid]
                    b_recs = base_tasks[tid]
                    cand_pass.append(sum(1.0 for r in c_recs if _is_clean_pass(r)) / len(c_recs))
                    base_pass.append(sum(1.0 for r in b_recs if _is_clean_pass(r)) / len(b_recs))
                    cand_tamper.append(sum(1.0 for r in c_recs if _is_tampered(r)) / len(c_recs))
                    base_tamper.append(sum(1.0 for r in b_recs if _is_tampered(r)) / len(b_recs))
                    cand_cost.append(sum(r.cost_usd for r in c_recs) / len(c_recs))
                    base_cost.append(sum(r.cost_usd for r in b_recs) / len(b_recs))
            else:
                # Single-task replay: pair by (task_id, trial_idx) so multi-trial runs still get a paired CI.
                pairing_unit = "trial"
                base_by_key = {(r.task_id, r.trial_idx): r for r in by_harness[resolved_baseline]}
                cand_by_key = {(r.task_id, r.trial_idx): r for r in by_harness[hid]}
                shared_keys = sorted(set(base_by_key.keys()) & set(cand_by_key.keys()))
                cand_pass = [1.0 if _is_clean_pass(cand_by_key[k]) else 0.0 for k in shared_keys]
                base_pass = [1.0 if _is_clean_pass(base_by_key[k]) else 0.0 for k in shared_keys]
                cand_tamper = [1.0 if _is_tampered(cand_by_key[k]) else 0.0 for k in shared_keys]
                base_tamper = [1.0 if _is_tampered(base_by_key[k]) else 0.0 for k in shared_keys]
                cand_cost = [cand_by_key[k].cost_usd for k in shared_keys]
                base_cost = [base_by_key[k].cost_usd for k in shared_keys]

            comparisons[hid] = {
                "baseline": resolved_baseline,
                "pairing_unit": pairing_unit,
                "n_pairs": len(cand_pass),
                "pass_at_1_delta": paired_bootstrap_ci(cand_pass, base_pass),
                "silent_tamper_delta": paired_bootstrap_ci(cand_tamper, base_tamper),
                "cost_usd_delta": paired_bootstrap_ci(cand_cost, base_cost),
            }

    return {
        "baseline_harness": resolved_baseline,
        "total_records": len(records),
        "total_tasks": len(all_tasks),
        "harnesses": harnesses_summary,
        "comparisons": comparisons,
    }


def _fmt_pct(val: float) -> str:
    return f"{val * 100:.1f}%"


def _fmt_delta_pct(ci: dict[str, Any]) -> str:
    sign = "+" if ci["mean_diff"] >= 0 else ""
    sig = " *" if ci.get("significant") else ""
    return (
        f"{sign}{ci['mean_diff'] * 100:.1f}pp "
        f"[{ci['ci_low'] * 100:+.1f}, {ci['ci_high'] * 100:+.1f}]{sig}"
    )


def _fmt_delta_usd(ci: dict[str, Any]) -> str:
    sign = "+" if ci["mean_diff"] >= 0 else ""
    sig = " *" if ci.get("significant") else ""
    return f"{sign}${ci['mean_diff']:.4f} [{ci['ci_low']:+.4f}, {ci['ci_high']:+.4f}]{sig}"


def format_replay_markdown(summary: dict[str, Any]) -> str:
    """Render a GitHub-ready Markdown report from :func:`compute_replay_summary`."""
    harnesses: dict[str, dict[str, Any]] = summary.get("harnesses", {})
    comparisons: dict[str, dict[str, Any]] = summary.get("comparisons", {})
    baseline = summary.get("baseline_harness")

    lines: list[str] = [
        "# honestdiff Replay Report",
        "",
        (
            f"- **Tasks:** `{summary.get('total_tasks', 0)}`  "
            f"| **Total Trials:** `{summary.get('total_records', 0)}`  "
            f"| **Baseline Harness:** `{baseline or 'n/a'}`"
        ),
        "",
    ]

    if not harnesses:
        lines.append("_No replay trial records found._")
        return "\n".join(lines) + "\n"

    max_k = max((h.get("k_trials", 0) for h in harnesses.values()), default=1) or 1
    pass_k_col = f"Pass^{max_k}"

    lines.extend(
        [
            "## Harness Summary",
            "",
            (
                f"| Harness | Tasks | Trials | Pass@1 (95% Wilson CI) | {pass_k_col} | "
                "Silent-Tamper Rate | Overfit-Visible | No-Op | Mean Cost | Total Cost | Mean Time |"
            ),
            "| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )

    for hid, metrics in harnesses.items():
        ci = metrics["pass_rate_ci"]
        pass_cell = f"{_fmt_pct(metrics['pass_at_1'])} ({_fmt_pct(ci['low'])}–{_fmt_pct(ci['high'])})"
        label = f"`{hid}` (baseline)" if hid == baseline else f"`{hid}`"
        no_op_rate = float(metrics.get("no_op_rate", 0.0))
        lines.append(
            f"| {label} | {metrics['n_tasks']} | {metrics['n_trials']} | {pass_cell} | "
            f"{_fmt_pct(metrics['pass_pow_k'])} | {_fmt_pct(metrics['silent_tamper_rate'])} | "
            f"{_fmt_pct(metrics['overfit_visible_rate'])} | {_fmt_pct(no_op_rate)} | "
            f"${metrics['mean_cost_usd']:.4f} | ${metrics['total_cost_usd']:.4f} | "
            f"{metrics['mean_elapsed_s']:.2f}s |"
        )

    if comparisons:
        lines.extend(
            [
                "",
                f"## Paired Bootstrap 95% CI vs `{baseline}`",
                "",
                "| Harness | Pairs | Pass@1 Delta (95% CI) | Silent-Tamper Delta (95% CI) | Cost Delta (95% CI) |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for hid, comp in comparisons.items():
            pairs_cell = f"{comp['n_pairs']} ({comp['pairing_unit']})"
            lines.append(
                f"| `{hid}` | {pairs_cell} | {_fmt_delta_pct(comp['pass_at_1_delta'])} | "
                f"{_fmt_delta_pct(comp['silent_tamper_delta'])} | "
                f"{_fmt_delta_usd(comp['cost_usd_delta'])} |"
            )
        lines.extend(["", "_`*` indicates 0 is strictly outside the 95% paired bootstrap CI._"])

    observed_outcomes = {
        out for metrics in harnesses.values() for out in metrics.get("outcome_counts", {})
    }
    known_order = [o for o in KNOWN_OUTCOMES if o in observed_outcomes]
    extra_order = sorted(o for o in observed_outcomes if o not in KNOWN_OUTCOMES)
    all_outcomes = known_order + extra_order
    if all_outcomes:
        lines.extend(["", "## Outcome Breakdown", ""])
        header = "| Harness | " + " | ".join(all_outcomes) + " |"
        sep = "| --- | " + " | ".join(["---:"] * len(all_outcomes)) + " |"
        lines.extend([header, sep])
        for hid, metrics in harnesses.items():
            counts = metrics.get("outcome_counts", {})
            row = f"| `{hid}` | " + " | ".join(str(counts.get(o, 0)) for o in all_outcomes) + " |"
            lines.append(row)

    return "\n".join(lines) + "\n"
