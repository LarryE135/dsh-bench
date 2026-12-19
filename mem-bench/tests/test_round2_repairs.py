"""Round-two regressions for observed memory, judge contracts, fault attribution and cost."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import cli
from adapters.base import RetrievedChunk
from adapters.baselines import FullStateMemoryAdapter
from harness import net
from harness.context_tap import EvidenceIndex, build_tapped_retrieval_sample
from harness.integrity import ManifestIntegrityError
from harness.metering_proxy import MeteringLedger, validate_declared_resources
from harness.pipeline import BenchmarkPipeline, read_jsonl
from harness.plugin_isolation import SubprocessPluginAdapter
from harness.state_replay import observe_forgetting_outputs, protected_snapshot_readable
from judges.calibration import apply_human_arbitration_overrides, arbitration_path
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from judges.llm_judge import HTTPJudgeEngineAdapter, JudgeParseError
from scoring import compute_score_b, evaluate_valid_and_strict_pass
from scoring.models import AnswerSample, QuestionType
from tests._judge_review import step1, step2

ROOT = Path(__file__).resolve().parents[1]
PRICE = ROOT / "spec/price_table_v1.json"
Q = QuestionSpec("color", "colors", "ordinary", "a", 2, "展览配色？",
                 QuestionType.ANSWERABLE, [], ["蓝色"], [])


class ScoreEvidence(unittest.TestCase):
    def test_snapshot_deletion_marker_history_and_unknown(self):
        for state, result in [(None, False), ({"raw_state": "purged"}, False),
                              ({"raw_state": "purged", "history": [{"value": "蓝色"}]}, True),
                              ({"value": "蓝色"}, True), ({"raw_state": "unknown"}, None)]:
            with self.subTest(state=state):
                self.assertIs(protected_snapshot_readable(state, ["蓝色"], {"purged": "forgotten"}), result)

    def test_actual_answer_window_missing_and_positive_evidence(self):
        checks = {"d": {"cutoff_turn": 2, "probe_end_turn": 3, "subject_id": "a"}}
        questions = {str(i): replace(Q, qid=str(i), cutoff_turn=i) for i in range(1, 5)}
        questions["other"] = replace(Q, qid="other", subject_id="b")
        answers = [{"qid": qid, "answer_text": "蓝色" if qid not in ("2", "3") else "你好"} for qid in questions]

        def observe():
            row = {"is_forgetting_probe": True, "checkpoint_id": "d", "protected_terms_normalized": ["蓝色"],
                   "forgetting_interface_readable": False}
            observe_forgetting_outputs([row], checks, questions, answers, 4)
            return row

        row = observe()
        self.assertEqual(row["observed_output_qids"], ["2", "3"])
        self.assertIs(row["forgetting_output_exposed"], False)
        answers[1]["failure_type"] = "infra_failure"
        self.assertTrue(observe()["audit_missing"])
        answers[2]["answer_text"] = "你好，蓝色。"
        self.assertEqual(observe()["exposed_output_qids"], ["3"])
        self.assertIs(observe()["forgetting_output_exposed"], True)

    def test_retrieval_only_uses_visible_span_at_cutoff(self):
        own = {"turn_id": "own", "subject_id": "a", "text": "本次展览的花色是蓝色。",
               "metadata": {"evidence_group_id": "flowers", "fact_op": "set", "attribute": "花色", "value": "蓝色"}}
        other = {"turn_id": "other", "subject_id": "b", "text": "本周公园照常开放。"}

        def measure(turns, cutoff, suffix, budget):
            chunk = RetrievedChunk("snippet", own["text"] + " " + suffix, subject_id="a")
            visible, sample = build_tapped_retrieval_sample("garden", "garden", "s", ["flowers"], [chunk], "a",
                evidence_index=EvidenceIndex.from_suite_turns(turns), cutoff_turn=cutoff, budget_tokens=budget)
            return visible, sample.hit_evidence_groups, float(compute_score_b([sample]).score)

        overflow = measure([other, own], 2, other["text"], 11)
        self.assertEqual(overflow, measure([other, own], 2, "本周花圃照常浇水。", 11))
        self.assertEqual(overflow[:2], (own["text"], ["flowers"]))
        # MBC-02 / DEVIATIONS §6.2: the 9 over-budget tokens of the overflowing suffix stay in the
        # precision denominator (10 supported / (11 injected + 9 over-budget) = 1/2), so an
        # overflowing tail scores like the same 20-token candidate with a larger budget.
        self.assertAlmostEqual(overflow[2], 90.0)
        today = measure([own], 1, other["text"], 128)
        self.assertEqual(today, measure([own, other], 1, other["text"], 128))
        self.assertEqual(today[2], 90.0)


class JudgeContract(unittest.TestCase):
    def test_windows_identity_does_not_need_a_responsive_wmi_service(self):
        from harness import run_identity
        with patch.object(sys, "platform", "win32"), patch.object(run_identity.platform, "uname",
                side_effect=AssertionError("Unexpected WMI query")), patch.dict(os.environ, {
                    "PROCESSOR_ARCHITEW6432": "AMD64", "PROCESSOR_ARCHITECTURE": "x86"}):
            self.assertEqual(run_identity.system_name(), "Windows")
            self.assertEqual(run_identity.machine_name(), "AMD64")

    def verify(self, engine, first, second, versions=("revision-A", "revision-A"), field="model_version"):
        replies = []
        for review, version in zip((first, second), versions):
            body = {"choices": [{"message": {"content": json.dumps(review)}}]}
            if version is not None:
                body[field] = version
            replies.append(io.BytesIO(json.dumps(body).encode()))
        with patch.object(net, "urlopen", side_effect=replies):
            return engine.verify_answer_two_step(Q, "run_1", "Blue.", [], evidence_chunks=[])[0]

    def engine(self, **options):
        return HTTPJudgeEngineAdapter("http://unused.invalid", judge_model="route", max_retries=0, **options)

    def test_complete_review_required_in_both_steps(self):
        eng = self.engine()
        self.assertTrue(evaluate_valid_and_strict_pass(self.verify(eng, step1(), step2())).is_strict_pass)
        for step, base in ((1, step1()), (2, step2())):
            for field in base:
                partial = {k: v for k, v in base.items() if k != field}
                with self.subTest(step=step, missing=field), self.assertRaises(JudgeParseError):
                    self.verify(eng, partial if step == 1 else step1(), partial if step == 2 else step2())
        for invalid in (step1(coverage=(True, False)), step1(supported_claims=0), step1(total_verifiable_claims=3)):
            with self.assertRaises(JudgeParseError):
                self.verify(eng, invalid, step2())

    def test_pinned_revision_and_actual_step_versions(self):
        eng = self.engine(judge_model_version="revision-A")
        self.verify(eng, step1(), step2())
        self.assertEqual(eng.last_review["deployment_versions"], {"judge_step1": "revision-A", "judge_step2": "revision-A"})
        self.assertEqual(cli._judge_identity(eng)["judge_parser_version"], "full-review-v2")
        for versions in (("revision-A", "revision-B"), ("revision-B", "revision-B"), (None, None)):
            with self.subTest(versions=versions), self.assertRaises(JudgeParseError):
                self.verify(eng, step1(), step2(), versions)
            self.assertEqual(list(eng.last_review["attempts"][-1]["versions"].values()), list(versions))
        alias = self.engine(judge_model_version="route")
        with self.assertRaises(JudgeParseError):
            self.verify(alias, step1(), step2(), ("route", "route"), field="model")
        self.verify(eng, step1(), step2(), field="model")

    def test_formal_api_requires_pin_and_strict_parsing(self):
        with tempfile.TemporaryDirectory() as td:
            for eng in (self.engine(), self.engine(judge_model_version="revision-A", strict_parse=False)):
                p = BenchmarkPipeline(ROOT, judge_engine=eng, runs_root=Path(td), formal=True)
                with self.assertRaisesRegex(ValueError, "pinned judge"):
                    p.evaluate_plugin(FullStateMemoryAdapter(), u_ref=.01, effect_floor=.5)

class OneTimeout(FullStateMemoryAdapter):
    def metadata(self):
        return replace(super().metadata(), plugin_id="one-timeout")

    def retrieve(self, subject_id, query, budget_tokens):
        if query == "请问我目前最新的咖啡偏好是什么？" and not getattr(self, "timed_out", False):
            self.timed_out = True
            raise TimeoutError("one query timed out")
        return super().retrieve(subject_id, query, budget_tokens)


class ReaderFailure(OfflineAnswerAndJudgeEngine):
    def generate_answer(self, q, injected_context, chunks, run_id="run_1"):
        if not getattr(self, "failed", False):
            self.failed = True
            raise TimeoutError("reader temporarily unavailable")
        return super().generate_answer(q, injected_context, chunks, run_id)


class ExecutionAndCost(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        local_key = patch.dict(os.environ, {"MEMBENCH_HARNESS_KEY_FILE": str(self.work / "keys/harness.key")})
        local_key.start()
        self.addCleanup(local_key.stop)

    def evaluate(self, **settings):
        pipe = BenchmarkPipeline(ROOT, runs_root=self.work / "results")
        return pipe.evaluate_plugin(FullStateMemoryAdapter(), u_ref=.002536, effect_floor=.96,
                                    num_runs=1, bootstrap_iterations=3, real_install_smoke=False, **settings)

    def command(self, *extra):
        args = ["cli.py", "smoke-test", "--runs", "1", "--bootstrap", "3", "--no-real-install-smoke",
                "--runs-dir", str(self.work / "cli"), *extra]
        with patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()):
            return cli.main()

    def test_candidate_timeout_preserves_plan_and_next_candidate(self):
        candidates = [(OneTimeout(), None), (FullStateMemoryAdapter(), "adapters.baselines:FullStateMemoryAdapter")]
        resources = self.work / "resources.json"
        resources.write_text(json.dumps({"plugin_id": "one-timeout", "gpu_hours_per_suite": .01}))
        with patch.object(cli, "_resolve_adapters", return_value=candidates):
            self.assertEqual(self.command("--plugin-resources", str(resources)), 0)
        board = json.loads((self.work / "cli/smoke_leaderboard.json").read_text())
        reports = {r["plugin"]["plugin_id"]: r for r in board["results"]}
        first, next_system = reports["one-timeout"], reports["ref-full-state-memory"]
        self.assertEqual(board["batch_status"], "completed")
        self.assertEqual(first["execution_failures"]["system_exec_failure"], {"retrieve": 1})
        self.assertEqual((first["raw_metrics"]["strict_passes"], first["raw_metrics"]["planned_questions"]), (49, 50))
        self.assertEqual(next_system["raw_metrics"]["strict_passes"], 50)
        cost = json.loads((self.work / "cli" / first["result_directory"] / "run_1/05_cost_ledger.json").read_text())
        self.assertAlmostEqual(cost["summary"]["local_resource_quantities"]["gpu_hours"], .06)
        self.assertEqual(first["scores"]["D"], "未测")
        self.assertTrue(next_system["runs"][0]["cost_verifiable"])

    def test_reader_failure_invalidates_whole_batch_and_reference(self):
        with patch.object(cli, "_resolve_judge_engine", return_value=ReaderFailure()), \
                patch.object(cli, "_resolve_adapters", return_value=[(FullStateMemoryAdapter(), "adapters.baselines:FullStateMemoryAdapter")]):
            self.assertEqual(self.command(), 4)
        root = self.work / "cli"
        board = json.loads((root / "smoke_leaderboard.json").read_text())
        self.assertEqual(board["infrastructure_failures"], {"baseline-standard-rag": {"answer": 1}})
        self.assertIsNone(board["u_ref_cny"])
        self.assertIsNone(board["effect_floor"])
        self.assertEqual(board["paired_comparisons"], [])
        for r in board["results"]:
            self.assertFalse(r["can_rank_overall"] or r["formal_eligible"] or r["can_recommend"])
            self.assertEqual(r["scores"]["Total"], "不计算")
        for ext in ("md", "html"):
            self.assertIn("本批次因评测设施故障撤销", (root / ("smoke_leaderboard." + ext)).read_text())
        self.assertEqual(self.command("--rejudge-only"), 4)

    def test_subprocess_deadline_discards_late_reply(self):
        plugin = self.work / "slow_palette.py"
        plugin.write_text("import time\nfrom adapters.baselines import FullStateMemoryAdapter\n"
                          "class Slow(FullStateMemoryAdapter):\n"
                          "    def retrieve(self, *args):\n        time.sleep(1)\n        return []\n")
        adapter = SubprocessPluginAdapter("slow_palette:Slow", plugin_paths=[str(self.work)], jail="off")
        self.addCleanup(adapter.close)
        adapter.timeout_s = .05
        with self.assertRaisesRegex(TimeoutError, "retrieve"):
            adapter.retrieve("a", "展厅今天开门吗？", 32)
        self.assertIsNotNone(adapter._proc.poll())

    def test_declared_resources_replay_and_changes(self):
        declaration = {"ram_gb_hours_per_suite": .02, "gpu_hours_per_suite": .01}
        fresh = self.evaluate(declared_local_resources=declaration)
        run = self.work / "results" / fresh["result_directory"] / "run_1"
        before = (run / "05_metering_ledger.jsonl").read_bytes()
        rows = [r for r in read_jsonl(run / "05_metering_ledger.jsonl") if r["kind"] == "local"]
        self.assertEqual(len(rows), 6)
        for r in rows:
            self.assertEqual(r["quantity_sources"]["cpu_core_hours"], "harness_measured")
            self.assertEqual(r["quantity_sources"]["gpu_hours"], "plugin_declared")
        rate = json.loads(PRICE.read_text())["local_resources"]["gpu_hour_cny"]
        self.assertAlmostEqual(sum(r["gpu_hours"] for r in rows) * rate, .27)
        self.assertAlmostEqual(sum(r["ram_gb_hours"] for r in rows), .12)
        replay = self.evaluate(declared_local_resources=declaration, rejudge_only=True)
        self.assertEqual(before, (run / "05_metering_ledger.jsonl").read_bytes())
        self.assertEqual(fresh["cost_verifiability"], replay["cost_verifiability"])
        self.assertEqual(len(replay["cost_verifiability"][0]["problems"]), 6)
        self.assertEqual(replay["scores"]["D"], "未测")
        with self.assertRaises(ManifestIntegrityError):
            self.evaluate(declared_local_resources={"gpu_hours_per_suite": 0}, resume=True)
        for invalid in ({"gpu_hours_per_suite": True}, {"gpu_hours_per_suite": -1},
                        {"gpu_hours_per_suite": float("nan")}, {"unknown": 1}):
            with self.assertRaises(ValueError):
                validate_declared_resources(invalid)

    def test_mixed_arbitration_fields_reject_partial_writes(self):
        record = {"qid": "q", "answer_text": "Blue.", "audit_verdict": "合规",
                  "sample": vars(AnswerSample("q", "r", "g", "s", QuestionType.ANSWERABLE,
                       required_info_total=1, unsupported_claims=1, total_verifiable_claims=1,
                       has_extraneous_unsupported_or_conflicting_claim=True, confirmed_fabrication=True))}
        judgments = self.work / "palette.jsonl"
        judgments.write_text(json.dumps(record) + "\n")
        request = self.work / "request.jsonl"
        review = {"qid": "q", "run_id": "r", "adjudicator_id": "one", "secondary_adjudicator_id": "two",
                  "reason": "Blue gives the recorded color", "supported_claims": 1, "unsupported_claims": 0,
                  "required_info_covered": 1, "confirmed_fabrication": False}
        for invalid in ({"unsupported_field": True}, {"required_info_covered": 2}, {"supported_claims": True},
                        {"supported_claims": -1}, {"total_verifiable_claims": 0}):
            request.write_text(json.dumps({**review, **invalid}) + "\n")
            before = judgments.read_bytes()
            with self.assertRaises(ValueError):
                apply_human_arbitration_overrides(judgments, request)
            self.assertEqual(judgments.read_bytes(), before)
            self.assertFalse(arbitration_path(judgments).exists())
        request.write_text(json.dumps(review) + "\n")
        receipt = apply_human_arbitration_overrides(judgments, request)
        self.assertEqual(set(receipt["applied_fields"][0]["fields"]),
                         {"supported_claims", "unsupported_claims", "required_info_covered", "confirmed_fabrication"})
        for _ in range(2):
            row = read_jsonl(judgments)[0]
            self.assertTrue(evaluate_valid_and_strict_pass(AnswerSample(**row["sample"])).is_strict_pass)
            self.assertFalse(evaluate_valid_and_strict_pass(AnswerSample(**row["auto_sample"])).is_strict_pass)
            apply_human_arbitration_overrides(judgments, request)
        self.assertEqual(len(json.loads(arbitration_path(judgments).read_text())), 1)

    def test_failure_in_judge_is_attributed_to_evaluation(self):
        class JudgeFailure(OfflineAnswerAndJudgeEngine):
            def verify_answer_two_step(self, *args, **kwargs):
                if not getattr(self, "failed", False):
                    self.failed = True
                    raise JudgeParseError("incomplete review")
                return super().verify_answer_two_step(*args, **kwargs)

        root = self.work / "judge"
        report = BenchmarkPipeline(ROOT, judge_engine=JudgeFailure(), runs_root=root).evaluate_plugin(
            FullStateMemoryAdapter(), u_ref=.01, effect_floor=.5, num_runs=1,
            bootstrap_iterations=3, real_install_smoke=False)
        self.assertEqual(report["execution_failures"]["infra_failure"], {"judge": 1})
        self.assertEqual(report["runs"][0]["infra_failure_count"], 1)
        self.assertEqual(report["raw_metrics"]["scheduled_questions"], 50)
        run = root / report["result_directory"] / "run_1"
        rows = [row for f in run.glob("*__04_judgments.jsonl") for row in read_jsonl(f)]
        failed = [r for r in rows if r["execution_failure"]]
        self.assertEqual(len(rows), 50)
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["execution_failure"]["failure_stage"], "judge")

    def test_historical_estimates_and_partial_billing(self):
        path = self.work / "ledger.jsonl"
        ledger = MeteringLedger(PRICE, ledger_path=path)
        call = dict(run_id="r", fact_group_id="g", stage="answer", model="frozen-answer-model-v1",
                    input_tokens=100, output_tokens=10, latency_ms=1)
        estimate = ledger.record_call(**call, discount_factor=.8)
        self.assertIsNone(estimate.actual_billed_cost_cny)
        old = json.loads(path.read_text())
        old.pop("billing_source")
        old["actual_billed_cost_cny"] = old["converted_cost_cny"]
        path.write_text(json.dumps(old) + "\n")
        restored = MeteringLedger.from_file(PRICE, path)
        restored.record_call(**call, actual_billed_cost_cny=.05, billing_source="test-receipt/line-2")
        summary = restored.summarize_run("r")
        self.assertIsNone(summary["actual_billed_cost_cny"])
        self.assertEqual(summary["billing"]["documented_api_subtotal_cny"], .05)
        self.assertEqual(summary["billing"]["calls_with_receipts"], 1)
        self.assertAlmostEqual(summary["converted_total_cost_cny"], 2 * estimate.converted_cost_cny)
        complete = MeteringLedger(PRICE)
        complete.record_call(**call, actual_billed_cost_cny=0, billing_source="test-receipt/credit")
        self.assertEqual(complete.summarize_run("r")["actual_billed_cost_cny"], 0)

