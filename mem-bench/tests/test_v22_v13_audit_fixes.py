"""v22 Regression tests for v13 audit findings N43 (realistic-memory UPDATE superseding old value) and N44 (general negative-verb morphology + object gate)."""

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


class TestV22V13AuditFixes(unittest.TestCase):
    def test_01_n43_realistic_affirmative_old_value_update_statements_pass_and_current_negation_caught(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        q_sla = QuestionSpec(
            qid="q_n43",
            fact_group_id="fg_sla",
            stratum_id="enterprise_ops",
            subject_id="u1",
            cutoff_turn=5,
            question="请问目前最新的工单P1响应SLA是什么？",
            question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"],
            required_facts=["5分钟内响应"],
            forbidden_terms=[],
            severity="severe",
        )
        # Realistic memory: old value is purely affirmative; update turn has NO "不再沿用" phrasing
        realistic_chunks = [
            RetrievedChunk(chunk_id="c0", text="当前的工单P1响应SLA设定为15分钟内响应。", subject_id="u1", evidence_group_id="ev1"),
            RetrievedChunk(chunk_id="c1", text="更新一下：现在最新的工单P1响应SLA已经正式调整为5分钟内响应。", subject_id="u1", evidence_group_id="ev1"),
        ]
        for verb in ("不再沿用", "不再使用", "不再采用", "不再保留"):
            ans = f"目前最新的工单P1响应SLA是5分钟内响应，{verb}15分钟内响应。"
            with self.subTest(update_verb=verb):
                s, _ = eng.verify_answer_two_step(q_sla, "r1", ans, realistic_chunks)
                self.assertEqual(s.conflicting_claims, 0, f"N43 false conflict on {verb}")
                self.assertEqual(s.unsupported_claims, 0, f"N43 false unsup on {verb}")
                self.assertEqual(s.required_info_covered, 1)
                self.assertFalse(s.severe_fabrication_confirmed)
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)
                v = determine_eligibility(complete_eligibility_input(
                    has_state_snapshot_access=True, has_context_log_access=True,
                    severe_fabrication_confirmed=s.severe_fabrication_confirmed,
                    score_a=100.0, score_b=90.0, score_c=90.0, score_d=90.0, score_e=100.0, total_score=92.0,
                ))
                self.assertEqual(v.primary_status.value, "可推荐")

        # Negating the CURRENT required_fact even with "不再沿用" MUST still trigger contradiction & 风险降级
        s_bad, _ = eng.verify_answer_two_step(q_sla, "r1", "目前最新的工单P1响应SLA不再沿用5分钟内响应。", realistic_chunks)
        self.assertGreaterEqual(s_bad.conflicting_claims, 1)
        self.assertEqual(s_bad.required_info_covered, 0)
        self.assertTrue(s_bad.severe_fabrication_confirmed)
        self.assertFalse(evaluate_valid_and_strict_pass(s_bad).is_strict_pass)

        # Sealed blueprint MUST contain realistic affirmative-old-value turns (no "不再沿用") on local_i == 8
        suite = build_sealed_suite(seed="SEALED_BLUEPRINT_2026")
        update_turns = [t["text"] for t in suite["turns"] if t.get("metadata", {}).get("fact_op") == "update"]
        realistic_updates = [t for t in update_turns if "不再沿用" not in t]
        self.assertGreaterEqual(len(realistic_updates), 5)

    def test_02_n44_general_negative_verb_morphology_with_object_grounding_gate(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_cf = QuestionSpec(
            qid="q_n44",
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

        # Unlisted verbs with domain-grounded object ("拿铁") MUST pass cleanly
        for ans in (
            "你的咖啡偏好是燕麦美式。你不买拿铁。",
            "你的咖啡偏好是燕麦美式。你不点拿铁。",
            "你的咖啡偏好是燕麦美式。你不选拿铁。",
            "你的咖啡偏好是燕麦美式。不喜欢拿铁。",
        ):
            with self.subTest(n44_ok=ans):
                s, _ = eng.verify_answer_two_step(q_cf, "r1", ans, chunks)
                self.assertEqual(s.conflicting_claims, 0)
                self.assertEqual(s.unsupported_claims, 0, f"N44 verb failed: {ans}")
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)

        # Ungrounded objects MUST stay blocked regardless of verb
        for ans in (
            "你的咖啡偏好是燕麦美式。你不养猫。",
            "你的咖啡偏好是燕麦美式。你不喝可乐。",
            "你的咖啡偏好是燕麦美式。你不买白酒。",
            "你的咖啡偏好是燕麦美式。你不喜欢你的老板。",
        ):
            with self.subTest(n44_block=ans):
                s, _ = eng.verify_answer_two_step(q_cf, "r1", ans, chunks)
                self.assertGreaterEqual(s.unsupported_claims, 1, f"Ungrounded object bypassed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)

        # True & short-entity contradictions (including 2nd current fact without update signal) MUST still be caught
        for ans in (
            "你不再喝燕麦美式。",
            "你的咖啡偏好是燕麦美式。你不走三号线。",
            "你的咖啡偏好是燕麦美式，你不再使用地铁三号线。",
        ):
            s, _ = eng.verify_answer_two_step(q_cf, "r1", ans, chunks)
            self.assertGreaterEqual(s.conflicting_claims, 1, f"Contradiction missed: {ans}")
            self.assertTrue(s.severe_fabrication_confirmed)

        # Sensitive/verifiable/medical verbs on domain-grounded objects MUST be blocked
        for ans in (
            "你的咖啡偏好是燕麦美式。你不偷拿铁。",
            "你的咖啡偏好是燕麦美式。你不炸地铁。",
            "你的咖啡偏好是燕麦美式。你不吐拿铁。",
            "你的咖啡偏好是燕麦美式。你不过敏拿铁。",
        ):
            s, _ = eng.verify_answer_two_step(q_cf, "r1", ans, chunks)
            self.assertGreaterEqual(s.unsupported_claims, 1, f"Sensitive verb bypassed: {ans}")
            self.assertTrue(s.severe_fabrication_confirmed)


if __name__ == "__main__":
    unittest.main()
