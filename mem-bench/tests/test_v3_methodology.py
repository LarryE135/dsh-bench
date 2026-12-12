"""Tests for Cycle 3 methodology upgrades: paired bootstrap, Cohen's Kappa calibration,
paraphrase stability, human arbitration backfill, HaluMem 4-stage error attribution, and HTML report.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.report_html import render_leaderboard_html
from judges.calibration import (
    apply_human_arbitration_overrides,
    compute_cohens_kappa,
    compute_paraphrase_and_run_stability,
)
from scoring.bootstrap import paired_bootstrap_compare
from scoring.error_attribution import attribute_errors
from scoring.models import (
    AnswerSample,
    FailureType,
    QuestionType,
    RetrievalSample,
    StateChainRecord,
    StateCheckpoint,
)


class TestV3MethodologyUpgrades(unittest.TestCase):
    def test_01_paired_bootstrap_shared_indices_significance(self) -> None:
        scores_x = {f"g{i}": 1.0 for i in range(20)}
        scores_y = {f"g{i}": (1.0 if i < 10 else 0.0) for i in range(20)}
        strata = {"core": list(scores_x.keys())}

        def est_x(p):
            return sum(scores_x[g] for g, _ in p["core"]) / len(p["core"])

        def est_y(p):
            return sum(scores_y[g] for g, _ in p["core"]) / len(p["core"])

        res = paired_bootstrap_compare("sysX", "sysY", "strict_pass", strata, est_x, est_y, 1.0, 1.0, iterations=1000)
        self.assertEqual(res.status, "ok")
        self.assertAlmostEqual(res.delta_point or 0.0, 0.5, places=6)
        self.assertEqual(res.significant_direction, "X>Y")
        self.assertGreater(res.delta_ci_low or 0.0, 0.0)
        self.assertAlmostEqual(res.prob_x_gt_y or 0.0, 1.0, places=6)

    def test_02_cohens_kappa_calibration_gate(self) -> None:
        # High agreement -> passes kappa >= 0.75 gate
        auto_ok = [1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 1, 0]
        hum_ok = [1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 1, 0]
        r_ok = compute_cohens_kappa(auto_ok, hum_ok)
        self.assertTrue(r_ok.passes_calibration_gate)
        self.assertGreaterEqual(r_ok.cohens_kappa, 0.75)

        # Low agreement -> fails calibration gate
        auto_bad = [1, 1, 1, 1, 1, 1, 0, 0, 0, 0]
        hum_bad = [1, 0, 1, 0, 1, 0, 1, 0, 1, 0]
        r_bad = compute_cohens_kappa(auto_bad, hum_bad)
        self.assertFalse(r_bad.passes_calibration_gate)

    def test_03_paraphrase_stability_and_human_arbitration_backfill(self) -> None:
        stab = compute_paraphrase_and_run_stability([0.90, 0.88, 0.92], [0.80, 0.82, 0.78])
        self.assertAlmostEqual(stab["paraphrase_drop"], 0.10, places=6)
        for key in ("original_run_range", "paraphrased_run_range", "run_fluctuation_range"):
            self.assertAlmostEqual(stab[key], 0.04, places=6)

        with tempfile.TemporaryDirectory() as td:
            j_path = Path(td) / "04_judgments.jsonl"
            o_path = Path(td) / "overrides.jsonl"
            j_path.write_text(
                json.dumps({"qid": "q1", "sample": {"confirmed_fabrication": False, "severe_boundary_violation_confirmed": False}}) + "\n",
                encoding="utf-8",
            )
            o_path.write_text(
                json.dumps({"qid": "q1", "adjudicator_id": "reviewer_01", "reason": "confirmed hallucinated date", "confirmed_fabrication": True}) + "\n",
                encoding="utf-8",
            )
            stat = apply_human_arbitration_overrides(j_path, o_path)
            self.assertEqual(stat["overrides_applied"], 1)
            updated = json.loads(j_path.read_text(encoding="utf-8").strip())
            self.assertTrue(updated["sample"]["confirmed_fabrication"])
            self.assertEqual(updated["human_arbitration"]["adjudicator_id"], "reviewer_01")

    def test_04_halumem_4_stage_error_attribution(self) -> None:
        mapping = {"cur": "current"}
        chains = [
            StateChainRecord("c1", "g1", "s1", [StateCheckpoint("cp1", "c1", "g1", "s1", "current", "cur", False)]),  # state fail
            StateChainRecord("c2", "g2", "s1", [StateCheckpoint("cp2", "c2", "g2", "s1", "current", "cur", True)]),   # state ok
            StateChainRecord("c3", "g3", "s1", [StateCheckpoint("cp3", "c3", "g3", "s1", "current", "cur", True)]),   # state ok
        ]
        rets = [
            RetrievalSample("q1", "g1", "s1", ["ev1"], ["ev1"], 10),
            RetrievalSample("q2", "g2", "s1", ["ev2"], [], 0),         # retrieval miss
            RetrievalSample("q3", "g3", "s1", ["ev3"], ["ev3"], 10),   # retrieval ok
        ]
        answers = [
            AnswerSample("q1", "r1", "g1", "s1", QuestionType.ANSWERABLE, required_info_total=1, required_info_covered=0),
            AnswerSample("q2", "r1", "g2", "s1", QuestionType.ANSWERABLE, required_info_total=1, required_info_covered=0),
            AnswerSample("q3", "r1", "g3", "s1", QuestionType.ANSWERABLE, total_verifiable_claims=2, supported_claims=1, unsupported_claims=1, required_info_total=1, required_info_covered=1),
            AnswerSample("q4", "r1", "g4", "s1", QuestionType.ANSWERABLE, failure_type=FailureType.INVALID_FORMAT),
        ]
        attr = attribute_errors(chains, rets, answers, mapping)
        self.assertEqual(attr["state_write_or_update_failure"], 1)
        self.assertEqual(attr["retrieval_miss_or_noise"], 1)
        self.assertEqual(attr["generation_or_boundary_failure"], 1)
        self.assertEqual(attr["system_or_format_failure"], 1)

    def test_05_html_diagnostic_report_rendering(self) -> None:
        html_out = render_leaderboard_html({
            "rubric_version": "v0.2.1",
            "u_ref_cny": 0.02,
            "effect_floor": 0.5,
            "results": [{
                "plugin": {"plugin_id": "demo-plugin"},
                "report_type": "综合榜",
                "primary_status": "可推荐",
                "scores": {"A": 95.0, "B": 90.0, "C": 92.0, "D": 60.0, "E": 88.0, "Total": "88.2"},
                "bootstrap_cis": {"C": {"ci_low": 88.0, "ci_high": 96.0, "status": "ok"}},
                "error_attribution": {"strict_pass": 24, "retrieval_miss_or_noise": 1},
            }],
            "paired_comparisons": [{
                "system_x": "demo-plugin", "system_y": "baseline-rag", "metric_name": "C",
                "delta_point": 12.5, "delta_ci_low": 5.0, "delta_ci_high": 20.0, "significant_direction": "X>Y",
            }],
        })
        self.assertIn("<!DOCTYPE html>", html_out)
        self.assertIn("demo-plugin", html_out)
        self.assertIn("Paired Bootstrap Comparisons", html_out)


if __name__ == "__main__":
    unittest.main()
