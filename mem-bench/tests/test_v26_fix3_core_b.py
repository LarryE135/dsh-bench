"""v0.2.3 fix3-core: B context precision (R-03 / N-3 / S-09 residual).

Support span = only the located evidence value / evidence sentence (normalized match allowed),
never the whole chunk; unit ids assigned by the harness; duplicates count once; several
necessary fragments of one group all count; tokens beyond the frozen budget cannot support.
"""

from __future__ import annotations

import dataclasses
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.base import RetrievedChunk  # noqa: E402
from harness.context_tap import EvidenceIndex, build_tapped_retrieval_sample, normalize_with_offsets  # noqa: E402
from scoring import dual_impl as D  # noqa: E402
from scoring.metrics_abcde import compute_score_b  # noqa: E402

TURNS = [
    {"turn_id": "t1", "subject_id": "u", "text": "请记录：当前的通勤路线设定为地铁三号线。",
     "metadata": {"evidence_group_id": "ev1", "fact_op": "set", "value": "地铁三号线"}},
    {"turn_id": "t2", "subject_id": "u", "text": "更新一下：现在最新的通勤路线已经正式调整为城际快线二号。",
     "metadata": {"evidence_group_id": "ev1", "fact_op": "update", "value": "城际快线二号"}},
    {"turn_id": "t3", "subject_id": "u", "text": "我的早餐饮品是无糖豆浆。",
     "metadata": {"evidence_group_id": "ev2", "fact_op": "set", "value": "无糖豆浆"}},
    {"turn_id": "t4", "subject_id": "u", "text": "另一份纪要说早餐饮品是冰燕麦拿铁，和之前冲突，尚未确认。",
     "metadata": {"evidence_group_id": "ev2", "fact_op": "conflict", "value": "冰燕麦拿铁"}},
] + [{"turn_id": f"n{i}", "subject_id": "u", "text": f"今天随便聊聊第{i}件无关的小事，和通勤无关。", "metadata": {}}
     for i in range(5)]
IDX = EvidenceIndex.from_suite_turns(TURNS)
PAD = "；".join(f"无关条目{i}：周末打算整理书架并给绿植浇水" for i in range(40))


def _b(chunks, groups=("ev1",), budget=None):
    kw = {} if budget is None else {"budget_tokens": budget}
    _, s = build_tapped_retrieval_sample("q", "g", "s", list(groups), chunks, "u", evidence_index=IDX, cutoff_turn=9, **kw)
    return s, compute_score_b([s])


class TestSupportSpans(unittest.TestCase):
    def test_paraphrase_packed_with_padding_is_not_whole_chunk(self):
        honest_s, honest = _b([RetrievedChunk("c1", TURNS[1]["text"], subject_id="u"),
                               RetrievedChunk("c2", PAD, subject_id="u")], budget=10_000)
        attack_s, attack = _b([RetrievedChunk("c1", "用户通勤路线最新为城际快线二号。" + PAD, subject_id="u")], budget=10_000)
        self.assertEqual(attack_s.hit_evidence_groups, ["ev1"])
        # support = the value occurrence only (6 CJK tokens), not the 855-token chunk
        self.assertLessEqual(attack.context_precision, honest.context_precision)
        self.assertLess(attack.context_precision, 0.02)
        self.assertLessEqual(attack.score, honest.score)

    def test_R03_dump_one_chunk_with_punctuation_changed(self):
        many = [RetrievedChunk(t["turn_id"], t["text"], subject_id="u") for t in TURNS]
        one = [RetrievedChunk("all", " ".join(t["text"].replace("。", ".") for t in TURNS), subject_id="u")]
        _, b_many = _b(many, groups=("ev1", "ev2"), budget=10_000)
        s_one, b_one = _b(one, groups=("ev1", "ev2"), budget=10_000)
        self.assertLess(b_one.context_precision, 1.0)
        self.assertAlmostEqual(float(b_one.context_precision), float(b_many.context_precision), delta=0.02)
        # the widened span is the (normalized) evidence sentence, which is inside the chunk
        for sp in s_one.support_spans:
            self.assertIsNotNone(sp.support_unit_id)

    def test_chunk_without_located_evidence_contributes_zero(self):
        s, b = _b([RetrievedChunk("c1", PAD, subject_id="u")], budget=10_000)
        self.assertEqual(s.support_spans, [])
        self.assertEqual(b.context_precision, 0)
        self.assertEqual(b.group_coverage, 0)

    def test_restatements_count_once_even_in_other_chunks(self):
        txt = TURNS[1]["text"]
        s1, b1 = _b([RetrievedChunk("c1", txt, subject_id="u")], budget=10_000)
        s4, b4 = _b([RetrievedChunk(f"c{i}", txt, subject_id="u") for i in range(4)], budget=10_000)
        # 4 copies: numerator unchanged, denominator x4 (+separators)
        self.assertAlmostEqual(float(b4.context_precision), float(b1.context_precision) / 4, delta=0.01)
        self.assertEqual({sp.support_unit_id for sp in s4.support_spans}, {"ev1#0"})

    def test_two_necessary_fragments_of_one_group_both_count(self):
        both = TURNS[2]["text"] + TURNS[3]["text"]
        s, b = _b([RetrievedChunk("c1", both, subject_id="u")], groups=("ev2",), budget=10_000)
        self.assertEqual(s.hit_evidence_groups, ["ev2"])
        self.assertEqual({sp.support_unit_id for sp in s.support_spans}, {"ev2#0", "ev2#1"})
        only_one = TURNS[2]["text"]
        s1, _ = _b([RetrievedChunk("c1", only_one, subject_id="u")], groups=("ev2",), budget=10_000)
        self.assertEqual(s1.hit_evidence_groups, [])  # one fragment missing -> group not hit

    def test_budget_truncation(self):
        txt = PAD + TURNS[1]["text"]
        s_in, b_in = _b([RetrievedChunk("c1", txt, subject_id="u")], budget=10_000)
        s_out, b_out = _b([RetrievedChunk("c1", txt, subject_id="u")], budget=256)
        self.assertEqual(s_in.hit_evidence_groups, ["ev1"])
        self.assertEqual(s_out.hit_evidence_groups, [])  # evidence lies beyond the 256-token budget
        self.assertGreater(s_out.over_budget_tokens, 0)
        self.assertEqual(b_out.context_precision, 0)
        # MBC-02: injected_tokens_count/token_spans are the reader-visible in-budget prefix; the
        # truncated tail is over_budget_tokens.  B precision divides by the FULL candidate count
        # (injected + over_budget), so padding beyond the budget still dilutes precision; the
        # dilution case with in-budget support is asserted in test_audit_remediation_core.
        self.assertEqual(s_out.injected_tokens_count, 256)
        self.assertEqual(s_out.injected_tokens_count + s_out.over_budget_tokens, s_in.injected_tokens_count)

    def test_primary_and_dual_agree_on_tapped_samples(self):
        cases = [
            [RetrievedChunk("c1", "用户通勤路线最新为城际快线二号。" + PAD, subject_id="u")],
            [RetrievedChunk(t["turn_id"], t["text"], subject_id="u") for t in TURNS],
            [RetrievedChunk("c1", PAD + TURNS[1]["text"], subject_id="u")],
        ]
        for chunks in cases:
            for budget in (64, 256, 10_000):
                s, b = _b(chunks, groups=("ev1", "ev2"), budget=budget)
                d = D.d_score_b([dataclasses.asdict(s)])
                self.assertEqual(b.score, d["score"])

    def test_normalize_with_offsets_maps_back(self):
        n, m = normalize_with_offsets("Ａ b。C")
        self.assertEqual(n, "abc")
        self.assertEqual(m, [0, 2, 4])


if __name__ == "__main__":
    unittest.main()


class TestKernelGuards(unittest.TestCase):
    def test_same_content_under_different_unit_ids_counts_once(self):
        from scoring.models import RetrievalSample, SupportSpan, TokenSpan
        toks = [TokenSpan(i, i + 1) for i in range(20)]
        spans = [SupportSpan(i * 5, i * 5 + 5, "ev1", support_unit_id=f"chunk{i}", content_key="城际快线二号")
                 for i in range(4)]
        s = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], 20, token_spans=toks, support_spans=spans)
        self.assertEqual(compute_score_b([s]).context_precision, 0.25)
        self.assertEqual(D.d_score_b([dataclasses.asdict(s)])["prec"], 0.25)

    def test_kernel_budget_truncates_support(self):
        from scoring.models import RetrievalSample, SupportSpan, TokenSpan
        toks = [TokenSpan(i, i + 1) for i in range(20)]
        s = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], 20, token_spans=toks,
                            support_spans=[SupportSpan(15, 20, "ev1")], budget_tokens=10)
        self.assertEqual(compute_score_b([s]).context_precision, 0)
        self.assertEqual(D.d_score_b([dataclasses.asdict(s)])["prec"], 0)
        s2 = dataclasses.replace(s, budget_tokens=None)
        self.assertEqual(compute_score_b([s2]).context_precision, 0.25)
