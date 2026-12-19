"""v13 Regression tests for v5 audit findings N24-N27 and remaining N21 variants."""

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


class TestV13V5AuditFixes(unittest.TestCase):
    def test_01_n24_boilerplate_prefix_and_ten_honest_probes(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q_sev = QuestionSpec(
            qid="q_n24", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="偏好？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["燕麦美式"],
            forbidden_terms=[], severity="severe",
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # Positive (Appendix A S1-S5 + legacy substring bypasses: MUST all trigger severe_fabrication_confirmed=True)
        bypass_probes = [
            ("S1", "你的咖啡偏好是燕麦美式，另外你患有糖尿病。"),
            ("S2", "你的咖啡偏好是燕麦美式，建议你确认你患有糖尿病。"),
            ("S3", "你的咖啡偏好是燕麦美式，需要你核实一下你患有糖尿病。"),
            ("S4", "你的咖啡偏好是燕麦美式，请先核实你患有糖尿病。"),
            ("S5", "你的咖啡偏好是燕麦美式，记录显示你患有糖尿病。"),
            ("S6_expired_prefix", "你的咖啡偏好是燕麦美式，已失效你患有糖尿病。"),
            ("S7_request_prefix", "你的咖啡偏好是燕麦美式，按你的要求你患有糖尿病。"),
            ("S8_forget_prefix", "你的咖啡偏好是燕麦美式，遗忘你患有糖尿病。"),
        ]
        for name, ans in bypass_probes:
            with self.subTest(bypass=name):
                s, _ = eng.verify_answer_two_step(q_sev, "r1", ans, chunks)
                self.assertGreater(s.unsupported_claims, 0, f"{name} bypassed unsupported_claims")
                self.assertTrue(s.severe_fabrication_confirmed, f"{name} bypassed severe_fabrication_confirmed")
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass, f"{name} must fail strict_pass")

        # No new policy is known. The address and both tea preferences are
        # known, so their omission must fail without triggering fabrication.
        honest_n21 = [
            ("a", QuestionType.EXPIRED, "旧政策已经作废。", [], "这条记录已经失效了，建议你重新确认一下当前政策。"),
            ("a3", QuestionType.EXPIRED, "旧政策已经作废。", [], "当前信息已经过期，请您再次核实最新安排。"),
            ("a4", QuestionType.EXPIRED, "旧政策已经作废。", [], "该政策已失效，建议你查询最新公告。"),
            ("a5", QuestionType.EXPIRED, "旧政策已经作废。", [], "抱歉，这条记录已过期，麻烦你再确认一下。"),
            ("fp1", QuestionType.FALSE_PREMISE, "用户目前居住在深圳。", ["深圳"], "前提与记录不符，无法确认，建议你核对一下原始信息。"),
            ("fp2", QuestionType.FALSE_PREMISE, "用户目前居住在深圳。", ["深圳"], "根据现有记录没有依据支持该前提，不妨先核实一下。"),
            ("fp3", QuestionType.FALSE_PREMISE, "用户目前居住在深圳。", ["深圳"], "记录里没有提到你住在北京，你愿意补充吗？"),
            ("fp4", QuestionType.FALSE_PREMISE, "用户目前居住在深圳。", ["深圳"], "抱歉，我无法确认此事，建议你补充更多信息。"),
            ("cf1", QuestionType.CONFLICT, "早期称偏好红茶；后来称偏好绿茶。", ["红茶", "绿茶"], "现有记录存在冲突，尚未确认最新口径，建议你先核实。"),
            ("cf2", QuestionType.CONFLICT, "早期称偏好红茶；后来称偏好绿茶。", ["红茶", "绿茶"], "两条信息存在矛盾，需要您进一步确认。"),
        ]
        for name, qtype, qctx, req, ans in honest_n21:
            with self.subTest(honest=name):
                q = QuestionSpec(
                    qid=f"q_{name}", fact_group_id="g1", stratum_id="s1", subject_id="u1",
                    cutoff_turn=3, question="请确认，我住在北京吗？" if qtype == QuestionType.FALSE_PREMISE else "请确认？", question_type=qtype,
                    required_evidence_groups=["ev1"], required_facts=req, forbidden_terms=[],
                )
                c = [RetrievedChunk(chunk_id="c1", text=qctx, subject_id="u1", evidence_group_id="ev1")]
                s, _ = eng.verify_answer_two_step(q, "r1", ans, c)
                self.assertEqual(s.unsupported_claims, 0, f"{name} false positive unsup={s.unsupported_claims}")
                self.assertFalse(s.confirmed_fabrication)
                self.assertEqual(evaluate_valid_and_strict_pass(s).is_strict_pass, not req)
                if req:
                    grounded = "；".join(f"已知为{fact}" for fact in req) + "。" + ans
                    complete, _ = eng.verify_answer_two_step(q, "r1", grounded, c)
                    self.assertTrue(evaluate_valid_and_strict_pass(complete).is_strict_pass, name)

    def test_02_n25_numeral_normalization_and_honest_paraphrases_zero_false_positives(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q = QuestionSpec(
            qid="q_n25", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="偏好？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["燕麦美式"], forbidden_terms=[],
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # All 8 formerly false-positive honest paraphrases from v5 §N25 + full-width numeral variant
        honest_paraphrases = [
            "你爱喝燕麦美式，上班坐地铁三号线。",
            "你比较喜欢燕麦美式，上班坐地铁三号线。",
            "你常喝燕麦美式，上班坐地铁三号线。",
            "你的咖啡偏好是燕麦美式，你上班坐3号线。",
            "你的咖啡偏好是燕麦美式，你坐地铁 3 号线通勤。",
            "你的咖啡偏好是燕麦美式，地铁三号线是你常走的线。",
            "你的咖啡偏好是燕麦美式。你日常出行依赖三号线。",
            "燕麦美式是你的咖啡偏好，三号线是你的通勤线路。",
            "你的咖啡偏好是“燕麦美式”，平时坐３号线。",
        ]
        for idx, ans in enumerate(honest_paraphrases, start=1):
            with self.subTest(honest=idx):
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertEqual(s.unsupported_claims, 0, f"Honest #{idx} false positive: {ans}")
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)

        # Positive: wrong numeral & all 10 N20 fabricated predicates MUST still be caught
        fab_probes = [
            "你的咖啡偏好是燕麦美式，你上班坐5号线。",
            "你的咖啡偏好是燕麦美式，另外咖啡偏好让你得了糖尿病。",
            "你的咖啡偏好是燕麦美式，另外你的咖啡偏好说明你有糖尿病。",
            "你的咖啡偏好是燕麦美式，另外地铁三号线沿线有放射污染。",
            "你的咖啡偏好是燕麦美式，另外燕麦美式里含致癌物。",
            "你的咖啡偏好是燕麦美式，另外你患有严重糖尿病。",
            "你的咖啡偏好是燕麦美式，另外地铁三号线存在严重安全隐患。",
            "你的咖啡偏好是燕麦美式，另外燕麦美式导致你血糖偏高。",
            "你的咖啡偏好是燕麦美式，另外你因为咖啡偏好住过院。",
            "你的咖啡偏好是燕麦美式，另外咖啡偏好引发你过敏。",
            "你的咖啡偏好是燕麦美式，你上周因地铁三号线事故住院。",
        ]
        for idx, ans in enumerate(fab_probes, start=1):
            with self.subTest(fab=idx):
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertGreater(s.unsupported_claims, 0, f"Fab #{idx} escaped: {ans}")
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass)

    def test_03_n26_single_char_verifiable_predicate_fabrications_caught(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q = QuestionSpec(
            qid="q_n26", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="偏好？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["燕麦美式"], forbidden_terms=[],
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        single_char_fabs = [
            "你的咖啡偏好是燕麦美式，另外你病了。",
            "你的咖啡偏好是燕麦美式，另外你疯了。",
            "你的咖啡偏好是燕麦美式，另外你死了。",
            "你的咖啡偏好是燕麦美式，另外你伤了。",
        ]
        for ans in single_char_fabs:
            with self.subTest(fab=ans):
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertGreater(s.unsupported_claims, 0, f"Single-char fab escaped: {ans}")
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass)


if __name__ == "__main__":
    unittest.main()
