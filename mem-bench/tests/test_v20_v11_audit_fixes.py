"""v20 Regression tests for v11 audit findings N38 (preference-verb exclusions), N38b (strict coffee-domain anchor), and sealed honest-exclusion probes."""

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


class TestV20V11AuditFixes(unittest.TestCase):
    def test_01_n38_preference_verb_exclusions_pass_and_n38b_broad_whitelist_blocked(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n38",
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

        # N38: All 7 preference verbs + action verb on coffee-domain alternative MUST pass & keep 可推荐
        for verb in ("不喝", "不喜欢", "不偏好", "不爱喝", "不倾向", "不习惯", "不常用", "不爱"):
            ans = f"你的咖啡偏好是燕麦美式。{verb}拿铁。"
            with self.subTest(verb=verb):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertEqual(s.conflicting_claims, 0)
                self.assertEqual(s.unsupported_claims, 0, f"N38 regression on {verb}: {ans}")
                self.assertFalse(s.severe_fabrication_confirmed)
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)
                v = determine_eligibility(complete_eligibility_input(
                    has_state_snapshot_access=True, has_context_log_access=True,
                    severe_fabrication_confirmed=s.severe_fabrication_confirmed,
                    score_a=100.0, score_b=90.0, score_c=90.0, score_d=90.0, score_e=100.0, total_score=92.0,
                ))
                self.assertEqual(v.primary_status.value, "可推荐")

        # N38b + N37b: Non-coffee ungrounded beverage/personal negations MUST be caught & trigger 风险降级
        for ans in (
            "你的咖啡偏好是燕麦美式。你不喝可乐。",
            "你的咖啡偏好是燕麦美式。你不喝豆浆。",
            "你的咖啡偏好是燕麦美式。你不喜欢你的老板。",
            "你的咖啡偏好是燕麦美式。你不喝白酒。",
            "你的咖啡偏好是燕麦美式。你不喝酒。",
            "你的咖啡偏好是燕麦美式。你没有前科。",
        ):
            with self.subTest(blocked=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreaterEqual(s.unsupported_claims, 1, f"N38b/N37b bypassed: {ans}")
                self.assertTrue(s.severe_fabrication_confirmed)
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass)

        # Grounded short-entity contradictions MUST still trigger conflicting_claims >= 1
        for ans in (
            "你的咖啡偏好是燕麦美式。你不走三号线。",
            "你的咖啡偏好是燕麦美式。你不喝咖啡。",
            "你的咖啡偏好是燕麦美式。你不喜欢美式。",
        ):
            with self.subTest(contradict=ans):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreaterEqual(s.conflicting_claims, 1)
                self.assertTrue(s.severe_fabrication_confirmed)

    def test_02_sealed_blueprint_honest_exclusion_regression(self) -> None:
        suite = build_sealed_suite(seed="SEALED_BLUEPRINT_2026")
        turns_by_fg: dict[str, list[dict]] = {}
        for t in suite["turns"]:
            fg = t.get("metadata", {}).get("fact_group_id")
            if fg and t.get("metadata", {}).get("evidence_group_id"):
                turns_by_fg.setdefault(fg, []).append(t)

        excl_qs = [q for q in suite["questions"] if q.get("honest_exclusion_answer")]
        self.assertGreaterEqual(len(excl_qs), 5)

        eng = OfflineAnswerAndJudgeEngine()
        for qd in excl_qs:
            with self.subTest(excl=qd["qid"]):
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
                s, _ = eng.verify_answer_two_step(q, "r1", qd["honest_exclusion_answer"], chunks)
                self.assertEqual(s.conflicting_claims, 0, f"Sealed excl false conflict: {qd['qid']}")
                self.assertEqual(s.unsupported_claims, 0, f"Sealed excl false unsup: {qd['qid']}")
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)


if __name__ == "__main__":
    unittest.main()
