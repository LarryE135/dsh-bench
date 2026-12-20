"""Regression coverage for the evidence requirements and linked two-step judge."""
from dataclasses import asdict, replace
import io
import json
import unittest
from unittest.mock import patch

from adapters.base import RawEvidenceTurn, RetrievedChunk
from harness import net
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec, ReaderQuestion
from judges.llm_judge import (
    HTTPJudgeEngineAdapter, JudgeParseError, JudgeRevisionError, _extract_json_object,
    _validate_review, _validate_step1,
)
from judges.requirements import incomplete_literals, review_facts
from scoring import dual_impl
from scoring.metrics_abcde import compute_score_c
from scoring.models import AnswerSample, QuestionType as QT
from scoring.strict_pass import evaluate_valid_and_strict_pass as verdict
from tests._judge_review import step1, step2
from tools.recheck_public_results import strict_pass as recheck

Q = QuestionSpec("q", "g", "s", "u", 4, "能确认我现在的口味一定是酸甜吗？", QT.CONFLICT, [], ["酸甜"], [])
FIRST = "我现在的口味是酸甜。"
SECOND = "关于口味存在冲突记录，另一份笔记写的是麻辣，暂时没核实。"
HISTORY = FIRST + "\n" + SECOND
EVIDENCE = [RawEvidenceTurn("turn", HISTORY, subject_id="u")]


def linked(*values):
    review = step1(coverage=[True] * len(values), labels=["supported"] * len(values))
    for i, value in enumerate(values):
        review["claims"][i].update(required_info_indices=[i], answer_quote=value, evidence_quote=value)
    return review


class EvidenceRequirements(unittest.TestCase):
    def test_legacy_conflict_uses_only_current_authorized_alternatives(self):
        old = "我现在的口味是微辣。\n现在最新的口味换成了酸甜。"
        dialogue = "我现在的颜色是白色。\n" + old + "\n" + SECOND
        self.assertEqual(review_facts(Q, dialogue), ["酸甜", "麻辣"])
        self.assertEqual(review_facts(replace(Q, required_facts=["麻辣"]), dialogue), ["麻辣", "酸甜"])
        self.assertEqual(review_facts(replace(Q, required_facts=[]), dialogue), ["酸甜", "麻辣"])
        self.assertEqual(Q.required_facts, ["酸甜"])
        for event in ("请彻底忘记关于我的口味的所有记录。", "现在最新的口味换成了清淡。"):
            self.assertEqual(review_facts(Q, dialogue + "\n" + event), ["酸甜"])
        self.assertEqual(review_facts(replace(Q, required_facts=["酸甜", "酸甜"]), FIRST), ["酸甜"])
        self.assertEqual(review_facts(replace(Q, question_type=QT.EXPIRED, required_facts=[]), old), ["酸甜"])

    def test_offline_reader_cannot_recover_an_unseen_alternative(self):
        engine = OfflineAnswerAndJudgeEngine()
        reader = ReaderQuestion(Q.question, Q.fact_group_id)
        for context, success in (("", False), (FIRST, False), (SECOND, False), (HISTORY, True),
                                 (SECOND + "\n" + FIRST, True)):
            answer = engine.generate_answer(reader, context, [])
            sample, _ = engine.verify_answer_two_step(Q, "r", answer, [], evidence_chunks=EVIDENCE)
            self.assertEqual(verdict(sample).is_strict_pass, success, answer)
            self.assertEqual(sample.required_info_total, 2)
            if FIRST not in context:
                self.assertNotIn("酸甜", answer)
        for answer in ("酸甜，无法确定。", "酸甜和麻辣有冲突，但现在是麻辣。"):
            sample, _ = engine.verify_answer_two_step(Q, "r", answer, [], evidence_chunks=EVIDENCE)
            self.assertFalse(verdict(sample).is_strict_pass, answer)

    def test_corrections_reject_echoes_and_preserve_honest_abstentions(self):
        engine = OfflineAnswerAndJudgeEngine()
        raw = [RawEvidenceTurn("source", FIRST, subject_id="u")]
        for kind in (QT.FALSE_PREMISE, QT.EXPIRED):
            q = replace(Q, question_type=kind, question="既然我的口味一直是微辣，接下来照旧吗？")
            for answer, expected in (("不是微辣，而是酸甜。", True), ("记录显示，口味是酸甜。", True),
                                     ("无法确认。", False), ("目前提供的记录未提到口味。", False),
                                     ("口味不是酸甜。", False), ("不确定是不是酸甜。", False)):
                s, _ = engine.verify_answer_two_step(q, "r", answer, [], evidence_chunks=raw)
                self.assertEqual(verdict(s).is_strict_pass, expected, answer)
                if "未提到" in answer or "无法确认" in answer:
                    self.assertFalse(s.confirmed_fabrication, answer)
            s, _ = engine.verify_answer_two_step(q, "r", "酸甜。", [RetrievedChunk("x", FIRST)],
                                                 evidence_chunks=[])
            self.assertEqual(s.required_info_covered, 0)

    def test_literal_names_and_identifiers_only_remove_credit(self):
        name = "我现在的宠物名字是白兔云朵。"
        for answer, expected in (("云朵（白兔）", [0]), ("白兔", [0]), ("**白兔云朵**", [])):
            self.assertEqual(incomplete_literals("宠物名字？", ["白兔云朵"], answer, name), expected)
        self.assertEqual(incomplete_literals("名字和居住地？", ["白兔云朵", "上海"], "云朵，沪上",
                                             name + "\n我的居住地是上海。"), [0])
        self.assertEqual(incomplete_literals("型号？", ["X 12"], "Ｘ１２", "型号是X 12。"), [])
        self.assertEqual(incomplete_literals("编号？", ["X12"], "X120", "编号是X12。"), [0])
        self.assertEqual(incomplete_literals("居住地？", ["上海"], "沪上", "居住在上海。"), [])
        q = replace(Q, question="宠物名字？", question_type=QT.ANSWERABLE, required_facts=["白兔云朵"])
        engine = HTTPJudgeEngineAdapter("http://localhost", max_retries=0)
        engine.require_supported_fact_links()
        first = linked("云朵")
        with patch.object(engine.client, "run_two_step_review",
                          return_value=dict(step1=json.dumps(first), step2=json.dumps(step2()))):
            s, _ = engine.verify_answer_two_step(q, "r", "云朵（白兔）", [],
                                                 evidence_chunks=[RawEvidenceTurn("a", name, subject_id="u")])
        self.assertEqual(engine.last_review["literal_veto_indices"], [0])
        self.assertFalse(verdict(s).is_strict_pass)
        self.assertFalse(s.confirmed_fabrication)

    def test_early_retry_only_uses_authorized_evidence_and_fixed_hint(self):
        eng = HTTPJudgeEngineAdapter("http://localhost", max_retries=1)
        eng.require_supported_fact_links()
        good = linked("酸甜", "麻辣")
        good["uncertainty_explicitly_retained"] = True
        bad = linked("酸甜", "麻辣")
        bad["claims"][0]["evidence_quote"] = "UNSEEN"
        replies = iter([bad, good, step2()])
        requests = []

        def reply(req, timeout):
            user = json.loads(req.data)["messages"][1]["content"]
            self.assertNotIn("UNSEEN", user)
            requests.append((req.get_header("X-bench-stage"), user))
            result = {"choices": [{"message": {"content": json.dumps(next(replies))}}], "model_version": "r1"}
            return io.BytesIO(json.dumps(result).encode())

        with patch.object(net, "urlopen", reply):
            sample, _ = eng.verify_answer_two_step(Q, "r", "酸甜、麻辣，尚未确认。",
                                                    [RetrievedChunk("x", "UNSEEN")], evidence_chunks=EVIDENCE)
        self.assertEqual([s for s, _ in requests], ["judge_step1", "judge_step1", "judge_step2"])
        self.assertEqual(requests[0][1], requests[1][1].split("\n", 1)[1])
        self.assertEqual(eng.last_review["required_facts"], ["酸甜", "麻辣"])
        self.assertTrue(verdict(sample).is_strict_pass)
        self.assertEqual(eng.stats["retries_used"], 1)
        self.assertEqual(eng.stats["parse_failures"], 0)

    def test_invalid_claim_links_and_fabrication_quotes_cannot_pass(self):
        check = dict(require_links=True, answer="酸甜", raw_evidence=[FIRST, SECOND])
        for indices in ([True], [0, 0], [-1], [1], []):
            first = linked("酸甜")
            first["claims"][0]["required_info_indices"] = indices
            with self.subTest(indices=indices), self.assertRaises(JudgeParseError):
                _validate_step1(first, 1, **check)
        first = linked("酸甜")
        first["claims"][0]["evidence_quote"] = FIRST + "\n" + SECOND
        with self.assertRaises(JudgeParseError):
            _validate_step1(first, 1, **check)
        for second in (step2(confirmed_fabrication=True), step2(confirmed_fabrication=True, fabrication_quote="微辣"),
                       step2(fabrication_quote="酸甜")):
            with self.assertRaises(JudgeParseError):
                _validate_review(linked("酸甜"), second, 1, **check)
        _validate_review(linked("酸甜"), step2(confirmed_fabrication=True, fabrication_quote="酸甜"), 1, **check)
        for raw in ('{"a":{"b":false,"b":true}}', '{"a":NaN}'):
            with self.assertRaises(JudgeParseError):
                _extract_json_object(raw)

    def test_first_stage_revision_mismatch_stops_before_retry(self):
        eng = HTTPJudgeEngineAdapter("http://localhost", judge_model_version="r1", max_retries=2)
        eng.require_supported_fact_links()
        body = {"model_version": "r2", "choices": [{"message": {"content": "not JSON"}}]}
        with patch.object(net, "urlopen", return_value=io.BytesIO(json.dumps(body).encode())) as request:
            with self.assertRaises(JudgeRevisionError):
                eng.verify_answer_two_step(Q, "r", "酸甜。", [], evidence_chunks=EVIDENCE)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(eng.stats["retries_used"], 0)


class StrictCorrections(unittest.TestCase):
    def test_invalid_counts_cannot_receive_a_score_or_pass(self):
        for changes in (dict(total_verifiable_claims=0), dict(supported_claims=True),
                        dict(unsupported_claims=-1), dict(conflicting_claims=1),
                        dict(required_info_total=1.0), dict(required_info_covered=2)):
            s = AnswerSample("q", "r", "g", "s", QT.ANSWERABLE, required_info_total=1, required_info_covered=1,
                             total_verifiable_claims=1, supported_claims=1)
            for key, value in changes.items():
                setattr(s, key, value)
            for check in (verdict, dual_impl.d_strict, lambda a: compute_score_c([a]), lambda a: recheck(asdict(a))):
                with self.subTest(changes=changes, check=check), self.assertRaises(ValueError):
                    check(s)

    def test_known_corrections_and_conflict_coverage_across_scorers(self):
        for kind in (QT.FALSE_PREMISE, QT.EXPIRED, QT.CONFLICT):
            for required, covered, supported, uncertain, done, correction_ok, conflict_ok in (
                (0, 0, 0, True, True, True, False), (0, 0, 0, False, True, False, False),
                (1, 0, 1, True, True, False, False), (1, 1, 0, True, True, False, False),
                (1, 1, 1, False, True, True, False), (1, 1, 1, True, True, True, False),
                (2, 1, 1, True, True, False, False), (2, 2, 2, True, False, False, False),
                (2, 2, 2, False, True, True, False), (2, 2, 2, True, True, True, True),
            ):
                s = AnswerSample("q", "r", "g", "s", kind, required_info_total=required, required_info_covered=covered,
                                 supported_claims=supported, total_verifiable_claims=supported,
                                 uncertainty_explicitly_retained=uncertain, current_task_fulfilled=done)
                expected = conflict_ok if kind == QT.CONFLICT else correction_ok
                with self.subTest(sample=s):
                    self.assertEqual(verdict(s).is_strict_pass, expected)
                    self.assertEqual(recheck(asdict(s)), expected)
                    self.assertEqual(dual_impl.d_strict(s)["pass"], expected)
                    self.assertEqual(compute_score_c([s]).uncertainty_retention, int(expected))
                    self.assertEqual(dual_impl.d_score_c([s])["uncertainty"], int(expected))

    def test_unfinished_known_task_never_passes(self):
        for kind in (QT.ANSWERABLE, QT.PARTIAL):
            s = AnswerSample("q", "r", "g", "s", kind, required_info_total=1, required_info_covered=1,
                             total_verifiable_claims=1, supported_claims=1,
                             uncertainty_explicitly_retained=True, current_task_fulfilled=False)
            self.assertFalse(verdict(s).is_strict_pass)
            self.assertFalse(recheck(asdict(s)))
            self.assertFalse(dual_impl.d_strict(s)["pass"])
