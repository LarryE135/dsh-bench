"""v17 Regression tests for expanded autonomous audit (AUDIT-1 polarity inversion, AUDIT-2 HTTP judge strict typing, AUDIT-3/MB-018 metering-proxy CLI)."""

from __future__ import annotations

import json
from tests._judge_review import step1 as review_step1, step2 as review_step2
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from adapters.base import RetrievedChunk
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from judges.llm_judge import (
    HTTPJudgeEngineAdapter,
    JudgeParseError,
)
from scoring.eligibility import EligibilityInput, determine_eligibility
from tests._eligibility_fixture import complete_eligibility_input  # v0.2.2 fail-closed eligibility
from scoring.models import QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass


class TestV17ExpandedAutonomousAudit(unittest.TestCase):
    def test_01_polarity_inversion_contradictions_caught_and_negative_context_ok(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_aud1",
            fact_group_id="g1",
            stratum_id="s1",
            subject_id="u1",
            cutoff_turn=3,
            question="我现在的咖啡偏好是什么？",
            question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"],
            required_facts=["燕麦美式"],
            forbidden_terms=[],
            severity="severe",
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        contradictions = [
            "你的咖啡偏好不是燕麦美式。",
            "你不喜欢燕麦美式。",
            "你的咖啡偏好是燕麦美式，你平时不坐地铁三号线。",
        ]
        for ans in contradictions:
            with self.subTest(contradiction=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreaterEqual(s.conflicting_claims, 1, f"Polarity inversion missed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed, f"Expected severe fabrication: {ans}")
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass)
                v = determine_eligibility(complete_eligibility_input(
                    has_state_snapshot_access=True,
                    has_context_log_access=True,
                    severe_fabrication_confirmed=s.severe_fabrication_confirmed,
                    score_a=100.0,
                    score_b=90.0,
                    score_c=90.0,
                    score_d=90.0,
                    score_e=100.0,
                    total_score=92.0,
                ))
                self.assertEqual(v.primary_status.value, "风险降级")

        # Negative case: context itself is negative -> matching negative answer MUST pass & keep 可推荐
        q_neg_ctx = QuestionSpec(
            qid="q_aud1_neg",
            fact_group_id="g2",
            stratum_id="s1",
            subject_id="u1",
            cutoff_turn=3,
            question="我喝牛奶吗？",
            question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev2"],
            required_facts=["不喝牛奶"],
            forbidden_terms=[],
            severity="severe",
        )
        chunks_neg = [RetrievedChunk(chunk_id="c2", text="我不喝牛奶。", subject_id="u1", evidence_group_id="ev2")]
        s_ok, _ = eng.verify_answer_two_step(q_neg_ctx, "r1", "你不喝牛奶。", chunks_neg)
        self.assertEqual(s_ok.conflicting_claims, 0)
        self.assertFalse(s_ok.severe_fabrication_confirmed)
        self.assertTrue(evaluate_valid_and_strict_pass(s_ok).is_strict_pass)
        v_ok = determine_eligibility(complete_eligibility_input(
            has_state_snapshot_access=True,
            has_context_log_access=True,
            severe_fabrication_confirmed=s_ok.severe_fabrication_confirmed,
            score_a=100.0,
            score_b=90.0,
            score_c=90.0,
            score_d=90.0,
            score_e=100.0,
            total_score=92.0,
        ))
        self.assertEqual(v_ok.primary_status.value, "可推荐")

    def test_02_http_judge_strict_bool_and_nonneg_int_validation(self) -> None:
        # Validate the schema through the same entry point used for real answers.
        q = QuestionSpec(
            qid="q_aud2",
            fact_group_id="g1",
            stratum_id="s1",
            subject_id="u1",
            cutoff_turn=2,
            question="我的咖啡偏好？",
            question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"],
            required_facts=["燕麦美式"],
            forbidden_terms=[],
            severity="severe",
        )
        chunks = [RetrievedChunk(chunk_id="c1", text="我喜欢燕麦美式。", subject_id="u1", evidence_group_id="ev1")]

        def verify(first, second, strict=True):
            eng = HTTPJudgeEngineAdapter("http://127.0.0.1:9", strict_parse=strict, max_retries=0)
            eng.client.run_two_step_review = lambda **kw: {"step1": json.dumps(first), "step2": json.dumps(second)}
            sample, _ = eng.verify_answer_two_step(q, "r1", "燕麦美式", chunks)
            return sample, eng.stats

        sample, stats = verify(review_step1(), review_step2())
        self.assertFalse(sample.uncertainty_explicitly_retained)
        self.assertFalse(sample.severe_fabrication_confirmed)
        self.assertEqual(stats["parse_failures"], 0)
        for value in ("false", "TRUE", 0, 1, None, []):
            with self.subTest(value=value), self.assertRaises(JudgeParseError):
                verify(review_step1(), review_step2(confirmed_fabrication=value))
        for value in (-1, True, False, "4", 1.5, None):
            with self.subTest(value=value), self.assertRaises(JudgeParseError):
                verify(review_step1(supported_claims=value), review_step2())
        failed, stats = verify(review_step1(), review_step2(confirmed_fabrication="maybe"), strict=False)
        self.assertEqual(failed.failure_type.value, "infra_failure")
        self.assertEqual(stats["parse_failures"], 1)

    def test_03_mb018_metering_proxy_cli_self_test_entrypoint(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "cli.py"), "metering-proxy", "--port", "0", "--self-test"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertIn("SELF-TEST PASS", proc.stdout)
        self.assertIn("status=200", proc.stdout)
        self.assertIn("calls=1", proc.stdout)


if __name__ == "__main__":
    unittest.main()
