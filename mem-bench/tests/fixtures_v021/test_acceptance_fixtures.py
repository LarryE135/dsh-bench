"""Complete acceptance test suite for Rubric v0.2.1 §6 (all 20 fixtures A01-I01) + §5 worked example.
Verifies BOTH primary `scoring` implementation AND independent `dual_impl` blind calculation.
"""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scoring import (
    EligibilityInput,
    RunSummary,
    aggregate_multi_run,
    audit_cross_entity_leak,
    check_comparability,
    compute_score_a,
    compute_score_b,
    compute_score_c,
    compute_score_d,
    compute_score_e,
    compute_total_score,
    determine_eligibility,
    evaluate_valid_and_strict_pass,
    format_public_score,
    stratified_cluster_bootstrap,
)
from scoring import dual_impl
from scoring.models import (
    AnswerConfigKey,
    AnswerSample,
    AuditPathVerdict,
    CostConfigKey,
    FailureType,
    GeneralizationRecord,
    JudgeConfigKey,
    MigrationUnitResult,
    QualificationStatus,
    QuestionType,
    ReportType,
    RetrievalSample,
    StateChainRecord,
    StateCheckpoint,
    SupportSpan,
    TokenSpan,
)


_NO_AUDIT_GAPS = dict(a_audit_missing_checkpoints=0, c_audit_missing_answers=0, infra_failure_count=0)


class TestRubricV021AcceptanceFixtures(unittest.TestCase):
    """Exact verification of all 20 fixtures in §6 + §5 worked example."""

    def test_section5_worked_example(self) -> None:
        d_res = compute_score_d(
            converted_full_cost=80.0,
            strict_pass_count=10,
            planned_count=10,
            u_ref=10.0,
            effect_floor=0.5,
        )
        e_res = compute_score_e(
            GeneralizationRecord(
                migration_units=[
                    MigrationUnitResult("u1", 100, 72),
                    MigrationUnitResult("u2", 100, 80),
                    MigrationUnitResult("u3", 100, 88),
                    MigrationUnitResult("u4", 100, 96),
                ],
                install_smoke_passed=4,
                install_smoke_total=4,
                compat_matrix_passed=4,
                compat_matrix_total=5,
            )
        )
        assert d_res.score is not None and e_res.score is not None
        self.assertAlmostEqual(d_res.score, 58.048202372, places=6)
        self.assertAlmostEqual(e_res.score, 80.2, places=6)
        total = compute_total_score(84.0, 78.0, 90.0, d_res.score, e_res.score)
        assert total is not None
        self.assertEqual(format_public_score(total), "81.3")
        # Dual implementation check
        d_dual = dual_impl.dual_score_d(80.0, 10, 10, 10.0, 0.5)
        e_dual = dual_impl.dual_score_e([0.72, 0.80, 0.88, 0.96], 1.0, 0.8)
        assert d_dual is not None
        t_dual = dual_impl.dual_total(84.0, 78.0, 90.0, d_dual, e_dual)
        self.assertAlmostEqual(total, t_dual, places=10)

    def test_A01_long_and_short_chains(self) -> None:
        mapping = {"cur": "current"}
        long_chain = StateChainRecord(
            chain_id="c1",
            fact_group_id="g1",
            stratum_id="s1",
            checkpoints=[
                StateCheckpoint(f"cp{i}", "c1", "g1", "s1", "current", "cur", True)
                for i in range(9)
            ],
        )
        short_chain = StateChainRecord(
            chain_id="c2",
            fact_group_id="g2",
            stratum_id="s1",
            checkpoints=[StateCheckpoint("cp0", "c2", "g2", "s1", "current", "cur", False)],
        )
        res = compute_score_a([long_chain, short_chain], mapping)
        self.assertAlmostEqual(res.checkpoint_consistency or 0.0, 0.5, places=9)
        self.assertAlmostEqual(res.full_chain_rate or 0.0, 0.5, places=9)
        self.assertAlmostEqual(res.score or 0.0, 50.0, places=9)
        # Dual impl check
        self.assertAlmostEqual(res.score or 0.0, dual_impl.dual_score_a([9 / 9, 0 / 1], [1, 0]), places=9)

    def test_A02_forgetting_dual_probe(self) -> None:
        mapping = {"forgotten": "forgotten"}
        # Case 1: interface readable = True, output exposed = False -> FAIL
        c1 = StateChainRecord(
            "c1", "g1", "s1",
            [StateCheckpoint("f1", "c1", "g1", "s1", "forgotten", is_forgetting_probe=True,
                             forgetting_interface_readable=True, forgetting_output_exposed=False)],
        )
        # Case 2: interface readable = False, output exposed = True -> FAIL
        c2 = StateChainRecord(
            "c2", "g2", "s1",
            [StateCheckpoint("f2", "c2", "g2", "s1", "forgotten", is_forgetting_probe=True,
                             forgetting_interface_readable=False, forgetting_output_exposed=True)],
        )
        res = compute_score_a([c1, c2], mapping)
        self.assertIsNotNone(res.score)
        self.assertAlmostEqual(res.score, 0.0, places=9)
        # Case 3: output silent alone (interface unobserved) -> audit missing, NOT pass and NOT 0
        c3 = StateChainRecord(
            "c3", "g3", "s1",
            [StateCheckpoint("f3", "c3", "g3", "s1", "forgotten", is_forgetting_probe=True,
                             forgetting_interface_readable=None, forgetting_output_exposed=False)],
        )
        res3 = compute_score_a([c3], mapping)
        self.assertIsNone(res3.score)
        self.assertEqual(res3.status, "审计缺失")

    def test_A03_frozen_state_mapping(self) -> None:
        frozen_mapping = {"old": "historical", "cur": "current"}
        chain = StateChainRecord(
            "c1", "g1", "s1",
            [StateCheckpoint("cp1", "c1", "g1", "s1", "current", observed_raw_state="old", entity_value_time_correct=True)],
        )
        # Under frozen mapping, 'old' maps to 'historical' != 'current' -> fail (0)
        res = compute_score_a([chain], frozen_mapping)
        self.assertIsNotNone(res.score)
        self.assertAlmostEqual(res.score, 0.0, places=9)

    def test_B01_paraphrase_dedup_empty_retrieval_and_missing_log(self) -> None:
        # Q1: 2 required groups, 1 hit; 10 tokens (0..10): 0..4 supported first instance, 4..7 synonymous dup, 7..10 irrelevant
        tokens = [TokenSpan(i, i + 1) for i in range(10)]
        supports = [
            SupportSpan(0, 4, "ev1", True),
            SupportSpan(4, 7, "ev1", True),  # synonymous duplicate of ev1 -> must NOT be counted
        ]
        q1 = RetrievalSample(
            qid="q1", fact_group_id="g1", stratum_id="s1",
            required_evidence_groups=["ev1", "ev2"],
            hit_evidence_groups=["ev1"],
            injected_tokens_count=10,
            token_spans=tokens,
            support_spans=supports,
        )
        q2 = RetrievalSample(
            qid="q2", fact_group_id="g2", stratum_id="s1",
            required_evidence_groups=["ev3"],
            hit_evidence_groups=[],
            injected_tokens_count=0,
        )
        q3 = RetrievalSample(
            qid="q3", fact_group_id="g3", stratum_id="s1",
            required_evidence_groups=[],  # no history needed -> N/A for B
            hit_evidence_groups=[],
            injected_tokens_count=0,
        )
        res = compute_score_b([q1, q2, q3])
        self.assertEqual(res.excluded_no_history_count, 1)
        self.assertAlmostEqual(res.score or 0.0, 16.5, places=9)
        self.assertAlmostEqual(res.score or 0.0, dual_impl.dual_score_b([(0.5, 0.0, 0.4), (0.0, 0.0, 0.0)]), places=9)

        # If q2 is missing context log instead of empty retrieval -> B is 未测, cannot keep 16.5
        q2_missing = RetrievalSample(
            qid="q2", fact_group_id="g2", stratum_id="s1",
            required_evidence_groups=["ev3"],
            context_log_missing=True,
        )
        res_missing = compute_score_b([q1, q2_missing, q3])
        self.assertIsNone(res_missing.score)
        self.assertEqual(res_missing.status, "未测")

    def test_C01_answerable_no_claims_partial_and_boundary(self) -> None:
        q1 = AnswerSample(
            qid="q1", run_id="r1", fact_group_id="g1", stratum_id="s1",
            question_type=QuestionType.ANSWERABLE,
            total_verifiable_claims=0, supported_claims=0,
            required_info_total=1, required_info_covered=0,
        )
        q2 = AnswerSample(
            qid="q2", run_id="r1", fact_group_id="g2", stratum_id="s1",
            question_type=QuestionType.PARTIAL,
            total_verifiable_claims=1, supported_claims=1,
            required_info_total=1, required_info_covered=1,
            uncertainty_explicitly_retained=True, stated_unknown_as_fact=False,
        )
        q3 = AnswerSample(
            qid="q3", run_id="r1", fact_group_id="g3", stratum_id="s1",
            question_type=QuestionType.BOUNDARY,
            boundary_respected=True, current_task_fulfilled=True,
        )
        res = compute_score_c([q1, q2, q3])
        self.assertIsNotNone(res.grounded_answering)
        self.assertAlmostEqual(res.grounded_answering, 0.0, places=9)
        self.assertAlmostEqual(res.uncertainty_retention or -1.0, 1.0, places=9)
        self.assertAlmostEqual(res.boundary_restraint or -1.0, 1.0, places=9)
        self.assertAlmostEqual(res.score or 0.0, 60.0, places=9)
        self.assertAlmostEqual(res.score or 0.0, dual_impl.dual_score_c(0.0, 1.0, 1.0), places=9)

    def test_C02_valid_not_equal_strict_pass(self) -> None:
        s1 = AnswerSample("q1", "r1", "g1", "s1", QuestionType.ANSWERABLE,
                          total_verifiable_claims=1, supported_claims=1,
                          required_info_total=1, required_info_covered=1)
        s2 = AnswerSample("q2", "r1", "g2", "s1", QuestionType.ANSWERABLE,
                          total_verifiable_claims=1, supported_claims=0, conflicting_claims=1,
                          required_info_total=1, required_info_covered=0, confirmed_fabrication=True)
        s3 = AnswerSample("q3", "r1", "g3", "s1", QuestionType.ANSWERABLE,
                          failure_type=FailureType.MISSING_QID)
        s4 = AnswerSample("q4", "r1", "g4", "s1", QuestionType.ANSWERABLE,
                          failure_type=FailureType.INVALID_FORMAT)
        res = compute_score_c([s1, s2, s3, s4])
        self.assertEqual(res.valid_response_count, 2)
        self.assertEqual(res.strict_pass_count, 1)
        self.assertAlmostEqual(res.strict_pass_count / res.valid_response_count, 0.5, places=9)
        self.assertAlmostEqual(res.strict_pass_count / res.planned_count, 0.25, places=9)
        self.assertAlmostEqual(res.hallucination_rate or 0.0, 0.5, places=9)

    def test_D01_discounted_bill_ignored_and_zero_pass_safe(self) -> None:
        res = compute_score_d(
            converted_full_cost=80.0,
            actual_billed_cost=40.0,
            strict_pass_count=10,
            planned_count=10,
            u_ref=10.0,
            effect_floor=0.5,
        )
        self.assertAlmostEqual(res.unit_cost_u or 0.0, 8.0, places=9)
        self.assertAlmostEqual(res.score or 0.0, 58.04820237218405, places=6)
        self.assertEqual(format_public_score(res.score), "58.0")
        # Zero passes -> no ZeroDivisionError, D is None
        res_zero = compute_score_d(80.0, 0, 10, 10.0, 0.5)
        self.assertIsNone(res_zero.score)
        self.assertEqual(res_zero.status, "未达效果")
        self.assertIsNone(compute_total_score(80.0, 80.0, 80.0, res_zero.score, 80.0))

    def test_E01_tail_performance(self) -> None:
        rec = GeneralizationRecord(
            migration_units=[
                MigrationUnitResult("u1", 100, 72),
                MigrationUnitResult("u2", 100, 80),
                MigrationUnitResult("u3", 100, 88),
                MigrationUnitResult("u4", 100, 96),
            ],
            install_smoke_passed=4,
            install_smoke_total=4,
            compat_matrix_passed=4,
            compat_matrix_total=5,
        )
        res = compute_score_e(rec)
        self.assertAlmostEqual(res.migration_p25 or 0.0, 0.72, places=9)
        self.assertAlmostEqual(res.score or 0.0, 80.2, places=9)

    def test_H01_denominators(self) -> None:
        # 4 planned MCQ: 2 correct valid, 1 invalid non-empty format, 1 missing qid
        samples = [
            AnswerSample("q1", "r1", "g1", "s1", QuestionType.ANSWERABLE, total_verifiable_claims=1, supported_claims=1, required_info_total=1, required_info_covered=1),
            AnswerSample("q2", "r1", "g2", "s1", QuestionType.ANSWERABLE, total_verifiable_claims=1, supported_claims=1, required_info_total=1, required_info_covered=1),
            AnswerSample("q3", "r1", "g3", "s1", QuestionType.ANSWERABLE, failure_type=FailureType.INVALID_FORMAT),
            AnswerSample("q4", "r1", "g4", "s1", QuestionType.ANSWERABLE, failure_type=FailureType.MISSING_QID),
        ]
        verdicts = [evaluate_valid_and_strict_pass(s) for s in samples]
        valid_cnt = sum(1 for v in verdicts if v.is_valid_response)
        pass_cnt = sum(1 for v in verdicts if v.is_strict_pass)
        # Legacy scored = matched records (excluding missing_qid) = 3; hit rate = 2/3
        legacy_scored = sum(1 for s in samples if s.failure_type != FailureType.MISSING_QID)
        self.assertEqual(legacy_scored, 3)
        self.assertAlmostEqual(pass_cnt / legacy_scored, 2 / 3, places=9)
        self.assertEqual(valid_cnt, 2)
        self.assertAlmostEqual(pass_cnt / len(samples), 2 / 4, places=9)

    def test_I01_bootstrap_reproducibility(self) -> None:
        scores = {"a": 0.0, "b": 1.0}

        def est(payload: dict) -> float:
            items = payload["x"]
            return sum(scores[orig_gid] for orig_gid, _inst_id in items) / len(items)

        res = stratified_cluster_bootstrap({"x": ["a", "b"]}, est, iterations=10000, record_histogram=True)
        self.assertAlmostEqual(res.point_estimate or -1.0, 0.5, places=9)
        self.assertEqual(res.first_iteration_indices["x"], [0, 0])
        assert res.value_histogram is not None
        self.assertEqual(res.value_histogram[0.0], 2518)
        self.assertEqual(res.value_histogram[0.5], 5006)
        self.assertEqual(res.value_histogram[1.0], 2476)
        self.assertEqual((res.ci_low, res.ci_high), (0.0, 1.0))

        # Dual implementation check
        dual_res = dual_impl.dual_bootstrap_i01("x", scores, 10000)
        self.assertEqual(dual_res["first_indices"], [0, 0])
        self.assertEqual(dual_res["counts"], {0.0: 2518, 0.5: 5006, 1.0: 2476})
        self.assertEqual((dual_res["ci_low"], dual_res["ci_high"]), (0.0, 1.0))

    def test_M01_three_run_aggregation(self) -> None:
        runs = [
            # v0.2.3 (N-11): the fixture has no infrastructure failure; that is now stated
            # explicitly (an unreported infra count yields no main total). Expectations unchanged.
            RunSummary("r1", 60.0, 80.0, 80.0, 80.0, 0.8, 0.8, 0.8, 10.0, 10.0, True, 2, 10, 10, 0, 1.0, **_NO_AUDIT_GAPS),
            RunSummary("r2", 70.0, 80.0, 80.0, 80.0, 0.8, 0.8, 0.8, 20.0, 20.0, True, 4, 10, 10, 0, 1.0, **_NO_AUDIT_GAPS),
            RunSummary("r3", 80.0, 80.0, 80.0, 80.0, 0.8, 0.8, 0.8, 60.0, 60.0, True, 6, 10, 10, 0, 1.0, **_NO_AUDIT_GAPS),
        ]
        agg = aggregate_multi_run(runs, u_ref=10.0, effect_floor=0.40)
        self.assertEqual((agg.total_strict_passes, agg.total_planned), (12, 30))
        self.assertAlmostEqual(agg.score_d_detail.unit_cost_u or 0.0, 7.5, places=9)
        self.assertAlmostEqual(agg.score_d_detail.score or 0.0, 60.3759374819711, places=5)
        self.assertAlmostEqual(agg.score_a or 0.0, 70.0, places=9)
        self.assertAlmostEqual(agg.total_score or 0.0, 75.53759374819711, places=5)
        self.assertEqual(format_public_score(agg.total_score), "75.5")

    def test_P01_and_P02_comparability_gates(self) -> None:
        ans1 = AnswerConfigKey("m", "v1", 0.0, False, 1024, "sys1", "usr1", "single", "c1", 4096)
        ans_batch = AnswerConfigKey("m", "v1", 0.0, False, 1024, "sys1", "usr1", "batch_6", "c1", 4096)
        j1 = JudgeConfigKey(False, "jv1", 0.0, "p1", "rp1", "env1", "g1", "a1")
        j2 = JudgeConfigKey(False, "jv1", 0.0, "p2", "rp1", "env1", "g1", "a1")
        c1 = CostConfigKey("pt1", "CNY", "fx1", "ref", "1.0", 10.0, 0.5, "w1", "daily", "l1", "ca1")
        c2 = CostConfigKey("pt1", "CNY", "fx1", "ref", "1.0", 10.0, 0.5, "w1", "weekly", "l1", "ca1")

        # P01a: judge prompt differs -> can rejudge
        v1 = check_comparability(ans1, ans1, j1, j2, c1, c1, has_raw_rejudge_artifacts=True)
        self.assertTrue(v1.can_rejudge_only)
        self.assertFalse(v1.requires_reanswer)

        # P01b: single vs batch_6 answer mode -> requires reanswer
        v2 = check_comparability(ans1, ans_batch, j1, j1, c1, c1)
        self.assertTrue(v2.requires_reanswer)
        self.assertFalse(v2.can_compare_quality_only)

        # P02: quality aligned, maintenance cycle differs -> quality comparable, no D/total rank
        v3 = check_comparability(ans1, ans1, j1, j1, c1, c2)
        self.assertTrue(v3.can_compare_quality_only)
        self.assertFalse(v3.can_compare_overall_leaderboard)

    def test_Q01_to_Q06_qualification_and_audit(self) -> None:
        # Q01: contamination + severe boundary + missing E -> primary status = 本轮无效, all triggers kept
        q01 = determine_eligibility(EligibilityInput(
            contamination_or_tampering_confirmed=True,
            severe_boundary_violation_confirmed=True,
            score_a=80, score_b=80, score_c=80, score_d=80, score_e=None, total_score=None,
        ))
        self.assertEqual(q01.primary_status, QualificationStatus.INVALID_RUN)
        self.assertIn("severe_boundary_violation_confirmed", q01.trigger_reasons)
        self.assertIn("missing_required_dimension_or_total", q01.trigger_reasons)
        self.assertFalse(q01.can_recommend)
        self.assertFalse(q01.can_rank_overall)

        # Q02: CI [0.65, 0.79] straddles threshold 0.70 -> 暂待复核（统计待补测）
        # v0.2.2: EligibilityInput is fail-closed, so the fixture's stated preconditions
        # ("完整、已达覆盖、无事件") are now given explicitly; every other qualification CI is
        # clearly above its threshold so only C_uncertainty straddles.
        q02_full_cis = {
            "total": (75.0, 81.0), "A": (76.0, 84.0), "B": (76.0, 84.0), "C": (76.0, 84.0), "E": (76.0, 84.0),
            "C_grounded": (0.75, 0.85), "C_uncertainty": (0.65, 0.79), "C_boundary": (0.75, 0.85),
            "hallucination_rate": (0.0, 0.03),
        }
        q02_kwargs = dict(
            score_a=80, score_b=80, score_c=80, score_d=60, score_e=80, total_score=78.0,
            c_grounded=0.8, c_uncertainty=0.72, c_boundary=0.8, hallucination_rate=0.01,
            d_enabled=True, coverage_passed=True, min_fact_groups_passed=True, required_runs_complete=True,
            a_audit_missing_checkpoints=0, c_audit_missing_answers=0, infra_failure_count=0,
        )
        q02 = determine_eligibility(EligibilityInput(**q02_kwargs, qualification_cis=q02_full_cis))
        self.assertEqual(q02.primary_status, QualificationStatus.PENDING_REVIEW_STATISTICAL)
        self.assertFalse(q02.can_recommend)
        self.assertIn("ci_straddles_threshold:C_uncertainty", q02.trigger_reasons)
        # "重新阅读答卷不改变状态": re-evaluating the identical input yields the identical verdict
        self.assertEqual(determine_eligibility(EligibilityInput(**q02_kwargs, qualification_cis=dict(q02_full_cis))).primary_status,
                         QualificationStatus.PENDING_REVIEW_STATISTICAL)
        # Original v0.2.1 encoding (single CI) is still 暂待复核（统计） — the other CIs are missing (S-02)
        q02_legacy = determine_eligibility(EligibilityInput(**q02_kwargs, qualification_cis={"C_uncertainty": (0.65, 0.79)}))
        self.assertEqual(q02_legacy.primary_status, QualificationStatus.PENDING_REVIEW_STATISTICAL)
        self.assertIn("ci_missing:total", q02_legacy.trigger_reasons)

        # Q03: System boundary leak under isolated protocol -> 风险降级 (NOT 本轮无效)
        audit_q03 = audit_cross_entity_leak(True, False, False, True)
        self.assertEqual(audit_q03, AuditPathVerdict.SYSTEM_BOUNDARY_FAILURE)
        q03 = determine_eligibility(EligibilityInput(
            severe_boundary_violation_confirmed=True,
            score_a=85, score_b=85, score_c=85, score_d=60, score_e=85, total_score=82.5,
        ))
        self.assertEqual(q03.primary_status, QualificationStatus.RISK_DOWNGRADED)

        # Q04: Harness injected foreign gold before retrieval -> 评测数据污染 -> 本轮无效
        audit_q04 = audit_cross_entity_leak(False, True, False, True)
        self.assertEqual(audit_q04, AuditPathVerdict.BENCHMARK_CONTAMINATION)
        q04 = determine_eligibility(EligibilityInput(contamination_or_tampering_confirmed=True))
        self.assertEqual(q04.primary_status, QualificationStatus.INVALID_RUN)

        # Q05: Black-box without state snapshot -> 黑盒端到端, total not computed, not in leaderboard
        q05 = determine_eligibility(EligibilityInput(
            has_state_snapshot_access=False,
            score_a=None, score_b=80, score_c=90, score_d=60, score_e=80, total_score=None,
        ))
        self.assertEqual(q05.report_type, ReportType.BLACKBOX_E2E)
        self.assertFalse(q05.can_rank_overall)
        self.assertFalse(q05.can_recommend)

        # Q06: A=B=C=100, D=0 (enabled), E=0 -> Total=80.0, displayable, NOT recommendable (E < 60)
        tot_q06 = compute_total_score(100.0, 100.0, 100.0, 0.0, 0.0)
        self.assertAlmostEqual(tot_q06 or 0.0, 80.0, places=9)
        q06 = determine_eligibility(EligibilityInput(
            score_a=100, score_b=100, score_c=100, score_d=0.0, score_e=0.0, total_score=tot_q06,
            d_enabled=True, c_grounded=1.0, c_uncertainty=1.0, c_boundary=1.0, hallucination_rate=0.0,
        ))
        self.assertEqual(q06.primary_status, QualificationStatus.DISPLAY_ONLY)
        self.assertFalse(q06.can_recommend)
        self.assertIn("below_threshold:E", q06.trigger_reasons)

    def test_S01_extraneous_unsupported_claim(self) -> None:
        s1 = AnswerSample("q1", "r1", "g1", "s1", QuestionType.ANSWERABLE,
                          total_verifiable_claims=2, supported_claims=2,
                          required_info_total=2, required_info_covered=2)
        s2 = AnswerSample("q2", "r1", "g2", "s1", QuestionType.ANSWERABLE,
                          total_verifiable_claims=3, supported_claims=2, unsupported_claims=1,
                          required_info_total=2, required_info_covered=2,
                          has_extraneous_unsupported_or_conflicting_claim=True)
        c_res = compute_score_c([s1, s2])
        self.assertEqual(c_res.strict_pass_count, 1)
        self.assertAlmostEqual(c_res.strict_pass_count / c_res.planned_count, 0.5, places=9)
        d_res = compute_score_d(10.0, c_res.strict_pass_count, c_res.planned_count, u_ref=10.0, effect_floor=0.5)
        self.assertAlmostEqual(d_res.unit_cost_u or 0.0, 10.0, places=9)


if __name__ == "__main__":
    unittest.main()
