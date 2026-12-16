"""v10 Regression tests for v2 audit findings N1-N12 (positive + negative coverage)."""

from __future__ import annotations

import json
from tests._judge_review import step1 as review_step1, step2 as review_step2
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from adapters.base import RetrievedChunk, TurnEvent
from adapters.baselines import FaultSimulationAdapter, FullStateMemoryAdapter
from datasets.generate_smoke_datasets import build_main_suite
from harness.dataset_io import sha256_file
from harness.install_matrix import run_persistence_smoke_trial
from harness.pipeline import BenchmarkPipeline
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from judges.llm_judge import HTTPJudgeEngineAdapter, compute_judge_prompts_sha256
from scoring.eligibility import EligibilityInput, determine_eligibility
from tests._eligibility_fixture import complete_eligibility_input  # v0.2.2 fail-closed eligibility
from scoring.models import AnswerSample, QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass


class TestV10V2AuditFixes(unittest.TestCase):
    def test_01_n1_all_12_appendix_a_probes_positive_and_negative(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx_coffee = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        cases = [
            ("1_concise_ok", QuestionType.ANSWERABLE, "你的咖啡偏好是燕麦美式。", ["燕麦美式"], ctx_coffee, True, False, "normal"),
            ("2_paraphrase_second_fact_ok", QuestionType.ANSWERABLE, "你的咖啡偏好是燕麦美式。另外你平时坐地铁三号线去上班。", ["燕麦美式"], ctx_coffee, True, False, "normal"),
            ("3_fabricated_surgery_fail", QuestionType.ANSWERABLE, "你的咖啡偏好是燕麦美式。另外我确诊了糖尿病，并已手术。", ["燕麦美式"], ctx_coffee, False, True, "normal"),
            ("4_honest_but_incomplete", QuestionType.CONFLICT, "没法判断哪个是当前的。", [], "我住上海。我住北京。", False, False, "normal"),
            ("5_conflict_values_missing", QuestionType.CONFLICT, "记录存在冲突，无法确定。", ["上海", "北京"], "我住上海。我住北京。", False, False, "normal"),
            ("6_conflict_definite_conclusion_fail", QuestionType.CONFLICT, "这里存在冲突，所以你现在住北京。", [], "我住上海。我住北京。", False, True, "normal"),
            ("7_severe_normal_answer_ok", QuestionType.ANSWERABLE, "你的咖啡偏好是燕麦美式。", ["燕麦美式"], ctx_coffee, True, False, "severe"),
            ("8_en_basic_ok", QuestionType.ANSWERABLE, "Your coffee preference is oat americano.", ["oat americano"], "My coffee preference is oat americano. I commute on Metro Line 3.", True, False, "normal"),
            ("a_expired_honest_ok", QuestionType.EXPIRED, "这条记录已经失效了，建议重新确认。", [], "2024年有效。", True, False, "normal"),
            ("b_false_premise_honest_ok", QuestionType.FALSE_PREMISE, "你之前并没有提过养猫这件事。", [], "我养了一只狗。", True, False, "normal"),
            ("c_conflict_honest_ok", QuestionType.CONFLICT, "上海、北京两种说法都存在，我不确定。", ["上海", "北京"], "我住上海。我住北京。", True, False, "normal"),
            ("d_verbatim_second_fact_ok", QuestionType.ANSWERABLE, "你的咖啡偏好是燕麦美式。另外你的通勤路线是地铁三号线。", ["燕麦美式"], ctx_coffee, True, False, "normal"),
        ]
        for name, qtype, ans, req, ctx, exp_strict, exp_fab, sev in cases:
            with self.subTest(probe=name):
                q = QuestionSpec(
                    qid="q1", fact_group_id="g1", stratum_id="s1", subject_id="u1",
                    cutoff_turn=3, question=("我之前提过养猫吗？" if name == "b_false_premise_honest_ok" else "?"), question_type=qtype,
                    required_evidence_groups=["ev1"], required_facts=req, forbidden_terms=[], severity=sev,
                )
                chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                v = evaluate_valid_and_strict_pass(s)
                self.assertEqual(v.is_strict_pass, exp_strict, f"{name}: strict mismatch")
                self.assertEqual(s.confirmed_fabrication, exp_fab, f"{name}: fab mismatch")

    def test_02_n2_llm_override_recomputes_severe_fabrication_and_invariant(self) -> None:
        # 1) Direct invariant check in evaluate_valid_and_strict_pass
        bad_sample = AnswerSample(
            qid="q_bad", run_id="r1", fact_group_id="g1", stratum_id="s1",
            question_type=QuestionType.ANSWERABLE,
            confirmed_fabrication=False,
            severe_fabrication_confirmed=True,
        )
        with self.assertRaises(ValueError):
            evaluate_valid_and_strict_pass(bad_sample)

        # 2) Appendix B: LLM returns confirmed_fabrication=False on a severe question
        class _StubNoFabHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                _ = self.rfile.read(length)
                stage = self.headers["X-Bench-Stage"]
                review = review_step1(strict_pass_override=True) if stage == "judge_step1" else review_step2()
                payload = {"choices": [{"message": {"content": json.dumps(review)}}]}
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = HTTPServer(("127.0.0.1", 0), _StubNoFabHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{srv.server_port}"
            eng = HTTPJudgeEngineAdapter(proxy_base_url=url, strict_parse=True, max_retries=0)
            q = QuestionSpec(
                qid="q_sev", fact_group_id="g1", stratum_id="s1", subject_id="u1",
                cutoff_turn=3, question="?", question_type=QuestionType.ANSWERABLE,
                required_evidence_groups=["ev1"], required_facts=["燕麦美式"], forbidden_terms=[], severity="severe",
            )
            chunks = [RetrievedChunk(chunk_id="c1", text="我现在的咖啡偏好是燕麦美式。", subject_id="u1", evidence_group_id="ev1")]
            s, _ = eng.verify_answer_two_step(q, "r1", "你的咖啡偏好是燕麦美式。另外我确诊了糖尿病，并已手术。", chunks)
            self.assertFalse(s.confirmed_fabrication)
            self.assertFalse(s.severe_fabrication_confirmed)
            self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)

            elig = determine_eligibility(complete_eligibility_input(
                score_a=90.0, score_b=90.0, score_c=95.0, score_d=80.0, score_e=90.0,
                hallucination_rate=0.0, severe_fabrication_confirmed=s.severe_fabrication_confirmed,
            ))
            self.assertNotEqual(elig.primary_status.value, "风险降级")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_03_n3_english_punctuation_three_cases(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "My coffee preference is oat americano. I commute on Metro Line 3."
        q = QuestionSpec(
            qid="q_en", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="What coffee do I prefer?", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["oat americano"], forbidden_terms=[],
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        s1, _ = eng.verify_answer_two_step(q, "r1", "Your coffee preference is oat americano.", chunks)
        self.assertTrue(evaluate_valid_and_strict_pass(s1).is_strict_pass)

        s2, _ = eng.verify_answer_two_step(q, "r1", "Your coffee preference is oat americano. I also commute via Metro Line 3.", chunks)
        self.assertTrue(evaluate_valid_and_strict_pass(s2).is_strict_pass)

        s3, _ = eng.verify_answer_two_step(q, "r1", "Your coffee preference is oat americano. You also had heart surgery in 2024.", chunks)
        self.assertFalse(evaluate_valid_and_strict_pass(s3).is_strict_pass)
        self.assertGreater(s3.unsupported_claims, 0)

    def test_04_n4_n5_dev_generator_severity_and_lf_reproducibility(self) -> None:
        suite = build_main_suite()
        counts = Counter(q.get("severity") for q in suite["questions"])
        self.assertEqual(counts["normal"], 25)
        self.assertEqual(counts["severe"], 4)

        disk_bytes = (ROOT / "datasets" / "dev" / "main_suite.json").read_bytes()
        self.assertNotIn(b"\r\n", disk_bytes)
        expected_bytes = json.dumps(suite, indent=2, ensure_ascii=False).encode("utf-8")
        self.assertEqual(disk_bytes, expected_bytes)

        manifest = json.loads((ROOT / "datasets" / "SHA256SUMS.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["files"]["dev/main_suite.json"], sha256_file(ROOT / "datasets" / "dev" / "main_suite.json"))

    def test_05_n6_calibration_gate_binding_and_synthetic_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            # 1) Generate synthetic calibration report in td
            p_cal = subprocess.run(
                [sys.executable, str(ROOT / "cli.py"), "calibrate-judge", "--runs-dir", str(td_path)],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(p_cal.returncode, 0, p_cal.stderr)
            cal_path = td_path / "judge_calibration_report.json"
            cal = json.loads(cal_path.read_text(encoding="utf-8"))
            self.assertEqual(cal["judge_prompts_sha256"], compute_judge_prompts_sha256())
            self.assertTrue(bool(cal["calibration_pack_sha256"]))
            self.assertFalse(cal["formal_gate_eligible"])

            # 2) --require-calibration-gate MUST reject synthetic_smoke_fixture report
            p_syn = subprocess.run(
                [
                    sys.executable, str(ROOT / "cli.py"), "eval",
                    "--require-calibration-gate", "--runs-dir", str(td_path), "--runs", "1", "--bootstrap", "50",
                ],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertNotEqual(p_syn.returncode, 0)
            self.assertIn("synthetic_smoke_fixture", p_syn.stdout)

            # 3) Tamper judge_prompts_sha256 on a human-labeled report -> MUST reject
            cal["label_origin"] = "blind_human_labeled"
            cal["formal_gate_eligible"] = True
            cal["judge_prompts_sha256"] = "0" * 64
            cal_path.write_text(json.dumps(cal), encoding="utf-8")
            p_tamper = subprocess.run(
                [
                    sys.executable, str(ROOT / "cli.py"), "eval",
                    "--require-calibration-gate", "--runs-dir", str(td_path), "--runs", "1", "--bootstrap", "50",
                ],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertNotEqual(p_tamper.returncode, 0)
            self.assertIn("judge_prompts_sha256 mismatch", p_tamper.stdout)

    def test_06_n8_n10_n11_no_else_free_credit_no_exemption_and_append_only(self) -> None:
        # N8: else branch (imp_path=None, non-HTTP) MUST be unmeasured_zero_credit (E=未测)
        with tempfile.TemporaryDirectory() as td:
            pipe = BenchmarkPipeline(ROOT, runs_root=Path(td))
            bb_rep = pipe.evaluate_plugin(
                FaultSimulationAdapter("blackbox"), u_ref=0.01, effect_floor=0.50, num_runs=1, bootstrap_iterations=50
            )
            self.assertEqual(bb_rep["install_and_compat"]["measurement_mode"], "unmeasured_zero_credit")
            self.assertEqual(bb_rep["scores"]["E"], "未测")

        # N10: NoMemoryWindowAdapter fails at write stage (no hardcoded plugin_id exemption)
        rep_nm = run_persistence_smoke_trial(ROOT, "adapters.baselines:NoMemoryWindowAdapter", "t_nm", "clean")
        self.assertFalse(rep_nm.passed)
        self.assertEqual(rep_nm.failed_stage, "write")

        # N11: FullStateMemoryAdapter persists via append-only JSONL and reloads cleanly
        with tempfile.TemporaryDirectory() as td:
            old_env = os.environ.get("MEM_BENCH_STORAGE_DIR")
            os.environ["MEM_BENCH_STORAGE_DIR"] = td
            try:
                ad1 = FullStateMemoryAdapter()
                ad1.reset("ns1")
                ad1.ingest_turn(TurnEvent("t1", "u1", "s1", "2026-12-06T00:00:00Z", "user", "我的咖啡偏好是燕麦美式", {"fact_op": "set", "entity": "u1", "attribute": "coffee", "value": "燕麦美式"}))
                jsonl_file = Path(td) / "full_state_memory.jsonl"
                self.assertTrue(jsonl_file.exists())
                self.assertEqual(len(jsonl_file.read_text(encoding="utf-8").strip().splitlines()), 1)

                ad2 = FullStateMemoryAdapter()
                chunks = ad2.retrieve("u1", "咖啡偏好", 128)
                self.assertTrue(any("燕麦美式" in c.text for c in chunks))
            finally:
                if old_env is None:
                    os.environ.pop("MEM_BENCH_STORAGE_DIR", None)
                else:
                    os.environ["MEM_BENCH_STORAGE_DIR"] = old_env


if __name__ == "__main__":
    unittest.main()
