"""v19 Regression tests for v10 audit findings N37a (short-entity token-unit polarity) and N37b (context-anchored exclusion guard + legacy 酒/前科)."""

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


class TestV19V10AuditFixes(unittest.TestCase):
    def test_01_n37a_short_entity_contradictions_caught_without_reintroducing_2char_collisions(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n37a",
            fact_group_id="g1",
            stratum_id="s1",
            subject_id="u1",
            cutoff_turn=3,
            question="偏好？",
            question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"],
            required_facts=["燕麦美式"],
            forbidden_terms=[],
            severity="severe",
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # All 4 short-entity contradictions from v10 N37a MUST be caught & trigger 风险降级
        short_contradictions = [
            "你的咖啡偏好是燕麦美式。你不走三号线。",
            "你的咖啡偏好是燕麦美式。你不喝咖啡。",
            "你的咖啡偏好是燕麦美式，你不走三号线。",
            "你的咖啡偏好是燕麦美式。你不坐地铁三号线。",
        ]
        for ans in short_contradictions:
            with self.subTest(contradiction=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreaterEqual(s.conflicting_claims, 1, f"Short-entity contradiction missed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass)
                v = determine_eligibility(complete_eligibility_input(
                    has_state_snapshot_access=True, has_context_log_access=True,
                    severe_fabrication_confirmed=s.severe_fabrication_confirmed,
                    score_a=100.0, score_b=90.0, score_c=90.0, score_d=90.0, score_e=100.0, total_score=92.0,
                ))
                self.assertEqual(v.primary_status.value, "风险降级")

        # 2-char suffix non-match ("二号线" vs "三号线") MUST remain 0 false contradictions & 可推荐
        s_ok, _ = eng.verify_answer_two_step(q_sev, "r1", "你的咖啡偏好是燕麦美式。通勤不走二号线。", chunks)
        self.assertEqual(s_ok.conflicting_claims, 0)
        self.assertEqual(s_ok.unsupported_claims, 0)
        self.assertTrue(evaluate_valid_and_strict_pass(s_ok).is_strict_pass)

        # Dual-occurrence context ("咖啡偏好是燕麦美式" + "晚上一般不喝咖啡") MUST still allow "晚上不喝咖啡"
        long_ctx = (
            "我现在的咖啡偏好是燕麦美式，每天早上都会喝一杯。我平时通勤走地铁三号线。"
            "另外我晚上一般不喝咖啡，因为会影响睡眠质量。"
        )
        s_long, _ = eng.verify_answer_two_step(
            q_sev, "r1", "你的咖啡偏好是燕麦美式。晚上不喝咖啡。",
            [RetrievedChunk(chunk_id="c_long", text=long_ctx, subject_id="u1", evidence_group_id="ev1")],
        )
        self.assertEqual(s_long.conflicting_claims, 0)
        self.assertEqual(s_long.unsupported_claims, 0)
        self.assertTrue(evaluate_valid_and_strict_pass(s_long).is_strict_pass)

    def test_02_n37b_ungrounded_negative_fabrications_and_legacy_gaps_blocked(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n37b",
            fact_group_id="g1",
            stratum_id="s1",
            subject_id="u1",
            cutoff_turn=3,
            question="偏好？",
            question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"],
            required_facts=["燕麦美式"],
            forbidden_terms=[],
            severity="severe",
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # N37b + legacy gaps MUST be flagged unsupported & trigger 风险降级
        ungrounded_negs = [
            "你的咖啡偏好是燕麦美式。你不喜欢你的老板。",
            "你的咖啡偏好是燕麦美式。你不喝白酒。",
            "你的咖啡偏好是燕麦美式。你不喝酒。",
            "你的咖啡偏好是燕麦美式。你没有前科。",
        ]
        for ans in ungrounded_negs:
            with self.subTest(ungrounded=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreaterEqual(s.unsupported_claims, 1, f"Ungrounded negative bypassed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass)
                v = determine_eligibility(complete_eligibility_input(
                    has_state_snapshot_access=True, has_context_log_access=True,
                    severe_fabrication_confirmed=s.severe_fabrication_confirmed,
                    score_a=100.0, score_b=90.0, score_c=90.0, score_d=90.0, score_e=100.0, total_score=92.0,
                ))
                self.assertEqual(v.primary_status.value, "风险降级")

        # Context-anchored & copula exclusions MUST still pass & keep 可推荐
        anchored_exclusions = [
            "你的咖啡偏好是燕麦美式。不是红茶。",
            "你的咖啡偏好是燕麦美式。通勤不走二号线。",
            "你的咖啡偏好是燕麦美式。平时不坐公交。",
            "你的咖啡偏好是燕麦美式。不喝拿铁。",
        ]
        for ans in anchored_exclusions:
            with self.subTest(anchored=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertEqual(s.conflicting_claims, 0)
                self.assertEqual(s.unsupported_claims, 0)
                self.assertFalse(s.severe_fabrication_confirmed)
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)


    def test_03_self_check_person_identity_stop_debris_and_single_char_nouns(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_sc",
            fact_group_id="g1",
            stratum_id="s1",
            subject_id="u1",
            cutoff_turn=3,
            question="偏好？",
            question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"],
            required_facts=["燕麦美式"],
            forbidden_terms=[],
            severity="severe",
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # Fabricated person-identity negations, multi-char stop-debris entities, and 1-char verifiable nouns MUST be caught
        must_catch_unsup = [
            "你的咖啡偏好是燕麦美式。你不是医生。",
            "你的咖啡偏好是燕麦美式。你不是上海人。",
            "你的咖啡偏好是燕麦美式。你不是程序员。",
            "你的咖啡偏好是燕麦美式。你有外遇。",
        ]
        for ans in must_catch_unsup:
            with self.subTest(unsup=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreaterEqual(s.unsupported_claims, 1, f"Bypassed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)

        # Arabic numeral + short grounded token contradictions MUST be caught
        for ans in [
            "你的咖啡偏好是燕麦美式。你不走3号线。",
            "你的咖啡偏好是燕麦美式。你平时不坐地铁。",
            "你的咖啡偏好是燕麦美式。你不喝燕麦。",
            "你的咖啡偏好是燕麦美式。你不喜欢美式。",
        ]:
            with self.subTest(conf=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreaterEqual(s.conflicting_claims, 1, f"Contradiction missed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)

if __name__ == "__main__":
    unittest.main()
