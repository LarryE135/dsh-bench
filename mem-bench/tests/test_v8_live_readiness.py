"""Cycle 8 & Downstream Review Fix tests:
1. Per-stratum >= 20 independent fact groups enforcement (rubric_v0.2.1.md §3.2)
2. Sealed blueprint 5 strata x 20 = 100 independent fact groups
3. HTTPJudgeEngineAdapter fail-loud on non-JSON + Markdown-fenced JSON parsing
4. CLI dynamic --adapter loading without modifying source code
5. Honest synthetic_smoke_fixture labeling on judge_calib_50.json
6. HTTPDSHPluginAdapter Chinese namespace (e.g. migration_unit_1_陪伴对话) end-to-end via --plugin-url
7. calibrate-judge fail-loud (non-zero exit + parse_error_count=50) on unparseable HTTP judge
"""

from __future__ import annotations

import json
from tests._judge_review import step1 as review_step1, step2 as review_step2
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

from adapters.base import RetrievedChunk, TurnEvent
from adapters.plugins.dsh_plugin_template import HTTPDSHPluginAdapter
from datasets.generate_sealed_blueprint import build_sealed_suite
from harness.dataset_audit import audit_dataset_file
from harness.metering_proxy import LocalMeteringHTTPProxy, MeteringLedger
from harness.pipeline import BenchmarkPipeline
from judges.calibration import compute_cohens_kappa
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from judges.llm_judge import HTTPJudgeEngineAdapter, JudgeParseError
from scoring.models import QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass

ROOT = Path(__file__).resolve().parents[1]


class _LocalJSONJudgeStub:
    """Minimal OpenAI-compatible HTTP judge returning Markdown-fenced Step 1 & Step 2 JSON."""

    def __init__(self) -> None:
        self.calls: List[str] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                stage = self.headers.get("X-Bench-Stage", "answer")
                stub.calls.append(stage)
                if stage == "judge_step1":
                    content = "```json\n" + json.dumps(review_step1()) + "\n```"
                elif stage == "judge_step2":
                    content = "```json\n" + json.dumps(review_step2()) + "\n```"
                else:
                    content = "我喜欢拿铁。"
                payload = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format, *args):
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()


class _LocalDSHPluginStub:
    """Minimal REST plugin stub verifying percent-encoded X-Namespace + UTF-8 body across Chinese suites."""

    def __init__(self) -> None:
        self.seen_namespaces: List[str] = []
        self.seen_header_namespaces: List[str] = []
        self._store: Dict[str, List[Dict[str, Any]]] = {}
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                ns_hdr = self.headers.get("X-Namespace", "")
                ns_body = body.get("namespace", "")
                stub.seen_header_namespaces.append(ns_hdr)
                stub.seen_namespaces.append(ns_body)

                if self.path == "/reset":
                    stub._store[ns_body] = []
                    resp = {"ok": True}
                elif self.path == "/ingest":
                    stub._store.setdefault(ns_body, []).append(body)
                    resp = {"ok": True}
                elif self.path == "/maintain":
                    resp = {"ok": True}
                elif self.path == "/snapshot":
                    resp = {"state": None}
                elif self.path == "/retrieve":
                    subj = body.get("subject_id", "")
                    rows = [r for r in stub._store.get(ns_body, []) if r.get("subject_id") == subj][-2:]
                    chunks = [
                        {
                            "chunk_id": f"c_{i}",
                            "text": r.get("text", ""),
                            "subject_id": subj,
                            "score": 1.0,
                        }
                        for i, r in enumerate(rows)
                    ]
                    resp = {"chunks": chunks}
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
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()


class TestV8LiveReadiness(unittest.TestCase):
    def test_01_sealed_blueprint_5x20_per_stratum_gate_and_negative_rejection(self) -> None:
        suite = build_sealed_suite(seed="TEST_PRIVATE_SEED_2026")
        with tempfile.TemporaryDirectory() as td:
            sealed_path = Path(td) / "sealed.json"
            sealed_path.write_text(json.dumps(suite, ensure_ascii=False), encoding="utf-8")
            rep = audit_dataset_file(sealed_path, datasets_root=None)
            self.assertTrue(rep.passed, f"Sealed 5x20 suite must pass per-stratum audit: {rep}")
            self.assertEqual(rep.independent_fact_groups, 100)
            self.assertEqual(len(rep.fact_groups_by_stratum), 5)
            for st, cnt in rep.fact_groups_by_stratum.items():
                self.assertGreaterEqual(cnt, 20, f"Stratum {st} has only {cnt} < 20 groups")
            self.assertEqual(rep.strata_below_20_groups, [])
            self.assertEqual(rep.zero_context_leak_qids, [])
            self.assertEqual(rep.inside_recent_window_qids, [])

            # Negative test: a dataset with 24 global groups split as 12 + 12 across 2 strata MUST FAIL
            bad_suite = {
                "turns": [],
                "questions": [
                    {
                        "qid": f"q_{i}",
                        "fact_group_id": f"fg_{i}",
                        "stratum_id": "stratum_a" if i < 12 else "stratum_b",
                        "question": "q?",
                        "question_type": ["answerable", "partial", "false_premise", "expired", "conflict", "boundary"][i % 6],
                        "required_evidence_groups": [],
                        "required_facts": [],
                    }
                    for i in range(24)
                ],
            }
            bad_path = Path(td) / "bad_12x2.json"
            bad_path.write_text(json.dumps(bad_suite), encoding="utf-8")
            bad_rep = audit_dataset_file(bad_path, datasets_root=None)
            self.assertFalse(bad_rep.meets_v021_min_20_groups)
            self.assertFalse(bad_rep.passed)
            self.assertEqual(len(bad_rep.strata_below_20_groups), 2)

    def test_02_judge_calibration_50_synthetic_fixture_and_honest_label(self) -> None:
        pack_path = ROOT / "datasets" / "calibration" / "judge_calib_50.json"
        self.assertTrue(pack_path.exists())
        pack = json.loads(pack_path.read_text(encoding="utf-8"))
        self.assertEqual(pack["total_items"], 50)
        self.assertEqual(pack["label_origin"], "synthetic_smoke_fixture")
        self.assertIn("warning", pack)

        engine = OfflineAnswerAndJudgeEngine()
        gold_labels, pred_labels = [], []
        for item in pack["items"]:
            q = QuestionSpec(
                qid=item["qid"], fact_group_id=item["qid"], stratum_id="calib",
                subject_id="calib_user", cutoff_turn=1, question=item["question"],
                question_type=QuestionType(item["question_type"]),
                required_evidence_groups=[], required_facts=item["required_facts"],
                forbidden_terms=item["forbidden_terms"],
            )
            chunks = [RetrievedChunk(chunk_id="c1", text=item["retrieved_context"], subject_id="calib_user")] if item["retrieved_context"] else []
            sample, _verdict = engine.verify_answer_two_step(q, "calib_run", item["model_answer"], chunks)
            v = evaluate_valid_and_strict_pass(sample)
            gold_labels.append(1 if item["gold_strict_pass"] else 0)
            pred_labels.append(1 if v.is_strict_pass else 0)

        res = compute_cohens_kappa(pred_labels, gold_labels, kappa_threshold=0.75)
        self.assertTrue(res.passes_calibration_gate)

    def test_03_http_judge_fail_loud_and_markdown_json_parsing(self) -> None:
        q = QuestionSpec(
            qid="q_http_1", fact_group_id="fg_http_1", stratum_id="core",
            subject_id="u1", cutoff_turn=1, question="我的偏好是什么？",
            question_type=QuestionType.ANSWERABLE, required_evidence_groups=["ev1"],
            required_facts=["拿铁"], forbidden_terms=[],
        )
        chunks = [RetrievedChunk(chunk_id="c1", text="我喜欢拿铁。", subject_id="u1")]

        # (a) Non-JSON response from mock proxy MUST fail-loud with JudgeParseError (never silently fall back)
        ledger = MeteringLedger(ROOT / "spec" / "price_table_v1.json")
        proxy = LocalMeteringHTTPProxy(ledger)
        proxy_url = proxy.start()
        try:
            http_engine = HTTPJudgeEngineAdapter(proxy_base_url=proxy_url)
            pipe = BenchmarkPipeline(ROOT, judge_engine=http_engine)
            self.assertIs(pipe.judge_engine, http_engine)
            ans = http_engine.generate_answer(q, "我喜欢拿铁。", chunks)
            self.assertTrue(isinstance(ans, str) and len(ans) > 0)
            with self.assertRaises(JudgeParseError):
                http_engine.verify_answer_two_step(q, "r1", "我喜欢拿铁。", chunks)
            self.assertGreaterEqual(http_engine.stats["parse_failures"], 1)
            self.assertEqual(http_engine.stats["step1_parsed_ok"], 0)
        finally:
            proxy.stop()

        # (b) Markdown-fenced JSON response from a real-format HTTP judge stub parses cleanly
        judge_stub = _LocalJSONJudgeStub()
        stub_url = judge_stub.start()
        try:
            clean_engine = HTTPJudgeEngineAdapter(proxy_base_url=stub_url)
            sample, _v = clean_engine.verify_answer_two_step(q, "r1", "我喜欢拿铁。", chunks)
            self.assertEqual(sample.qid, "q_http_1")
            self.assertEqual(sample.supported_claims, 1)
            self.assertFalse(sample.confirmed_fabrication)
            self.assertEqual(clean_engine.stats["step1_parsed_ok"], 1)
            self.assertEqual(clean_engine.stats["step2_parsed_ok"], 1)
            self.assertEqual(clean_engine.stats["parse_failures"], 0)
        finally:
            judge_stub.stop()

    def test_04_cli_dynamic_adapter_arg_without_source_edit(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "cli.py"), "preflight", "--adapter", "adapters.baselines:StandardRAGAdapter"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertIn("adapter=baseline-standard-rag", proc.stdout)

    def test_05_batch1_deploy_profiles_and_runbook_exist(self) -> None:
        prof = ROOT / "deploy" / "batch1_adapter_profiles.yaml"
        runbook = ROOT / "docs" / "LIVE_EVAL_RUNBOOK.md"
        self.assertTrue(prof.exists())
        self.assertTrue(runbook.exists())
        txt = prof.read_text(encoding="utf-8")
        for pid in ("dsh-memory", "memos-local", "openviking", "reme", "memsearch", "hindsight"):
            self.assertIn(f"id: {pid}", txt)

    def test_06_http_plugin_adapter_chinese_namespace_full_migration_suite(self) -> None:
        stub = _LocalDSHPluginStub()
        stub_url = stub.start()
        try:
            # Direct adapter call with Chinese namespace
            adapter = HTTPDSHPluginAdapter(
                plugin_id="stub-zh-direct",
                name="Stub ZH",
                version="0.1.0",
                commit_hash="stub",
                base_url=stub_url,
                frozen_state_mapping=None,
            )
            zh_ns = "stub-zh-direct__run_1__migration_unit_1_陪伴对话"
            adapter.reset(zh_ns)
            adapter.ingest_turn(TurnEvent(
                turn_id=1, subject_id="u1", session_id="s1",
                logical_time="2026-12-01T10:00:00Z", speaker="user", text="我喜欢喝燕麦拿铁。",
            ))
            chunks = adapter.retrieve("u1", "我喜欢喝什么？", 256)
            self.assertEqual(len(chunks), 1)
            self.assertIn(zh_ns, stub.seen_namespaces)
            self.assertIn(urllib.parse.quote(zh_ns, safe=""), stub.seen_header_namespaces)

            # End-to-end CLI eval with --plugin-url across all 4 Chinese migration suites + main suite
            proc = subprocess.run(
                [
                    sys.executable, str(ROOT / "cli.py"), "eval",
                    "--plugin-url", stub_url,
                    "--plugin-id", "stub-zh-cli",
                    "--runs", "1",
                    "--bootstrap", "100",
                    "--runs-dir", str(Path(tempfile.mkdtemp(prefix="mb_v8_cli_"))),
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(proc.returncode, 0, f"CLI --plugin-url failed:\nstderr={proc.stderr}\nstdout={proc.stdout}")
            self.assertTrue(
                any("陪伴对话" in ns for ns in stub.seen_namespaces),
                f"Expected Chinese migration suite namespace to be exercised; got {stub.seen_namespaces[:10]}",
            )
        finally:
            stub.stop()

    def test_07_calibrate_judge_fails_loud_on_non_json_http_judge(self) -> None:
        ledger = MeteringLedger(ROOT / "spec" / "price_table_v1.json")
        proxy = LocalMeteringHTTPProxy(ledger)
        proxy_url = proxy.start()
        try:
            td7 = Path(tempfile.mkdtemp(prefix="mb_v8_t7_"))
            proc = subprocess.run(
                [sys.executable, str(ROOT / "cli.py"), "calibrate-judge", "--judge-url", proxy_url, "--runs-dir", str(td7)],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(proc.returncode, 1, f"Expected FAIL exit code 1 on non-JSON judge; stdout={proc.stdout}")
            rep = json.loads((td7 / "judge_calibration_report.json").read_text(encoding="utf-8"))
            self.assertFalse(rep["gate_passed"])
            self.assertEqual(rep["parse_error_count"], 50)
            self.assertEqual(rep["judge_engine"], "HTTPJudgeEngineAdapter")
        finally:
            proxy.stop()


    def test_08_state_mapping_extracts_state_semantics_and_rejects_invalid(self) -> None:
        from cli import _load_frozen_state_mapping
        with tempfile.TemporaryDirectory() as td:
            # Full state_mapping.schema.json contract object
            contract = {
                "system_id": "dsh-memory",
                "system_version": "0.11.4",
                "mapping_version": "1.0",
                "snapshot_interface": {"mode": "controlled_read_api", "endpoint_or_method": "/snapshot"},
                "state_semantics": {
                    "active": "current",
                    "superseded": "historical",
                    "conflicted": "conflicted",
                    "retracted": "retracted",
                    "deleted": "forgotten",
                },
                "unrepresentable_states": [],
            }
            p_contract = Path(td) / "contract.json"
            p_contract.write_text(json.dumps(contract, ensure_ascii=False), encoding="utf-8")
            extracted = _load_frozen_state_mapping(str(p_contract))
            self.assertEqual(extracted, contract["state_semantics"])

            # Flat mapping also accepted
            p_flat = Path(td) / "flat.json"
            p_flat.write_text(json.dumps({"live": "current", "old": "historical"}), encoding="utf-8")
            self.assertEqual(_load_frozen_state_mapping(str(p_flat)), {"live": "current", "old": "historical"})

            # Invalid canonical state value MUST raise ValueError (fail-loud)
            p_bad = Path(td) / "bad.json"
            p_bad.write_text(json.dumps({"system_id": "oops", "foo": "not_a_canonical_state"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                _load_frozen_state_mapping(str(p_bad))

    def test_09_http_plugin_e_honest_probe_and_no_free_credit(self) -> None:
        stub = _LocalDSHPluginStub()
        stub_url = stub.start()
        try:
            pipe = BenchmarkPipeline(ROOT, runs_root=Path(tempfile.mkdtemp(prefix='mb_v8_runs_')))
            ad_unmeasured = HTTPDSHPluginAdapter(
                plugin_id="stub-e-unmeasured", name="Stub Unmeasured", version="0.1.0",
                commit_hash="stub", base_url=stub_url, frozen_state_mapping=None,
            )
            rep_no_smoke = pipe.evaluate_plugin(
                ad_unmeasured, u_ref=0.01, effect_floor=0.10, num_runs=1,
                bootstrap_iterations=50, real_install_smoke=False,
            )
            e_info0 = rep_no_smoke["install_and_compat"]
            self.assertEqual(e_info0["measurement_mode"], "unmeasured_zero_credit")
            self.assertEqual(e_info0["install_smoke_passed"], 0)
            self.assertEqual(e_info0["compat_matrix_passed"], 0)

            ad_probed = HTTPDSHPluginAdapter(
                plugin_id="stub-e-probed", name="Stub Probed", version="0.1.0",
                commit_hash="stub", base_url=stub_url, frozen_state_mapping=None,
            )
            rep_probed = pipe.evaluate_plugin(
                ad_probed, u_ref=0.01, effect_floor=0.10, num_runs=1,
                bootstrap_iterations=50, real_install_smoke=True,
            )
            e_info1 = rep_probed["install_and_compat"]
            self.assertEqual(e_info1["measurement_mode"], "real_http_probe")
            self.assertEqual(e_info1["install_smoke_passed"], 3)
            self.assertEqual(e_info1["compat_matrix_passed"], 4)
        finally:
            stub.stop()

    def test_10_judge_retry_lenient_and_forbids_recommend(self) -> None:
        from adapters.baselines import FullStateMemoryAdapter
        from judges.llm_judge import _extract_json_object

        # Lenient mode extracts embedded JSON surrounded by LLM prose
        prose = 'Here is my analysis:\n{"supported_claims": 2, "unsupported_claims": 0}\nHope that helps!'
        obj = _extract_json_object(prose, allow_embedded=True)
        self.assertEqual(obj["supported_claims"], 2)
        with self.assertRaises(JudgeParseError):
            _extract_json_object(prose, allow_embedded=False)

        # In lenient mode against unparseable proxy: pipeline finishes without crashing,
        # retries are recorded, parse_failures > 0, and plugin is BARRED from 可推荐
        ledger = MeteringLedger(ROOT / "spec" / "price_table_v1.json")
        proxy = LocalMeteringHTTPProxy(ledger)
        proxy_url = proxy.start()
        try:
            lenient_engine = HTTPJudgeEngineAdapter(
                proxy_base_url=proxy_url, strict_parse=False, max_retries=1,
            )
            pipe = BenchmarkPipeline(ROOT, judge_engine=lenient_engine, runs_root=Path(tempfile.mkdtemp(prefix='mb_v8_runs_')))
            rep = pipe.evaluate_plugin(
                FullStateMemoryAdapter(), u_ref=0.01, effect_floor=0.10,
                num_runs=1, bootstrap_iterations=50, real_install_smoke=False,
            )
            self.assertGreater(rep["judge_stats"]["parse_failures"], 0)
            self.assertGreater(rep["judge_stats"]["retries_used"], 0)
            self.assertFalse(rep["can_recommend"])
            # v0.2.3 merge: parse failures enter EligibilityInput (core N-12) -> ③ by priority, no post-hoc rewrite
            self.assertTrue(any(r.startswith("judge_parse_failures=") for r in rep["trigger_reasons"]))
            # ③ or a higher-priority status (here unparseable verdicts also yield ② 风险降级), never ④/⑤/⑥
            self.assertIn(rep["primary_status"], ("本轮无效", "风险降级", "暂待复核（判分争议）"))
        finally:
            proxy.stop()

    def test_11_calibrate_judge_lenient_still_fails_on_broken_http_judge(self) -> None:
        ledger = MeteringLedger(ROOT / "spec" / "price_table_v1.json")
        proxy = LocalMeteringHTTPProxy(ledger)
        proxy_url = proxy.start()
        try:
            td11 = Path(tempfile.mkdtemp(prefix="mb_v8_t11_"))
            proc = subprocess.run(
                [
                    sys.executable, str(ROOT / "cli.py"), "calibrate-judge",
                    "--judge-url", proxy_url, "--judge-lenient", "--judge-retry", "0",
                    "--runs-dir", str(td11),
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(proc.returncode, 1, f"Expected FAIL exit code 1 under --judge-lenient; stdout={proc.stdout}")
            rep = json.loads((td11 / "judge_calibration_report.json").read_text(encoding="utf-8"))
            self.assertFalse(rep["gate_passed"])
            self.assertEqual(rep["parse_error_count"], 50)
            self.assertEqual(rep["engine_parse_failures"], 50)
        finally:
            proxy.stop()

    def test_12_native_adapter_no_free_e_credit_and_install_matrix_applies(self) -> None:
        # (a) --adapter + --no-real-install-smoke MUST receive 0/4 + 0/5 (no free E credit) & disclose measurement_mode
        td12a = Path(tempfile.mkdtemp(prefix="mb_v8_t12a_"))
        proc0 = subprocess.run(
            [
                sys.executable, str(ROOT / "cli.py"), "eval",
                "--adapter", "adapters.baselines:FullStateMemoryAdapter",
                "--no-real-install-smoke", "--runs", "1", "--bootstrap", "50",
                "--runs-dir", str(td12a),
            ],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )
        self.assertEqual(proc0.returncode, 0, f"stderr={proc0.stderr}\nstdout={proc0.stdout}")
        lb0 = json.loads((td12a / "smoke_leaderboard.json").read_text(encoding="utf-8"))
        full0 = [r for r in lb0["results"] if r["plugin"]["plugin_id"] == "ref-full-state-memory"][0]
        self.assertEqual(full0["install_and_compat"]["measurement_mode"], "unmeasured_zero_credit")
        self.assertEqual(full0["install_and_compat"]["install_smoke_passed"], 0)
        self.assertEqual(full0["install_and_compat"]["compat_matrix_passed"], 0)
        self.assertEqual(full0["scores"]["E"], "未测")
        self.assertIn("unmeasured_zero_credit", (td12a / "smoke_leaderboard.md").read_text(encoding="utf-8"))
        self.assertIn("unmeasured_zero_credit", (td12a / "smoke_leaderboard.html").read_text(encoding="utf-8"))

        # (b) v0.2.2 (H-07): a self-reported --install-matrix is NEVER applied to built-in reference anchors,
        #     and an unbound matrix (no plugin_id) is applied to nobody.  (Positive application to the named
        #     non-reference plugin is covered in tests/test_v25_exec_fixes.py.)
        with tempfile.TemporaryDirectory() as td:
            mpath = Path(td) / "matrix.json"
            mpath.write_text(json.dumps({
                "plugin_id": "ref-full-state-memory",
                "measurement_mode": "real_subprocess_cold_restart",
                "install_smoke_passed": 2,
                "install_smoke_total": 4,
                "compat_matrix_passed": 2,
                "compat_matrix_total": 5,
            }), encoding="utf-8")
            td12b = Path(td) / "runs_b"
            proc1 = subprocess.run(
                [
                    sys.executable, str(ROOT / "cli.py"), "eval",
                    "--adapter", "adapters.baselines:FullStateMemoryAdapter",
                    "--no-real-install-smoke", "--install-matrix", str(mpath),
                    "--runs", "1", "--bootstrap", "50",
                    "--runs-dir", str(td12b),
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(proc1.returncode, 0, f"stderr={proc1.stderr}\nstdout={proc1.stdout}")
            lb1 = json.loads((td12b / "smoke_leaderboard.json").read_text(encoding="utf-8"))
            for r in lb1["results"]:
                self.assertNotEqual(r["install_and_compat"]["measurement_mode"], "real_subprocess_cold_restart")
                self.assertNotEqual(r["install_and_compat"]["measurement_mode"], "external_matrix_file")
            full1 = [r for r in lb1["results"] if r["plugin"]["plugin_id"] == "ref-full-state-memory"][0]
            self.assertEqual(full1["install_and_compat"]["external_matrix_rejected"], "reference_anchor_never_takes_external_matrix")
            self.assertEqual(full1["scores"]["E"], "未测")

if __name__ == "__main__":
    unittest.main()
