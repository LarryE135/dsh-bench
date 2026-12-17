"""v0.2.3 merge: integration of fix3-core's scoring/data helpers into fix3-exec's harness/pipeline.py.

1. build_tapped_retrieval_sample(...) gets budget_tokens=self.budget_tokens (both call sites)
2. judge_parse_failures / cross_entity_path_unclear enter EligibilityInput (no post-hoc status rewrite)
3. formal main-suite gate = scoring.sealed_manifest.check_formal_main_suite; ONE sealed-manifest verifier
4. bootstrap strata = planned_strata_groups(main_suite, audit_suite)
5. paraphrase stability uses paraphrase_qids(suite), not a '_para' suffix
6. D status '设施故障需重跑' is displayed and handled by eligibility
7. exec's opaque per-run session ids compose with core's opaque sealed ids (qid -> answer joins intact)
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

import harness.pipeline as P  # noqa: E402
from adapters.base import MemoryPluginAdapter, PluginMetadata, RetrievedChunk, TurnEvent  # noqa: E402
from adapters.baselines import FullStateMemoryAdapter  # noqa: E402
from harness.integrity import sign_sealed_manifest, verify_sealed_bundle  # noqa: E402
from harness.pipeline import BenchmarkPipeline, render_leaderboard_markdown  # noqa: E402
from harness.report_html import render_leaderboard_html  # noqa: E402
from judges.evaluators import OfflineAnswerAndJudgeEngine  # noqa: E402
from scoring.bootstrap import planned_strata_groups  # noqa: E402
from scoring.eligibility import EligibilityInput, determine_eligibility  # noqa: E402
from scoring.models import AuditPathVerdict, QualificationStatus  # noqa: E402
from scoring.multi_run import RunSummary, aggregate_multi_run  # noqa: E402
from scoring.sealed_manifest import build_sealed_manifest, verify_sealed_manifest  # noqa: E402

DEV_MAIN = ROOT / "datasets" / "dev" / "main_suite.json"
DEV_AUDIT = ROOT / "datasets" / "audit" / "cross_subject_audit.json"


def _run(td: Path, adapter=None, **kw) -> Dict[str, Any]:
    pipe_kw = {k: kw.pop(k) for k in ("judge_engine", "formal", "budget_tokens", "sealed_attestation") if k in kw}
    pipe = BenchmarkPipeline(ROOT, runs_root=Path(td), **pipe_kw)
    return pipe.evaluate_plugin(adapter or FullStateMemoryAdapter(), u_ref=0.01, effect_floor=0.1,
                                num_runs=kw.pop("num_runs", 1), bootstrap_iterations=kw.pop("bootstrap_iterations", 5), **kw)


class ParseFailJudge(OfflineAnswerAndJudgeEngine):
    """Offline judge that reports N un-parseable verdicts (like HTTPJudgeEngineAdapter.stats)."""

    def __init__(self, n: int) -> None:
        super().__init__()
        self.n = n
        self.stats = {"parse_failures": n}

    def reset_stats(self) -> None:
        self.stats = {"parse_failures": self.n}


class UnclearJudge(OfflineAnswerAndJudgeEngine):
    def verify_answer_two_step(self, *a, **k):
        s, _v = super().verify_answer_two_step(*a, **k)
        return s, AuditPathVerdict.PATH_UNCLEAR


class TestBudgetTokensWired(unittest.TestCase):
    def test_both_call_sites_pass_budget(self) -> None:
        seen: List[Any] = []
        real = P.build_tapped_retrieval_sample

        def spy(*a, **k):
            seen.append(k.get("budget_tokens", "MISSING"))
            return real(*a, **k)

        with tempfile.TemporaryDirectory() as td, mock.patch.object(P, "build_tapped_retrieval_sample", spy):
            _run(Path(td), budget_tokens=123)
        self.assertTrue(seen)
        self.assertEqual(set(seen), {123})  # live retrieve path AND harness-side re-derivation


class TestEligibilityInputsWired(unittest.TestCase):
    def test_parse_failures_go_through_state_machine(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = _run(Path(td), judge_engine=ParseFailJudge(2))
        # smoke on public dev data would be 展示成绩 at ④; ③ wins by priority now (no post-hoc rewrite)
        self.assertEqual(rep["primary_status"], QualificationStatus.PENDING_REVIEW_DISPUTE.value)
        self.assertTrue(any(t.startswith("judge_parse_failures=2") for t in rep["trigger_reasons"]))
        self.assertEqual(sum(1 for t in rep["trigger_reasons"] if "judge_parse_failures" in t), 1)
        self.assertFalse(rep["can_recommend"])

    def test_zero_parse_failures_reported_not_unreported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = _run(Path(td))
        self.assertNotIn("judge_parse_failures_unreported", rep["trigger_reasons"])

    def test_path_unclear_counts_to_dispute(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = _run(Path(td), judge_engine=UnclearJudge())
        self.assertEqual(rep["primary_status"], QualificationStatus.PENDING_REVIEW_DISPUTE.value)
        self.assertTrue(any(t.startswith("cross_entity_path_unclear=") for t in rep["trigger_reasons"]))

    def test_no_path_unclear_no_trigger(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = _run(Path(td))
        self.assertFalse(any("cross_entity_path_unclear" in t for t in rep["trigger_reasons"]))


class TestFormalGateAndBootstrap(unittest.TestCase):
    def test_formal_pipeline_uses_core_main_suite_gate(self) -> None:
        d = json.loads(DEV_MAIN.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "outside" / "main.json"   # demo suite OUTSIDE datasets/ (review r10)
            out.parent.mkdir()
            out.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            rep = _run(Path(td) / "r", formal=True, suite_path=out)
        self.assertFalse(rep["formal_eligible"])
        for r in ("main_suite_not_sealed", "sealed_manifest_missing"):
            self.assertIn(r, rep["formal_ineligible_reasons"])

    def test_bootstrap_strata_from_frozen_package(self) -> None:
        seen: List[Dict[str, List[str]]] = []
        real = P.stratified_cluster_bootstrap

        def spy(strata, *a, **k):
            seen.append({k_: list(v) for k_, v in strata.items()})
            return real(strata, *a, **k)

        with tempfile.TemporaryDirectory() as td, mock.patch.object(P, "stratified_cluster_bootstrap", spy):
            _run(Path(td))
        want = planned_strata_groups(json.loads(DEV_MAIN.read_text(encoding="utf-8")),
                                     json.loads(DEV_AUDIT.read_text(encoding="utf-8")))
        self.assertTrue(seen)
        for path in sorted((ROOT / "datasets" / "migrations").glob("unit_*.json")):
            unit = json.loads(path.read_text(encoding="utf-8"))
            for sid, groups in planned_strata_groups(unit).items():
                key = "migration:" + json.dumps([unit["suite_id"], sid], ensure_ascii=False)
                want[key] = groups
        self.assertEqual(seen[0], want)

    def test_paraphrase_by_flag_not_suffix(self) -> None:
        captured: List[Any] = []
        real = P.compute_paraphrase_and_run_stability

        def spy(a, b, *r, **k):
            captured.append((list(a), list(b)))
            return real(a, b, *r, **k)

        d = json.loads(DEV_MAIN.read_text(encoding="utf-8"))
        n_para = sum(1 for q in d["questions"] if q.get("is_paraphrase"))
        self.assertGreater(n_para, 0)
        opaque = json.loads(json.dumps(d))
        new_ids = {q["qid"]: "q_" + hashlib.sha256(f"{i}".encode()).hexdigest()[:12]
                   for i, q in enumerate(opaque["questions"])}
        for q in opaque["questions"]:
            q["qid"] = new_ids[q["qid"]]  # opaque, no '_para'
            if "paired_origin_qid" in q:
                q["paired_origin_qid"] = new_ids[q["paired_origin_qid"]]
        with tempfile.TemporaryDirectory() as td, mock.patch.object(P, "compute_paraphrase_and_run_stability", spy):
            p1 = Path(td) / "a" / "main.json"
            p1.parent.mkdir()
            p1.write_text(json.dumps(opaque, ensure_ascii=False), encoding="utf-8")
            _run(Path(td) / "r1")
            _run(Path(td) / "r2", suite_path=p1)
        self.assertEqual(len(captured), 2)
        self.assertEqual([len(series) for series in captured[0]], [1, 1])
        self.assertEqual(captured[0], captured[1])  # same paraphrase split with suffix-free opaque qids


class TestInfraDStatus(unittest.TestCase):
    def test_infra_d_status_displayed_and_not_recommendable(self) -> None:
        runs = [RunSummary(run_id=f"r{i}", score_a=80.0, score_b=80.0, score_c=80.0, score_e=80.0, c_grounded=0.9,
                           c_uncertainty=0.9, c_boundary=0.9, converted_cost=1.0, actual_billed_cost=1.0,
                           cost_verifiable=True, strict_pass_count=8, planned_count=10, valid_response_count=10,
                           confirmed_fabrication_count=0, overall_coverage_rate=1.0, key_stratum_coverage_rates={"s": 1.0},
                           a_audit_missing_checkpoints=0, c_audit_missing_answers=0, infra_failure_count=(1 if i == 0 else 0))
                for i in range(3)]
        agg = aggregate_multi_run(runs, u_ref=0.1, effect_floor=0.1, required_min_runs=3)
        self.assertEqual(agg.score_d_detail.status, "设施故障需重跑")
        self.assertIsNone(agg.score_d_detail.score)
        v = determine_eligibility(EligibilityInput(
            has_state_snapshot_access=True, has_context_log_access=True, contamination_or_tampering_confirmed=False,
            severe_fabrication_confirmed=False, severe_boundary_violation_confirmed=False,
            score_a=agg.score_a, score_b=agg.score_b, score_c=agg.score_c, score_d=agg.score_d_detail.score,
            score_e=agg.score_e, total_score=agg.total_score, d_enabled=(agg.score_d_detail.status == "ok"),
            c_grounded=agg.c_grounded, c_uncertainty=agg.c_uncertainty, c_boundary=agg.c_boundary,
            hallucination_rate=agg.hallucination_rate, coverage_passed=True, min_fact_groups_passed=True,
            required_runs_complete=agg.required_runs_complete, qualification_cis={},
            a_audit_missing_checkpoints=0, c_audit_missing_answers=0, infra_failure_count=agg.infra_failure_count,
            judge_parse_failures=0, cross_entity_path_unclear=0))
        self.assertEqual(v.primary_status, QualificationStatus.DISPLAY_ONLY)
        self.assertIn("cost_D_not_enabled", v.trigger_reasons)
        self.assertTrue(any(t.startswith("infra_failure_rerun_required=") for t in v.trigger_reasons))
        # pipeline publishes the D status string verbatim; both renderers accept it
        res = {"plugin": {"plugin_id": "x"}, "report_type": "t", "primary_status": v.primary_status.value,
               "formal_eligible": False, "scores": {"A": 80.0, "B": 80.0, "C": 80.0, "D": agg.score_d_detail.status,
                                                     "E": 80.0, "Total": "不计算"},
               "bootstrap_cis": {}, "install_and_compat": {}}
        payload = {"rubric_version": "v0.2.1", "u_ref_cny": 0.1, "effect_floor": 0.1, "results": [res]}
        self.assertIn("设施故障需重跑", render_leaderboard_markdown(payload))
        self.assertIn("设施故障需重跑", render_leaderboard_html(payload))


class _Reached(Exception):
    pass


class TestCliFormalMainSuiteGate(unittest.TestCase):
    """The CLI formal path (calibration gate stubbed) refuses a bundle whose main suite fails the core gate,
    and lets a generator-made sealed bundle through to pipeline construction."""

    def _call(self, bundle: Path, td: Path):
        import argparse
        import cli
        from harness import ed25519
        td.mkdir(parents=True, exist_ok=True)
        reviewer_keys = td / "test_reviewer_keys.json"
        reviewer_keys.write_text(json.dumps({f"reviewer-{i}": ed25519.public_key(os.urandom(32)).hex()
                                             for i in range(2)}), encoding="utf-8")
        args = argparse.Namespace(reviewer_keys=reviewer_keys, plugin_subprocess=["candidate:Adapter"], formal=True, sealed_root=str(bundle), runs_dir=str(td), suite=None, adapter=[], plugin_upstream="http://localhost/v1", answer_model_version="test-reader",
                                  plugin_jail="auto", plugin_url=None, require_calibration_gate=False,
                                  skip_calibration_gate=False, judge_url=None, model_profile=None, runs=3,
                                  bootstrap=10000, resume=False, rejudge_only=False, config_profile="stock_default")
        seen = []

        def boom(*a, **k):
            seen.append(k)
            raise _Reached()
        with mock.patch.object(cli, "_check_calibration_gate", return_value=None), \
                mock.patch.object(cli, "BenchmarkPipeline", boom):
            try:
                rc = cli.cmd_smoke_test(args)
            except _Reached:
                rc = "reached_pipeline"
        return rc

    def test_cli_gate(self) -> None:
        import datasets.generate_sealed_blueprint as G
        from test_v24_sealed_data import make_private_pool, strong_secret
        secret = strong_secret("v023-merge-cli-gate")
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"MEMBENCH_SEALED_SECRET": secret}):
            b = Path(td) / "bundle"
            G.write_sealed_bundle(b, secret, make_private_pool(random.Random(5)))
            from harness.dataset_audit import audit_dataset_file
            self.assertFalse(audit_dataset_file(b / "main_suite.json").formal_independence_ready)
            self.assertEqual(self._call(b, Path(td) / "r1"), 2)
            with mock.patch("cli.audit_dataset_file") as audited, mock.patch("cli.validate_formal_workload"):
                audited.return_value.formal_independence_ready = True
                self.assertEqual(self._call(b, Path(td) / "r1"), "reached_pipeline")
            # flip the suite to split "sealed_test" and re-sign: bytes attested, but the core gate refuses
            suite = json.loads((b / "main_suite.json").read_text(encoding="utf-8"))
            suite["split"] = "sealed_test"
            (b / "main_suite.json").write_text(json.dumps(suite, ensure_ascii=False), encoding="utf-8")
            man = json.loads((b / "sealed_manifest.json").read_text(encoding="utf-8"))
            man["suite_sha256"] = hashlib.sha256((b / "main_suite.json").read_bytes()).hexdigest()
            man = sign_sealed_manifest({k: v for k, v in man.items() if k != "signature"}, secret)
            (b / "sealed_manifest.json").write_text(json.dumps(man), encoding="utf-8")
            (b / "SHA256SUMS.json").unlink()  # optional legacy checksums; the signed manifest is authoritative
            self.assertIsNotNone(verify_sealed_bundle(b, ROOT / "datasets")[0])
            self.assertEqual(self._call(b, Path(td) / "r2"), 2)


class TestDualS12(unittest.TestCase):
    def test_dual_eligibility_path_unclear_is_dispute(self) -> None:
        from scoring import dual_impl as D
        base = {"contamination": False, "severe": False, "dispute": False, "blackbox": False,
                "audit_a": 0, "audit_c": 0, "infra": 0, "judge_parse_failures": 0,
                "metrics": {"total": 70, "A": 70, "B": 70, "C": 70, "D": 50, "E": 70, "C_grounded": .8,
                            "C_uncertainty": .8, "C_boundary": .8, "hallucination_rate": 0.0},
                "prereqs": {"d_enabled": True, "coverage": True, "groups": True, "runs": True},
                "cis": {"total": (65, 75), "A": (65, 75), "B": (65, 75), "C": (65, 75), "E": (65, 75),
                        "C_grounded": (.7, .9), "C_uncertainty": (.75, .9), "C_boundary": (.75, .9),
                        "hallucination_rate": (0.0, 0.01)}}
        self.assertEqual(D.d_eligibility(base), "可推荐")
        for pu, want in ((0, "可推荐"), (None, "可推荐"), (1, "暂待复核（判分争议）"), (-1, "暂待复核（判分争议）"),
                         (True, "暂待复核（判分争议）")):
            self.assertEqual(D.d_eligibility(dict(base, cross_entity_path_unclear=pu)), want, pu)


class SessionRecorder(MemoryPluginAdapter):
    """Honest full-history plugin that records the session ids / turn ids it is shown."""

    def __init__(self) -> None:
        self.inner = FullStateMemoryAdapter()
        self.sessions: List[str] = []

    def metadata(self) -> PluginMetadata:
        m = self.inner.metadata()
        return PluginMetadata(**{**m.__dict__, "plugin_id": "session-recorder"})

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def reset(self, namespace: str) -> None:
        self.inner.reset(namespace)

    def ingest_turn(self, event: TurnEvent) -> None:
        self.sessions.append(event.session_id)
        self.inner.ingest_turn(event)

    def retrieve(self, subject_id, query, budget_tokens) -> List[RetrievedChunk]:
        return self.inner.retrieve(subject_id, query, budget_tokens)

    def snapshot_state(self, *a):
        return self.inner.snapshot_state(*a)

    def trigger_maintenance(self, *a):
        return self.inner.trigger_maintenance(*a)

    def get_frozen_state_mapping(self):
        return self.inner.get_frozen_state_mapping()

    def state_mapping_sha256(self):
        return self.inner.state_mapping_sha256()


class TestOpaqueIdsCompose(unittest.TestCase):
    def test_sealed_opaque_ids_and_per_run_session_hmac(self) -> None:
        import datasets.generate_sealed_blueprint as G
        from test_v24_sealed_data import make_private_pool, strong_secret
        secret = strong_secret("v023-merge-compose")
        suite = G.build_sealed_suite(seed=secret, private_pool=make_private_pool(random.Random(99)))
        sealed_sessions = {t["session_id"] for t in suite["turns"]}
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "bundle" / "main_suite.json"
            sp.parent.mkdir()
            sp.write_text(json.dumps(suite, ensure_ascii=False), encoding="utf-8")
            rec = SessionRecorder()
            rep = _run(Path(td) / "r", adapter=rec, suite_path=sp, num_runs=2)
            # plugin never sees the sealed session ids, only per-run HMAC ids; two runs -> disjoint id sets
            self.assertTrue(rec.sessions)
            self.assertFalse(set(rec.sessions) & sealed_sessions)
            half = len(rec.sessions) // 2
            # qid -> answer join: every planned main-suite question answered and judged exactly once per run
            planned = {q["qid"] for q in suite["questions"]}
            root = Path(td) / "r"
            jdg_files = sorted(root.rglob("*__04_judgments.jsonl"))
            self.assertTrue(jdg_files)
            judged = []
            for f in jdg_files:
                for line in f.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        judged.append(json.loads(line)["qid"])
            for qid in planned:
                self.assertEqual(judged.count(qid), 2, qid)
        self.assertGreater(half, 0)
        self.assertNotEqual(rep["scores"]["C"], "未测")
        self.assertEqual(rep["runs"][0]["planned_count"], rep["runs"][1]["planned_count"])


class TestOneSealedVerifier(unittest.TestCase):
    def test_exec_bundle_check_accepts_core_generator_manifest(self) -> None:
        import datasets.generate_sealed_blueprint as G
        from test_v24_sealed_data import make_private_pool, strong_secret
        secret = strong_secret("v023-merge-one-verifier")
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"MEMBENCH_SEALED_SECRET": secret}):
            b = Path(td) / "bundle"
            man = G.write_sealed_bundle(b, secret, make_private_pool(random.Random(7)))
            self.assertTrue(verify_sealed_manifest(b / "sealed_manifest.json", key=secret).ok)
            att, problems = verify_sealed_bundle(b, ROOT / "datasets")
            self.assertIsNotNone(att, problems)
            self.assertIn(str((b / "main_suite.json").resolve()), att["files"])
            self.assertEqual(att["suite_sha256"], man["suite_sha256"])
            self.assertEqual(len(att["files"]), 1 + len(man["units"]))
            # exec's producer helper emits exactly core's format
            body = {k: v for k, v in man.items() if k != "signature"}
            self.assertEqual(sign_sealed_manifest(body, secret)["signature"], man["signature"])
            # weak secret refused by the single verifier
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"MEMBENCH_SEALED_SECRET": "sec"}):
            att, problems = verify_sealed_bundle(Path(td), ROOT / "datasets")
            self.assertIsNone(att)
            self.assertTrue(problems[0].startswith("sealed_secret_rejected"), problems)

    def test_extra_manifest_key_rejected(self) -> None:
        import datasets.generate_sealed_blueprint as G
        from test_v24_sealed_data import make_private_pool, strong_secret
        secret = strong_secret("v023-merge-extra-key")
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"MEMBENCH_SEALED_SECRET": secret}):
            b = Path(td) / "bundle"
            man = G.write_sealed_bundle(b, secret, make_private_pool(random.Random(8)))
            body = {k: v for k, v in man.items() if k != "signature"}
            body["note"] = "x"
            (b / "sealed_manifest.json").write_text(json.dumps(sign_sealed_manifest(body, secret)), encoding="utf-8")
            att, problems = verify_sealed_bundle(b, ROOT / "datasets")
        self.assertIsNone(att)
        self.assertTrue(any(p.startswith("manifest_keys_mismatch") for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
