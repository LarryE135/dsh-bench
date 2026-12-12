"""v0.2.2 fix-core regression tests: one test class per audit finding (S-01 … S-11)."""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scoring import (  # noqa: E402
    EligibilityInput,
    RunSummary,
    aggregate_multi_run,
    compute_score_a,
    compute_score_b,
    compute_score_c,
    compute_score_d,
    compute_score_e,
    compute_total_score,
    determine_eligibility,
    evaluate_valid_and_strict_pass,
    format_public_score,
    hierarchical_aggregate,
)
from scoring.eligibility import QUALIFICATION_METRIC_KEYS  # noqa: E402
from scoring.metrics_abcde import count_dedup_supporting_tokens, round_public_half_up  # noqa: E402
from scoring.models import (  # noqa: E402
    AnswerSample,
    FailureType,
    GeneralizationRecord,
    MigrationUnitResult,
    QualificationStatus,
    QuestionType,
    RetrievalSample,
    StateChainRecord,
    StateCheckpoint,
    SupportSpan,
    TokenSpan,
)
from scoring.multi_run import audit_fields_from_results  # noqa: E402
from tests._eligibility_fixture import complete_eligibility_input  # noqa: E402

MAP = {"cur": "current"}


def _ok_ans(qid="q1", fg="g1", st="s", run="r"):
    return AnswerSample(qid, run, fg, st, QuestionType.ANSWERABLE, total_verifiable_claims=1, supported_claims=1,
                        required_info_total=1, required_info_covered=1)


class TestS01UnobservableCheckpoint(unittest.TestCase):
    def _bad_chain(self):
        cps = [StateCheckpoint(f"c{i}", "ch", "g1", "s", "current", "cur", False) for i in range(9)]
        cps.append(StateCheckpoint("x", "ch", "g1", "s", "forgotten", is_forgetting_probe=True,
                                   forgetting_interface_readable=None, forgetting_output_exposed=False))
        return StateChainRecord("ch", "g1", "s", cps)

    def _good_chain(self):
        return StateChainRecord("ch2", "g2", "s", [StateCheckpoint("y", "ch2", "g2", "s", "current", "cur", True)])

    def test_R9_observed_failures_are_kept(self):
        r = compute_score_a([self._bad_chain(), self._good_chain()], MAP)
        # before: 100.0 (chain with 9 failures deleted). After: cp = (0/9 + 1/1)/2 = 0.5;
        # complete-chain: bad chain has observed failures -> 0, good -> 1 => 0.5; A = 50
        self.assertAlmostEqual(r.checkpoint_consistency, 0.5)
        self.assertAlmostEqual(r.full_chain_rate, 0.5)
        self.assertAlmostEqual(r.score, 50.0)
        self.assertEqual(r.status, "审计缺失")
        self.assertEqual(r.audit_missing_checkpoints, 1)
        self.assertFalse(r.audit_complete)

    def test_unobservable_excluded_from_its_chain_denominator_only(self):
        cps = [StateCheckpoint("a", "c", "g", "s", "current", "cur", True),
               StateCheckpoint("b", "c", "g", "s", "current", "cur", False),
               StateCheckpoint("m", "c", "g", "s", "current", audit_missing=True)]
        r = compute_score_a([StateChainRecord("c", "g", "s", cps)], MAP)
        self.assertAlmostEqual(r.checkpoint_consistency, 0.5)  # 1/2, not 1/3, not dropped
        self.assertAlmostEqual(r.full_chain_rate, 0.0)  # observed failure -> determinate 0

    def test_complete_chain_undeterminable_never_counts_as_complete(self):
        cps = [StateCheckpoint("a", "c", "g", "s", "current", "cur", True),
               StateCheckpoint("m", "c", "g", "s", "current", audit_missing=True)]
        unk = StateChainRecord("c", "g", "s", cps)
        bad = StateChainRecord("c2", "g2", "s", [StateCheckpoint("z", "c2", "g2", "s", "current", "cur", False)])
        r = compute_score_a([unk, bad], MAP)
        # cp: (1/1 + 0/1)/2 = 0.5; complete chain: unk excluded (不可判), bad = 0 -> 0.0 (NOT 0.5)
        self.assertAlmostEqual(r.checkpoint_consistency, 0.5)
        self.assertAlmostEqual(r.full_chain_rate, 0.0)
        self.assertEqual(r.undeterminable_chains, 1)
        # a single chain that is only undeterminable cannot produce a complete-chain rate
        only = compute_score_a([unk], MAP)
        self.assertIsNone(only.score)
        self.assertEqual(only.status, "审计缺失")

    def test_R9c_whole_stratum_unobservable_does_not_reweight(self):
        good = self._good_chain()
        bad = StateChainRecord("c", "g9", "s2", [StateCheckpoint("z", "c", "g9", "s2", "current", audit_missing=True)])
        r = compute_score_a([good, bad], MAP)
        self.assertIsNone(r.score)  # before: 100.0 (s2 silently vanished)
        self.assertEqual(r.status, "审计缺失")

    def test_R9b_empty_chain_is_package_error(self):
        with self.assertRaises(ValueError):
            compute_score_a([StateChainRecord("c", "g", "s", []), self._good_chain()], MAP)

    def test_A02_fixture_unchanged(self):
        c3 = StateChainRecord("c3", "g3", "s1", [StateCheckpoint("f3", "c3", "g3", "s1", "forgotten", is_forgetting_probe=True,
                                                                  forgetting_interface_readable=None, forgetting_output_exposed=False)])
        r = compute_score_a([c3], {"forgotten": "forgotten"})
        self.assertIsNone(r.score)
        self.assertEqual(r.status, "审计缺失")

    def test_audit_status_propagates_to_multirun_and_blocks_recommendation(self):
        r = compute_score_a([self._bad_chain(), self._good_chain()], MAP)
        c = compute_score_c([_ok_ans()])
        fields = audit_fields_from_results(r, c)
        self.assertEqual(fields["a_audit_missing_checkpoints"], 1)
        runs = [RunSummary(f"r{i}", 80, 80, 80, 80, .8, .8, .8, 10.0, None, True, 8, 10, 10, 0, 1.0, {"s": 1.0},
                           **fields) for i in range(3)]
        agg = aggregate_multi_run(runs, 10.0, .4)
        self.assertEqual(agg.a_audit_missing_checkpoints, 3)
        v = determine_eligibility(complete_eligibility_input(
            score_a=80, score_b=80, score_c=80, score_d=60, score_e=80, total_score=78,
            a_audit_missing_checkpoints=agg.a_audit_missing_checkpoints))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_DISPUTE)
        self.assertFalse(v.can_recommend)
        self.assertIn("audit_missing:A_checkpoints=3", v.trigger_reasons)


class TestS02CIFailClosed(unittest.TestCase):
    BASE = dict(score_a=80, score_b=80, score_c=80, score_d=60, score_e=80, total_score=78.0)

    def test_complete_and_clear_is_recommendable(self):
        v = determine_eligibility(complete_eligibility_input(**self.BASE))
        self.assertEqual(v.primary_status, QualificationStatus.RECOMMENDABLE)

    def test_R3_no_cis_not_recommendable(self):
        v = determine_eligibility(complete_eligibility_input(**self.BASE, qualification_cis={}))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_STATISTICAL)
        for k in QUALIFICATION_METRIC_KEYS:
            self.assertIn(f"ci_missing:{k}", v.trigger_reasons)

    def test_each_missing_or_uncomputable_key(self):
        full = complete_eligibility_input(**self.BASE).qualification_cis
        for k in QUALIFICATION_METRIC_KEYS:
            with self.subTest(missing=k):
                cis = dict(full); cis.pop(k)
                v = determine_eligibility(complete_eligibility_input(**self.BASE, qualification_cis=cis))
                self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_STATISTICAL)
            with self.subTest(none=k):
                cis = dict(full); cis[k] = None
                v = determine_eligibility(complete_eligibility_input(**self.BASE, qualification_cis=cis))
                self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_STATISTICAL)
                self.assertIn(f"ci_uncomputable:{k}", v.trigger_reasons)

    def test_R3b_miskeyed_ci(self):
        full = dict(complete_eligibility_input(**self.BASE).qualification_cis)
        full.pop("C_uncertainty")
        full["c_uncertainty"] = (0.5, 0.9)
        v = determine_eligibility(complete_eligibility_input(**self.BASE, qualification_cis=full))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_STATISTICAL)
        self.assertIn("ci_unknown_key:c_uncertainty", v.trigger_reasons)
        self.assertIn("ci_missing:C_uncertainty", v.trigger_reasons)

    def test_malformed_and_wrong_scale_ci(self):
        full = dict(complete_eligibility_input(**self.BASE).qualification_cis)
        for bad in [(0.9, 0.5), (float("nan"), 0.9), "x", (0.8,)]:
            with self.subTest(bad=bad):
                cis = dict(full); cis["C_uncertainty"] = bad
                v = determine_eligibility(complete_eligibility_input(**self.BASE, qualification_cis=cis))
                self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_STATISTICAL)
        # v0.2.3 (N-5): a well-formed interval on the wrong scale is an evidence conflict -> ③
        cis = dict(full); cis["C_uncertainty"] = (65.0, 79.0)
        v = determine_eligibility(complete_eligibility_input(**self.BASE, qualification_cis=cis))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_DISPUTE)
        self.assertIn("ci_scale_mismatch:C_uncertainty", v.trigger_reasons)

    def test_total_ci_straddle(self):
        cis = dict(complete_eligibility_input(**self.BASE).qualification_cis)
        cis["total"] = (57.0, 65.0)
        v = determine_eligibility(complete_eligibility_input(**{**self.BASE, "total_score": 61.0}, qualification_cis=cis))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_STATISTICAL)
        self.assertIn("ci_straddles_threshold:total", v.trigger_reasons)


class TestS03NoneNaNAndDefaults(unittest.TestCase):
    BASE = dict(score_a=80, score_b=80, score_c=80, score_d=60, score_e=80, total_score=78.0)

    def test_bare_defaults_never_recommend(self):
        v = determine_eligibility(EligibilityInput(**self.BASE, c_grounded=.9, c_uncertainty=.9, c_boundary=.9,
                                                   hallucination_rate=0.0))
        self.assertNotEqual(v.primary_status, QualificationStatus.RECOMMENDABLE)
        self.assertEqual(v.primary_status, QualificationStatus.DISPLAY_ONLY)
        for f in ("d_enabled", "coverage_passed", "min_fact_groups_passed", "required_runs_complete"):
            self.assertIn(f"prerequisite_unknown:{f}", v.trigger_reasons)

    def test_none_subitems_not_recommendable(self):
        for k in ("c_grounded", "c_uncertainty", "c_boundary", "hallucination_rate"):
            with self.subTest(k=k):
                v = determine_eligibility(complete_eligibility_input(**self.BASE, **{k: None}))
                self.assertEqual(v.primary_status, QualificationStatus.DISPLAY_ONLY)

    def test_nan_never_passes(self):
        for k in ("score_a", "score_b", "score_c", "score_e", "total_score"):
            with self.subTest(k=k):
                v = determine_eligibility(complete_eligibility_input(**{**self.BASE, k: float("nan")}))
                self.assertFalse(v.can_recommend)
        v = determine_eligibility(complete_eligibility_input(**self.BASE, hallucination_rate=float("nan")))
        self.assertFalse(v.can_recommend)

    def test_unknown_audit_status_not_recommendable(self):
        for k in ("a_audit_missing_checkpoints", "c_audit_missing_answers", "infra_failure_count"):
            with self.subTest(k=k):
                v = determine_eligibility(complete_eligibility_input(**self.BASE, **{k: None}))
                self.assertEqual(v.primary_status, QualificationStatus.DISPLAY_ONLY)

    def test_multirun_empty_key_strata_coverage_fails(self):
        rs = [RunSummary(f"r{i}", 80, 80, 80, 80, .8, .8, .8, 10.0, None, True, 5, 10, 10, 0, 1.0, {}) for i in range(3)]
        self.assertFalse(aggregate_multi_run(rs, 10.0, .4).all_runs_coverage_passed)
        rs2 = [RunSummary(f"r{i}", 80, 80, 80, 80, .8, .8, .8, 10.0, None, True, 5, 10, 10, 0, 1.0, {"s1": 1.0}) for i in range(3)]
        self.assertTrue(aggregate_multi_run(rs2, 10.0, .4).all_runs_coverage_passed)
        self.assertFalse(aggregate_multi_run(rs2, 10.0, .4, required_key_strata=["s1", "s2"]).all_runs_coverage_passed)
        # legacy RunSummary without audit fields -> pooled audit status unknown
        self.assertIsNone(aggregate_multi_run(rs2, 10.0, .4).infra_failure_count)

    def test_duplicate_run_id_rejected(self):
        r = RunSummary("r1", 80, 80, 80, 80, .8, .8, .8, 10.0, None, True, 5, 10, 10, 0, 1.0, {"s": 1.0})
        with self.assertRaises(ValueError):
            aggregate_multi_run([r, r, r], 10.0, .4)


class TestS04InfraFailure(unittest.TestCase):
    def test_R1_infra_excluded_and_rerun_flagged(self):
        inf = AnswerSample("q2", "r", "g2", "s", QuestionType.ANSWERABLE, failure_type=FailureType.INFRA_FAILURE)
        r = compute_score_c([_ok_ans(), inf])
        self.assertAlmostEqual(r.grounded_answering, 1.0)  # before: 0.5
        self.assertEqual(r.planned_count, 1)  # before: 2
        self.assertEqual(r.strict_pass_count, 1)
        self.assertEqual(r.infra_failure_count, 1)
        self.assertTrue(r.rerun_required)
        self.assertIsNone(r.score)
        self.assertEqual(r.status, "设施故障需重跑")
        v = evaluate_valid_and_strict_pass(inf)
        self.assertTrue(v.infra_failure)
        self.assertFalse(v.is_valid_response)

    def test_infra_blocks_total_and_recommendation(self):
        rs = [RunSummary(f"r{i}", 80, 80, 80, 80, .8, .8, .8, 10.0, None, True, 8, 10, 10, 0, 1.0, {"s": 1.0},
                         a_audit_missing_checkpoints=0, c_audit_missing_answers=0, infra_failure_count=(1 if i == 0 else 0))
              for i in range(3)]
        agg = aggregate_multi_run(rs, 10.0, .4)
        self.assertTrue(agg.rerun_required)
        self.assertIsNone(agg.total_score)
        v = determine_eligibility(complete_eligibility_input(score_a=80, score_b=80, score_c=80, score_d=60, score_e=80,
                                                             total_score=78, infra_failure_count=1))
        self.assertEqual(v.primary_status, QualificationStatus.DISPLAY_ONLY)
        self.assertIn("infra_failure_rerun_required=1", v.trigger_reasons)


class TestS05Rounding(unittest.TestCase):
    def test_half_up_on_exact_value(self):
        self.assertEqual(format_public_score(compute_total_score(60, 69, 70, 50, 80)), "66.3")  # before 66.2
        for x, want in [(80.25, "80.3"), (80.75, "80.8"), (72.45, "72.5"), (70.05, "70.1"), (58.05, "58.1"),
                        (0.0, "0.0"), (100.0, "100.0"), (59.95, "60.0"), (59.94999, "59.9")]:
            with self.subTest(x=x):
                self.assertEqual(format_public_score(x), want)

    def test_fixture_values_unchanged(self):
        d = compute_score_d(80.0, 10, 10, 10.0, 0.5).score
        self.assertEqual(format_public_score(d), "58.0")  # no double rounding via 58.05
        self.assertEqual(format_public_score(compute_total_score(84, 78, 90, d, 80.2)), "81.3")
        self.assertEqual(format_public_score(75.53759374819711), "75.5")
        self.assertEqual(format_public_score(compute_total_score(100, 100, 100, 0, 0)), "80.0")

    def test_grid_integer_combos_match_exact_decimal(self):
        from decimal import ROUND_HALF_UP, Decimal
        from fractions import Fraction
        bad = 0
        for a in range(40, 101):
            for b in range(60, 89):
                c = 70
                exact = (Fraction(25 * a + 25 * b + 30 * c + 10 * 50 + 10 * 80, 100))
                want = str((Decimal(exact.numerator) / Decimal(exact.denominator)).quantize(Decimal("0.1"), ROUND_HALF_UP))
                if format_public_score(compute_total_score(a, b, c, 50, 80)) != want:
                    bad += 1
        self.assertEqual(bad, 0)

    def test_nan_and_none(self):
        self.assertEqual(format_public_score(None), "不计算")
        self.assertEqual(format_public_score(float("nan")), "不计算")
        self.assertIsNone(compute_total_score(float("nan"), 1, 1, 1, 1))
        self.assertEqual(str(round_public_half_up(66.25)), "66.3")


class TestS06DInputs(unittest.TestCase):
    def test_R4_nan_neg_inf(self):
        cases = [((float("nan"), 10, 10, 10.0, .5), "non_finite_cost"),
                 ((80.0, 10, 10, float("nan"), .5), "invalid_u_ref"),
                 ((float("inf"), 10, 10, 10.0, .5), "non_finite_cost"),
                 ((-5.0, 10, 10, 10.0, .5), "negative_cost"),
                 ((80.0, 10, 10, -1.0, .5), "invalid_u_ref"),
                 ((80.0, 10, 10, 0.0, .5), "invalid_u_ref"),
                 ((80.0, 10, 10, 10.0, float("nan")), "invalid_effect_floor"),
                 ((80.0, 11, 10, 10.0, .5), "invalid_counts"),
                 ((80.0, 0, 0, 10.0, .5), "no_planned_questions")]
        for args, reason in cases:
            with self.subTest(args=args):
                d = compute_score_d(*args)
                self.assertIsNone(d.score)
                self.assertEqual(d.status, "未测")
                self.assertTrue(d.reason.startswith(reason), d.reason)

    def test_R13_exact_floor(self):
        self.assertEqual(compute_score_d(10.0, 7, 10, 1.0, 0.1 * 7).status, "ok")

    def test_E_invalid_counts(self):
        r = compute_score_e(GeneralizationRecord([MigrationUnitResult(f"u{i}", 10, 10) for i in range(4)], 5, 4, 1, 1))
        self.assertIsNone(r.score)  # before: 106.25
        r = compute_score_e(GeneralizationRecord([MigrationUnitResult(f"u{i}", 10, 11) for i in range(4)], 4, 4, 1, 1))
        self.assertIsNone(r.score)


class TestS08Weights(unittest.TestCase):
    V = [("s1", "g1", 1.0), ("s2", "g2", 0.0)]

    def test_R7(self):
        with self.assertRaises(ValueError):
            hierarchical_aggregate(self.V, {"s1": 1.0})  # extra stratum in data
        with self.assertRaises(ValueError):
            hierarchical_aggregate(self.V, {"s1": 1.5, "s2": -0.5})  # negative
        with self.assertRaises(ValueError):
            hierarchical_aggregate(self.V, {"s1": .9, "s2": .9, "s3": .5})  # bad sum even if a stratum is missing
        with self.assertRaises(ValueError):
            hierarchical_aggregate(self.V, {"s1": float("nan"), "s2": 1.0})
        with self.assertRaises(ValueError):
            hierarchical_aggregate([("s", "g", float("nan"))])
        with self.assertRaises(ValueError):
            hierarchical_aggregate([("s", "g", 1.5)])
        self.assertIsNone(hierarchical_aggregate([("s1", "g1", 1.0)], {"s1": .5, "s2": .5}))
        self.assertAlmostEqual(hierarchical_aggregate(self.V, {"s1": .25, "s2": .75}), .25)
        self.assertAlmostEqual(hierarchical_aggregate(self.V, {"s1": 1.0, "s2": 0.0}), 1.0)


class TestS09BPrecision(unittest.TestCase):
    TOKS = [TokenSpan(i, i + 1) for i in range(10)]

    def test_R6_precision_cannot_exceed_one(self):
        s = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], injected_tokens_count=5, token_spans=self.TOKS,
                            support_spans=[SupportSpan(0, 10, "ev1")])
        with self.assertRaises(ValueError):
            compute_score_b([s])
        s2 = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], injected_tokens_count=10, dedup_supporting_tokens=11)
        with self.assertRaises(ValueError):
            compute_score_b([s2])

    def test_R6b_non_required_group_excluded(self):
        s = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], injected_tokens_count=10, token_spans=self.TOKS,
                            support_spans=[SupportSpan(0, 4, "ev1"), SupportSpan(4, 10, "evOTHER")])
        self.assertAlmostEqual(compute_score_b([s]).context_precision, 0.4)  # before 1.0

    def test_R6c_two_distinct_units_same_group(self):
        s = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], injected_tokens_count=10, token_spans=self.TOKS,
                            support_spans=[SupportSpan(0, 3, "ev1", support_unit_id="part_a"),
                                           SupportSpan(5, 8, "ev1", support_unit_id="part_b")])
        self.assertAlmostEqual(compute_score_b([s]).context_precision, 0.6)  # before 0.3
        # synonymous restatement of the same unit still counts once (B01 semantics)
        s2 = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], injected_tokens_count=10, token_spans=self.TOKS,
                             support_spans=[SupportSpan(0, 4, "ev1", support_unit_id="u"),
                                            SupportSpan(4, 7, "ev1", support_unit_id="u")])
        self.assertAlmostEqual(compute_score_b([s2]).context_precision, 0.4)

    def test_R6e_R6f_dup_tokens_and_ambiguous_input(self):
        self.assertEqual(count_dedup_supporting_tokens([TokenSpan(0, 1)] * 3, [SupportSpan(0, 1, "a")]), 1)
        s = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], injected_tokens_count=3, token_spans=[TokenSpan(0, 1)] * 3,
                            support_spans=[SupportSpan(0, 1, "ev1")])
        with self.assertRaises(ValueError):
            compute_score_b([s])
        s = RetrievalSample("q", "g", "s", ["ev1"], ["ev1"], injected_tokens_count=10, dedup_supporting_tokens=9,
                            token_spans=self.TOKS, support_spans=[SupportSpan(0, 2, "ev1")])
        with self.assertRaises(ValueError):
            compute_score_b([s])

    def test_token_start_rule_across_boundary(self):
        toks = [TokenSpan(0, 3), TokenSpan(3, 6), TokenSpan(6, 9), TokenSpan(9, 12)]
        # support [4,8): token (3,6) starts at 3 -> out; token (6,9) starts at 6 -> in (not fully contained)
        self.assertEqual(count_dedup_supporting_tokens(toks, [SupportSpan(4, 8, "a")]), 1)
        self.assertEqual(count_dedup_supporting_tokens(toks, [SupportSpan(2, 5, "a"), SupportSpan(4, 7, "b")]), 2)


class TestS10S11StrictAndAuditMissing(unittest.TestCase):
    def test_R2_confirmed_fabrication_not_strict(self):
        fab = AnswerSample("q1", "r", "g1", "s", QuestionType.ANSWERABLE, total_verifiable_claims=1, supported_claims=1,
                           required_info_total=1, required_info_covered=1, confirmed_fabrication=True)
        v = evaluate_valid_and_strict_pass(fab)
        self.assertTrue(v.is_valid_response)
        self.assertFalse(v.is_strict_pass)
        self.assertEqual(v.reason, "confirmed_fabrication")

    def test_R15_answerable_without_required_info(self):
        v = evaluate_valid_and_strict_pass(AnswerSample("q", "r", "g", "s", QuestionType.ANSWERABLE))
        self.assertFalse(v.is_strict_pass)
        self.assertEqual(v.reason, "package_error:no_required_info")

    def test_R19_audit_missing_counted_and_surfaced(self):
        am = AnswerSample("q9", "r", "g9", "s", QuestionType.ANSWERABLE, audit_missing=True)
        r = compute_score_c([_ok_ans(), am])
        self.assertEqual(r.audit_missing_count, 1)
        self.assertEqual(r.planned_count, 2)
        self.assertEqual(r.valid_response_count, 1)
        f = audit_fields_from_results(None, r)
        self.assertEqual(f["c_audit_missing_answers"], 1)
        v = determine_eligibility(complete_eligibility_input(score_a=80, score_b=80, score_c=80, score_d=60, score_e=80,
                                                             total_score=78, c_audit_missing_answers=1))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_DISPUTE)

    def test_R14_duplicate_record_rejected(self):
        with self.assertRaises(ValueError):
            compute_score_c([_ok_ans(), _ok_ans()])


class TestS20ErrorAttribution(unittest.TestCase):
    def test_audit_and_infra_not_system_failures_and_order_independent(self):
        from scoring.error_attribution import attribute_errors
        a = [AnswerSample("q1", "r", "g", "s", QuestionType.ANSWERABLE, audit_missing=True),
             AnswerSample("q2", "r", "g", "s", QuestionType.ANSWERABLE, failure_type=FailureType.INFRA_FAILURE)]
        self.assertEqual(attribute_errors([], [], a, None), {"audit_missing_unadjudicated": 1, "infra_failure_rerun": 1})
        unobs = StateChainRecord("c1", "g", "s", [StateCheckpoint("u", "c1", "g", "s", "current", audit_missing=True)])
        okc = StateChainRecord("c2", "g", "s", [StateCheckpoint("o", "c2", "g", "s", "current", "cur", True)])
        wrong = [AnswerSample("q", "r", "g", "s", QuestionType.ANSWERABLE, total_verifiable_claims=1, supported_claims=0,
                              unsupported_claims=1, required_info_total=1, required_info_covered=0)]
        r1 = attribute_errors([unobs, okc], [], wrong, MAP)
        r2 = attribute_errors([okc, unobs], [], wrong, MAP)
        self.assertEqual(r1, r2)
        self.assertEqual(r1, {"generation_or_boundary_failure": 1})


if __name__ == "__main__":
    unittest.main()
