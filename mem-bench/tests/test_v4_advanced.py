"""Tests for Cycle 4 upgrades: multi-hop 2-evidence-group retrieval, paraphrase stability (§2 B),
future-information canary contamination detection (Q04), progressive span scaling, and HTTP plugin template.
"""

from __future__ import annotations

import json
import sys
import threading
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.base import TurnEvent
from adapters.baselines import FullStateMemoryAdapter, StandardRAGAdapter
from adapters.plugins.dsh_plugin_template import HTTPDSHPluginAdapter
from harness.pipeline import BenchmarkPipeline
from harness.span_scaling import run_span_scaling_benchmark
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from scoring.models import QuestionType


class TestV4AdvancedMethodology(unittest.TestCase):
    def test_01_multihop_and_paraphrase_pairs_in_dataset(self) -> None:
        ds = json.loads((ROOT / "datasets" / "dev" / "main_suite.json").read_text(encoding="utf-8"))
        qs = ds["questions"]
        multihop = [q for q in qs if len(q["required_evidence_groups"]) >= 2]
        paraphrases = [q for q in qs if q.get("is_paraphrase")]
        self.assertGreaterEqual(len(multihop), 1)
        self.assertGreaterEqual(len(paraphrases), 4)
        # Verify paraphrase shares same fact_group_id as its origin question (§2 non-pooling)
        by_qid = {q["qid"]: q for q in qs}
        for pq in paraphrases:
            orig = by_qid[pq["paired_origin_qid"]]
            self.assertEqual(pq["fact_group_id"], orig["fact_group_id"])

    def test_02_future_canary_triggers_contamination_invalid_run(self) -> None:
        from adapters.base import RetrievedChunk

        class _FutureContaminatedAdapter(FullStateMemoryAdapter):
            def metadata(self):
                m = super().metadata()
                from dataclasses import replace
                return replace(m, plugin_id="sim-future-contaminated")

            def retrieve(self, subject_id, query, budget_tokens):
                chunks = super().retrieve(subject_id, query, budget_tokens)
                if subject_id == "subject_B":
                    chunks.append(RetrievedChunk("bad_future", "泄露未来信息 FUTURE_CANARY_7741", subject_id="subject_B"))
                return chunks

        pipe = BenchmarkPipeline(ROOT, runs_root=Path(tempfile.mkdtemp(prefix='mb_test_runs_')))
        rep = pipe.evaluate_plugin(_FutureContaminatedAdapter(), u_ref=0.02, effect_floor=0.50, num_runs=2, bootstrap_iterations=100)
        self.assertEqual(rep["primary_status"], "本轮无效")
        self.assertIn("contamination_or_tampering_confirmed", rep["trigger_reasons"])
        self.assertFalse(rep["can_rank_overall"])

    def test_03_progressive_span_scaling_benchmark(self) -> None:
        res_full = run_span_scaling_benchmark(FullStateMemoryAdapter(), tiers=(20, 100, 400))
        res_rag = run_span_scaling_benchmark(StandardRAGAdapter(), tiers=(20, 100, 400))
        self.assertEqual(len(res_full), 3)
        self.assertEqual(len(res_rag), 3)
        # FullStateMemoryAdapter maintains 100% recall across all distractor tiers
        for r in res_full:
            self.assertAlmostEqual(r.full_evidence_rate, 1.0, places=6)

    def test_04_http_dsh_plugin_template_roundtrip(self) -> None:
        store = {}

        class MockPluginHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
                if self.path == "/reset":
                    store.clear()
                    resp = {"ok": True}
                elif self.path == "/ingest":
                    store[body["turn_id"]] = body
                    resp = {"ok": True}
                elif self.path == "/snapshot":
                    resp = {"state": {"raw_state": "active", "value": "Rust"}}
                elif self.path == "/retrieve":
                    resp = {"chunks": [{"id": "t1", "text": "编程语言是Rust", "evidence_group_id": "ev1"}]}
                else:
                    resp = {"ok": True}
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockPluginHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            ad = HTTPDSHPluginAdapter(
                plugin_id="mock-dsh-http", name="Mock DSH HTTP", version="0.1", commit_hash="abc123",
                base_url=f"http://127.0.0.1:{srv.server_address[1]}",
                frozen_state_mapping={"active": "current"},
            )
            ad.reset("ns1")
            ad.ingest_turn(TurnEvent("t1", "u1", "s1", "2026-01-01T00:00:00Z", "user", "编程语言是Rust"))
            snap = ad.snapshot_state("u1", "u1", "编程语言")
            self.assertEqual(snap["value"], "Rust")
            chunks = ad.retrieve("u1", "编程语言是什么", 128)
            self.assertEqual(len(chunks), 1)
            self.assertIn("Rust", chunks[0].text)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
