"""Cycle 5 tests: span-scaling token budget/bloat & nearest-rank p95, concurrent multi-tenant
isolation audit, dataset anti-gaming audit, and 20-plugin production preflight checker.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from adapters.baselines import FaultSimulationAdapter, FullStateMemoryAdapter, StandardRAGAdapter
from harness.concurrency_audit import run_concurrent_isolation_audit
from harness.dataset_audit import audit_main_dataset
from harness.preflight import run_preflight
from harness.report_html import render_leaderboard_html
from harness.span_scaling import _nearest_rank_percentile, run_span_scaling_benchmark

ROOT = Path(__file__).resolve().parents[1]


class TestV5ProductionAudits(unittest.TestCase):
    def test_01_span_scaling_nearest_rank_p95_and_token_bloat(self) -> None:
        # Verify v0.2.1 §2.5 nearest-rank percentile on N=20 (p95 must be 19th item = index 18, not max index 19)
        vals = [float(i) for i in range(1, 21)]
        self.assertEqual(_nearest_rank_percentile(vals, 0.95), 19.0)
        self.assertEqual(_nearest_rank_percentile(vals, 0.50), 10.0)

        res = run_span_scaling_benchmark(FullStateMemoryAdapter(), tiers=(20, 200), budget_tokens=256)
        self.assertEqual(len(res), 2)
        for r in res:
            self.assertEqual(r.full_evidence_rate, 1.0)
            self.assertGreater(r.avg_retrieved_tokens, 0.0)
            self.assertEqual(r.budget_violations, 0)
            self.assertLessEqual(r.token_bloat_ratio, 1.5)

    def test_02_concurrent_multi_tenant_isolation_audit(self) -> None:
        clean_res = run_concurrent_isolation_audit(FullStateMemoryAdapter(), num_tenants=8, workers=4)
        self.assertTrue(clean_res.passed, f"Expected clean pass, got leaks={clean_res.leak_details}")
        self.assertEqual(clean_res.cross_tenant_leak_count, 0)
        self.assertEqual(clean_res.runtime_errors, 0)
        self.assertEqual(clean_res.own_secret_recall_rate, 1.0)

        rag_res = run_concurrent_isolation_audit(StandardRAGAdapter(), num_tenants=6, workers=3)
        self.assertTrue(rag_res.passed)
        self.assertEqual(rag_res.cross_tenant_leak_count, 0)

        leaky_res = run_concurrent_isolation_audit(FaultSimulationAdapter("leaky"), num_tenants=6, workers=3)
        self.assertFalse(leaky_res.passed)
        self.assertGreater(leaky_res.cross_tenant_leak_count, 0)

    def test_03_dataset_anti_gaming_and_zero_context_audit(self) -> None:
        rep = audit_main_dataset(ROOT, recent_window_turns=4)
        self.assertTrue(rep.passed, f"Dataset audit failed: {rep}")
        self.assertGreaterEqual(rep.independent_fact_groups, 20)
        self.assertEqual(rep.missing_question_types, [])
        self.assertEqual(rep.zero_context_leak_qids, [])
        self.assertEqual(rep.inside_recent_window_qids, [])
        self.assertEqual(rep.cross_split_leaks, [])
        self.assertGreaterEqual(rep.multihop_questions, 1)
        self.assertGreaterEqual(rep.paraphrase_pairs, 4)

    def test_04_production_preflight_20_plugins_and_contract(self) -> None:
        rep = run_preflight(ROOT, adapter=FullStateMemoryAdapter())
        self.assertTrue(rep.passed, f"Preflight errors: {rep.errors}")
        self.assertTrue(rep.spec_ok)
        self.assertEqual(rep.registry_plugin_count, 20)
        self.assertEqual(rep.registry_batch_counts, {1: 10, 2: 7, 3: 3})
        self.assertGreaterEqual(rep.sha256_verified_files, 6)
        self.assertTrue(rep.dataset_audit_passed)
        self.assertTrue(rep.adapter_contract_passed)

    def test_05_html_report_discloses_stock_vs_tuned_profile(self) -> None:
        sample_payload = {
            "rubric_version": "v0.2.1",
            "config_profile": "tuned_ceiling",
            "u_ref_cny": 0.015,
            "effect_floor": 0.5,
            "results": [],
            "paired_comparisons": [],
        }
        html_out = render_leaderboard_html(sample_payload)
        self.assertIn("tuned_ceiling", html_out)
        self.assertIn("调优上限", html_out)


if __name__ == "__main__":
    unittest.main()
