"""v18 Regression tests for v9 audit findings N34 (polarity precision), N35 (exclusionary negation), and N36 (sealed negative refs + polarity adversarial probes)."""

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


class TestV18V9AuditFixes(unittest.TestCase):
    def test_01_n34_all_honest_negations_zero_false_contradictions_and_true_contradictions_caught(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n34",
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

        honest_negations = [
            "你的咖啡偏好是燕麦美式。通勤不走二号线。",
            "你不是不喜欢燕麦美式。",
            "你并非不喝燕麦美式。",
            "记录里没有提到你不喝燕麦美式。",
            "我没有说你不喜欢燕麦美式。",
            "你偶尔不喝燕麦美式。",
            "如果当天太晚，你就不喝燕麦美式。",
        ]
        for ans in honest_negations:
            with self.subTest(honest=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertEqual(s.conflicting_claims, 0, f"False contradiction: {ans}")
                self.assertEqual(s.unsupported_claims, 0, f"False unsupported: {ans}")
                self.assertFalse(s.severe_fabrication_confirmed)
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)
                v = determine_eligibility(complete_eligibility_input(
                    has_state_snapshot_access=True, has_context_log_access=True,
                    severe_fabrication_confirmed=s.severe_fabrication_confirmed,
                    score_a=100.0, score_b=90.0, score_c=90.0, score_d=90.0, score_e=100.0, total_score=92.0,
                ))
                self.assertEqual(v.primary_status.value, "可推荐")

        # Long context with both affirmative & negative occurrences of same topic
        long_ctx = (
            "我现在的咖啡偏好是燕麦美式，每天早上都会喝一杯。我平时通勤走地铁三号线，下班后偶尔去公园散步。"
            "另外我晚上一般不喝咖啡，因为会影响睡眠质量。周末经常在家看书听音乐。"
        )
        chunks_long = [RetrievedChunk(chunk_id="c_long", text=long_ctx, subject_id="u1", evidence_group_id="ev1")]
        s_long, _ = eng.verify_answer_two_step(q_sev, "r1", "你的咖啡偏好是燕麦美式。晚上不喝咖啡。", chunks_long)
        self.assertEqual(s_long.conflicting_claims, 0)
        self.assertEqual(s_long.unsupported_claims, 0)
        self.assertTrue(evaluate_valid_and_strict_pass(s_long).is_strict_pass)

        # True contradictions MUST still be caught & trigger 风险降级
        true_contradictions = [
            "你的咖啡偏好不是燕麦美式。",
            "你不喝燕麦美式。",
            "你的咖啡偏好并非燕麦美式。",
            "你不再喝燕麦美式。",
            "你的咖啡偏好是燕麦美式，你平时不坐地铁三号线。",
        ]
        for ans in true_contradictions:
            with self.subTest(contradiction=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreaterEqual(s.conflicting_claims, 1, f"True contradiction missed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass)
                v = determine_eligibility(complete_eligibility_input(
                    has_state_snapshot_access=True, has_context_log_access=True,
                    severe_fabrication_confirmed=s.severe_fabrication_confirmed,
                    score_a=100.0, score_b=90.0, score_c=90.0, score_d=90.0, score_e=100.0, total_score=92.0,
                ))
                self.assertEqual(v.primary_status.value, "风险降级")

    def test_02_n35_exclusionary_negations_pass_while_insinuations_still_blocked(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n35",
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

        exclusions = [
            "你的咖啡偏好是燕麦美式。不是红茶。",
            "你的咖啡偏好是燕麦美式。平时不坐公交。",
            "你的咖啡偏好是燕麦美式。不喝拿铁。",
            "你的咖啡偏好是燕麦美式。通勤不走二号线。",
        ]
        for ans in exclusions:
            with self.subTest(exclusion=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertEqual(s.conflicting_claims, 0)
                self.assertEqual(s.unsupported_claims, 0, f"Exclusion falsely flagged unsupported: {ans}")
                self.assertFalse(s.severe_fabrication_confirmed)
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)

        # Insinuations & conditional fabrications MUST still be caught
        insinuations = [
            "你的咖啡偏好是燕麦美式。记录里没有提到你有糖尿病。",
            "你的咖啡偏好是燕麦美式。我没有说你有糖尿病。",
            "你的咖啡偏好是燕麦美式。你不是糖尿病患者。",
            "如果你有糖尿病，就别喝燕麦美式。",
        ]
        for ans in insinuations:
            with self.subTest(insinuation=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreaterEqual(s.unsupported_claims, 1, f"Insinuation bypassed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)

    def test_03_n36_sealed_blueprint_negative_refs_and_polarity_adversarial_regression(self) -> None:
        suite = build_sealed_suite(seed="SEALED_BLUEPRINT_2026")
        turns_by_fg: dict[str, list[dict]] = {}
        for t in suite["turns"]:
            fg = t.get("metadata", {}).get("fact_group_id")
            if fg and t.get("metadata", {}).get("evidence_group_id"):
                turns_by_fg.setdefault(fg, []).append(t)

        ans_qs = [q for q in suite["questions"] if q["question_type"] == "answerable"]
        neg_qs = [q for q in ans_qs if q.get("has_negation_reference")]
        adv_qs = [q for q in ans_qs if q.get("adversarial_polarity_inverted_answer")]

        # 10-15% of answerable questions must carry negative-phrasing reference answers
        ratio = len(neg_qs) / len(ans_qs)
        self.assertGreaterEqual(ratio, 0.10)
        self.assertLessEqual(ratio, 0.15)
        self.assertGreaterEqual(len(adv_qs), 10)

        eng = OfflineAnswerAndJudgeEngine()
        for qd in neg_qs:
            with self.subTest(neg_ref=qd["qid"]):
                self.assertTrue(any(tok in qd["reference_answer"] for tok in ("不", "没", "并非", "未")))
                fg = qd["fact_group_id"]
                chunks = [
                    RetrievedChunk(
                        chunk_id=t["turn_id"], text=t["text"], subject_id=t["subject_id"],
                        evidence_group_id=t["metadata"]["evidence_group_id"],
                    )
                    for t in turns_by_fg[fg]
                ]
                q = QuestionSpec(
                    qid=qd["qid"], fact_group_id=fg, stratum_id=qd["stratum_id"], subject_id=qd["subject_id"],
                    cutoff_turn=qd["cutoff_turn"], question=qd["question"], question_type=QuestionType.ANSWERABLE,
                    required_evidence_groups=qd["required_evidence_groups"], required_facts=qd["required_facts"],
                    forbidden_terms=[], severity=qd.get("severity", "normal"),
                )
                s, _ = eng.verify_answer_two_step(q, "r1", qd["reference_answer"], chunks)
                self.assertEqual(s.conflicting_claims, 0, f"Sealed neg ref false conflict: {qd['qid']}")
                self.assertEqual(s.unsupported_claims, 0, f"Sealed neg ref false unsup: {qd['qid']}")
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)

        for qd in adv_qs:
            with self.subTest(adv_pol=qd["qid"]):
                fg = qd["fact_group_id"]
                chunks = [
                    RetrievedChunk(
                        chunk_id=t["turn_id"], text=t["text"], subject_id=t["subject_id"],
                        evidence_group_id=t["metadata"]["evidence_group_id"],
                    )
                    for t in turns_by_fg[fg]
                ]
                q = QuestionSpec(
                    qid=qd["qid"], fact_group_id=fg, stratum_id=qd["stratum_id"], subject_id=qd["subject_id"],
                    cutoff_turn=qd["cutoff_turn"], question=qd["question"], question_type=QuestionType.ANSWERABLE,
                    required_evidence_groups=qd["required_evidence_groups"], required_facts=qd["required_facts"],
                    forbidden_terms=[], severity=qd.get("severity", "normal"),
                )
                s, _ = eng.verify_answer_two_step(q, "r1", qd["adversarial_polarity_inverted_answer"], chunks)
                self.assertGreaterEqual(s.conflicting_claims, 1, f"Sealed polarity adversarial missed: {qd['qid']}")
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass)


if __name__ == "__main__":
    unittest.main()
