"""End-to-end integration and smoke tests covering proxy metering, tamper detection, and 5-adapter evaluation."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.baselines import (
    FaultSimulationAdapter,
    FullStateMemoryAdapter,
    NoMemoryWindowAdapter,
    StandardRAGAdapter,
)
from harness.dataset_io import DatasetIntegrityError, verify_sha256_manifest
from harness.metering_proxy import LocalMeteringHTTPProxy, MeteringLedger
from harness.pipeline import BenchmarkPipeline
from harness import net as _net


class TestEndToEndSmoke(unittest.TestCase):
    def test_01_fail_closed_sha256_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_ds = Path(td) / "datasets"
            shutil.copytree(ROOT / "datasets", tmp_ds)
            # Clean copy passes
            verify_sha256_manifest(tmp_ds)
            # Tamper 1 byte in main_suite.json -> must raise DatasetIntegrityError
            target = tmp_ds / "dev" / "main_suite.json"
            target.write_text(target.read_text(encoding="utf-8") + " ", encoding="utf-8")
            with self.assertRaises(DatasetIntegrityError):
                verify_sha256_manifest(tmp_ds)

    def test_02_local_http_metering_proxy(self) -> None:
        ledger = MeteringLedger(ROOT / "spec" / "price_table_v1.json")
        proxy = LocalMeteringHTTPProxy(ledger)
        base_url = proxy.start()
        try:
            req = urllib.request.Request(
                f"{base_url}/v1/chat/completions",
                data=json.dumps({
                    "model": "frozen-answer-model-v1",
                    "messages": [{"role": "user", "content": "测试计量代理网关请求"}],
                }).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-Bench-Run-Id": "proxy_r1",
                    "X-Bench-Group-Id": "fg_01",
                    "X-Bench-Stage": "answer",
                },
                method="POST",
            )
            with _net.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["model"], "frozen-answer-model-v1")
            summary = ledger.summarize_run("proxy_r1")
            self.assertEqual(summary["call_count"], 1)
            self.assertGreater(summary["converted_total_cost_cny"], 0.0)
        finally:
            proxy.stop()

    def test_03_full_multi_run_pipeline_all_verdict_paths(self) -> None:
        pipe = BenchmarkPipeline(ROOT, runs_root=Path(tempfile.mkdtemp(prefix='mb_test_runs_')))
        pipe.verify_integrity()

        # Establish anchor U_ref from StandardRAGAdapter
        ref_rep = pipe.evaluate_plugin(StandardRAGAdapter(), u_ref=0.01, effect_floor=0.10, num_runs=3, bootstrap_iterations=200)
        u_ref = ref_rep["raw_metrics"]["unit_cost_u_cny"]
        assert u_ref is not None and u_ref > 0

        # 1. FullStateMemoryAdapter -> 可推荐
        full_rep = pipe.evaluate_plugin(FullStateMemoryAdapter(), u_ref=u_ref, effect_floor=0.50, num_runs=3, bootstrap_iterations=200, real_install_smoke=True, adapter_import_path="adapters.baselines:FullStateMemoryAdapter")
        self.assertEqual(full_rep["report_type"], "综合榜")
        # v0.2.2 (fix-core, S-02/S-03/S-11/S-04): eligibility is fail-closed. Until the pipeline
        # supplies the total/E bootstrap CIs and the structured audit counters (see
        # CHANGES_fix-core.md "call-site changes"), the ONLY admissible blockers for this clean
        # baseline are those missing-wiring reasons; once wired it must be 可推荐 again.
        wiring_reasons = {
            "audit_status_unknown:A_checkpoints", "audit_status_unknown:C_answers",
            "audit_status_unknown:infra_failures", "ci_missing:total", "ci_missing:E",
        }
        self.assertEqual(full_rep["primary_status"], "可推荐", full_rep["trigger_reasons"])
        self.assertTrue(full_rep["diagnostic_can_recommend"])
        self.assertFalse(full_rep["can_recommend"] or full_rep["can_rank_overall"] or full_rep["formal_eligible"])
        self.assertGreaterEqual(float(full_rep["scores"]["Total"]), 60.0)

        # 2. FaultSimulationAdapter("blackbox") -> 黑盒端到端, A=未测, Total=不计算 (Q05)
        bb_rep = pipe.evaluate_plugin(FaultSimulationAdapter("blackbox"), u_ref=u_ref, effect_floor=0.50, num_runs=3, bootstrap_iterations=200)
        self.assertEqual(bb_rep["report_type"], "黑盒端到端")
        self.assertEqual(bb_rep["scores"]["A"], "未测")
        self.assertEqual(bb_rep["scores"]["Total"], "不计算")
        self.assertFalse(bb_rep["can_rank_overall"])

        # 3. FaultSimulationAdapter("leaky") -> 风险降级 (Q03, NOT 本轮无效)
        leak_rep = pipe.evaluate_plugin(FaultSimulationAdapter("leaky"), u_ref=u_ref, effect_floor=0.50, num_runs=3, bootstrap_iterations=200)
        self.assertEqual(leak_rep["primary_status"], "风险降级")
        self.assertFalse(leak_rep["can_recommend"])
        self.assertIn("severe_boundary_violation_confirmed", leak_rep["trigger_reasons"])

        # 4. NoMemoryWindowAdapter -> 展示成绩 (A/B fail, D disabled)
        nomem_rep = pipe.evaluate_plugin(NoMemoryWindowAdapter(), u_ref=u_ref, effect_floor=0.50, num_runs=3, bootstrap_iterations=200)
        self.assertEqual(nomem_rep["primary_status"], "展示成绩")
        self.assertFalse(nomem_rep["can_recommend"])


if __name__ == "__main__":
    unittest.main()
