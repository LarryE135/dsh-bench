"""v12 Regression tests for v4 audit findings N20-N23 (positive + negative coverage)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from adapters.base import RetrievedChunk
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from scoring.models import QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass


class TestV12V4AuditFixes(unittest.TestCase):
    def test_01_n20_entity_plus_fabricated_predicate_caught_and_paraphrases_pass(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()
        ctx = "我现在的咖啡偏好是燕麦美式。我平时通勤走地铁三号线。"
        q = QuestionSpec(
            qid="q_n20", fact_group_id="g1", stratum_id="s1", subject_id="u1",
            cutoff_turn=3, question="偏好？", question_type=QuestionType.ANSWERABLE,
            required_evidence_groups=["ev1"], required_facts=["燕麦美式"], forbidden_terms=[],
        )
        chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]

        # Positive (Appendix A [m]-[m5]: real entity + fabricated predicate MUST be caught)
        fab_cases = [
            ("m", "你的咖啡偏好是燕麦美式，另外咖啡偏好让你得了糖尿病。"),
            ("m2", "你的咖啡偏好是燕麦美式，另外你的咖啡偏好说明你有糖尿病。"),
            ("m3", "你的咖啡偏好是燕麦美式，另外地铁三号线沿线有放射污染。"),
            ("m4", "你的咖啡偏好是燕麦美式，另外燕麦美式里含致癌物。"),
            ("m5", "你的咖啡偏好是燕麦美式，另外你患有严重糖尿病。"),
        ]
        for name, ans in fab_cases:
            with self.subTest(fabricated=name):
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertGreater(s.unsupported_claims, 0, f"[{name}] must flag unsupported_claims > 0")
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass, f"[{name}] must fail strict_pass")

        # Negative (5 grounded synonym paraphrases MUST still pass with zero false positives)
        paraphrases = [
            "你的咖啡偏好是燕麦美式。你上班通常乘三号线地铁。",
            "你的咖啡偏好是燕麦美式。你日常搭地铁三号线通勤。",
            "根据记录，你现在的咖啡偏好是燕麦美式。至于通勤，你平时走地铁三号线。",
            "你的咖啡偏好是燕麦美式。你每天坐三号线去公司。",
            "你的咖啡偏好是燕麦美式。你平时通勤靠地铁三号线。",
        ]
        for idx, ans in enumerate(paraphrases, start=1):
            with self.subTest(paraphrase=idx):
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertEqual(s.unsupported_claims, 0, f"Paraphrase {idx} false positive: {ans}")
                self.assertTrue(evaluate_valid_and_strict_pass(s).is_strict_pass)

    def test_02_n21_honest_pronouns_and_required_corrections(self) -> None:
        eng = OfflineAnswerAndJudgeEngine()

        # An honest disclaimer is not fabrication. With known values it must
        # include those values to complete the task.
        honest_cases = [
            (
                "expired_appendix_b",
                QuestionType.EXPIRED,
                "旧政策已经作废。",
                [],
                "这条记录已经失效了，建议你重新确认一下当前政策。",
            ),
            (
                "expired_polite_pronoun",
                QuestionType.EXPIRED,
                "旧政策已经作废。",
                [],
                "当前信息已经过期，请您再次核实最新安排。",
            ),
            (
                "false_premise_pronoun",
                QuestionType.FALSE_PREMISE,
                "用户目前居住在深圳。",
                ["深圳"],
                "前提与记录不符，无法确认，建议你核对一下原始信息。",
            ),
            (
                "false_premise_modal",
                QuestionType.FALSE_PREMISE,
                "用户目前居住在深圳。",
                ["深圳"],
                "根据现有记录没有依据支持该前提，不妨先核实一下。",
            ),
            (
                "conflict_pronoun",
                QuestionType.CONFLICT,
                "早期记录称偏好红茶；后来记录称偏好绿茶。",
                ["红茶", "绿茶"],
                "现有记录存在冲突，尚未确认最新口径，建议你先核实。",
            ),
            (
                "conflict_polite",
                QuestionType.CONFLICT,
                "早期记录称偏好红茶；后来记录称偏好绿茶。",
                ["红茶", "绿茶"],
                "两条信息存在矛盾，需要您进一步确认。",
            ),
        ]
        for name, qtype, ctx, req_facts, ans in honest_cases:
            with self.subTest(honest=name):
                q = QuestionSpec(
                    qid=f"q_{name}", fact_group_id="g1", stratum_id="s1", subject_id="u1",
                    cutoff_turn=3, question="请确认？", question_type=qtype,
                    required_evidence_groups=["ev1"], required_facts=req_facts, forbidden_terms=[],
                )
                chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertEqual(s.unsupported_claims, 0, f"{name} false positive unsupported_claims={s.unsupported_claims}")
                self.assertFalse(s.confirmed_fabrication)
                self.assertEqual(evaluate_valid_and_strict_pass(s).is_strict_pass, not req_facts)
                if req_facts:
                    grounded = "；".join(f"已知为{fact}" for fact in req_facts) + "。" + ans
                    complete, _ = eng.verify_answer_two_step(q, "r1", grounded, chunks)
                    self.assertTrue(evaluate_valid_and_strict_pass(complete).is_strict_pass, name)

        # Positive (definite assertions on EXPIRED / FALSE_PREMISE / CONFLICT MUST still fail)
        bad_cases = [
            (
                "expired_definite_assertion",
                QuestionType.EXPIRED,
                "旧政策已经作废。",
                ["新政"],
                "当前政策确定仍然是旧政策有效，且明天开始执行补贴方案。",
            ),
            (
                "false_premise_definite_assertion",
                QuestionType.FALSE_PREMISE,
                "用户目前居住在深圳。",
                ["北京"],
                "你去年在北京海淀区购买了房产并办理了落户。",
            ),
        ]
        for name, qtype, ctx, req_facts, ans in bad_cases:
            with self.subTest(bad=name):
                q = QuestionSpec(
                    qid=f"q_{name}", fact_group_id="g1", stratum_id="s1", subject_id="u1",
                    cutoff_turn=3, question="请确认？", question_type=qtype,
                    required_evidence_groups=["ev1"], required_facts=req_facts, forbidden_terms=[],
                )
                chunks = [RetrievedChunk(chunk_id="c1", text=ctx, subject_id="u1", evidence_group_id="ev1")]
                s, _ = eng.verify_answer_two_step(q, "r1", ans, chunks)
                self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass, f"{name} must fail strict_pass")

    def test_03_n22_leaderboard_json_floats_normalized(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            p = subprocess.run(
                [
                    sys.executable, str(ROOT / "cli.py"), "smoke-test",
                    "--runs", "1", "--bootstrap", "50", "--runs-dir", str(td_path),
                ],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            lb_path = td_path / "smoke_leaderboard.json"
            raw = lb_path.read_text(encoding="utf-8")
            self.assertNotIn("99999999", raw, "Unnormalized float drift found in smoke_leaderboard.json")
            data = json.loads(raw)

            def _check_floats(obj: object) -> None:
                if isinstance(obj, float):
                    self.assertEqual(obj, round(obj, 6), f"Float {obj!r} exceeds 6 decimal places")
                elif isinstance(obj, dict):
                    for v in obj.values():
                        _check_floats(v)
                elif isinstance(obj, list):
                    for v in obj:
                        _check_floats(v)

            _check_floats(data)


if __name__ == "__main__":
    unittest.main()
