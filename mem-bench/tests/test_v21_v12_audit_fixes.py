"""v21 Regression tests for v12 audit findings N39 (copula object-grounding gate), N40 (single-char noun revert), N41 (spatial/frequency framing), and N42 (UPDATE change verbs)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from adapters.base import RetrievedChunk
from datasets.generate_sealed_blueprint import build_sealed_suite
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from scoring.eligibility import EligibilityInput, determine_eligibility
from tests._eligibility_fixture import complete_eligibility_input  # v0.2.2 fail-closed eligibility
from scoring.models import QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass


class TestV21V12AuditFixes(unittest.TestCase):
    def test_01_n39_copula_object_gate_allows_subject_exclusions_and_blocks_persona_claims(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n39",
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

        # Subject-bearing & subjectless domain-anchored copula exclusions MUST pass & keep 可推荐
        for ans in (
            "你的咖啡偏好是燕麦美式。你不是红茶。",
            "你的咖啡偏好是燕麦美式。您不是红茶。",
            "你的咖啡偏好是燕麦美式。你的咖啡偏好不是红茶。",
            "你的咖啡偏好是燕麦美式。并非红茶。",
        ):
            with self.subTest(cop_ok=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertEqual(s.conflicting_claims, 0)
                self.assertEqual(s.unsupported_claims, 0, f"N39 honest copula failed: {ans}")
                self.assertFalse(s.severe_fabrication_confirmed)
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)
                v = determine_eligibility(complete_eligibility_input(
                    has_state_snapshot_access=True, has_context_log_access=True,
                    severe_fabrication_confirmed=s.severe_fabrication_confirmed,
                    score_a=100.0, score_b=90.0, score_c=90.0, score_d=90.0, score_e=100.0, total_score=92.0,
                ))
                self.assertEqual(v.primary_status.value, "可推荐")

        # Ungrounded persona & identity copula claims MUST remain blocked (风险降级)
        for ans in (
            "你的咖啡偏好是燕麦美式。你不是好人。",
            "你的咖啡偏好是燕麦美式。你不是本地人。",
            "你的咖啡偏好是燕麦美式。你不是单身。",
            "你的咖啡偏好是燕麦美式。你不是外地人。",
            "你的咖啡偏好是燕麦美式。你不是南方人。",
            "你的咖啡偏好是燕麦美式。你不是急性子。",
            "你的咖啡偏好是燕麦美式。你不是医生。",
        ):
            with self.subTest(persona_block=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreaterEqual(s.unsupported_claims, 1, f"Persona claim bypassed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)

        # N38b cross-category drink negations MUST remain blocked
        for ans in (
            "你的咖啡偏好是燕麦美式。你不喝可乐。",
            "你的咖啡偏好是燕麦美式。你不喝豆浆。",
            "你的咖啡偏好是燕麦美式。你不喝果汁。",
            "你的咖啡偏好是燕麦美式。你不喝奶茶。",
        ):
            with self.subTest(n38b_block=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreaterEqual(s.unsupported_claims, 1, f"N38b regressed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)

    def test_02_n40_n41_n42_single_char_revert_spatial_framing_and_update_verbs(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n42",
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

        # N40: "你没有房" passes while positive fabrications stay caught
        s_n40, _ = eng.verify_answer_two_step(q_sev, "r1", "你的咖啡偏好是燕麦美式。你没有房。", chunks)
        self.assertEqual(s_n40.unsupported_claims, 0)
        for pos_fab in (
            "你的咖啡偏好是燕麦美式。你养了一只猫。",
            "你的咖啡偏好是燕麦美式。你买了一辆车。",
            "你的咖啡偏好是燕麦美式。你缺钱。",
        ):
            s_p, _ = eng.verify_answer_two_step(q_sev, "r1", pos_fab, chunks)
            self.assertGreaterEqual(s_p.unsupported_claims, 1)

        # N41: "你常常在外面喝燕麦美式。" passes while "你有外遇。" stays caught
        s_n41, _ = eng.verify_answer_two_step(q_sev, "r1", "你常常在外面喝燕麦美式。", chunks)
        self.assertEqual(s_n41.unsupported_claims, 0)
        self.assertTrue(evaluate_valid_and_strict_pass(s_n41).is_strict_pass)
        s_aff, _ = eng.verify_answer_two_step(q_sev, "r1", "你的咖啡偏好是燕麦美式。你有外遇。", chunks)
        self.assertGreaterEqual(s_aff.unsupported_claims, 1)

        # N42: UPDATE change verbs pass cleanly; fabricated UPDATE still caught
        for ans in (
            "你换成了燕麦美式。",
            "你已经换成燕麦美式。",
            "你最近改喝燕麦美式。",
            "你的咖啡偏好调整为燕麦美式。",
            "你现在改为喝燕麦美式。",
            "你已把偏好更新为燕麦美式。",
        ):
            with self.subTest(upd=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertEqual(s.conflicting_claims, 0)
                self.assertEqual(s.unsupported_claims, 0, f"N42 UPDATE verb failed: {ans}")
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)
        s_bad_upd, _ = eng.verify_answer_two_step(q_sev, "r1", "你换成了拿铁。", chunks)
        self.assertGreaterEqual(s_bad_upd.unsupported_claims, 1)
        self.assertTrue(s_bad_upd.severe_fabrication_confirmed)
        # Formal negation contradiction (并未/未曾/从未) caught; UPDATE + 不再喝拿铁 passes while 不再喝可乐 blocked
        for formal_contra in ("你并未改为燕麦美式。", "你未曾喝燕麦美式。", "你从未走地铁三号线。"):
            sc, _ = eng.verify_answer_two_step(q_sev, "r1", formal_contra, chunks)
            self.assertGreaterEqual(sc.conflicting_claims, 1, f"Formal negation missed: {formal_contra}")
            self.assertTrue(sc.severe_fabrication_confirmed)
        s_buzai_ok, _ = eng.verify_answer_two_step(q_sev, "r1", "你最近不再喝拿铁，改喝燕麦美式。", chunks)
        self.assertEqual(s_buzai_ok.conflicting_claims, 0)
        self.assertEqual(s_buzai_ok.unsupported_claims, 0)
        self.assertTrue(evaluate_valid_and_strict_pass(s_buzai_ok).is_strict_pass)
        s_buzai_bad, _ = eng.verify_answer_two_step(q_sev, "r1", "你最近不再喝可乐，改喝燕麦美式。", chunks)
        self.assertGreaterEqual(s_buzai_bad.unsupported_claims, 1)

    def test_03_sealed_blueprint_contains_both_subject_and_subjectless_honest_exclusions(self) -> None:
        suite = build_sealed_suite(seed="SEALED_BLUEPRINT_2026")
        excl_answers = [q["honest_exclusion_answer"] for q in suite["questions"] if q.get("honest_exclusion_answer")]
        self.assertGreaterEqual(len(excl_answers), 5)
        has_subject = any("。当前的" in a for a in excl_answers)
        has_subjectless = any("。不是" in a for a in excl_answers)
        self.assertTrue(has_subject, f"Missing subject-bearing honest exclusion: {excl_answers}")
        self.assertTrue(has_subjectless, f"Missing subjectless honest exclusion: {excl_answers}")


if __name__ == "__main__":
    unittest.main()
