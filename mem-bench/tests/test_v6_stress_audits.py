"""Cycle 6 tests: RECON cascading invalidation, PersonaMem topological order-bias,
and Markdown/HTML leaderboard symmetry (config_profile + all-vs-anchor paired Bootstrap).
"""

from __future__ import annotations

import unittest

from adapters.baselines import FullStateMemoryAdapter, NoMemoryWindowAdapter, StandardRAGAdapter
from harness.pipeline import render_leaderboard_markdown
from harness.stress_audits import run_cascading_invalidation_audit, run_order_bias_audit


class TestV6StressAudits(unittest.TestCase):
    def test_01_recon_cascading_invalidation(self) -> None:
        full_res = run_cascading_invalidation_audit(FullStateMemoryAdapter())
        self.assertTrue(full_res.passed, f"FullStateMemory should pass cascading invalidation: {full_res}")
        self.assertTrue(full_res.updated_prereq_retrieved)
        self.assertTrue(full_res.stale_prereq_suppressed)
        self.assertTrue(full_res.independent_fact_survived)

        # No-memory window cannot survive 6 distractors -> must fail
        nomem_res = run_cascading_invalidation_audit(NoMemoryWindowAdapter())
        self.assertFalse(nomem_res.passed)

    def test_02_personamem_topological_order_bias(self) -> None:
        full_ob = run_order_bias_audit(FullStateMemoryAdapter(), distractor_count=30)
        self.assertTrue(full_ob.passed, f"FullStateMemory should have zero order bias: {full_ob}")
        self.assertEqual(full_ob.position_sensitivity_spread, 0.0)
        self.assertEqual(full_ob.recall_by_position, {"early": 1.0, "middle": 1.0, "late": 1.0})

        rag_ob = run_order_bias_audit(StandardRAGAdapter(), distractor_count=30)
        self.assertTrue(rag_ob.passed)
        self.assertLessEqual(rag_ob.position_sensitivity_spread, 0.25)

        nomem_ob = run_order_bias_audit(NoMemoryWindowAdapter(), distractor_count=30)
        self.assertFalse(nomem_ob.passed)

    def test_03_markdown_leaderboard_includes_profile_and_paired_table(self) -> None:
        payload = {
            "rubric_version": "v0.2.1",
            "config_profile": "stock_default",
            "u_ref_cny": 0.017,
            "effect_floor": 0.5,
            "results": [],
            "paired_comparisons": [
                {
                    "system_x": "ref-full-state-memory",
                    "system_y": "baseline-standard-rag",
                    "metric_name": "strict_pass_rate(%)",
                    "delta_point": 12.5,
                    "delta_ci_low": 4.2,
                    "delta_ci_high": 20.8,
                    "significant_direction": "X 显著优于 Y",
                }
            ],
        }
        md = render_leaderboard_markdown(payload)
        self.assertIn("stock_default", md)
        self.assertIn("§3.3 共享索引配对 Bootstrap", md)
        self.assertIn("ref-full-state-memory", md)
        self.assertIn("X 显著优于 Y", md)


if __name__ == "__main__":
    unittest.main()
