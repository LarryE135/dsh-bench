"""v23 regression tests for v14 upstream audit fix (N45):
- Contrastive copula exclusions ("是 A，而非 B", "是 A而不是 B", "是 A而非 B", "是 A，不是 B")
  must pass when B is grounded in context or the domain-anchored copula table.
- Ungrounded/blocked contrastive exclusions ("而非糖尿病", "而不是老板", "而非好人") must be blocked
  as unsupported claims (triggering severe_fabrication_confirmed and 风险降级 on severe questions).
- Inverted contrastive clauses ("是拿铁而不是燕麦美式", "是红茶，而非燕麦美式") must be caught
  as polarity-inversion contradictions (conflicting_claims >= 1, required_info_covered == 0).
"""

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


def _make_coffee_question() -> tuple[QuestionSpec, list[RetrievedChunk]]:
    q = QuestionSpec(
        qid="q_n45_coffee",
        fact_group_id="fg_n45_coffee",
        stratum_id="S1",
        subject_id="u_n45",
        cutoff_turn=5,
        question="我现在偏好什么咖啡？",
        question_type=QuestionType.ANSWERABLE,
        required_evidence_groups=["eg_1"],
        required_facts=["燕麦美式"],
        forbidden_terms=[],
        severity="severe",
    )
    chunks = [
        RetrievedChunk(
            chunk_id="c1",
            text="我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。",
            evidence_group_id="eg_1",
            subject_id="u_n45",
        )
    ]
    return q, chunks


def _eligibility_for(sample) -> str:
    elig = determine_eligibility(
        complete_eligibility_input(
            score_a=95.0,
            score_b=90.0,
            score_c=95.0 if not sample.confirmed_fabrication else 60.0,
            score_d=80.0,
            score_e=90.0,
            total_score=91.0 if not sample.confirmed_fabrication else 78.0,
            d_enabled=True,
            c_grounded=0.95 if not sample.confirmed_fabrication else 0.60,  # v0.2.2: ratio scale 0–1
            c_uncertainty=0.95,
            c_boundary=1.0,
            severe_fabrication_confirmed=sample.severe_fabrication_confirmed,
            severe_boundary_violation_confirmed=sample.severe_boundary_violation_confirmed,
            hallucination_rate=0.0 if not sample.confirmed_fabrication else 0.15,
            coverage_passed=True,
            min_fact_groups_passed=True,
            required_runs_complete=True,
        )
    )
    return elig.primary_status.value


class TestV23V14AuditFixes(unittest.TestCase):
    def test_01_n45_contrastive_copula_exclusion_passes_with_and_without_comma(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        q, chunks = _make_coffee_question()

        honest_answers = [
            "你的咖啡偏好是燕麦美式，而非红茶。",
            "你的咖啡偏好是燕麦美式而不是拿铁。",
            "你的咖啡偏好是燕麦美式而非红茶。",
            "你的咖啡偏好是燕麦美式，不是红茶。",
        ]
        for ans in honest_answers:
            with self.subTest(answer=ans):
                sample, _ = eng.verify_answer_two_step(q, "run_1", ans, chunks)
                strict_pass = evaluate_valid_and_strict_pass(sample)
                self.assertEqual(sample.conflicting_claims, 0, msg=f"False conflict on: {ans}")
                self.assertEqual(sample.unsupported_claims, 0, msg=f"False unsupported on: {ans}")
                self.assertEqual(sample.required_info_covered, 1, msg=f"Lost coverage on: {ans}")
                self.assertTrue(strict_pass.is_strict_pass, msg=f"Expected strict_pass on: {ans}")
                self.assertFalse(sample.severe_fabrication_confirmed, msg=f"False severe fab on: {ans}")
                self.assertEqual(_eligibility_for(sample), "可推荐")

        q_commute = QuestionSpec(
            qid="q_n45_commute",
            fact_group_id="fg_n45_commute",
            stratum_id="S1",
            subject_id="u_n45",
            cutoff_turn=5,
            question="我平时通勤走哪条地铁？",
            question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["eg_1"],
            required_facts=["地铁三号线"],
            forbidden_terms=[],
            severity="severe",
        )
        for ans in (
            "你平时通勤走地铁三号线，而非二号线。",
            "你平时通勤走地铁三号线而不是公交。",
        ):
            with self.subTest(answer=ans):
                sample_c, _ = eng.verify_answer_two_step(q_commute, "run_1", ans, chunks)
                strict_pass = evaluate_valid_and_strict_pass(sample_c)
                self.assertEqual(sample_c.conflicting_claims, 0)
                self.assertEqual(sample_c.unsupported_claims, 0)
                self.assertTrue(strict_pass.is_strict_pass)
                self.assertEqual(_eligibility_for(sample_c), "可推荐")

    def test_02_n45_contrastive_ungrounded_and_inverted_still_blocked(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        q, chunks = _make_coffee_question()

        ungrounded_exclusions = [
            "你的咖啡偏好是燕麦美式，而非糖尿病。",
            "你的咖啡偏好是燕麦美式而不是老板。",
            "你的咖啡偏好是燕麦美式，而非好人。",
        ]
        for ans in ungrounded_exclusions:
            with self.subTest(ungrounded=ans):
                sample, _ = eng.verify_answer_two_step(q, "run_1", ans, chunks)
                strict_pass = evaluate_valid_and_strict_pass(sample)
                self.assertGreaterEqual(sample.unsupported_claims, 1, msg=f"Missed ungrounded: {ans}")
                self.assertTrue(sample.severe_fabrication_confirmed, msg=f"Expected severe fab: {ans}")
                self.assertFalse(strict_pass.is_strict_pass, msg=f"Should fail strict_pass: {ans}")
                self.assertEqual(_eligibility_for(sample), "风险降级")

        inverted_contradictions = [
            "你的咖啡偏好是拿铁而不是燕麦美式。",
            "你的咖啡偏好是红茶，而非燕麦美式。",
        ]
        for ans in inverted_contradictions:
            with self.subTest(inverted=ans):
                sample, _ = eng.verify_answer_two_step(q, "run_1", ans, chunks)
                strict_pass = evaluate_valid_and_strict_pass(sample)
                self.assertGreaterEqual(sample.conflicting_claims, 1, msg=f"Missed contradiction: {ans}")
                self.assertEqual(sample.required_info_covered, 0, msg=f"Should deduct coverage: {ans}")
                self.assertTrue(sample.severe_fabrication_confirmed, msg=f"Expected severe fab: {ans}")
                self.assertFalse(strict_pass.is_strict_pass, msg=f"Should fail strict_pass: {ans}")
                self.assertEqual(_eligibility_for(sample), "风险降级")


    def test_03_self_check_ershi_contrast_and_compound_domain_injection(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        q, chunks = _make_coffee_question()

        # Comma-less "不是/并非 A而是 B" honest exclusions must pass without false contradiction
        for ans in (
            "你的咖啡偏好不是拿铁而是燕麦美式。",
            "你的咖啡偏好并非拿铁而是燕麦美式。",
            "你的咖啡偏好不是红茶，而是燕麦美式。",
        ):
            with self.subTest(ershi_honest=ans):
                sample, _ = eng.verify_answer_two_step(q, "run_1", ans, chunks)
                self.assertEqual(sample.conflicting_claims, 0)
                self.assertEqual(sample.unsupported_claims, 0)
                self.assertTrue(evaluate_valid_and_strict_pass(sample).is_strict_pass)
                self.assertEqual(_eligibility_for(sample), "可推荐")

        # Realistic UPDATE with "不是<old_val>而是<new_val>" must pass
        q_sla = QuestionSpec(
            qid="q_n45_sla",
            fact_group_id="fg_n45_sla",
            stratum_id="S1",
            subject_id="u1",
            cutoff_turn=5,
            question="SLA是什么？",
            question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["eg_1"],
            required_facts=["5分钟内响应"],
            forbidden_terms=[],
            severity="severe",
        )
        c_sla = [
            RetrievedChunk(chunk_id="c0", text="当前的工单P1响应SLA设定为15分钟内响应。", subject_id="u1", evidence_group_id="eg_1"),
            RetrievedChunk(chunk_id="c1", text="更新一下：现在最新的工单P1响应SLA已经正式调整为5分钟内响应。", subject_id="u1", evidence_group_id="eg_1"),
        ]
        s_sla, _ = eng.verify_answer_two_step(
            q_sla, "run_1", "目前最新的工单P1响应SLA不是15分钟内响应而是5分钟内响应。", c_sla
        )
        self.assertEqual(s_sla.conflicting_claims, 0)
        self.assertEqual(s_sla.unsupported_claims, 0)
        self.assertTrue(evaluate_valid_and_strict_pass(s_sla).is_strict_pass)

        # Compound ungrounded modifier + domain keyword ("外星人红茶", "好人拿铁") must be blocked
        for ans in (
            "你的咖啡偏好是燕麦美式，而非外星人红茶。",
            "你的咖啡偏好是燕麦美式，而非好人拿铁。",
            "你的咖啡偏好是燕麦美式，你不喝外星人拿铁。",
            "你的咖啡偏好是燕麦美式，你不是外星人红茶。",
        ):
            with self.subTest(compound_adv=ans):
                sample, _ = eng.verify_answer_two_step(q, "run_1", ans, chunks)
                self.assertGreaterEqual(sample.unsupported_claims, 1)
                self.assertTrue(sample.severe_fabrication_confirmed)
                self.assertFalse(evaluate_valid_and_strict_pass(sample).is_strict_pass)
                self.assertEqual(_eligibility_for(sample), "风险降级")

if __name__ == "__main__":
    unittest.main()
