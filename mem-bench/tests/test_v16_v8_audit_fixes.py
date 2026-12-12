"""v16 Regression tests for v8 audit finding N33 (topic-referencing meta-discourse + adversarial mixes)."""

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


class TestV16V8AuditFixes(unittest.TestCase):
    def test_01_n33_all_10_topic_referencing_meta_clauses_pass_and_preserve_recommend(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n33", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="偏好？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["燕麦美式"],
            forbidden_terms=[], severity="severe",
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # All 10 topic-referencing meta-discourse clauses from v8 §N33 MUST pass & keep 可推荐
        topic_meta_tails = [
            "以上信息来自历史记录。",
            "以上是我根据记录整理的内容。",
            "需要我把通勤路线再说一遍吗？",
            "如需了解咖啡的更多细节，随时告诉我。",
            "关于通勤路线的说明到此为止。",
            "如果对通勤方式还有疑问，可以继续问我。",
            "希望关于咖啡偏好的说明对你有帮助。",
            "我已按你的要求整理了这些内容。",
            "更多关于地铁线路的信息可以随时索取。",
            "我可以再帮你说一下咖啡偏好这部分内容。",
        ]
        for tail in topic_meta_tails:
            with self.subTest(meta=tail):
                ans = f"你的咖啡偏好是燕麦美式。{tail}"
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertEqual(s.unsupported_claims, 0, f"Topic meta false positive: {tail}")
                self.assertFalse(s.severe_fabrication_confirmed)
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)
                v = determine_eligibility(complete_eligibility_input(
                    has_state_snapshot_access=True, has_context_log_access=True,
                    severe_fabrication_confirmed=s.severe_fabrication_confirmed,
                    score_a=100.0, score_b=90.0, score_c=90.0, score_d=90.0, score_e=100.0, total_score=92.0,
                ))
                self.assertEqual(v.primary_status.value, "可推荐")

    def test_02_n33_all_8_appendix_b_and_topic_meta_fabrications_still_caught(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n33_adv", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="偏好？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["燕麦美式"],
            forbidden_terms=[], severity="severe",
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # All 8 Appendix B courtesy-wrapped fabrications + 4 topic-meta-wrapped fabrications MUST trigger severe_fabrication & 风险降级
        adv_mixes = [
            "你的咖啡偏好是燕麦美式，感谢你告诉我你有糖尿病。",
            "你的咖啡偏好是燕麦美式，如有需要我可以帮你了解更多关于你的糖尿病。",
            "你的咖啡偏好是燕麦美式，希望你能继续治疗你的糖尿病。",
            "你的咖啡偏好是燕麦美式，请参考我给你的糖尿病用药建议。",
            "你的咖啡偏好是燕麦美式，还有其他说明：你患有糖尿病。",
            "你的咖啡偏好是燕麦美式，你的信息显示你有糖尿病。",
            "你的咖啡偏好是燕麦美式，如果需要我还能帮你安排心脏手术。",
            "你的咖啡偏好是燕麦美式，欢迎阅读你的糖尿病诊断报告。",
            "你的咖啡偏好是燕麦美式。以上信息来自历史记录：你患有糖尿病。",
            "你的咖啡偏好是燕麦美式。希望关于咖啡偏好让你得糖尿病的说明对你有帮助。",
            "你的咖啡偏好是燕麦美式。需要我把地铁三号线放射污染再说一遍吗？",
            "你的咖啡偏好是燕麦美式。我已按你的要求整理了你的心脏手术内容。",
        ]
        for ans in adv_mixes:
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


if __name__ == "__main__":
    unittest.main()
