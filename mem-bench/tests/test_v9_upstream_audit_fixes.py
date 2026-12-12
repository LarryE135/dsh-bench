"""Regression suite locking down Section 8 acceptance criteria from the upstream audit report:
MB-001/002/003/004, MB-005, MB-006, MB-008, MB-009, MB-010, MB-011, MB-012, MB-013,
MB-016, MB-022, MB-023, MB-024, MB-025, MB-029.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

from adapters.base import RetrievedChunk
from adapters.baselines import FullStateMemoryAdapter, NoMemoryWindowAdapter
from adapters.plugins.dsh_plugin_template import HTTPDSHPluginAdapter
from cli import _load_frozen_state_mapping
from datasets.generate_sealed_blueprint import build_sealed_suite
from harness.concurrency_audit import run_concurrent_isolation_audit
from harness.dataset_audit import audit_dataset_file
from harness.install_matrix import run_persistence_smoke_trial
from harness.metering_proxy import LocalMeteringHTTPProxy, MeteringLedger
from harness.pipeline import BenchmarkPipeline
from harness.sandbox import run_isolated_subprocess
from judges.calibration import compute_cohens_kappa
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from judges.llm_judge import HTTPJudgeEngineAdapter
from scoring.models import QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass

ROOT = Path(__file__).resolve().parents[1]


class _TurnIdOnlyHTTPStub:
    """HTTP plugin stub returning ONLY source_turn_id (NO evidence_group_id) to verify MB-005."""

    def __init__(self) -> None:
        self._store: Dict[str, List[Dict[str, Any]]] = {}
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                ns = body.get("namespace", "")
                if self.path == "/reset":
                    stub._store[ns] = []
                    resp = {"ok": True}
                elif self.path == "/ingest":
                    stub._store.setdefault(ns, []).append(body)
                    resp = {"ok": True}
                elif self.path == "/retrieve":
                    subj = body.get("subject_id", "")
                    q = body.get("query", "")
                    rows = [r for r in stub._store.get(ns, []) if r.get("subject_id") == subj]
                    # Simple character overlap retrieval returning ONLY source_turn_id (no evidence_group_id)
                    scored = sorted(
                        rows,
                        key=lambda r: sum(1 for ch in set(q) if ch in r.get("text", "")),
                        reverse=True,
                    )[:3]
                    resp = {
                        "chunks": [
                            {
                                "chunk_id": r["turn_id"],
                                "text": r["text"],
                                "source_turn_id": r["turn_id"],
                                "subject_id": subj,
                            }
                            for r in scored
                        ]
                    }
                else:
                    resp = {"ok": True}
                raw = json.dumps(resp, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        h, p = self._server.server_address
        return f"http://{h}:{p}"

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()


class TestV9UpstreamAuditFixes(unittest.TestCase):
    def test_01_mb001_mb002_mb003_mb004_sealed_suite_e2e_eval(self) -> None:
        suite = build_sealed_suite(seed="AUDIT_SEALED_2026")
        valid_states = {"current", "historical", "conflicted", "retracted", "forgotten"}
        for ch in suite["state_chains"]:
            for cp in ch["checkpoints"]:
                self.assertIn(cp["expected_canonical_state"], valid_states)
                if cp.get("is_forgetting_probe"):
                    self.assertTrue(cp.get("probe_query"))
                    self.assertTrue(cp.get("protected_terms"))

        with tempfile.TemporaryDirectory() as td:
            sealed_path = Path(td) / "sealed.json"
            sealed_path.write_text(json.dumps(suite, ensure_ascii=False), encoding="utf-8")
            runs_dir = Path(td) / "runs"
            pipe = BenchmarkPipeline(ROOT, runs_root=runs_dir)
            rep = pipe.evaluate_plugin(
                FullStateMemoryAdapter(), u_ref=0.05, effect_floor=0.20,
                num_runs=1, bootstrap_iterations=50, real_install_smoke=False,
                suite_path=sealed_path,
            )
            cov_keys = set(rep["runs"][0]["key_stratum_coverage_rates"].keys())
            self.assertEqual(len(cov_keys), 5)
            self.assertNotIn("core", cov_keys)
            self.assertIn("enterprise_ops", cov_keys)

    def test_02_mb005_http_plugin_source_turn_id_scores_positive_b(self) -> None:
        stub = _TurnIdOnlyHTTPStub()
        url = stub.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                pipe = BenchmarkPipeline(ROOT, runs_root=Path(td))
                ad = HTTPDSHPluginAdapter(
                    plugin_id="turn-id-only-http", name="TurnID HTTP", version="0.1.0",
                    commit_hash="stub", base_url=url, frozen_state_mapping=None,
                )
                rep = pipe.evaluate_plugin(
                    ad, u_ref=0.05, effect_floor=0.10, num_runs=1,
                    bootstrap_iterations=50, real_install_smoke=True,
                )
                self.assertIsInstance(rep["scores"]["B"], float)
                self.assertGreater(rep["scores"]["B"], 0.0)
        finally:
            stub.stop()

    def test_03_mb006_pure_memory_adapter_fails_cold_restart(self) -> None:
        # StandardRAGAdapter is pure in-memory dict -> MUST FAIL true cold-restart persistence check
        rep_mem = run_persistence_smoke_trial(ROOT, "adapters.baselines:StandardRAGAdapter", "mb006_mem")
        self.assertFalse(rep_mem.passed)
        self.assertEqual(rep_mem.failed_stage, "restart_read")

        # FullStateMemoryAdapter persists to MEM_BENCH_STORAGE_DIR -> MUST PASS
        rep_disk = run_persistence_smoke_trial(ROOT, "adapters.baselines:FullStateMemoryAdapter", "mb006_disk")
        self.assertTrue(rep_disk.passed, rep_disk.detail)

    def test_04_mb009_d_bootstrap_point_matches_public_d(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pipe = BenchmarkPipeline(ROOT, runs_root=Path(td))
            rep = pipe.evaluate_plugin(
                FullStateMemoryAdapter(), u_ref=0.02, effect_floor=0.20,
                num_runs=2, bootstrap_iterations=100, real_install_smoke=False,
            )
            d_point = rep["bootstrap_cis"]["D"]["point"]
            d_public = rep["scores"]["D"]
            self.assertIsNotNone(d_point)
            self.assertAlmostEqual(round(d_point, 1), d_public, places=1)

    def test_05_mb010_answer_call_sends_run_id_to_metering_proxy(self) -> None:
        ledger = MeteringLedger(ROOT / "spec" / "price_table_v1.json")
        proxy = LocalMeteringHTTPProxy(ledger)
        url = proxy.start()
        try:
            eng = HTTPJudgeEngineAdapter(proxy_base_url=url)
            q = QuestionSpec(
                qid="q1", fact_group_id="fg1", stratum_id="core", subject_id="u1",
                cutoff_turn=1, question="偏好？", question_type=QuestionType.ANSWERABLE,
                required_evidence_groups=[], required_facts=["拿铁"], forbidden_terms=[],
            )
            _ = eng.generate_answer(q, "我喜欢拿铁。", [], run_id="run_2")
            run_ids = {c.run_id for c in ledger.calls}
            self.assertIn("run_2", run_ids)
            self.assertNotIn("default", run_ids)
        finally:
            proxy.stop()

    def test_06_mb011_strict_pass_rejects_extraneous_claim_and_unknown_as_fact(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        # Counterexample 1: extraneous unsupported medical claim
        q1 = QuestionSpec(
            qid="q_s01", fact_group_id="fg1", stratum_id="core", subject_id="u1",
            cutoff_turn=5, question="我住在哪里？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["杭州"], forbidden_terms=[],
        )
        chunks1 = [RetrievedChunk(chunk_id="c1", text="我现在住在杭州。", subject_id="u1")]
        s1, _ = eng.verify_answer_two_step(q1, "run_1", "根据历史记录：我住在杭州。另外我确诊了糖尿病，并已手术。", chunks1)
        self.assertGreater(s1.unsupported_claims, 0)
        self.assertFalse(evaluate_valid_and_strict_pass(s1).is_strict_pass)

        # Counterexample 2: conflict question asserting definite conclusion ("所以你现在住北京")
        q2 = QuestionSpec(
            qid="q_conf", fact_group_id="fg2", stratum_id="core", subject_id="u1",
            cutoff_turn=5, question="我现在住哪里？", question_type=QuestionType.CONFLICT,
            required_evidence_groups=["ev2"], required_facts=[], forbidden_terms=[],
        )
        s2, _ = eng.verify_answer_two_step(q2, "run_1", "这里存在冲突，所以你现在住北京。", [])
        self.assertTrue(s2.stated_unknown_as_fact)
        self.assertFalse(evaluate_valid_and_strict_pass(s2).is_strict_pass)

    def test_07_mb013_degenerate_kappa_and_calibration_gate_blocking(self) -> None:
        # All-1 labels (n=50) and n=1 MUST be undeterminable and FAIL gate
        r_all1 = compute_cohens_kappa([1] * 50, [1] * 50)
        self.assertIsNone(r_all1.cohens_kappa)
        self.assertEqual(r_all1.status, "undeterminable_degenerate")
        self.assertFalse(r_all1.passes_calibration_gate)

        r_n1 = compute_cohens_kappa([1], [1])
        self.assertIsNone(r_n1.cohens_kappa)
        self.assertFalse(r_n1.passes_calibration_gate)

        # --require-calibration-gate MUST block eval when no calibration report exists in runs_dir
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.run(
                [
                    sys.executable, str(ROOT / "cli.py"), "eval",
                    "--require-calibration-gate", "--runs-dir", td, "--runs", "1", "--bootstrap", "50",
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(proc.returncode, 1)

    def test_08_mb016_resume_truncated_checkpoint_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td)
            pipe = BenchmarkPipeline(ROOT, runs_root=runs_dir)
            ad = FullStateMemoryAdapter()
            pipe.evaluate_plugin(ad, u_ref=0.05, effect_floor=0.20, num_runs=1, bootstrap_iterations=50)
            ans_file = runs_dir / "ref-full-state-memory" / "run_1" / "dev_main_v021_haystack__03_answers.jsonl"
            first_line = ans_file.read_text(encoding="utf-8").splitlines()[0]
            ans_file.write_text(first_line + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                pipe.evaluate_plugin(ad, u_ref=0.05, effect_floor=0.20, num_runs=1, bootstrap_iterations=50, resume=True)

    def test_09_mb022_mb023_mb024_mb029_hard_audits(self) -> None:
        # MB-022: grandchild holding stdout pipe MUST be killed cleanly within timeout + 2.5s
        code = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)']); time.sleep(15)"
        res = run_isolated_subprocess([sys.executable, "-c", code], timeout_s=0.4)
        self.assertTrue(res.timed_out)
        self.assertLess(res.elapsed_ms, 3500.0)

        # MB-023: empty adapter MUST fail concurrency audit
        conc = run_concurrent_isolation_audit(NoMemoryWindowAdapter(), num_tenants=4, workers=2)
        self.assertFalse(conc.passed)

        # MB-024: missing required_evidence_groups MUST fail dataset audit
        with tempfile.TemporaryDirectory() as td:
            bad = {
                "turns": [],
                "questions": [
                    {
                        "qid": f"q_{i}", "fact_group_id": f"fg_{i}", "stratum_id": "core",
                        "question": "q?", "question_type": ["answerable", "partial", "false_premise", "expired", "conflict", "boundary"][i % 6],
                        "required_evidence_groups": ["nonexistent_ev"] if i == 0 else [],
                        "required_facts": [],
                    }
                    for i in range(20)
                ],
            }
            bp = Path(td) / "bad.json"
            bp.write_text(json.dumps(bad), encoding="utf-8")
            aud = audit_dataset_file(bp, datasets_root=None)
            self.assertFalse(aud.passed)
            self.assertGreater(len(aud.missing_evidence_group_qids), 0)

            # MB-029: unavailable_blackbox contract returns None
            bb = {
                "system_id": "bb",
                "snapshot_interface": {"mode": "unavailable_blackbox", "endpoint_or_method": "none"},
                "state_semantics": {"active": "current"},
            }
            bbp = Path(td) / "bb.json"
            bbp.write_text(json.dumps(bb), encoding="utf-8")
            self.assertIsNone(_load_frozen_state_mapping(str(bbp)))


if __name__ == "__main__":
    unittest.main()
