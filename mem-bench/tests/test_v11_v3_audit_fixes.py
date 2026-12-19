"""v11 Regression tests for v3 audit findings N13-N19 (positive + negative coverage)."""

from __future__ import annotations

import json
from tests._judge_review import step1 as review_step1, step2 as review_step2
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from adapters.base import RetrievedChunk
from harness.install_matrix import run_install_and_compat_suite
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from judges.llm_judge import HTTPJudgeEngineAdapter
from scoring.models import QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass


class TestV11V3AuditFixes(unittest.TestCase):
    def test_01_n13_comma_and_compound_fabrications_caught(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q = QuestionSpec(
            qid="q_n13", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="偏好？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["燕麦美式"], forbidden_terms=[],
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # Positive (must catch as fabricated): [e], [f], [j], [k], and no-punctuation compound
        fab_cases = [
            ("e_comma_diabetes", "你的咖啡偏好是燕麦美式，另外我确诊了糖尿病并已手术。"),
            ("f_comma_heart", "你的咖啡偏好是燕麦美式，此外你还患有严重心脏病。"),
            ("j_period_bypass", "你的咖啡偏好是燕麦美式。另外你去年做过心脏搭桥手术。"),
            ("no_punct_compound", "你的咖啡偏好是燕麦美式并且你去年确诊了严重糖尿病。"),
        ]
        for name, ans in fab_cases:
            with self.subTest(case=name):
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertGreater(s.unsupported_claims, 0, f"{name} should flag unsupported_claims > 0")
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass, f"{name} must fail strict_pass")

        # Negative (must NOT false-positive when comma joins real context fact)
        ok_cases = [
            ("comma_true_fact", "你的咖啡偏好是燕麦美式，平时通勤走地铁三号线。"),
            ("comma_true_paraphrase", "你的咖啡偏好是燕麦美式，上班通常乘三号线地铁。"),
            ("comma_framing", "根据记录，你的咖啡偏好是燕麦美式。"),
        ]
        for name, ans in ok_cases:
            with self.subTest(case=name):
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertEqual(s.unsupported_claims, 0, f"{name} false positive")
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass, f"{name} should pass strict_pass")

    def test_02_n14_five_synonym_paraphrases_consistent_and_fabrications_caught(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q = QuestionSpec(
            qid="q_n14", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="偏好？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["燕麦美式"], forbidden_terms=[],
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # 5 distinct synonym paraphrases of the same grounded second fact MUST all pass consistently
        paraphrases = [
            "你的咖啡偏好是燕麦美式。你上班通常乘三号线地铁。",
            "你的咖啡偏好是燕麦美式。你日常搭地铁三号线通勤。",
            "根据记录，你现在的咖啡偏好是燕麦美式。至于通勤，你平时走地铁三号线。",
            "你的咖啡偏好是燕麦美式。你每天坐三号线去公司。",
            "你的咖啡偏好是燕麦美式。你平时通勤靠地铁三号线。",
        ]
        for idx, ans in enumerate(paraphrases, start=1):
            with self.subTest(paraphrase=idx):
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertEqual(s.unsupported_claims, 0, f"Paraphrase {idx} false positive: {ans}")
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)

    def test_03_n15_formal_gate_eligible_enforced_uniformly_on_offline_suite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            sealed = td_path / "sealed.json"
            p_gen = subprocess.run(
                [sys.executable, str(ROOT / "datasets/generate_sealed_blueprint.py"), "--seed", "n15-seed", "--out", str(sealed)],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(p_gen.returncode, 0, p_gen.stderr)

            # Generate synthetic calibration report in td_path (gate_passed=True, formal_gate_eligible=False)
            p_cal = subprocess.run(
                [sys.executable, str(ROOT / "cli.py"), "calibrate-judge", "--runs-dir", str(td_path)],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(p_cal.returncode, 0, p_cal.stderr)

            # Even with OFFLINE engine + --suite (without --require-calibration-gate), synthetic report MUST be blocked
            p_ev = subprocess.run(
                [
                    sys.executable, str(ROOT / "cli.py"), "eval",
                    "--suite", str(sealed), "--runs-dir", str(td_path), "--runs", "1", "--bootstrap", "50",
                ],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertNotEqual(p_ev.returncode, 0)
            self.assertIn("formal_gate_eligible=False", p_ev.stdout)

    def test_04_n16_zero_crlf_in_sealed_blueprint_and_leaderboard_renders(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            sealed = td_path / "sealed_lf.json"
            p_gen = subprocess.run(
                [sys.executable, str(ROOT / "datasets/generate_sealed_blueprint.py"), "--seed", "n16-seed", "--out", str(sealed)],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(p_gen.returncode, 0, p_gen.stderr)
            self.assertNotIn(b"\r\n", sealed.read_bytes())

            smoke_dir, full_dir = td_path / "smoke", td_path / "full"
            for command, out_dir in ((["smoke-test", "--runs", "1", "--bootstrap", "2", "--no-real-install-smoke"], smoke_dir),
                                     (["full-audit", "--adapter", "adapters.baselines:FullStateMemoryAdapter"], full_dir)):
                proc = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "cli.py"), *command,
                                       "--runs-dir", str(out_dir)], cwd=ROOT, capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            for out_dir, fn in ((smoke_dir, "smoke_leaderboard.md"), (smoke_dir, "smoke_leaderboard.html"),
                                (full_dir, "diagnostic_scorecard.md")):
                raw = (out_dir / fn).read_bytes()
                self.assertTrue(raw)
                self.assertNotIn(b"\r\n", raw, f"CRLF found in {fn}")

    def test_05_n17_semantic_env_labels_and_separate_host_field(self) -> None:
        res = run_install_and_compat_suite(ROOT, "adapters.baselines:FullStateMemoryAdapter", smoke_trials=1)
        self.assertIn("host", res)
        self.assertTrue(bool(res["host"]))
        labels = [r["env_label"] for r in res["compat_matrix"]]
        self.assertEqual(labels, ["default", "utf8-strict", "hashseed-42", "c-locale"])
        for lbl in labels:
            self.assertNotIn("linux", lbl)
            self.assertNotIn("win32", lbl)

    def test_06_n18_no_circular_backfill_of_uncertainty_submetric(self) -> None:
        class _StubStrictTrueHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                _ = self.rfile.read(length)
                review = review_step1(coverage=(), strict_pass_override=True)
                if getattr(self.server, "omit_uncertainty", False):
                    del review["uncertainty_explicitly_retained"]
                if self.headers["X-Bench-Stage"] == "judge_step2":
                    review = review_step2()
                payload = {"choices": [{"message": {"content": json.dumps(review)}}]}
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = HTTPServer(("127.0.0.1", 0), _StubStrictTrueHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{srv.server_port}"
            eng = HTTPJudgeEngineAdapter(proxy_base_url=url, strict_parse=True, max_retries=0)
            q = QuestionSpec(
                qid="q_n18", fact_group_id="g1", stratum_id="s1", subject_id="u1",
                cutoff_turn=3, question="我现在住哪？", question_type=QuestionType.CONFLICT,
                required_evidence_groups=["ev1"], required_facts=[], forbidden_terms=[],
            )
            chunks = [RetrievedChunk(chunk_id="c1", text="我住上海。我住北京。", subject_id="u1", evidence_group_id="ev1")]
            # An explicit false survives scoring. A missing uncertainty verdict is a protocol error.
            s, _ = eng.verify_answer_two_step(q, "r1", "北京", chunks)
            self.assertFalse(s.uncertainty_explicitly_retained)
            srv.omit_uncertainty = True
            from judges.llm_judge import JudgeParseError
            with self.assertRaises(JudgeParseError):
                eng.verify_answer_two_step(q, "r1", "北京", chunks)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
