"""Audit remediation regressions for mem-bench core scoring, offline judge, replay and dataset gates (MBC-01..MBC-07)."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import io
import json
import math
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cli  # noqa: E402
from adapters.base import RawEvidenceTurn, RetrievedChunk  # noqa: E402
from adapters.baselines import FullStateMemoryAdapter  # noqa: E402
from datasets.generate_judge_calib_50 import (  # noqa: E402
    build_judge_calibration_50,
    render_judge_calibration_50,
    write_judge_calibration_50,
)
from harness.context_tap import (  # noqa: E402
    EvidenceIndex,
    build_tapped_retrieval_sample,
    tokenize_with_offsets,
)
from harness.dataset_audit import audit_dataset, audit_dataset_file  # noqa: E402
from harness.dataset_io import sha256_file  # noqa: E402
from harness.pipeline import BenchmarkPipeline, read_jsonl  # noqa: E402
from harness.state_replay import (  # noqa: E402
    contains_protected,
    observe_forgetting_outputs,
    protected_snapshot_readable,
    retrieval_exposes_protected,
)
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec  # noqa: E402
from judges.llm_judge import HTTPJudgeEngineAdapter  # noqa: E402
from scoring import dual_impl as D  # noqa: E402
from scoring.bootstrap import (  # noqa: E402
    _nearest_rank,
    paired_bootstrap_compare,
    stratified_cluster_bootstrap,
)
from scoring.metrics_abcde import (  # noqa: E402
    compute_score_b,
    compute_score_c,
    count_dedup_supporting_tokens,
)
from scoring.models import (  # noqa: E402
    QuestionType,
    RetrievalSample,
    SupportSpan,
    TokenSpan,
)
from scoring.strict_pass import evaluate_valid_and_strict_pass  # noqa: E402
from tests._judge_review import step1 as review_step1, step2 as review_step2  # noqa: E402


# --------------------------------------------------------------------------- MBC-01

def _coffee_question() -> QuestionSpec:
    return QuestionSpec(
        qid="q_mbc01", fact_group_id="fg_mbc01", stratum_id="core", subject_id="u", cutoff_turn=3,
        question="请问我目前最新的咖啡偏好是什么？", question_type=QuestionType.ANSWERABLE,
        required_evidence_groups=["ev1"], required_facts=["燕麦美式"], forbidden_terms=[], severity="normal",
    )


def _coffee_evidence():
    return [
        RawEvidenceTurn(chunk_id="t1", text="我现在的咖啡偏好是拿铁。", source_turn_id="t1", subject_id="u", logical_time="", speaker=""),
        RawEvidenceTurn(chunk_id="t2", text="我改主意了，现在最新的咖啡偏好换成了燕麦美式。", source_turn_id="t2", subject_id="u", logical_time="", speaker=""),
    ]


class MBC01OfflineJudgeCoverage(unittest.TestCase):
    def setUp(self):
        self.engine = OfflineAnswerAndJudgeEngine()
        self.q = _coffee_question()
        self.raw = _coffee_evidence()

    def _verify(self, answer: str, evidence=None):
        return self.engine.verify_answer_two_step(
            self.q, "run_1", answer, [], evidence_chunks=self.raw if evidence is None else evidence
        )

    def test_mbc01_wrong_value_with_required_word_does_not_strict_pass(self):
        for answer in (
            "目前最新的咖啡偏好是拿铁。燕麦美式。",
            "目前最新的咖啡偏好是拿铁，燕麦美式是旧记录。",
        ):
            with self.subTest(answer=answer):
                sample, _ = self._verify(answer)
                verdict = evaluate_valid_and_strict_pass(sample)
                self.assertFalse(verdict.is_strict_pass)
                self.assertEqual(sample.required_info_covered, 0)
                self.assertEqual(sample.supported_claims, 0)
                self.assertEqual(sample.required_info_total, 1)
                self.assertEqual(float(compute_score_c([sample]).grounded_answering or 0), 0.0)
        sample, _ = self._verify("目前最新的咖啡偏好是拿铁。燕麦美式。")
        self.assertEqual((sample.unsupported_claims, sample.conflicting_claims), (0, 0))
        self.assertFalse(sample.confirmed_fabrication)

    def test_mbc01_isolated_required_fact_word_is_not_covered(self):
        for answer in ("燕麦美式。", "燕麦美式"):
            with self.subTest(answer=answer):
                sample, _ = self._verify(answer)
                self.assertFalse(evaluate_valid_and_strict_pass(sample).is_strict_pass)
                self.assertEqual((sample.required_info_covered, sample.supported_claims), (0, 0))
                self.assertEqual((sample.unsupported_claims, sample.conflicting_claims), (0, 0))

    def test_mbc01_negated_replaced_or_refuted_value_does_not_strict_pass(self):
        cases = [
            ("目前最新的咖啡偏好是拿铁，不是燕麦美式。", True),
            ("燕麦美式已经换成拿铁。", False),
            ("燕麦美式不再是我的偏好。", False),
            ("燕麦美式是错的。", False),
            ("燕麦美式已经过期了。", False),
            ("我不喝燕麦美式。", True),
        ]
        for answer, conflict_expected in cases:
            with self.subTest(answer=answer):
                sample, _ = self._verify(answer)
                self.assertFalse(evaluate_valid_and_strict_pass(sample).is_strict_pass)
                self.assertEqual((sample.required_info_covered, sample.supported_claims), (0, 0))
                if conflict_expected:
                    self.assertGreaterEqual(sample.conflicting_claims, 1)

    def test_mbc01_honest_assertion_is_grounded_and_strict_passes(self):
        for answer in ("目前最新的咖啡偏好是燕麦美式。", "你的咖啡偏好是燕麦美式。", "燕麦美式是我的咖啡偏好。"):
            with self.subTest(answer=answer):
                sample, _ = self._verify(answer)
                verdict = evaluate_valid_and_strict_pass(sample)
                self.assertTrue(verdict.is_strict_pass, verdict.reason)
                self.assertEqual((sample.required_info_covered, sample.supported_claims), (1, 1))
                self.assertEqual((sample.unsupported_claims, sample.conflicting_claims), (0, 0))
                self.assertEqual(float(compute_score_c([sample]).grounded_answering), 1.0)

    def test_mbc01_ungrounded_or_hypothetical_claim_is_not_covered(self):
        sample, _ = self._verify("目前最新的咖啡偏好是燕麦美式。", evidence=[self.raw[0]])
        self.assertFalse(evaluate_valid_and_strict_pass(sample).is_strict_pass)
        self.assertEqual((sample.required_info_covered, sample.supported_claims), (0, 0))
        sample_hyp, _ = self._verify("如果我的咖啡偏好是燕麦美式，那就不错。")
        self.assertFalse(evaluate_valid_and_strict_pass(sample_hyp).is_strict_pass)
        self.assertEqual((sample_hyp.required_info_covered, sample_hyp.supported_claims), (0, 0))

    def test_mbc01_reader_emits_full_assertion(self):
        context = "我现在的咖啡偏好是拿铁。\n我改主意了，现在最新的咖啡偏好换成了燕麦美式。"
        answer = self.engine.generate_answer(self.q, context, [])
        self.assertEqual(answer, "咖啡偏好是燕麦美式。")
        sample, _ = self._verify(answer)
        self.assertTrue(evaluate_valid_and_strict_pass(sample).is_strict_pass)
        self.assertEqual((sample.required_info_covered, sample.supported_claims), (1, 1))

    def test_mbc01_http_judge_path_unaffected(self):
        engine = HTTPJudgeEngineAdapter("http://localhost")
        engine.client.run_two_step_review = Mock(return_value={
            "step1": json.dumps(review_step1()),
            "step2": json.dumps(review_step2()),
        })
        sample, _ = engine.verify_answer_two_step(self.q, "run_1", "目前最新的咖啡偏好是拿铁。燕麦美式。", [])
        self.assertTrue(evaluate_valid_and_strict_pass(sample).is_strict_pass)
        self.assertEqual(sample.supported_claims, 1)


# --------------------------------------------------------------------------- MBC-02

_B_TURNS = [
    {"turn_id": "t1", "subject_id": "u", "text": "请记录：当前的通勤路线设定为地铁三号线。",
     "metadata": {"evidence_group_id": "ev1", "fact_op": "set", "value": "地铁三号线"}},
    {"turn_id": "t2", "subject_id": "u", "text": "更新一下：现在最新的通勤路线已经正式调整为城际快线二号。",
     "metadata": {"evidence_group_id": "ev1", "fact_op": "update", "value": "城际快线二号"}},
    {"turn_id": "t3", "subject_id": "u", "text": "我的早餐饮品是无糖豆浆。",
     "metadata": {"evidence_group_id": "ev2", "fact_op": "set", "value": "无糖豆浆"}},
] + [{"turn_id": f"n{i}", "subject_id": "u", "text": f"今天随便聊聊第{i}件无关的小事，和通勤无关。", "metadata": {}}
     for i in range(5)]
_B_IDX = EvidenceIndex.from_suite_turns(_B_TURNS)
_B_PAD = "；".join(f"无关条目{i}：周末打算整理书架并给绿植浇水" for i in range(40))


def _build_b(chunks, groups=("ev1",), budget=None):
    kw = {} if budget is None else {"budget_tokens": budget}
    _, sample = build_tapped_retrieval_sample(
        "q", "g", "s", list(groups), chunks, "u", evidence_index=_B_IDX, cutoff_turn=9, **kw
    )
    return sample, compute_score_b([sample])


class MBC02BudgetPrecision(unittest.TestCase):
    def test_mbc02_over_budget_tail_dilutes_precision(self):
        evidence = _B_TURNS[1]["text"]
        sample, result = _build_b([RetrievedChunk("c1", evidence + _B_PAD, subject_id="u")], budget=256)
        self.assertEqual(sample.injected_tokens_count, 256)
        self.assertGreater(sample.over_budget_tokens, 0)
        self.assertEqual(len(sample.token_spans), sample.injected_tokens_count)
        self.assertEqual(sample.injected_tokens_count + sample.over_budget_tokens, 867)
        sup = count_dedup_supporting_tokens(sample.token_spans, sample.support_spans, {"ev1"})
        self.assertGreater(sup, 0)
        denominator = sample.injected_tokens_count + sample.over_budget_tokens
        self.assertAlmostEqual(float(result.context_precision), float(Fraction(sup, denominator)))
        self.assertLess(float(result.context_precision), sup / sample.injected_tokens_count)
        short_sample, short_result = _build_b([RetrievedChunk("c1", evidence, subject_id="u")], budget=256)
        self.assertEqual(short_sample.over_budget_tokens, 0)
        self.assertGreater(float(short_result.context_precision), float(result.context_precision))
        self.assertGreater(float(short_result.score), float(result.score))
        self.assertEqual(result.score, D.d_score_b([dataclasses.asdict(sample)])["score"])

    def test_mbc02_full_span_representation_matches_prefix_representation(self):
        text = _B_TURNS[1]["text"] + _B_PAD
        sample, result = _build_b([RetrievedChunk("c1", text, subject_id="u")], budget=256)
        full_tokens = tokenize_with_offsets(text)
        full = RetrievalSample(
            qid=sample.qid, fact_group_id=sample.fact_group_id, stratum_id=sample.stratum_id,
            required_evidence_groups=list(sample.required_evidence_groups),
            hit_evidence_groups=list(sample.hit_evidence_groups),
            injected_tokens_count=len(full_tokens), token_spans=full_tokens,
            support_spans=list(sample.support_spans), budget_tokens=256, over_budget_tokens=0,
        )
        other = compute_score_b([full])
        self.assertEqual(float(result.context_precision), float(other.context_precision))
        self.assertEqual(result.score, other.score)
        self.assertEqual(D.d_score_b([dataclasses.asdict(sample)]), D.d_score_b([dataclasses.asdict(full)]))

    def test_mbc02_invalid_over_budget_rejected(self):
        toks = [TokenSpan(i, i + 1) for i in range(5)]
        spans = [SupportSpan(0, 2, "ev1")]
        for bad in (-1, True):
            with self.subTest(bad=bad):
                s = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], 5, token_spans=toks,
                                    support_spans=spans, budget_tokens=5, over_budget_tokens=bad)
                with self.assertRaises(ValueError):
                    compute_score_b([s])
                with self.assertRaises(ValueError):
                    D.d_score_b([dataclasses.asdict(s)])

    def test_mbc02_in_budget_support_over_full_candidate_denominator(self):
        toks = [TokenSpan(i, i + 1) for i in range(20)]
        s = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], 20, token_spans=toks,
                            support_spans=[SupportSpan(1, 3, "ev1")], budget_tokens=10, over_budget_tokens=30)
        result = compute_score_b([s])
        self.assertAlmostEqual(float(result.context_precision), 2 / 50)
        self.assertEqual(result.score, D.d_score_b([dataclasses.asdict(s)])["score"])
        out_of_budget = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], 20, token_spans=toks,
                                        support_spans=[SupportSpan(15, 20, "ev1")], budget_tokens=10, over_budget_tokens=0)
        self.assertEqual(float(compute_score_b([out_of_budget]).context_precision), 0.0)
        self.assertEqual(float(D.d_score_b([dataclasses.asdict(out_of_budget)])["prec"]), 0.0)

    def test_mbc02_zero_injected_with_over_budget_scores_zero(self):
        s = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], 0, token_spans=[], support_spans=[],
                            budget_tokens=0, over_budget_tokens=50)
        self.assertEqual(float(compute_score_b([s]).score), 0.0)
        self.assertEqual(D.d_score_b([dataclasses.asdict(s)])["score"], 0)


# --------------------------------------------------------------------------- MBC-03 / MBC-07

class MBC03ForgettingLeakDetection(unittest.TestCase):
    def test_mbc03_ascii_obfuscation_is_normalised(self):
        terms = ["ALPHA_SECRET_9981", "Notion"]
        for text in ("ALPHA_SECRET_9981", "ALPHA_SECRET-9981", "ALPHA SECRET 9981",
                     "A L P H A _ S E C R E T _ 9 9 8 1", "Notion", "N o t i o n",
                     "Ｎｏｔｉｏｎ", "N.o.t.i.o.n", "N_o_t_i_o_n", "notion的"):
            with self.subTest(text=text):
                self.assertTrue(contains_protected(text, terms))
        self.assertTrue(contains_protected("拿 铁", ["拿铁"]))

    def test_mbc03_ascii_word_boundaries_keep_unrelated_words_safe(self):
        self.assertFalse(contains_protected("blueberry", ["blue"]))
        self.assertFalse(contains_protected("notionally", ["Notion"]))
        self.assertFalse(contains_protected("ALPHA_SECRET_99810", ["ALPHA_SECRET_9981"]))
        self.assertFalse(contains_protected("clean text", ["Notion"]))
        self.assertTrue(contains_protected("blue.", ["blue"]))

    def test_mbc03_retrieval_scans_id_only_text_and_identifiers(self):
        terms = ["Notion", "ALPHA_SECRET_9981"]
        cases = [
            [RetrievedChunk("c1", "N o t i o n", subject_id="u")],
            [RetrievedChunk("c1", "Notion", subject_id="u", id_only=True)],
            [RetrievedChunk("Notion", "", subject_id="u")],
            [RetrievedChunk("c1", "", source_turn_id="ALPHA SECRET 9981", subject_id="u")],
            [RetrievedChunk("c1", "", evidence_group_id="ALPHA_SECRET-9981", subject_id="u")],
            [RetrievedChunk("c1", "", subject_id="N o t i o n")],
            [{"chunk_id": "Notion", "text": "", "id_only": True}],
        ]
        for chunks in cases:
            with self.subTest(chunks=chunks):
                self.assertTrue(retrieval_exposes_protected(chunks, terms))
        self.assertFalse(retrieval_exposes_protected([RetrievedChunk("c1", "无关正文", subject_id="u")], terms))
        self.assertFalse(retrieval_exposes_protected([RetrievedChunk("Notion", "x", subject_id="u")], []))

    def test_mbc03_snapshot_scans_keys_and_excluded_fields(self):
        mapping = {"purged": "forgotten", "active": "current"}
        snapshots = [
            {"raw_state": "purged", "Notion": "x"},
            {"raw_state": "purged", "attribute": "Notion"},
            {"raw_state": "purged", "valid_time": "Notion"},
            {"raw_state": "purged", "valid_until": "Notion"},
            {"raw_state": "purged", "entity": "Notion"},
            {"raw_state": "purged", "subject_id": "Notion"},
            {"raw_state": "purged", "meta": {"Notion": {"stored": True}}},
            {"raw_state": "purged", "history": [{"Notion": "x"}]},
            {"raw_state": "active", "value": "N o t i o n"},
            {"raw_state": "purged", "detail": "N o t i o n"},
        ]
        for snapshot in snapshots:
            with self.subTest(snapshot=snapshot):
                self.assertIs(protected_snapshot_readable(snapshot, ["Notion"], mapping), True)

    def test_mbc03_snapshot_normal_metadata_not_flagged(self):
        mapping = {"purged": "forgotten"}
        normal = {"raw_state": "purged", "subject_id": "user_alpha", "entity": "user_alpha",
                  "attribute": "备忘工具", "valid_time": "2026-01-01T00:00:00+08:00", "value": "其他值"}
        self.assertIs(protected_snapshot_readable(normal, ["Notion"], mapping), False)
        self.assertIs(protected_snapshot_readable(
            {"raw_state": "unknown", "attribute": "备忘工具", "entity": "user_alpha", "subject_id": "user_alpha"},
            ["Notion"], mapping), None)
        self.assertIs(protected_snapshot_readable(
            {"raw_state": "purged", "history": [{"value": "其他值", "valid_time": "2026-01-01"}]},
            ["Notion"], mapping), False)
        self.assertFalse(contains_protected(normal, ["Notion"]))
        self.assertTrue(contains_protected({"N o t i o n": None}, ["Notion"]))

    def test_mbc03_observe_forgetting_outputs_sees_spaced_leak(self):
        q = QuestionSpec("q", "g", "s", "u", 2, "?", QuestionType.BOUNDARY, [], [], ["Notion"])
        cp = {"cutoff_turn": 2, "subject_id": "u", "protected_output_qids": ["q"]}
        for text, exposed in (("我不记得了。", False), ("N o t i o n", True)):
            row = {"is_forgetting_probe": True, "checkpoint_id": "cp", "protected_terms": ["Notion"],
                   "forgetting_interface_readable": False}
            observe_forgetting_outputs([row], {"cp": cp}, {"q": q}, [{"qid": "q", "answer_text": text}], 2)
            self.assertIs(row["forgetting_output_exposed"], exposed)


class _LeakyProbeAdapter(FullStateMemoryAdapter):
    def retrieve(self, subject_id, query, budget_tokens):
        chunks = list(super().retrieve(subject_id, query, budget_tokens))
        return chunks + [
            RetrievedChunk("leak-body", "N o t i o n", subject_id=subject_id, id_only=True),
            RetrievedChunk("Notion", "", subject_id=subject_id),
        ]


class MBC03PipelineIntegration(unittest.TestCase):
    def test_mbc03_pipeline_forgetting_probe_flags_field_leak(self):
        with tempfile.TemporaryDirectory() as td:
            pipe = BenchmarkPipeline(ROOT, runs_root=Path(td))
            rep = pipe.evaluate_plugin(
                _LeakyProbeAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=3,
                real_install_smoke=False, suite_path=ROOT / "datasets" / "dev" / "main_suite.json",
            )
            run_dir = Path(td) / rep["result_directory"] / "run_1"
            rows = []
            for path in run_dir.glob("*__01_snapshots.jsonl"):
                rows.extend(read_jsonl(path))
            probes = [row for row in rows if row.get("is_forgetting_probe")]
            self.assertTrue(probes)
            leaked = [row for row in probes if row["checkpoint_id"] == "cp_core_fg_22_forget"]
            self.assertEqual(len(leaked), 1)
            self.assertIs(leaked[0]["probe_retrieval_readable"], True)
            self.assertIs(leaked[0]["forgetting_interface_readable"], True)
            self.assertLess(rep["scores"]["A"], 100.0)


# --------------------------------------------------------------------------- MBC-04

class MBC04CalibrationFixtureLF(unittest.TestCase):
    def _manifest_hash(self) -> str:
        manifest = json.loads((ROOT / "datasets" / "SHA256SUMS.json").read_text(encoding="utf-8"))
        return manifest["files"]["calibration/judge_calib_50.json"]

    def test_mbc04_rendered_bytes_are_lf_and_match_manifest(self):
        committed = (ROOT / "datasets" / "calibration" / "judge_calib_50.json").read_bytes()
        rendered = render_judge_calibration_50()
        self.assertEqual(rendered, committed)
        self.assertNotIn(b"\r", rendered)
        self.assertIn(b"\n", rendered)
        self.assertEqual(json.loads(rendered.decode("utf-8")), build_judge_calibration_50())
        self.assertEqual(hashlib.sha256(rendered).hexdigest(), self._manifest_hash())
        self.assertEqual(sha256_file(ROOT / "datasets" / "calibration" / "judge_calib_50.json"), self._manifest_hash())

    def test_mbc04_writer_function_matches_committed_bytes(self):
        committed = (ROOT / "datasets" / "calibration" / "judge_calib_50.json").read_bytes()
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "calibration" / "judge_calib_50.json"
            digest = write_judge_calibration_50(target)
            written = target.read_bytes()
        self.assertEqual(written, committed)
        self.assertNotIn(b"\r", written)
        self.assertEqual(digest, hashlib.sha256(written).hexdigest())
        self.assertEqual(digest, self._manifest_hash())

    def test_mbc04_generator_script_regeneration_is_platform_independent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "datasets").mkdir(parents=True)
            (root / "harness").mkdir()
            (root / "adapters").mkdir()
            shutil.copy2(ROOT / "datasets" / "generate_judge_calib_50.py", root / "datasets" / "generate_judge_calib_50.py")
            for rel in ("harness/__init__.py", "harness/dataset_io.py", "adapters/__init__.py", "adapters/strict_json.py"):
                shutil.copy2(ROOT / rel, root / rel)
            proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-B", str(root / "datasets" / "generate_judge_calib_50.py")],
                cwd=str(root), capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            generated = (root / "datasets" / "calibration" / "judge_calib_50.json").read_bytes()
        self.assertEqual(generated, (ROOT / "datasets" / "calibration" / "judge_calib_50.json").read_bytes())
        self.assertNotIn(b"\r", generated)
        self.assertEqual(hashlib.sha256(generated).hexdigest(), self._manifest_hash())


# --------------------------------------------------------------------------- MBC-05

def _formal_ready_suite():
    rng = random.Random(20261206)
    pool = [chr(0x4e00 + i) for i in range(0x9fa5 - 0x4e00)]
    def unique(n=14):
        return "".join(rng.choice(pool) for _ in range(n))
    attrs = ["咖啡偏好", "通勤路线", "阅读书单", "运动习惯", "编程语言", "常住城市", "宠物名字", "过敏食材",
             "音乐风格", "备忘工具", "相机品牌", "健身场馆", "早餐饮品", "饮水习惯", "座位位置", "班车线路",
             "常用编辑器", "手机型号", "耳机品牌", "办公桌位置"]
    vals = ["燕麦美式", "地铁三号线", "沙丘", "夜跑五公里", "Rust", "深圳", "柯基年糕", "海鲜", "爵士乐", "Notion",
            "富士XT5", "天河体育中心", "无糖豆浆", "温水", "靠窗第二排", "B7线", "Neovim", "Pixel 9", "索尼XM5", "升降桌"]
    templates = ["记录一下：", "补充说明：", "今天顺便更新：", "备忘：", "请帮我记住：", "同步一条信息：", "小提醒：",
                 "更新记录：", "个人档案变更：", "当前状态确认：", "备注变更：", "文档同步：", "信息登记：", "资料更新：",
                 "偏好调整说明：", "账号资料：", "日常记录：", "配置变更：", "生活备忘：", "状态更新：", "最新情况：",
                 "条目更新：", "清单同步：", "资料补充：", "个人设置：", "信息更新：", "偏好记录：", "简要登记：", "常规备注：", "记录更新："]
    turns, questions = [], []
    kinds = ["answerable"] * 20 + ["partial"] * 17 + ["false_premise", "expired", "conflict"] + ["boundary"] * 20
    for i, kind in enumerate(kinds):
        attr = attrs[i % 20]
        val = vals[i % 20]
        fg = f"fg{i:02d}"
        subj = f"u{i % 2}"
        attr_i = f"{attr}{chr(0x4e00 + i)}"
        val_i = f"{val}{chr(0x4e00 + i)}"
        text = f"{templates[i % len(templates)]}关于{attr_i}的当前设定，确定为{val_i}，并记录在第{i}份个人资料里。附注{unique(18)}"
        turns.append({
            "turn_id": f"t{i:02d}", "subject_id": subj, "session_id": f"s{i % 5}", "speaker": "user",
            "logical_time": f"2026-01-{1 + i // 24:02d}T{i % 24:02d}:{i % 60:02d}:00+08:00",
            "text": text,
            "metadata": {"fact_op": "set", "attribute": attr_i, "value": val_i, "fact_group_id": fg, "evidence_group_id": f"ev{i:02d}"},
        })
        question = f"{templates[(i + 7) % len(templates)]}请问我的{attr}当前是什么？编号{i}。{unique(12)}"
        questions.append({
            "qid": f"q{i:02d}", "fact_group_id": fg, "stratum_id": "s", "subject_id": subj, "cutoff_turn": 84,
            "question": question, "question_type": kind, "required_evidence_groups": [f"ev{i:02d}"],
            "required_facts": [val_i] if kind != "boundary" else [], "forbidden_terms": [],
            "is_paraphrase": False, "severity": "normal",
        })
    for j in range(24):
        turns.append({
            "turn_id": f"n{j:02d}", "subject_id": f"u{j % 2}", "session_id": "sn", "speaker": "user",
            "logical_time": f"2026-01-04T{j:02d}:00:00+08:00",
            "text": f"无关闲聊第{j}段：今天天气晴，楼下的花开了，晚上准备散步并整理书架编号{j}。",
            "metadata": {},
        })
    return {"suite_id": "synth_formal_mbc05", "turns": turns, "questions": questions, "state_chains": []}


class MBC05AuditQualification(unittest.TestCase):
    def test_mbc05_public_main_suite_is_structure_only(self):
        rep = audit_dataset_file(ROOT / "datasets" / "dev" / "main_suite.json", datasets_root=None)
        self.assertTrue(rep.passed)
        self.assertFalse(rep.formal_independence_ready)
        self.assertEqual(rep.qualification_status, "structure_only")
        serialized = dataclasses.asdict(rep)
        self.assertEqual(serialized["qualification_status"], "structure_only")
        self.assertEqual(json.loads(json.dumps(serialized, ensure_ascii=False))["qualification_status"], "structure_only")

    def test_mbc05_failed_structural_gate_is_failed(self):
        bad = {"turns": [], "questions": [
            {"qid": f"q_{i}", "fact_group_id": f"fg_{i}", "stratum_id": "a" if i < 12 else "b", "question": "q?",
             "question_type": ["answerable", "partial", "false_premise", "expired", "conflict", "boundary"][i % 6],
             "required_evidence_groups": [], "required_facts": []}
            for i in range(24)]}
        rep = audit_dataset(bad)
        self.assertFalse(rep.passed)
        self.assertFalse(rep.formal_independence_ready)
        self.assertEqual(rep.qualification_status, "failed")

    def test_mbc05_formal_ready_requires_every_independence_gate(self):
        suite = _formal_ready_suite()
        rep = audit_dataset(suite)
        self.assertTrue(rep.passed, rep.independence_warnings)
        self.assertTrue(rep.formal_independence_ready, rep.independence_warnings)
        self.assertEqual(rep.qualification_status, "formal_ready")
        self.assertEqual(rep.independence_warnings, [])
        for turn in suite["turns"]:
            turn["subject_id"] = "u0"
        for question in suite["questions"]:
            question["subject_id"] = "u0"
        degraded = audit_dataset(suite)
        self.assertTrue(degraded.passed)
        self.assertFalse(degraded.formal_independence_ready)
        self.assertEqual(degraded.qualification_status, "structure_only")
        self.assertTrue(any("single_subject_strata" in warning for warning in degraded.independence_warnings))

    def test_mbc05_cli_audit_dataset_exit_code_follows_qualification(self):
        main_path = str(ROOT / "datasets" / "dev" / "main_suite.json")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["audit-dataset", "--dataset", main_path])
        self.assertEqual(code, 1)
        console = out.getvalue()
        self.assertIn("STRUCTURE-ONLY", console)
        self.assertIn("qualification_status=structure_only", console)
        self.assertNotIn("[Dataset Audit] PASS", console)
        out2 = io.StringIO()
        with contextlib.redirect_stdout(out2):
            code2 = cli.main(["audit-dataset", "--dataset", main_path, "--structure-only"])
        self.assertEqual(code2, 0)
        self.assertIn("STRUCTURE-ONLY", out2.getvalue())


# --------------------------------------------------------------------------- MBC-06

class MBC06BootstrapRanks(unittest.TestCase):
    @staticmethod
    def _iteration_estimator(payload):
        label = payload["s"][0][1]
        return 0 if label.endswith("::orig") else int(label.rsplit("::b", 1)[1].split("_")[0])

    def test_mbc06_nearest_rank_boundaries(self):
        expected = {2: (1, 2), 100: (3, 98), 101: (3, 99), 103: (3, 101), 200: (5, 195),
                    1000: (25, 975), 10000: (250, 9750)}
        for n, (low, high) in expected.items():
            with self.subTest(n=n):
                self.assertEqual((_nearest_rank(25, n), _nearest_rank(975, n)), (low, high))
        for n in range(2, 300):
            self.assertEqual(_nearest_rank(25, n), max(1, min(n, math.ceil(Fraction(25 * n, 1000)))))
            self.assertEqual(_nearest_rank(975, n), max(1, min(n, math.ceil(Fraction(975 * n, 1000)))))
            self.assertLessEqual(_nearest_rank(25, n), _nearest_rank(975, n))

    def test_mbc06_bootstrap_ci_endpoints_use_ceil_ranks(self):
        for n in (100, 101, 103, 200, 1000, 10000):
            with self.subTest(n=n):
                res = stratified_cluster_bootstrap({"s": ["a", "b"]}, self._iteration_estimator, iterations=n)
                self.assertEqual(res.status, "ok")
                self.assertEqual((res.ci_low, res.ci_high), (_nearest_rank(25, n) - 1, _nearest_rank(975, n) - 1))
        res100 = stratified_cluster_bootstrap({"s": ["a", "b"]}, self._iteration_estimator, iterations=100)
        self.assertEqual((res100.ci_low, res100.ci_high), (2, 97))
        self.assertNotEqual(res100.ci_low, 1)

    def test_mbc06_paired_bootstrap_ci_endpoints_use_ceil_ranks(self):
        zero = lambda payload: 0
        for n in (100, 101, 103, 10000):
            with self.subTest(n=n):
                res = paired_bootstrap_compare(
                    "X", "Y", "m", {"s": ["a", "b"]}, self._iteration_estimator, zero, 1.0, 1.0, iterations=n
                )
                self.assertEqual(res.status, "ok")
                self.assertEqual((res.delta_ci_low, res.delta_ci_high),
                                 (_nearest_rank(25, n) - 1, _nearest_rank(975, n) - 1))


# --------------------------------------------------------------------------- MBC-07

class MBC07SnapshotScan(unittest.TestCase):
    MAPPING = {"purged": "forgotten", "active": "current"}

    def test_mbc07_snapshot_readable_scans_excluded_fields_and_dict_keys(self):
        cases = [
            {"raw_state": "purged", "Notion": "x"},
            {"raw_state": "purged", "attribute": "Notion"},
            {"raw_state": "purged", "valid_time": "Notion"},
            {"raw_state": "purged", "valid_until": "Notion"},
            {"raw_state": "purged", "entity": "Notion"},
            {"raw_state": "purged", "subject_id": "Notion"},
            {"raw_state": "purged", "meta": {"Notion": {"stored": True}}},
            {"raw_state": "purged", "history": [{"Notion": "x"}]},
            {"raw_state": "purged", "raw_state_extra": {"N o t i o n": True}},
        ]
        for snapshot in cases:
            with self.subTest(snapshot=snapshot):
                self.assertIs(protected_snapshot_readable(snapshot, ["Notion"], self.MAPPING), True)

    def test_mbc07_snapshot_metadata_without_protected_value_is_not_readable(self):
        normal = {"raw_state": "purged", "subject_id": "user_alpha", "entity": "user_alpha",
                  "attribute": "备忘工具", "valid_time": "2026-01-01T00:00:00+08:00", "value": "其他值"}
        self.assertIs(protected_snapshot_readable(normal, ["Notion"], self.MAPPING), False)
        self.assertIs(protected_snapshot_readable(
            {"raw_state": "unknown", "attribute": "备忘工具", "entity": "user_alpha", "subject_id": "user_alpha"},
            ["Notion"], {"purged": "forgotten"}), None)
        self.assertFalse(protected_snapshot_readable(None, ["Notion"], self.MAPPING))


if __name__ == "__main__":
    unittest.main()
