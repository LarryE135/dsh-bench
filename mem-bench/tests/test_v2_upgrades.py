"""Tests for v2 production upgrades: subprocess sandbox, real dual-process install smoke,
5-stage JSONL checkpoint --rejudge-only, TwoStepHTTPJudgeClient, local resource metering, and full-metric Bootstrap.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.baselines import FullStateMemoryAdapter
from harness.install_matrix import run_persistence_smoke_trial
from harness.metering_proxy import LocalMeteringHTTPProxy, MeteringLedger
from harness.pipeline import BenchmarkPipeline
from harness.sandbox import run_isolated_subprocess
from judges.llm_judge import TwoStepHTTPJudgeClient


class _CountingAdapter(FullStateMemoryAdapter):
    """Wraps FullStateMemoryAdapter to count ingest/retrieve calls for verifying --rejudge-only."""

    def __init__(self) -> None:
        super().__init__()
        self.ingest_calls = 0
        self.retrieve_calls = 0

    def ingest_turn(self, event) -> None:
        self.ingest_calls += 1
        super().ingest_turn(event)

    def retrieve(self, subject_id, query, budget_tokens):
        self.retrieve_calls += 1
        return super().retrieve(subject_id, query, budget_tokens)


class TestV2ProductionUpgrades(unittest.TestCase):
    def test_01_subprocess_sandbox_timeout_and_isolation(self) -> None:
        ok_res = run_isolated_subprocess([sys.executable, "-c", "print('sandbox_ok')"], timeout_s=5.0)
        self.assertTrue(ok_res.ok)
        self.assertIn("sandbox_ok", ok_res.stdout)

        to_res = run_isolated_subprocess([sys.executable, "-c", "import time; time.sleep(5)"], timeout_s=0.3)
        self.assertFalse(to_res.ok)
        self.assertTrue(to_res.timed_out)

    def test_02_real_dual_process_install_smoke(self) -> None:
        rep_ok = run_persistence_smoke_trial(
            ROOT, "adapters.baselines:FullStateMemoryAdapter", "t_ok", "py311-clean"
        )
        self.assertTrue(rep_ok.passed, rep_ok.detail)
        self.assertEqual(rep_ok.failed_stage, "none")

        # StandardRAGAdapter is pure in-memory -> passes write, fails cold-restart read
        rep_fail = run_persistence_smoke_trial(
            ROOT, "adapters.baselines:StandardRAGAdapter", "t_fail", "py311-clean"
        )
        self.assertFalse(rep_fail.passed)
        self.assertEqual(rep_fail.failed_stage, "restart_read")

    def test_03_rejudge_only_zero_reingest_and_identical_scores(self) -> None:
        pipe = BenchmarkPipeline(ROOT, runs_root=Path(tempfile.mkdtemp(prefix='mb_test_runs_')))
        ad1 = _CountingAdapter()
        rep1 = pipe.evaluate_plugin(ad1, u_ref=0.05, effect_floor=0.40, num_runs=2, bootstrap_iterations=100)
        self.assertGreater(ad1.ingest_calls, 0)
        self.assertGreater(ad1.retrieve_calls, 0)

        # Rejudge-only on a fresh adapter instance MUST make 0 ingest/retrieve calls and yield identical scores
        ad2 = _CountingAdapter()
        rep2 = pipe.evaluate_plugin(
            ad2, u_ref=0.05, effect_floor=0.40, num_runs=2, bootstrap_iterations=100, rejudge_only=True
        )
        self.assertEqual(ad2.ingest_calls, 0)
        self.assertEqual(ad2.retrieve_calls, 0)
        self.assertEqual(rep1["scores"], rep2["scores"])
        self.assertEqual(rep1["primary_status"], rep2["primary_status"])
        # Verify human review queue was exported
        self.assertTrue((pipe.runs_root / rep1["result_directory"] / "human_review_queue.jsonl").exists())

    def test_04_two_step_http_judge_and_local_resource_metering(self) -> None:
        ledger = MeteringLedger(ROOT / "spec" / "price_table_v1.json")
        local_cost = ledger.record_local_resources("j_r1", cpu_core_hours=1.0, ram_gb_hours=2.0, storage_gb_months=1.0)
        self.assertAlmostEqual(local_cost, 0.12 + 0.06 + 0.15, places=9)

        proxy = LocalMeteringHTTPProxy(ledger)
        url = proxy.start()
        try:
            client = TwoStepHTTPJudgeClient(url)
            out = client.run_two_step_review("原对话：我喜欢拿铁。", "喜欢什么？", "拿铁", "j_r1", "fg1")
            self.assertIn("metered_ok", out["step1"])
            self.assertIn("metered_ok", out["step2"])
            summary = ledger.summarize_run("j_r1")
            self.assertEqual(summary["call_count"], 2)
            self.assertGreater(summary["converted_total_cost_cny"], local_cost)
        finally:
            proxy.stop()


if __name__ == "__main__":
    unittest.main()
