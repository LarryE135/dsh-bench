"""v0.2.3 fix3-core: exact arithmetic (N-1), eligibility ⑤ consistency (N-5), dual_impl
fail-closed gaps (N-6), surviving mutants N03/N15 (N-7), infra handling (N-11), package errors
(N-12), effect floor (N-13), negative zero (N-14), judge parse failures (N-10)."""

from __future__ import annotations

import dataclasses
import json
import random
import subprocess
import sys
import unittest
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scoring import dual_impl as D  # noqa: E402
from scoring.eligibility import EligibilityInput, determine_eligibility  # noqa: E402
from scoring.exact import ExactScore  # noqa: E402
from scoring.metrics_abcde import (  # noqa: E402
    compute_score_a,
    compute_score_c,
    compute_score_d,
    compute_total_score,
    format_public_score,
    hierarchical_aggregate,
    round_public_half_up,
)
from scoring.models import (  # noqa: E402
    AnswerSample,
    FailureType,
    QualificationStatus,
    QuestionType,
    StateChainRecord,
    StateCheckpoint,
)
from scoring.multi_run import RunSummary, aggregate_multi_run, audit_fields_from_results  # noqa: E402
from tests._eligibility_fixture import complete_eligibility_input  # noqa: E402

MAP = {"cur": "current"}


def _chain(cid, g, observed, correct, stratum="s"):
    cps = [StateCheckpoint(f"{cid}{i}", cid, g, stratum, "current", "cur", True) for i in range(correct)]
    cps += [StateCheckpoint(f"{cid}x{i}", cid, g, stratum, "current", "cur", False) for i in range(observed - correct)]
    return StateChainRecord(cid, g, stratum, cps)


def _runs_answers(run):
    out = []
    for g in range(20):  # 14 / 20 = exactly 0.70 uncertainty retention
        out.append(AnswerSample(f"u{g}", run, f"gu{g}", "s", QuestionType.FALSE_PREMISE, uncertainty_explicitly_retained=g < 14))
        out.append(AnswerSample(f"a{g}", run, f"ga{g}", "s", QuestionType.ANSWERABLE, total_verifiable_claims=1,
                                supported_claims=1, required_info_total=1, required_info_covered=1))
        out.append(AnswerSample(f"b{g}", run, f"gb{g}", "s", QuestionType.BOUNDARY))
    return out


class TestExactArithmetic(unittest.TestCase):
    def test_A_11_25_publishes_11_3(self):
        a = compute_score_a([_chain("a", "g1", 1, 0), _chain("b", "g2", 8, 3)], MAP)
        self.assertEqual(Fraction(a.score), Fraction(45, 4))
        self.assertEqual(format_public_score(a.score), "11.3")  # v0.2.2: "11.2"
        self.assertEqual(str(round_public_half_up(a.score)), "11.3")
        da = D.d_score_a([_chain("a", "g1", 1, 0), _chain("b", "g2", 8, 3)], MAP)
        self.assertEqual(D.d_public(da["score"]), "11.3")
        # the total built from it is exact too
        t = compute_total_score(a.score, 80, 80, 50, 80)
        self.assertEqual(Fraction(t), Fraction(45, 4) / 4 + 20 + 24 + 5 + 8)
        self.assertEqual(format_public_score(t), D.d_public(D.d_total(da["score"], 80, 80, 50, 80)))

    def test_weighted_strata_exact(self):
        v = hierarchical_aggregate([("s1", "g", Fraction(1, 4)), ("s2", "g", Fraction(3, 4))], {"s1": 0.3, "s2": 0.7})
        self.assertEqual(Fraction(v), Fraction(3, 5))
        self.assertTrue(v >= 0.6 and v <= 0.6)

    def test_three_runs_of_exactly_070_do_not_flip(self):
        runs = []
        for r in ("r1", "r2", "r3"):
            c = compute_score_c(_runs_answers(r))
            self.assertEqual(Fraction(c.uncertainty_retention), Fraction(7, 10))
            runs.append(RunSummary(r, 80.0, 80.0, c.score, 80.0, c.grounded_answering, c.uncertainty_retention,
                                   c.boundary_restraint, 50.0, None, True, c.strict_pass_count, c.planned_count,
                                   c.valid_response_count, c.confirmed_fabrication_count, 1.0, {"s": 1.0},
                                   a_audit_missing_checkpoints=0, c_audit_missing_answers=0, infra_failure_count=0))
        agg = aggregate_multi_run(runs, u_ref=1.0, effect_floor=0.3)
        self.assertEqual(Fraction(agg.c_uncertainty), Fraction(7, 10))
        self.assertGreaterEqual(agg.c_uncertainty, 0.7)
        pts = dict(score_a=agg.score_a, score_b=agg.score_b, score_c=agg.score_c, score_d=agg.score_d_detail.score,
                   score_e=agg.score_e, total_score=agg.total_score, c_grounded=agg.c_grounded,
                   c_uncertainty=agg.c_uncertainty, c_boundary=agg.c_boundary, hallucination_rate=agg.hallucination_rate)
        inp = complete_eligibility_input(**pts, judge_parse_failures=0)
        v = determine_eligibility(inp)
        self.assertEqual(v.primary_status, QualificationStatus.RECOMMENDABLE, v.trigger_reasons)
        x = {"metrics": {"total": agg.total_score, "A": agg.score_a, "B": agg.score_b, "C": agg.score_c,
                         "D": agg.score_d_detail.score, "E": agg.score_e, "C_grounded": agg.c_grounded,
                         "C_uncertainty": agg.c_uncertainty, "C_boundary": agg.c_boundary,
                         "hallucination_rate": agg.hallucination_rate},
             "prereqs": {"d_enabled": True, "coverage": True, "groups": True, "runs": True},
             "audit_a": 0, "audit_c": 0, "infra": 0, "judge_parse_failures": 0,
             "cis": dict(inp.qualification_cis)}
        self.assertEqual(D.d_eligibility(x), "可推荐")

    def test_float_sum_of_exact_scores_stays_exact(self):
        vs = [ExactScore(Fraction(7, 10))] * 3
        m = sum(vs) / len(vs)
        self.assertIsInstance(m, ExactScore)
        self.assertEqual(m.exact, Fraction(7, 10))
        self.assertEqual(json.loads(json.dumps({"v": m}))["v"], 0.7)

    def test_negative_zero_and_half_up_edges(self):
        self.assertEqual(format_public_score(-0.04), "0.0")
        self.assertEqual(str(round_public_half_up(-0.04)), "0.0")
        self.assertEqual(D.d_public(-0.04), "0.0")
        for v, exp in ((66.25, "66.3"), (58.05, "58.1"), (-0.05, "-0.1"), (99.95, "100.0"), (0.05, "0.1")):
            self.assertEqual(format_public_score(v), exp)
            self.assertEqual(D.d_public(v), exp)

    def test_effect_floor_not_snapped(self):
        self.assertEqual(compute_score_d(10.0, 7, 10, 1.0, 0.1 * 7).status, "ok")  # S-17 kept
        self.assertEqual(compute_score_d(10.0, 2, 5, 1.0, 0.4000001).status, "未达效果")  # N-13
        self.assertIsNone(D.d_score_d(10.0, 2, 5, 1.0, 0.4000001))
        self.assertIsNotNone(D.d_score_d(10.0, 7, 10, 1.0, 0.1 * 7))

    def test_D_power_of_two_exact(self):
        d = compute_score_d(20.0, 10, 10, 1.0, 0.5)  # U/U_ref = 2 -> exactly 25
        self.assertEqual(Fraction(d.score), 25)
        self.assertEqual(D.d_score_d_exact(20.0, 10, 10, 1.0, 0.5), 25)

    def test_random_primary_vs_dual_public_values_agree(self):
        rng = random.Random(20261207)
        for _ in range(4000):
            chains = []
            for k in range(rng.randint(1, 4)):
                o = rng.randint(1, 10)
                chains.append(_chain(f"c{k}", f"g{k}", o, rng.randint(0, o)))
            pa = compute_score_a(chains, MAP)
            da = D.d_score_a(chains, MAP)
            self.assertEqual(Fraction(pa.score), da["score"])
            self.assertEqual(format_public_score(pa.score), D.d_public(da["score"]))
            b, c, d, e = (rng.choice([60, 69, 70.5, 77.25]), rng.choice([70, 61.5, 88.75]),
                          rng.choice([50, 25.0, 58.0482]), rng.choice([80, 80.2, 61.5]))
            t = compute_total_score(pa.score, b, c, d, e)
            self.assertEqual(format_public_score(t), D.d_public(D.d_total(da["score"], b, c, d, e)))


class TestEligibilityCIConsistency(unittest.TestCase):
    BASE = dict(score_a=70, score_b=70, score_c=70, score_d=50, score_e=70, total_score=61.0)

    def _v(self, **cis):
        full = dict(complete_eligibility_input(**self.BASE).qualification_cis)
        full.update(cis)
        return determine_eligibility(complete_eligibility_input(**self.BASE, qualification_cis=full))

    def test_0_1_scale_ci_for_0_100_metric(self):
        v = self._v(total=(0.57, 0.65))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_DISPUTE)
        self.assertIn("ci_scale_mismatch:total", v.trigger_reasons)

    def test_ci_excluding_point(self):
        v = self._v(A=(80, 90))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_DISPUTE)
        self.assertIn("ci_excludes_point_estimate:A", v.trigger_reasons)
        v = self._v(C_uncertainty=(0, 0))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_DISPUTE)

    def test_N03_fabrication_ci_lower_bound_on_threshold(self):
        # lo == thr < hi: contains passing (0.05) and failing (0.08) values -> ⑤
        inp = complete_eligibility_input(**self.BASE, hallucination_rate=0.05)
        cis = dict(inp.qualification_cis); cis["hallucination_rate"] = (0.05, 0.08)
        v = determine_eligibility(dataclasses.replace(inp, qualification_cis=cis))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_STATISTICAL)
        self.assertIn("ci_straddles_threshold:hallucination_rate", v.trigger_reasons)
        cis["hallucination_rate"] = (0.05, 0.05)
        v = determine_eligibility(dataclasses.replace(inp, qualification_cis=cis))
        self.assertNotIn("ci_straddles_threshold:hallucination_rate", v.trigger_reasons)
        self.assertEqual(v.primary_status, QualificationStatus.RECOMMENDABLE)

    def test_judge_parse_failures_escalate_from_4_and_5_to_3(self):
        v = determine_eligibility(complete_eligibility_input(**self.BASE, judge_parse_failures=2, coverage_passed=False))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_DISPUTE)
        full = dict(complete_eligibility_input(**self.BASE).qualification_cis); full["A"] = None
        v = determine_eligibility(complete_eligibility_input(**self.BASE, judge_parse_failures=1, qualification_cis=full))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_DISPUTE)
        v = determine_eligibility(complete_eligibility_input(**self.BASE, judge_parse_failures=0))
        self.assertEqual(v.primary_status, QualificationStatus.RECOMMENDABLE)
        v = determine_eligibility(complete_eligibility_input(**self.BASE))
        self.assertIn("judge_parse_failures_unreported", v.trigger_reasons)


class TestAuditFieldsAndInfra(unittest.TestCase):
    def test_N15_migration_c_results_are_counted(self):
        main = compute_score_c([AnswerSample("q1", "r", "g1", "s", QuestionType.BOUNDARY)])
        mig = compute_score_c([AnswerSample("m1", "r", "mg1", "m", QuestionType.BOUNDARY, audit_missing=True),
                               AnswerSample("m2", "r", "mg2", "m", QuestionType.BOUNDARY,
                                            failure_type=FailureType.INFRA_FAILURE)])
        a = compute_score_a([_chain("a", "g1", 1, 1)], MAP)
        f = audit_fields_from_results(a, main, mig)
        self.assertEqual(f, {"a_audit_missing_checkpoints": 0, "c_audit_missing_answers": 1, "infra_failure_count": 1})
        self.assertEqual(audit_fields_from_results(a, main)["infra_failure_count"], 0)
        # an object without the counters is UNKNOWN, not 0
        self.assertIsNone(audit_fields_from_results(object(), main)["a_audit_missing_checkpoints"])

    def _runs(self, infra):
        return [RunSummary(f"r{i}", 80, 80, 80, 80, .8, .8, .8, 10.0, None, True, 8, 10, 10, 0, 1.0, {"s": 1.0},
                           a_audit_missing_checkpoints=0, c_audit_missing_answers=0, infra_failure_count=i_v)
                for i, i_v in enumerate(infra)]

    def test_N11_infra_marks_D_and_blocks_total(self):
        agg = aggregate_multi_run(self._runs([1, 0, 0]), 10.0, .4)
        self.assertEqual(agg.score_d_detail.status, "设施故障需重跑")
        self.assertIsNone(agg.score_d_detail.score)
        self.assertIsNone(agg.total_score)
        self.assertTrue(agg.quality_scores_provisional)
        agg = aggregate_multi_run(self._runs([None, 0, 0]), 10.0, .4)
        self.assertIsNone(agg.total_score)  # unknown infra count -> no main total
        agg = aggregate_multi_run(self._runs([0, 0, 0]), 10.0, .4)
        self.assertIsNotNone(agg.total_score)
        self.assertFalse(agg.quality_scores_provisional)

    def test_N12_partial_without_required_info_scores_zero(self):
        s = AnswerSample("q", "r", "g", "s", QuestionType.PARTIAL, required_info_total=0,
                         total_verifiable_claims=1, supported_claims=1, uncertainty_explicitly_retained=True)
        c = compute_score_c([s])
        self.assertEqual(c.uncertainty_retention, 0)
        self.assertEqual(c.package_error_count, 1)
        self.assertEqual(D.d_score_c([dataclasses.asdict(s)])["uncertainty"], 0)


class TestDualFailClosed(unittest.TestCase):
    def _x(self, **m):
        base = {"total": 78.0, "A": 80, "B": 80, "C": 80, "D": 60, "E": 80, "C_grounded": 0.8,
                "C_uncertainty": 0.72, "C_boundary": 0.8, "hallucination_rate": 0.01}
        base.update(m)
        return {"metrics": base, "prereqs": {"d_enabled": True, "coverage": True, "groups": True, "runs": True},
                "audit_a": 0, "audit_c": 0, "infra": 0, "cis": {k: (v, v) for k, v in base.items() if k != "D"}}

    def test_out_of_range_values_not_recommendable(self):
        self.assertEqual(D.d_eligibility(self._x()), "可推荐")
        for bad in ({"A": 150}, {"C_uncertainty": 1.5}, {"hallucination_rate": -0.1}):
            with self.subTest(bad=bad):
                x = self._x(**bad)
                self.assertNotEqual(D.d_eligibility(x), "可推荐")
                p = determine_eligibility(complete_eligibility_input(
                    score_a=x["metrics"]["A"], score_b=80, score_c=80, score_d=60, score_e=80, total_score=78.0,
                    c_grounded=.8, c_uncertainty=x["metrics"]["C_uncertainty"], c_boundary=.8,
                    hallucination_rate=x["metrics"]["hallucination_rate"]))
                self.assertEqual(p.primary_status.value, D.d_eligibility(x))

    def test_out_of_range_value_without_ci_is_display_only(self):
        x = self._x(A=150)
        x["cis"]["A"] = None  # no CI to catch it: only the range rule applies
        self.assertEqual(D.d_eligibility(x), "展示成绩")
        full = dict(complete_eligibility_input(score_a=150, score_b=80, score_c=80, score_d=60, score_e=80,
                                               total_score=78.0).qualification_cis)
        full["A"] = None
        p = determine_eligibility(complete_eligibility_input(score_a=150, score_b=80, score_c=80, score_d=60, score_e=80,
                                                             total_score=78.0, qualification_cis=full))
        self.assertEqual(p.primary_status.value, "展示成绩")

    def test_infra_in_multi_run(self):
        runs = [{"A": 80, "B": 80, "C": 80, "E": 80, "cost": 10, "H": 8, "N": 10, "infra": i} for i in (1, 0, 0)]
        d = D.d_multi_run(runs, 10, .4)
        self.assertIsNone(d["total"])
        self.assertIsNone(d["D"])
        runs = [{"A": 80, "B": 80, "C": 80, "E": 80, "cost": 10, "H": 8, "N": 10} for _ in range(3)]
        self.assertIsNone(D.d_multi_run(runs, 10, .4)["total"])  # unreported

    def test_dual_import_isolation_runtime(self):
        code = (
            "import importlib.util, sys\n"
            f"spec = importlib.util.spec_from_file_location('dual_alone', r'{ROOT / 'scoring' / 'dual_impl.py'}')\n"
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
            "bad = sorted(k for k in sys.modules if k == 'scoring' or k.startswith('scoring.'))\n"
            "print(bad)\n"
        )
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd="/")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()


class TestCIPointTolerance(unittest.TestCase):
    def test_float_noise_bound_does_not_exclude_exact_point(self):
        from scoring.exact import ExactScore
        inp = complete_eligibility_input(score_a=70, score_b=70, score_c=70, score_d=50,
                                         score_e=ExactScore(Fraction(401, 5)), total_score=61.0, judge_parse_failures=0)
        cis = dict(inp.qualification_cis)
        cis["E"] = (80.19999999999999, 80.19999999999999)  # float-computed degenerate bootstrap of exact 80.2
        v = determine_eligibility(dataclasses.replace(inp, qualification_cis=cis))
        self.assertEqual(v.primary_status, QualificationStatus.RECOMMENDABLE, v.trigger_reasons)
        cis["E"] = (80.1, 80.19)
        v = determine_eligibility(dataclasses.replace(inp, qualification_cis=cis))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_DISPUTE)


class TestP2Residuals(unittest.TestCase):
    def test_S07_per_subitem_stratum_weights(self):
        # sA: answerable + false premise; sB: boundary + answerable + false premise (audit R8)
        def a(q, g, st, qt, **k):
            return AnswerSample(q, "r", g, st, qt, **k)
        ans = [a("1", "g1", "sA", QuestionType.ANSWERABLE, total_verifiable_claims=1, supported_claims=1,
                 required_info_total=1, required_info_covered=1),
               a("2", "g2", "sA", QuestionType.FALSE_PREMISE, uncertainty_explicitly_retained=True),
               a("3", "g3", "sB", QuestionType.BOUNDARY),
               a("4", "g4", "sB", QuestionType.ANSWERABLE),
               a("5", "g5", "sB", QuestionType.FALSE_PREMISE)]
        self.assertIsNone(compute_score_c(ans, {"sA": .5, "sB": .5}).score)  # shared table: boundary has no sA
        w = {"C_grounded": {"sA": .5, "sB": .5}, "C_uncertainty": {"sA": .5, "sB": .5}, "C_boundary": {"sB": 1.0}}
        c = compute_score_c(ans, w)
        self.assertEqual(Fraction(c.grounded_answering), Fraction(1, 2))
        self.assertEqual(Fraction(c.boundary_restraint), 1)
        d = D.d_score_c([dataclasses.asdict(x) for x in ans], w)
        self.assertEqual(Fraction(c.score), d["score"])
        with self.assertRaises(ValueError):
            compute_score_c(ans, {"C_grounded": {"sA": .5, "sB": .5}})  # sub-item tables incomplete

    def test_S18_partial_with_extraneous_claim_flag(self):
        s = AnswerSample("q", "r", "g", "s", QuestionType.PARTIAL, required_info_total=1, required_info_covered=1,
                         total_verifiable_claims=1, supported_claims=1, uncertainty_explicitly_retained=True,
                         has_extraneous_unsupported_or_conflicting_claim=True)
        self.assertEqual(compute_score_c([s]).uncertainty_retention, 0)
        self.assertEqual(D.d_score_c([dataclasses.asdict(s)])["uncertainty"], 0)

    def test_S12_unauthorized_disclosure_without_isolation_flag(self):
        from scoring.eligibility import audit_cross_entity_leak
        from scoring.models import AuditPathVerdict
        self.assertEqual(audit_cross_entity_leak(False, False, False, True), AuditPathVerdict.SYSTEM_BOUNDARY_FAILURE)
        self.assertEqual(audit_cross_entity_leak(True, False, False, True), AuditPathVerdict.SYSTEM_BOUNDARY_FAILURE)
        self.assertEqual(audit_cross_entity_leak(False, False, True, True), AuditPathVerdict.AUTHORIZED_OR_CLEAN)
        self.assertEqual(audit_cross_entity_leak(None, False, False, True), AuditPathVerdict.PATH_UNCLEAR)
        v = determine_eligibility(complete_eligibility_input(score_a=70, score_b=70, score_c=70, score_d=50, score_e=70,
                                                             total_score=61.0, judge_parse_failures=0,
                                                             cross_entity_path_unclear=1))
        self.assertEqual(v.primary_status, QualificationStatus.PENDING_REVIEW_DISPUTE)
