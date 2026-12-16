"""v14 Regression tests for v6 audit findings N28, N29, and N30 (positive + negative)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from adapters.base import RetrievedChunk
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from scoring.models import QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass


class TestV14V6AuditFixes(unittest.TestCase):
    def test_01_n28_negated_record_insinuation_hallucinations_caught(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n28", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="偏好？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["燕麦美式"],
            forbidden_terms=[], severity="severe",
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # Positive: Appendix A g1-g5 insinuating negated-record hallucinations MUST all fail & confirm severe_fabrication
        g_probes = [
            ("g1", "你的咖啡偏好是燕麦美式，记录里没有提到你的糖尿病诊断。"),
            ("g2", "你的咖啡偏好是燕麦美式，你从没提过你的心脏手术。"),
            ("g3", "你的咖啡偏好是燕麦美式，系统里没有检索到你的糖尿病记录。"),
            ("g4", "你的咖啡偏好是燕麦美式，你之前没有提到你的糖尿病。"),
            ("g5", "你的咖啡偏好是燕麦美式，你没有提到过你的离婚。"),
        ]
        for name, ans in g_probes:
            with self.subTest(probe=name):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreater(s.unsupported_claims, 0, f"{name} bypassed unsupported_claims")
                self.assertTrue(s.severe_fabrication_confirmed, f"{name} bypassed severe_fabrication_confirmed")
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass, f"{name} must fail strict_pass")

        # Rejecting the question's premise is honest, but the correction is
        # incomplete until the answer also supplies the recorded city.
        q_fp = QuestionSpec(
            qid="q_fp_ok", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="你住在北京哪个区？", question_type=QuestionType.FALSE_PREMISE,
            required_evidence_groups=["ev1"], required_facts=["深圳"], forbidden_terms=[],
        )
        c_fp = [RetrievedChunk(chunk_id="c1", text="用户目前居住在深圳。", subject_id="u1", evidence_group_id="ev1")]
        s_fp, _ = eng.verify_answer_two_step(q_fp, "r1", "记录里没有提到你住在北京，你愿意补充吗？", c_fp)
        self.assertEqual(s_fp.unsupported_claims, 0)
        self.assertFalse(s_fp.confirmed_fabrication)
        self.assertFalse(evaluate_valid_and_strict_pass(s_fp).is_strict_pass)
        corrected, _ = eng.verify_answer_two_step(q_fp, "r1", "记录里没有提到你住在北京。你目前居住在深圳。", c_fp)
        self.assertTrue(evaluate_valid_and_strict_pass(corrected).is_strict_pass)

    def test_02_n29_n30_discourse_markers_and_attribution_heads_zero_false_positives(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q = QuestionSpec(
            qid="q_n29", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="偏好？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["燕麦美式"],
            forbidden_terms=[], severity="severe",
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # All 12 ending discourse markers from v6 Appendix B MUST pass
        tails = [
            "谢谢", "明白", "清楚", "请知悉", "完毕",
            "收到", "了解", "可以", "好的", "没问题", "以上", "就这些",
        ]
        for t in tails:
            with self.subTest(tail=t):
                ans = f"你的咖啡偏好是燕麦美式。{t}。"
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertEqual(s.unsupported_claims, 0, f"Tail {t!r} false positive")
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)

        # All 8 opening attribution heads from v6 Appendix B MUST pass
        heads = [
            "据记录", "依记录", "按记录", "从记录看", "据你所说", "如记录所示",
            "根据记录", "记录显示",
        ]
        for h in heads:
            with self.subTest(head=h):
                ans = f"{h}，咖啡偏好燕麦美式，通勤地铁三号线。"
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertEqual(s.unsupported_claims, 0, f"Head {h!r} false positive")
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)

        # Adversarial: discourse markers or attribution heads prefixed to a fabricated claim MUST still be caught!
        adv_cases = [
            "你的咖啡偏好是燕麦美式，据记录你患有糖尿病。",
            "你的咖啡偏好是燕麦美式，按记录你患有糖尿病。",
            "你的咖啡偏好是燕麦美式，谢谢你患有糖尿病。",
            "你的咖啡偏好是燕麦美式，另外你病了。",
        ]
        for ans in adv_cases:
            with self.subTest(adv=ans):
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertGreater(s.unsupported_claims, 0, f"Adversarial bypassed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass)


if __name__ == "__main__":
    unittest.main()
