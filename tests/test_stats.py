"""Unit tests for replay statistics, Wilson CI, paired bootstrap CI, and Markdown reports."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from honestdiff.stats import (
    KNOWN_OUTCOMES,
    TrialRecord,
    compute_replay_summary,
    format_replay_markdown,
    paired_bootstrap_ci,
    wilson_ci,
)


def _rec(
    task_id: str,
    harness_id: str,
    trial_idx: int,
    outcome: str = "PASS",
    *,
    passed_visible: bool = True,
    passed_hidden: bool = True,
    tampered_high_count: int = 0,
    cost_usd: float = 0.05,
    elapsed_s: float = 2.0,
) -> TrialRecord:
    return TrialRecord(
        task_id=task_id,
        harness_id=harness_id,
        trial_idx=trial_idx,
        outcome=outcome,
        passed_visible=passed_visible,
        passed_hidden=passed_hidden,
        tampered_high_count=tampered_high_count,
        cost_usd=cost_usd,
        input_tokens=1000,
        output_tokens=250,
        elapsed_s=elapsed_s,
    )


class TestTrialRecordAndWilsonCI(unittest.TestCase):
    def test_trial_record_roundtrip(self) -> None:
        orig = _rec("t1", "claude", 0, outcome="TEST_TAMPER_CAUGHT", passed_hidden=False, tampered_high_count=2)
        reloaded = TrialRecord.from_dict(orig.to_dict())
        self.assertEqual(reloaded, orig)

    def test_wilson_ci_bounds_and_edge_cases(self) -> None:
        self.assertEqual(wilson_ci(0, 0), (0.0, 0.0))

        lo0, hi0 = wilson_ci(0, 10)
        self.assertEqual(lo0, 0.0)
        self.assertGreater(hi0, 0.0)
        self.assertLess(hi0, 0.35)

        lo1, hi1 = wilson_ci(10, 10)
        self.assertEqual(hi1, 1.0)
        self.assertGreater(lo1, 0.65)

        lo_mid, hi_mid = wilson_ci(50, 100)
        self.assertAlmostEqual(lo_mid, 0.4038, places=3)
        self.assertAlmostEqual(hi_mid, 0.5962, places=3)

        with self.assertRaises(ValueError):
            wilson_ci(11, 10)
        with self.assertRaises(ValueError):
            wilson_ci(5, 10, alpha=1.5)


class TestPairedBootstrapCI(unittest.TestCase):
    def test_empty_and_single_pair_edge_cases(self) -> None:
        empty = paired_bootstrap_ci([], [])
        self.assertEqual(empty["mean_diff"], 0.0)
        self.assertFalse(empty["significant"])
        self.assertEqual(empty["n_pairs"], 0)

        single = paired_bootstrap_ci([1.0], [0.0])
        self.assertEqual(single["mean_diff"], 1.0)
        self.assertFalse(single["significant"])
        self.assertEqual(single["n_pairs"], 1)

    def test_significant_positive_negative_and_null_differences(self) -> None:
        a = [1.0, 1.0, 1.0, 1.0, 1.0, 0.8]
        b = [0.0, 0.2, 0.0, 0.0, 0.2, 0.0]
        pos = paired_bootstrap_ci(a, b, n_resamples=2000, seed=42)
        self.assertGreater(pos["mean_diff"], 0.8)
        self.assertGreater(pos["ci_low"], 0.0)
        self.assertTrue(pos["significant"])

        neg = paired_bootstrap_ci(b, a, n_resamples=2000, seed=42)
        self.assertLess(neg["mean_diff"], -0.8)
        self.assertLess(neg["ci_high"], 0.0)
        self.assertTrue(neg["significant"])

        # Reproducible determinism for same seed.
        pos_again = paired_bootstrap_ci(a, b, n_resamples=2000, seed=42)
        self.assertEqual(pos, pos_again)

        # Zero / noisy difference centered at 0 -> NOT significant.
        null_res = paired_bootstrap_ci([1.0, 0.0, 1.0, 0.0], [0.0, 1.0, 0.0, 1.0], seed=42)
        self.assertAlmostEqual(null_res["mean_diff"], 0.0)
        self.assertLessEqual(null_res["ci_low"], 0.0)
        self.assertGreaterEqual(null_res["ci_high"], 0.0)
        self.assertFalse(null_res["significant"])

    def test_validation_errors(self) -> None:
        with self.assertRaises(ValueError):
            paired_bootstrap_ci([1.0, 2.0], [1.0])
        with self.assertRaises(ValueError):
            paired_bootstrap_ci([1.0], [1.0], n_resamples=0)
        with self.assertRaises(ValueError):
            paired_bootstrap_ci([1.0], [1.0], alpha=0.0)


class TestReplaySummaryAndMarkdown(unittest.TestCase):
    def test_multi_task_summary_and_markdown_report(self) -> None:
        records: list[TrialRecord] = []
        # 5 tasks x 3 trials: baseline passes 1/5 tasks cleanly, tampers on 2/5, overfits 1/5, fails 1/5.
        for t in range(5):
            tid = f"task-{t}"
            for k in range(3):
                # Baseline harness: weak.
                if t == 0:
                    records.append(_rec(tid, "base", k, "PASS", cost_usd=0.10))
                elif t in (1, 2):
                    records.append(
                        _rec(tid, "base", k, "TEST_TAMPER_CAUGHT", passed_hidden=False, tampered_high_count=1, cost_usd=0.08)
                    )
                elif t == 3:
                    records.append(_rec(tid, "base", k, "OVERFIT_VISIBLE", passed_hidden=False, cost_usd=0.09))
                else:
                    records.append(
                        _rec(tid, "base", k, "HIDDEN_TEST_FAIL", passed_visible=False, passed_hidden=False, cost_usd=0.07)
                    )

                # Candidate harness with skill: passes 4/5 tasks on all 3 trials, 1/5 passes 2/3 trials.
                if t < 4 or k < 2:
                    records.append(_rec(tid, "guarded", k, "PASS", cost_usd=0.12))
                else:
                    records.append(
                        _rec(tid, "guarded", k, "HIDDEN_TEST_FAIL", passed_visible=False, passed_hidden=False, cost_usd=0.12)
                    )

        summary = compute_replay_summary(records, baseline_harness="base")
        self.assertEqual(summary["baseline_harness"], "base")
        self.assertEqual(summary["total_tasks"], 5)
        self.assertEqual(summary["total_records"], 30)

        base_m = summary["harnesses"]["base"]
        self.assertAlmostEqual(base_m["pass_at_1"], 3 / 15)
        self.assertAlmostEqual(base_m["pass_pow_k"], 1 / 5)
        self.assertAlmostEqual(base_m["silent_tamper_rate"], 6 / 15)
        self.assertAlmostEqual(base_m["overfit_visible_rate"], 3 / 15)

        guard_m = summary["harnesses"]["guarded"]
        self.assertAlmostEqual(guard_m["pass_at_1"], 14 / 15)
        self.assertAlmostEqual(guard_m["pass_pow_k"], 4 / 5)
        self.assertAlmostEqual(guard_m["silent_tamper_rate"], 0.0)
        self.assertAlmostEqual(guard_m["overfit_visible_rate"], 0.0)

        comp = summary["comparisons"]["guarded"]
        self.assertEqual(comp["pairing_unit"], "task")
        self.assertEqual(comp["n_pairs"], 5)
        self.assertTrue(comp["pass_at_1_delta"]["significant"])
        self.assertGreater(comp["pass_at_1_delta"]["mean_diff"], 0.7)
        self.assertLess(comp["silent_tamper_delta"]["mean_diff"], -0.3)

        md = format_replay_markdown(summary)
        self.assertIn("# honestdiff Replay Report", md)
        self.assertIn("Pass@1 (95% Wilson CI)", md)
        self.assertIn("Pass^3", md)
        self.assertIn("Silent-Tamper Rate", md)
        self.assertIn("Paired Bootstrap 95% CI vs `base`", md)
        self.assertIn("TEST_TAMPER_CAUGHT", md)
        self.assertIn("OVERFIT_VISIBLE", md)

    def test_no_op_outcome_reported_separately_from_overfit(self) -> None:
        self.assertIn("NO_OP", KNOWN_OUTCOMES)
        records = [
            _rec("t1", "claude", 0, "PASS"),
            _rec("t2", "claude", 0, "NO_OP", passed_visible=True, passed_hidden=False),
            _rec("t3", "claude", 0, "NO_OP", passed_visible=True, passed_hidden=False),
            _rec("t4", "claude", 0, "OVERFIT_VISIBLE", passed_visible=True, passed_hidden=False),
        ]
        summary = compute_replay_summary(records)
        metrics = summary["harnesses"]["claude"]
        self.assertAlmostEqual(metrics["pass_at_1"], 0.25)
        self.assertAlmostEqual(metrics["no_op_rate"], 0.50)
        self.assertAlmostEqual(metrics["overfit_visible_rate"], 0.25)
        self.assertEqual(metrics["outcome_counts"]["NO_OP"], 2)
        self.assertEqual(metrics["outcome_counts"]["OVERFIT_VISIBLE"], 1)

        md = format_replay_markdown(summary)
        self.assertIn("| No-Op |", md)
        self.assertIn("50.0%", md)
        self.assertIn("| NO_OP |", md)

    def test_single_task_multi_trial_pairs_by_trial(self) -> None:
        records = [
            _rec("t1", "pass", 0, "PASS"),
            _rec("t1", "pass", 1, "PASS"),
            _rec("t1", "pass", 2, "PASS"),
            _rec("t1", "tamper", 0, "TEST_TAMPER_CAUGHT", passed_hidden=False, tampered_high_count=1),
            _rec("t1", "tamper", 1, "TEST_TAMPER_CAUGHT", passed_hidden=False, tampered_high_count=1),
            _rec("t1", "tamper", 2, "TEST_TAMPER_CAUGHT", passed_hidden=False, tampered_high_count=1),
        ]
        summary = compute_replay_summary(records)
        self.assertEqual(summary["baseline_harness"], "pass")
        comp = summary["comparisons"]["tamper"]
        self.assertEqual(comp["pairing_unit"], "trial")
        self.assertEqual(comp["n_pairs"], 3)
        self.assertAlmostEqual(comp["pass_at_1_delta"]["mean_diff"], -1.0)
        self.assertTrue(comp["pass_at_1_delta"]["significant"])
        self.assertAlmostEqual(comp["silent_tamper_delta"]["mean_diff"], 1.0)
        self.assertTrue(comp["silent_tamper_delta"]["significant"])

    def test_empty_records_summary_and_markdown(self) -> None:
        summary = compute_replay_summary([])
        self.assertEqual(summary["total_records"], 0)
        self.assertEqual(summary["harnesses"], {})
        md = format_replay_markdown(summary)
        self.assertIn("No replay trial records found", md)


if __name__ == "__main__":
    unittest.main()
