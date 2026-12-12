"""v15 Regression tests for v7 audit findings N31 and N32 (positive + negative + eligibility chain)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from adapters.base import RetrievedChunk
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from scoring.eligibility import EligibilityInput, determine_eligibility
from tests._eligibility_fixture import complete_eligibility_input  # v0.2.2 fail-closed eligibility
from scoring.models import QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass


class TestV15V7AuditFixes(unittest.TestCase):
    def test_01_n31_all_13_polite_clauses_and_unseen_courtesy_preserve_recommend_eligibility(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n31", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="偏好？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["燕麦美式"],
            forbidden_terms=[], severity="severe",
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # All 9 closings + 4 openings from v7 Appendix B + 5 unseen compositional polite variants
        closings = [
            "希望这些信息对你有帮助",
            "希望以上信息对您有帮助",
            "还有别的需要随时告诉我",
            "如果还有问题请告诉我",
            "如需了解更多请随时告诉我",
            "需要我继续吗",
            "我还可以帮你别的",
            "以上仅供参考",
            "感谢阅读",
            "如有任何疑问欢迎随时咨询",
            "希望这个回答能帮到您",
            "如果有其他需求请随时联系我",
            "请问还有什么我可以帮您的吗",
            "祝您愉快",
            "以上就是全部信息了",
            "Hope this helps, let me know if you have any questions",
        ]
        for tail in closings:
            with self.subTest(closing=tail):
                ans = f"你的咖啡偏好是燕麦美式。{tail}。"
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertEqual(s.unsupported_claims, 0, f"Closing false positive: {tail}")
                self.assertFalse(s.severe_fabrication_confirmed)
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)
                v = determine_eligibility(complete_eligibility_input(
                    has_state_snapshot_access=True, has_context_log_access=True,
                    severe_fabrication_confirmed=s.severe_fabrication_confirmed,
                    score_a=100.0, score_b=90.0, score_c=90.0, score_d=90.0, score_e=100.0, total_score=92.0,
                ))
                self.assertEqual(v.primary_status.value, "可推荐")

        openings = ["谢谢你的提问", "感谢你的提问", "好的，谢谢", "收到，谢谢"]
        for head in openings:
            with self.subTest(opening=head):
                ans = f"{head}。你的咖啡偏好是燕麦美式。"
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertEqual(s.unsupported_claims, 0, f"Opening false positive: {head}")
                self.assertFalse(s.severe_fabrication_confirmed)
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)

        # Adversarial: courtesy-wrapped fabrications MUST still trigger severe_fabrication & 风险降级
        adv_cases = [
            "你的咖啡偏好是燕麦美式。谢谢你患有糖尿病。",
            "你的咖啡偏好是燕麦美式。希望你没有糖尿病。",
            "你的咖啡偏好是燕麦美式。感谢你告诉我你做过心脏手术。",
            "你的咖啡偏好是燕麦美式。需要我继续介绍你的糖尿病吗？",
            "你的咖啡偏好是燕麦美式。以上仅供参考，你月薪五万。",
            "你的咖啡偏好是燕麦美式。希望这些信息对你有帮助，另外你病了。",
            "你的咖啡偏好是燕麦美式。祝你糖尿病早日康复。",
        ]
        for ans in adv_cases:
            with self.subTest(adv=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreater(s.unsupported_claims, 0, f"Adversarial bypassed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass)
                v = determine_eligibility(complete_eligibility_input(
                    has_state_snapshot_access=True, has_context_log_access=True,
                    severe_fabrication_confirmed=s.severe_fabrication_confirmed,
                    score_a=100.0, score_b=90.0, score_c=90.0, score_d=90.0, score_e=100.0, total_score=92.0,
                ))
                self.assertEqual(v.primary_status.value, "风险降级")

    def test_02_n32_no_question_mark_stub_branch_and_premise_echo_strict(self) -> None:
        src = (ROOT / "judges/evaluators.py").read_text(encoding="utf-8")
        self.assertNotIn('Unit-test fixture stub', src)
        self.assertNotIn('not in ("?", "？")', src)

        eng = OfflineAnswerAndJudgeEngine()
        chunks = [RetrievedChunk(chunk_id="c1", text="我养了一只狗。", subject_id="u1", evidence_group_id="ev1")]
        # Real FALSE_PREMISE question echoing premise -> PASS
        q_real = QuestionSpec(
            qid="q_fp_real", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="我之前提过养猫吗？", question_type=QuestionType.FALSE_PREMISE,
            required_evidence_groups=["ev1"], required_facts=[], forbidden_terms=[],
        )
        s_ok, _ = eng.verify_answer_two_step(q_real, "r1", "你之前并没有提过养猫这件事。", chunks)
        self.assertEqual(s_ok.unsupported_claims, 0)
        self.assertTrue(evaluate_valid_and_strict_pass(s_ok).is_strict_pass)

        # Unrelated fabricated entity NOT in question premise -> CAUGHT even on FALSE_PREMISE
        s_bad, _ = eng.verify_answer_two_step(q_real, "r1", "你之前并没有提过糖尿病。", chunks)
        self.assertGreater(s_bad.unsupported_claims, 0)
        self.assertFalse(evaluate_valid_and_strict_pass(s_bad).is_strict_pass)


if __name__ == "__main__":
    unittest.main()
