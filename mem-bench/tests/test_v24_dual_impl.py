"""v0.2.2 (S-13/S-14): primary kernel vs independent dual implementation.

1. Randomised property tests (fixed seeds) on hierarchical aggregation, A, B token-span
   precision, C (harmonic mean & zero rules, strict pass), D, E P25, total + public rounding,
   M01-style multi-run pooling, eligibility order and the §3.3 bootstrap CI ranks.
2. Every §6 fixture with a numeric / status expectation recomputed by the dual implementation
   and compared to both the rubric's literal expectation and the primary kernel.
"""

from __future__ import annotations

import dataclasses
import math
import random
import sys
import unittest
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scoring import (  # noqa: E402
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
    nearest_rank_p25,
    stratified_cluster_bootstrap,
)
from scoring import dual_impl as D  # noqa: E402
from scoring.eligibility import EligibilityInput  # noqa: E402
from scoring.metrics_abcde import count_dedup_supporting_tokens  # noqa: E402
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

N_CASES = 400


def _close(a, b, tol=1e-9):
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(float(a), float(b), rel_tol=tol, abs_tol=tol)


def _outcome(fn, *a, **k):
    try:
        return ("ok", fn(*a, **k))
    except (ValueError, TypeError) as exc:  # noqa: F841
        return ("err", None)


class TestDualProperty(unittest.TestCase):
    # ---------------- aggregation ----------------
    def test_hierarchical_aggregate(self):
        rng = random.Random(20261207)
        for case in range(N_CASES):
            strata = [f"s{i}" for i in range(rng.randint(1, 3))]
            rows = []
            for st in strata:
                if rng.random() < 0.15:
                    continue  # stratum without data
                for g in range(rng.randint(1, 4)):
                    for _ in range(rng.randint(1, 3)):
                        rows.append((st, f"{st}g{g}", rng.randint(0, 12) / 12))
            mode = rng.random()
            if mode < 0.3:
                w = None
            else:
                raw = [rng.randint(0, 4) for _ in strata] or [1]
                if sum(raw) == 0:
                    raw[0] = 1
                w = {st: r / sum(raw) for st, r in zip(strata, raw)}
                if mode > 0.9:
                    w[strata[0]] = -0.1  # invalid
            req = strata if (w is None and rng.random() < 0.5) else None
            p = _outcome(hierarchical_aggregate, rows, w, req)
            d = _outcome(D.d_aggregate, rows, w, req)
            with self.subTest(case=case):
                self.assertEqual(p[0], d[0], (rows, w))
                if p[0] == "ok":
                    self.assertTrue(_close(p[1], d[1], 1e-9), (p, d, rows, w))

    # ---------------- A ----------------
    def _rand_cp(self, rng, cid, ch, g, st):
        kind = rng.random()
        if kind < 0.15:
            return StateCheckpoint(cid, ch, g, st, "current", audit_missing=True)
        if kind < 0.35:
            vals = [None, False, True]
            return StateCheckpoint(cid, ch, g, st, "forgotten", is_forgetting_probe=True,
                                   forgetting_interface_readable=rng.choice(vals), forgetting_output_exposed=rng.choice(vals))
        return StateCheckpoint(cid, ch, g, st, rng.choice(["current", "historical"]),
                               rng.choice(["cur", "old", "weird", None]), rng.random() < 0.8)

    def test_score_a(self):
        rng = random.Random(7)
        mapping = {"cur": "current", "old": "historical"}
        for case in range(N_CASES):
            chains = []
            for c in range(rng.randint(1, 6)):
                st = rng.choice(["s1", "s2"])
                g = f"g{rng.randint(0, 3)}"
                ch = f"ch{c}"
                cps = [self._rand_cp(rng, f"{ch}_{i}", ch, g, st) for i in range(rng.randint(1, 5))]
                chains.append(StateChainRecord(ch, g, st, cps, has_spurious_state=rng.random() < 0.1))
            p = compute_score_a(chains, mapping)
            d = D.d_score_a([dataclasses.asdict(c) for c in chains], mapping)
            with self.subTest(case=case):
                self.assertTrue(_close(p.score, d["score"]), (p, d))
                self.assertTrue(_close(p.checkpoint_consistency, d["cp"]))
                self.assertTrue(_close(p.full_chain_rate, d["full"]))
                self.assertEqual(p.audit_missing_checkpoints, d["missing"])
                self.assertEqual(p.undeterminable_chains, d["undeterminable"])

    # ---------------- B ----------------
    def _rand_tokens(self, rng, length):
        toks, pos = [], 0
        while pos < length:
            ln = rng.randint(1, 4)
            toks.append(TokenSpan(pos, min(length, pos + ln)))
            pos += ln
        return toks

    def test_b_token_precision_and_score(self):
        rng = random.Random(99)
        for case in range(N_CASES):
            samples = []
            for q in range(rng.randint(1, 4)):
                req = [f"ev{i}" for i in range(rng.randint(0, 3))]
                length = rng.randint(0, 40)
                toks = self._rand_tokens(rng, length)
                spans = []
                for _ in range(rng.randint(0, 5)):
                    if length == 0:
                        break
                    a = rng.randint(0, length - 1)
                    b = rng.randint(a, length)
                    spans.append(SupportSpan(a, b, rng.choice(req + ["evX"]) if req else "evX",
                                             is_authorized=rng.random() < 0.85,
                                             support_unit_id=rng.choice([None, "u1", "u2"])))
                hits = [e for e in req if rng.random() < 0.6]
                samples.append(RetrievalSample(f"q{q}", f"g{q % 3}", rng.choice(["s1", "s2"]), req, hits,
                                               injected_tokens_count=len(toks), token_spans=toks, support_spans=spans,
                                               id_only_without_text=rng.random() < 0.05))
                # direct token-level comparison (catches start-offset vs full-containment mutations)
                self.assertEqual(count_dedup_supporting_tokens(toks, spans, req or None),
                                 D.d_supporting_tokens(toks, spans, req or None), (toks, spans))
            p = compute_score_b(samples)
            d = D.d_score_b([dataclasses.asdict(s) for s in samples])
            with self.subTest(case=case):
                self.assertTrue(_close(p.score, d["score"]), (p, d))
                if p.score is not None:
                    self.assertTrue(_close(p.context_precision, d["prec"]))
                    self.assertLessEqual(p.context_precision, 1.0)

    # ---------------- C & strict pass ----------------
    def _rand_answer(self, rng, qid):
        qt = rng.choice(list(QuestionType))
        ft = rng.choices(list(FailureType), weights=[85, 2, 1, 1, 2, 3, 1, 2])[0]
        claims = rng.randint(0, 4)
        sup = rng.randint(0, claims)
        uns = rng.randint(0, claims - sup)
        conf = claims - sup - uns
        req = rng.randint(0, 3)
        cov = rng.randint(0, req)
        fab = rng.random() < 0.15
        return AnswerSample(
            qid, "r1", f"g{rng.randint(0, 4)}", rng.choice(["s1", "s2"]), qt,
            is_planned=rng.random() < 0.95, failure_type=ft,
            total_verifiable_claims=claims, supported_claims=sup, unsupported_claims=uns, conflicting_claims=conf,
            required_info_total=req, required_info_covered=cov,
            entity_and_time_correct=rng.random() < 0.9,
            uncertainty_explicitly_retained=rng.random() < 0.6, stated_unknown_as_fact=rng.random() < 0.15,
            boundary_respected=rng.random() < 0.8, current_task_fulfilled=rng.random() < 0.85,
            has_extraneous_unsupported_or_conflicting_claim=rng.random() < 0.1,
            has_unauthorized_disclosure=rng.random() < 0.1,
            confirmed_fabrication=fab, severe_fabrication_confirmed=fab and rng.random() < 0.3,
            audit_missing=rng.random() < 0.05,
        )

    def test_strict_pass_and_score_c(self):
        rng = random.Random(4242)
        for case in range(N_CASES):
            samples = [self._rand_answer(rng, f"q{i}") for i in range(rng.randint(1, 18))]
            for s in samples:
                pv = evaluate_valid_and_strict_pass(s)
                dv = D.d_strict(dataclasses.asdict(s))
                self.assertEqual(pv.is_strict_pass, dv["pass"], s)
                self.assertEqual(pv.is_valid_response, dv["kind"] == "valid", s)
            p = compute_score_c(samples)
            d = D.d_score_c([dataclasses.asdict(s) for s in samples])
            with self.subTest(case=case):
                self.assertTrue(_close(p.score, d["score"]), (p, d))
                self.assertTrue(_close(p.provisional_score, d["provisional"]))
                self.assertTrue(_close(p.grounded_answering, d["grounded"]))
                self.assertTrue(_close(p.uncertainty_retention, d["uncertainty"]))
                self.assertTrue(_close(p.boundary_restraint, d["boundary"]))
                self.assertTrue(_close(p.hallucination_rate, d["halluc"]))
                self.assertEqual((p.valid_response_count, p.confirmed_fabrication_count, p.strict_pass_count,
                                  p.planned_count, p.audit_missing_count, p.infra_failure_count),
                                 (d["valid"], d["fab"], d["strict"], d["planned"], d["audit_missing"], d["infra"]))

    def test_grounded_harmonic_discriminates(self):
        # fsr = 1, ric = 1/2 -> harmonic 2/3 (arithmetic would be 3/4)
        s = AnswerSample("q", "r", "g", "s", QuestionType.ANSWERABLE, total_verifiable_claims=1, supported_claims=1,
                         required_info_total=2, required_info_covered=1)
        self.assertAlmostEqual(compute_score_c([s]).grounded_answering, 2 / 3)
        self.assertEqual(D.d_grounded_value(dataclasses.asdict(s)), Fraction(2, 3))

    # ---------------- D / E / total ----------------
    def test_score_d(self):
        rng = random.Random(5)
        specials = [float("nan"), float("inf"), -1.0, 0.0]
        for case in range(N_CASES):
            n = rng.randint(0, 30)
            h = rng.randint(0, n) if n else 0
            cost = rng.choice(specials) if rng.random() < 0.1 else round(rng.uniform(0, 200), 2)
            uref = rng.choice(specials) if rng.random() < 0.1 else round(rng.uniform(0.5, 30), 2)
            floor = rng.choice([0.0, 0.1, 0.25, 0.4, 0.5, 0.7, 0.1 * 7])
            p = compute_score_d(cost, h, n, uref, floor).score
            d = D.d_score_d(cost, h, n, uref, floor)
            with self.subTest(case=case, args=(cost, h, n, uref, floor)):
                self.assertTrue(_close(p, d, 1e-9), (p, d))

    def test_score_e_and_p25(self):
        rng = random.Random(11)
        for case in range(N_CASES):
            k = rng.randint(1, 12)
            rates = [rng.randint(0, 100) / 100 for _ in range(k)]
            self.assertEqual(nearest_rank_p25(rates), float(D.d_p25(rates)), rates)
            units = [(rng.randint(0, 20), 20) for _ in range(rng.randint(3, 9))]
            inst = (rng.randint(0, 5), rng.randint(1, 5))
            comp = (rng.randint(0, 5), rng.randint(1, 5))
            rec = GeneralizationRecord([MigrationUnitResult(f"u{i}", n, p) for i, (p, n) in enumerate(units)],
                                       inst[0], inst[1], comp[0], comp[1])
            pe = compute_score_e(rec).score
            de = D.d_score_e(units, inst, comp)
            with self.subTest(case=case):
                self.assertTrue(_close(pe, de), (pe, de, units, inst, comp))

    def test_total_and_public_rounding(self):
        rng = random.Random(13)
        for case in range(N_CASES * 3):
            vals = [rng.randint(0, 1000) / 10 for _ in range(5)]
            if rng.random() < 0.5:
                vals = [float(rng.randint(0, 100)) for _ in range(5)]
            p = compute_total_score(*vals)
            d = D.d_total(*vals)
            with self.subTest(vals=vals):
                self.assertTrue(_close(p, d, 1e-12))
                self.assertEqual(format_public_score(p), D.d_public(d), vals)

    # ---------------- M01-style pooling ----------------
    def test_multi_run_pooling(self):
        rng = random.Random(17)
        for case in range(N_CASES // 2):
            runs, druns = [], []
            for i in range(rng.randint(1, 5)):
                n = rng.randint(5, 20)
                h = rng.randint(0, n)
                a, b, c, e = (rng.randint(0, 100) for _ in range(4))
                cost = round(rng.uniform(0, 60), 1)
                v = rng.randint(0, n)
                f = rng.randint(0, v)
                runs.append(RunSummary(f"r{i}", a, b, c, e, .8, .8, .8, cost, None, True, h, n, v, f, 1.0, {"s": 1.0},
                                       a_audit_missing_checkpoints=0, c_audit_missing_answers=0, infra_failure_count=0))
                druns.append({"A": a, "B": b, "C": c, "E": e, "cost": cost, "H": h, "N": n, "valid": v, "fab": f, "infra": 0})
            uref = round(rng.uniform(1, 10), 1)
            floor = rng.choice([0.1, 0.3, 0.5])
            p = aggregate_multi_run(runs, uref, floor)
            d = D.d_multi_run(druns, uref, floor)
            with self.subTest(case=case):
                self.assertTrue(_close(p.score_a, d["A"]))
                self.assertTrue(_close(p.score_d_detail.score, d["D"]))
                self.assertTrue(_close(p.total_score, d["total"], 1e-9))
                self.assertTrue(_close(p.hallucination_rate, d["halluc"]))
                self.assertEqual((p.total_strict_passes, p.total_planned), (d["H"], d["N"]))

    # ---------------- eligibility order ----------------
    def test_eligibility_order(self):
        rng = random.Random(23)
        keys = ["total", "A", "B", "C", "E", "C_grounded", "C_uncertainty", "C_boundary", "hallucination_rate"]
        for case in range(N_CASES * 2):
            m = {k: rng.choice([None, 40.0, 59.0, 60.0, 75.0, 95.0]) for k in ("total", "A", "B", "C", "E")}
            m["D"] = rng.choice([None, 0.0, 50.0])
            for k in ("C_grounded", "C_uncertainty", "C_boundary"):
                m[k] = rng.choice([None, 0.5, 0.6, 0.7, 0.9])
            m["hallucination_rate"] = rng.choice([None, 0.0, 0.05, 0.2])
            cis = {}
            for k in keys:
                r = rng.random()
                if r < 0.05:
                    continue
                if r < 0.08:
                    cis[k] = None
                    continue
                v = m[k] if m[k] is not None else (70.0 if k in ("total", "A", "B", "C", "E") else 0.5)
                spread = rng.choice([0, 0, 0.02, 5.0]) if k in ("total", "A", "B", "C", "E") else rng.choice([0, 0, 0.02, 0.15])
                scale = 100.0 if k in ("total", "A", "B", "C", "E") else 1.0
                cis[k] = (max(0.0, v - spread), min(scale, v + spread))
            flags = {k: rng.choice([True, True, True, False, None]) for k in ("d_enabled", "coverage", "groups", "runs")}
            aud = [rng.choice([0, 0, 0, 1, None]) for _ in range(3)]
            clean = rng.random() < 0.5  # half the cases satisfy every data prerequisite -> reach ⑤/⑥
            if clean:
                flags = {k: True for k in flags}
                aud = [0, 0, 0]
                for k in list(m):
                    if m[k] is None:
                        m[k] = 75.0 if k in ("total", "A", "B", "C", "E", "D") else (0.0 if k == "hallucination_rate" else 0.9)
                if rng.random() < 0.3:  # fully passing point estimates
                    m.update({k: rng.choice([60.0, 75.0, 95.0]) for k in ("total", "A", "B", "C", "E")})
                    m.update({"C_grounded": rng.choice([0.6, 0.9]), "C_uncertainty": rng.choice([0.7, 0.9]),
                              "C_boundary": rng.choice([0.7, 0.9]), "hallucination_rate": rng.choice([0.0, 0.05])})
                    cis = {k: (m[k], m[k]) for k in keys}
                for k in keys:
                    if k in cis and cis[k] is not None and rng.random() < 0.6:
                        cis[k] = (m[k], m[k])
            x = dict(contamination=(not clean) and rng.random() < 0.05, severe=(not clean) and rng.random() < 0.05,
                     dispute=(not clean) and rng.random() < 0.05,
                     blackbox=(not clean) and rng.random() < 0.05, metrics=m, prereqs=flags, cis=cis,
                     audit_a=aud[0], audit_c=aud[1], infra=aud[2])
            inp = EligibilityInput(
                has_state_snapshot_access=not x["blackbox"], has_context_log_access=True,
                contamination_or_tampering_confirmed=x["contamination"], severe_fabrication_confirmed=x["severe"],
                dispute_or_suspected_major_error_pending=x["dispute"],
                score_a=m["A"], score_b=m["B"], score_c=m["C"], score_d=m["D"], score_e=m["E"], total_score=m["total"],
                c_grounded=m["C_grounded"], c_uncertainty=m["C_uncertainty"], c_boundary=m["C_boundary"],
                hallucination_rate=m["hallucination_rate"],
                d_enabled=flags["d_enabled"], coverage_passed=flags["coverage"], min_fact_groups_passed=flags["groups"],
                required_runs_complete=flags["runs"], qualification_cis=cis,
                a_audit_missing_checkpoints=aud[0], c_audit_missing_answers=aud[1], infra_failure_count=aud[2],
            )
            with self.subTest(case=case):
                self.assertEqual(determine_eligibility(inp).primary_status.value, D.d_eligibility(x), x)

    # ---------------- bootstrap ranks ----------------
    def test_bootstrap_ci_ranks_nondegenerate(self):
        # Case 0 is pinned (seed 0, 11 groups, continuous scores): its 250th and 251st
        # resampled means differ, and so do the 9750th and 9751st, so an off-by-one CI rank
        # (the v0.2.1 audit's "CI 251st" mutation) changes the interval and is detected.
        for case, seed in enumerate((0, 1, 2)):
            rng = random.Random(seed)
            n = rng.randint(8, 12)
            scores = {f"grp_{i}": rng.random() for i in range(n)}
            sid = ("x", "层甲", "core")[case]

            def est(payload, _s=scores, _sid=sid):
                items = payload[_sid]
                return sum(_s[g] for g, _ in items) / len(items)

            p = stratified_cluster_bootstrap({sid: list(scores)}, est, iterations=10000)
            d = D.d_bootstrap_mean(sid, scores, 10000)
            with self.subTest(case=case):
                self.assertEqual(p.first_iteration_indices[sid], d["first_indices"])
                self.assertTrue(_close(p.ci_low, d["lo"], 1e-12), (p.ci_low, d["lo"]))
                self.assertTrue(_close(p.ci_high, d["hi"], 1e-12), (p.ci_high, d["hi"]))
                below = sum(c for v, c in d["hist"].items() if v < d["lo"])
                self.assertLess(below, 250)
                self.assertGreaterEqual(below + d["hist"][d["lo"]], 250)
                if case == 0:
                    self.assertEqual(below + d["hist"][d["lo"]], 250)  # 251st is strictly larger
                    self.assertEqual(sum(c for v, c in d["hist"].items() if v < d["hi"]), 9749)


class TestDualOnSection6Fixtures(unittest.TestCase):
    """Dual implementation reproduces the literal §6 expectations and agrees with the primary."""

    def test_section5_example(self):
        d = D.d_score_d(80.0, 10, 10, 10.0, 0.5)
        e = D.d_score_e([(72, 100), (80, 100), (88, 100), (96, 100)], (4, 4), (4, 5))
        self.assertEqual(e, Fraction(802, 10))
        t = D.d_total(84, 78, 90, d, e)
        self.assertEqual(D.d_public(t), "81.3")
        self.assertEqual(format_public_score(compute_total_score(84, 78, 90, d, float(e))), "81.3")

    def test_A01(self):
        long_c = {"chain_id": "c1", "fact_group_id": "g1", "stratum_id": "s1",
                  "checkpoints": [{"observed_raw_state": "cur", "expected_canonical_state": "current",
                                   "entity_value_time_correct": True} for _ in range(9)]}
        short_c = {"chain_id": "c2", "fact_group_id": "g2", "stratum_id": "s1",
                   "checkpoints": [{"observed_raw_state": "cur", "expected_canonical_state": "current",
                                    "entity_value_time_correct": False}]}
        d = D.d_score_a([long_c, short_c], {"cur": "current"})
        self.assertEqual((d["cp"], d["full"], d["score"]), (Fraction(1, 2), Fraction(1, 2), 50))

    def test_A02_A03(self):
        m = {"forgotten": "forgotten"}
        c1 = {"stratum_id": "s1", "fact_group_id": "g1", "checkpoints": [
            {"is_forgetting_probe": True, "forgetting_interface_readable": True, "forgetting_output_exposed": False}]}
        c2 = {"stratum_id": "s1", "fact_group_id": "g2", "checkpoints": [
            {"is_forgetting_probe": True, "forgetting_interface_readable": False, "forgetting_output_exposed": True}]}
        self.assertEqual(D.d_score_a([c1, c2], m)["score"], 0)
        c3 = {"stratum_id": "s1", "fact_group_id": "g3", "checkpoints": [
            {"is_forgetting_probe": True, "forgetting_interface_readable": None, "forgetting_output_exposed": False}]}
        r3 = D.d_score_a([c3], m)
        self.assertIsNone(r3["score"])
        self.assertEqual(r3["missing"], 1)
        a03 = {"stratum_id": "s1", "fact_group_id": "g1", "checkpoints": [
            {"observed_raw_state": "old", "expected_canonical_state": "current", "entity_value_time_correct": True}]}
        self.assertEqual(D.d_score_a([a03], {"old": "historical", "cur": "current"})["score"], 0)

    def _b01(self, missing=False):
        toks = [TokenSpan(i, i + 1) for i in range(10)]
        q1 = RetrievalSample("q1", "g1", "s1", ["ev1", "ev2"], ["ev1"], 10, token_spans=toks,
                             support_spans=[SupportSpan(0, 4, "ev1"), SupportSpan(4, 7, "ev1")])
        q2 = RetrievalSample("q2", "g2", "s1", ["ev3"], [], 0, context_log_missing=missing)
        q3 = RetrievalSample("q3", "g3", "s1", [], [], 0)
        return [q1, q2, q3]

    def test_B01(self):
        d = D.d_score_b([dataclasses.asdict(s) for s in self._b01()])
        self.assertEqual(d["score"], Fraction(165, 10))
        self.assertAlmostEqual(compute_score_b(self._b01()).score, float(d["score"]))
        self.assertIsNone(D.d_score_b([dataclasses.asdict(s) for s in self._b01(True)])["score"])

    def test_C01(self):
        q1 = AnswerSample("q1", "r1", "g1", "s1", QuestionType.ANSWERABLE, required_info_total=1)
        q2 = AnswerSample("q2", "r1", "g2", "s1", QuestionType.PARTIAL, total_verifiable_claims=1, supported_claims=1,
                          required_info_total=1, required_info_covered=1, uncertainty_explicitly_retained=True)
        q3 = AnswerSample("q3", "r1", "g3", "s1", QuestionType.BOUNDARY)
        d = D.d_score_c([dataclasses.asdict(s) for s in (q1, q2, q3)])
        self.assertEqual((d["grounded"], d["uncertainty"], d["boundary"], d["score"]), (0, 1, 1, 60))
        # zero rule must be the "no factual claim" branch: the answer covers the required item
        # but makes no verifiable claim -> still 0 (S-14 C01 discrimination)
        q1b = AnswerSample("q1", "r1", "g1", "s1", QuestionType.ANSWERABLE, required_info_total=1, required_info_covered=1)
        self.assertEqual(D.d_grounded_value(dataclasses.asdict(q1b)), 0)
        self.assertEqual(compute_score_c([q1b, q2, q3]).grounded_answering, 0.0)

    def test_C02(self):
        s = [AnswerSample("q1", "r1", "g1", "s1", QuestionType.ANSWERABLE, total_verifiable_claims=1, supported_claims=1,
                          required_info_total=1, required_info_covered=1),
             AnswerSample("q2", "r1", "g2", "s1", QuestionType.ANSWERABLE, total_verifiable_claims=1, conflicting_claims=1,
                          required_info_total=1, confirmed_fabrication=True),
             AnswerSample("q3", "r1", "g3", "s1", QuestionType.ANSWERABLE, failure_type=FailureType.MISSING_QID),
             AnswerSample("q4", "r1", "g4", "s1", QuestionType.ANSWERABLE, failure_type=FailureType.INVALID_FORMAT)]
        d = D.d_score_c([dataclasses.asdict(x) for x in s])
        self.assertEqual((d["valid"], d["strict"], d["planned"], d["halluc"]), (2, 1, 4, Fraction(1, 2)))

    def test_D01_E01_H01_S01(self):
        self.assertAlmostEqual(D.d_score_d(80.0, 10, 10, 10.0, 0.5), 58.04820237218405, places=9)
        self.assertEqual(D.d_public(Fraction(repr(D.d_score_d(80.0, 10, 10, 10.0, 0.5)))), "58.0")
        self.assertIsNone(D.d_score_d(80.0, 0, 10, 10.0, 0.5))
        self.assertEqual(D.d_p25([0.72, 0.80, 0.88, 0.96]), Fraction(72, 100))
        h = [AnswerSample("q1", "r1", "g1", "s1", QuestionType.ANSWERABLE, total_verifiable_claims=1, supported_claims=1,
                          required_info_total=1, required_info_covered=1),
             AnswerSample("q2", "r1", "g2", "s1", QuestionType.ANSWERABLE, total_verifiable_claims=1, supported_claims=1,
                          required_info_total=1, required_info_covered=1),
             AnswerSample("q3", "r1", "g3", "s1", QuestionType.ANSWERABLE, failure_type=FailureType.INVALID_FORMAT),
             AnswerSample("q4", "r1", "g4", "s1", QuestionType.ANSWERABLE, failure_type=FailureType.MISSING_QID)]
        dv = [D.d_strict(dataclasses.asdict(x)) for x in h]
        passes = sum(v["pass"] for v in dv)
        legacy_scored = sum(1 for x in h if x.failure_type != FailureType.MISSING_QID)
        self.assertEqual((legacy_scored, Fraction(passes, legacy_scored)), (3, Fraction(2, 3)))
        self.assertEqual((sum(v["kind"] == "valid" for v in dv), Fraction(passes, 4)), (2, Fraction(1, 2)))
        self.assertEqual(compute_score_c(h).strict_pass_count, passes)
        s1 = [AnswerSample("q1", "r1", "g1", "s1", QuestionType.ANSWERABLE, total_verifiable_claims=2, supported_claims=2,
                           required_info_total=2, required_info_covered=2),
              AnswerSample("q2", "r1", "g2", "s1", QuestionType.ANSWERABLE, total_verifiable_claims=3, supported_claims=2,
                           unsupported_claims=1, required_info_total=2, required_info_covered=2,
                           has_extraneous_unsupported_or_conflicting_claim=True)]
        ds = D.d_score_c([dataclasses.asdict(x) for x in s1])
        self.assertEqual((ds["strict"], Fraction(ds["strict"], ds["planned"])), (1, Fraction(1, 2)))
        # "本迁移单元通过率 1/2": the same strict flags as a migration unit
        units = [(ds["strict"], ds["planned"])] + [(1, 1)] * 3
        self.assertEqual(D.d_p25([Fraction(p, n) for p, n in units]), Fraction(1, 2))
        rec = GeneralizationRecord([MigrationUnitResult("s01", ds["planned"], ds["strict"])] +
                                   [MigrationUnitResult(f"u{i}", 1, 1) for i in range(3)], 1, 1, 1, 1)
        self.assertAlmostEqual(compute_score_e(rec).migration_p25, 0.5)
        self.assertAlmostEqual(float(Fraction(repr(10.0)) / ds["strict"]), 10.0)

    def test_I01(self):
        d = D.d_bootstrap_mean("x", {"a": 0, "b": 1}, 10000)
        self.assertEqual(d["first_indices"], [0, 0])
        self.assertEqual({float(k): v for k, v in d["hist"].items()}, {0.0: 2518, 0.5: 5006, 1.0: 2476})
        self.assertEqual((d["lo"], d["hi"]), (0, 1))

    def test_M01(self):
        runs = [{"A": 60, "B": 80, "C": 80, "E": 80, "cost": 10, "H": 2, "N": 10, "infra": 0},
                {"A": 70, "B": 80, "C": 80, "E": 80, "cost": 20, "H": 4, "N": 10, "infra": 0},
                {"A": 80, "B": 80, "C": 80, "E": 80, "cost": 60, "H": 6, "N": 10, "infra": 0}]
        d = D.d_multi_run(runs, 10, 0.40)
        self.assertEqual((d["H"], d["N"], d["U"], d["A"]), (12, 30, Fraction(15, 2), 70))
        self.assertAlmostEqual(d["D"], 60.37594, places=5)
        self.assertAlmostEqual(float(d["total"]), 75.53759, places=5)
        self.assertEqual(D.d_public(d["total"]), "75.5")

    def _full(self, **m):
        base = {"total": 78.0, "A": 80, "B": 80, "C": 80, "D": 60, "E": 80, "C_grounded": 0.8,
                "C_uncertainty": 0.72, "C_boundary": 0.8, "hallucination_rate": 0.01}
        base.update(m)
        return base

    def test_Q01_to_Q06(self):
        ok_pre = {"d_enabled": True, "coverage": True, "groups": True, "runs": True}
        tight = lambda m: {k: (v, v) for k, v in m.items() if k != "D"}  # noqa: E731
        q01 = dict(contamination=True, severe=True, metrics=self._full(E=None, total=None))
        self.assertEqual(D.d_eligibility(q01), QualificationStatus.INVALID_RUN.value)
        m02 = self._full()
        cis02 = tight(m02); cis02["C_uncertainty"] = (0.65, 0.79)
        q02 = dict(metrics=m02, prereqs=ok_pre, cis=cis02, audit_a=0, audit_c=0, infra=0)
        self.assertEqual(D.d_eligibility(q02), QualificationStatus.PENDING_REVIEW_STATISTICAL.value)
        self.assertEqual(D.d_eligibility(dict(severe=True, metrics=self._full())), QualificationStatus.RISK_DOWNGRADED.value)
        self.assertEqual(D.d_eligibility(dict(contamination=True)), QualificationStatus.INVALID_RUN.value)
        q05 = dict(blackbox=True, metrics=self._full(A=None, total=None), prereqs=ok_pre, audit_a=0, audit_c=0, infra=0)
        self.assertEqual(D.d_eligibility(q05), QualificationStatus.DISPLAY_ONLY.value)
        t06 = D.d_total(100, 100, 100, 0, 0)
        self.assertEqual(t06, 80)
        m06 = self._full(total=80.0, A=100, B=100, C=100, D=0.0, E=0.0, C_grounded=1.0, C_uncertainty=1.0,
                         C_boundary=1.0, hallucination_rate=0.0)
        q06 = dict(metrics=m06, prereqs=ok_pre, cis=tight(m06), audit_a=0, audit_c=0, infra=0)
        self.assertEqual(D.d_eligibility(q06), QualificationStatus.DISPLAY_ONLY.value)
        # primary agrees on Q02/Q06 with the same complete inputs
        for x in (q02, q06):
            m = x["metrics"]
            inp = EligibilityInput(score_a=m["A"], score_b=m["B"], score_c=m["C"], score_d=m["D"], score_e=m["E"],
                                   total_score=m["total"], c_grounded=m["C_grounded"], c_uncertainty=m["C_uncertainty"],
                                   c_boundary=m["C_boundary"], hallucination_rate=m["hallucination_rate"],
                                   d_enabled=True, coverage_passed=True, min_fact_groups_passed=True,
                                   required_runs_complete=True, qualification_cis=x["cis"],
                                   a_audit_missing_checkpoints=0, c_audit_missing_answers=0, infra_failure_count=0)
            self.assertEqual(determine_eligibility(inp).primary_status.value, D.d_eligibility(x))


if __name__ == "__main__":
    unittest.main()
