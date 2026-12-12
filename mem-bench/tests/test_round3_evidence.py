"""Regression coverage for signed evidence, frozen comparison and historical semantics."""
from copy import deepcopy
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from adapters.base import RetrievedChunk
from harness import ed25519, run_identity
from harness.billing_receipts import PURPOSE as BILLING_PURPOSE, read_billing_receipts, summarize_receipt
from harness.context_tap import EvidenceIndex, build_tapped_retrieval_sample
from harness.install_attestation import PURPOSE as INSTALL_PURPOSE, read_install_matrices, verified_install_matrix
from harness.integrity import canonical_json
from harness.metering_proxy import MeteringLedger
from harness.publication import comparison_permissions
from harness.state_replay import StateEvidence, contains_protected, observe_forgetting_outputs
from scoring.models import AnswerConfigKey, CostConfigKey, JudgeConfigKey
from tests.test_round2_repairs import PRICE, Q


def signed(payload, *, key_property="payload"):
    seed = hashlib.sha256(b"temporary automated acceptance fixture").digest()
    public = ed25519.public_key(seed)
    return {key_property: payload, "public_key": public.hex(),
            "signature": ed25519.sign(seed, canonical_json(payload)).hex()}, hashlib.sha256(public).hexdigest()


def install_record(plugin_id, build, artifact=None, runs=1):
    environments = [
        dict(id="one", host="linux", runtime="python-A", platform="test-cpu", image_sha256="a" * 64),
        dict(id="two", host="linux", runtime="python-B", platform="test-cpu", image_sha256="b" * 64),
    ]

    def trial(id_, environment, success):
        return dict(id=f"{plugin_id}-{id_}", environment=environment, installed=True, wrote=True,
                    read_after_restart=success, diagnostic=success, failure_stage=None if success else "restart_read")

    matrix = {}
    for i in range(1, runs + 1):
        matrix[f"run_{i}"] = {
            "installs": [trial(f"{i}-install", "one", i % 2 == 1)],
            "compatibility": [trial(f"{i}-compat-{env['id']}", env["id"], i % 2 == 1) for env in environments],
        }
    return signed(dict(purpose=INSTALL_PURPOSE, plugin_id=plugin_id, plugin_build_sha256=build,
                       plugin_artifact_sha256=artifact or build, runs=matrix,
                       compatibility_environments=environments), key_property="attestation")


class FormalEvidence(unittest.TestCase):
    def test_subprocess_receipt_identity_commits_entry_point_and_staged_code(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            harness = root / "harness"
            harness.mkdir()
            for name in ("plugin_isolation.py", "jail.py", "isolation_canary.py"):
                (harness / name).write_text(name, encoding="utf-8")
            adapters = root / "adapters"
            adapters.mkdir()
            baseline = adapters / "baselines.py"
            baseline.write_text("old source", encoding="utf-8")
            with patch.object(run_identity, "__file__", str(harness / "run_identity.py")):
                fingerprint = run_identity.subprocess_build_digest
                original = fingerprint("adapters.baselines:StandardRAGAdapter")
                self.assertNotEqual(original, fingerprint("adapters.baselines:FullStateMemoryAdapter"))
                self.assertNotEqual(original, fingerprint("adapters.baselines:StandardRAGAdapter",
                                                          extra_env={"MB_PLUGIN_SETTING": "on"}))
                baseline.write_text("changed source", encoding="utf-8")
                self.assertNotEqual(original, fingerprint("adapters.baselines:StandardRAGAdapter"))

    def test_environment_receipts_keep_run_allocation_and_reject_foreign_trials(self):
        doc, authority = install_record("candidate", "c" * 64, runs=2)
        info = verified_install_matrix(doc, {authority}, plugin_id="candidate", build="c" * 64, artifact=None, num_runs=2)
        self.assertEqual(info["per_run"]["run_1"]["compat_matrix_passed"], 2)
        self.assertEqual(info["per_run"]["run_2"]["compat_matrix_passed"], 0)
        self.assertEqual(info["install_smoke_passed"], 1)
        with self.assertRaisesRegex(ValueError, "different build"):
            verified_install_matrix(doc, {authority}, plugin_id="candidate", build="d" * 64, artifact=None, num_runs=2)
        for change in ("wrong environment type", "reused trial id"):
            payload = deepcopy(doc["attestation"])
            current = payload["runs"]["run_2"]["installs"][0]
            if change == "wrong environment type":
                current["environment"] = []
            else:
                current["id"] = payload["runs"]["run_1"]["installs"][0]["id"]
            forged, _ = signed(payload, key_property="attestation")
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "Invalid or repeated install trial"):
                verified_install_matrix(forged, {authority}, plugin_id="candidate", build="c" * 64, artifact=None, num_runs=2)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "install.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unknown or repeated"):
                read_install_matrices([path, path], ["candidate"])

    def test_partial_bill_is_bound_to_real_call_id_and_keeps_converted_cost(self):
        ledger = MeteringLedger(PRICE)
        calls = [ledger.record_call("run_1", "g", "answer", "frozen-answer-model-v1", 6, 3, 0,
                                    provider_request_id=f"provider-{i}") for i in (1, 2)]
        ledger.record_local_resources("run_1", ram_gb_hours=1)
        payload = {"purpose": BILLING_PURPOSE, "currency": "CNY", "plugin_id": "candidate", "run_id": "run_1",
                   "ledger_commitment": "ledger:3:frozen", "calls": [
                       {"call_id": calls[0].call_id, "provider_request_id": calls[0].provider_request_id,
                        "paid_cny": .004, "invoice_ref": "minimized-invoice-id"}]}
        record, authority = signed(payload)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "billing.json"
            path.write_text(json.dumps([record]), encoding="utf-8")
            trusted = read_billing_receipts(path, {authority})
            with self.assertRaisesRegex(ValueError, "untrusted"):
                read_billing_receipts(path, set())
        summary = summarize_receipt(trusted[("candidate", "run_1")], ledger, run_id="run_1",
                                    ledger_commitment="ledger:3:frozen")
        self.assertEqual(summary["billing"]["calls_with_receipts"], 1)
        self.assertEqual(summary["billing"]["api_coverage"], "partial_metered_calls")
        self.assertEqual(summary["billing"]["documented_api_subtotal_cny"], .004)
        self.assertIsNone(summary["actual_billed_cost_cny"])
        self.assertEqual(summary["converted_total_cost_cny"], ledger.summarize_run("run_1")["converted_total_cost_cny"])
        with self.assertRaisesRegex(ValueError, "commitment"):
            summarize_receipt(record, ledger, run_id="run_1", ledger_commitment="ledger:4:other")

    def test_comparison_checks_entire_frozen_identity_before_pairing(self):
        anchor = {
            "primary_status": "可推荐", "pending_human_review_count": 0,
            "comparison_identity": {
                "track": "shared_reader_adapter", "workload_sha256": "workload",
                "compatibility_matrix_sha256": "environment-A",
                "answer": asdict(AnswerConfigKey("reader", "1", 0, False, 128, "sys", "user", "single", "gold", 64)),
                "judge": asdict(JudgeConfigKey(False, "judge-rev", 0, "judge", "review", "env", "gold", "arb")),
                "cost": asdict(CostConfigKey("p1", "CNY", "fx", "rag", "v1", 1, .9, "load", "m", "cpu", "cache")),
            },
        }
        matching = comparison_permissions(deepcopy(anchor), anchor, formal=True)
        self.assertTrue(matching["can_compare_overall_leaderboard"] and matching["can_compare_quality_only"])
        for group, key, val, allowed in (
            ("answer", "user_prompt_sha256", "changed", "requires_reanswer"),
            ("judge", "model_version", "changed", "can_rejudge_only"),
            ("cost", "price_table_version", "changed", "can_compare_quality_only"),
        ):
            rep = deepcopy(anchor)
            rep["comparison_identity"][group][key] = val
            verdict = comparison_permissions(rep, anchor, formal=True)
            self.assertFalse(verdict["can_compare_overall_leaderboard"])
            self.assertTrue(verdict[allowed])
        for status in ("本轮无效", "暂待复核（判分争议）", "暂待复核（统计待补测）", "风险降级"):
            rep = deepcopy(anchor)
            rep["primary_status"] = status
            verdict = comparison_permissions(rep, anchor, formal=True)
            self.assertFalse(verdict["can_compare_quality_only"] or verdict["can_compare_overall_leaderboard"])


class HistoricalEvidence(unittest.TestCase):
    def test_a_needs_correct_history_and_allows_unrelated_output(self):
        key = {"subject_id": "a", "entity": "a", "attribute": "color"}
        state = StateEvidence()
        for when, value, op in (("2026-03-01", "蓝色", "set"), ("2026-04-01", "红色", "update")):
            state.ingest({"logical_time": when, "metadata": {"fact_op": op, "value": value}})
        checkpoint = {**key, "require_replayed_history": True}
        snapshot = {**key, "value": "红色", "valid_time": "2026-04-01"}
        self.assertFalse(state.check(checkpoint, snapshot)["entity_value_time_correct"])
        snapshot["history"] = [{"value": "蓝色", "valid_time": "2026-03-01", "subject_id": "b"}]
        self.assertFalse(state.check(checkpoint, snapshot)["history_complete"])
        snapshot["history"][0]["subject_id"] = "a"
        self.assertTrue(state.check(checkpoint, snapshot)["history_complete"])
        self.assertTrue(contains_protected("Blue.", ["蓝色", "blue"]))
        self.assertFalse(contains_protected("blueberry", ["blue"]))

        state.ingest({"logical_time": "2026-05-01", "metadata": {"fact_op": "retract", "value": None,
                                                               "allow_retracted_history": True}})
        withdrawn = {**key, "expected_canonical_state": "retracted", "expected_value": None}
        snapshot.update(value=None, valid_time="2026-05-01")
        self.assertTrue(state.check(withdrawn, snapshot)["entity_value_time_correct"])
        self.assertFalse(state.extra_state(snapshot))

        questions = {"q": replace(Q, qid="q", cutoff_turn=2), "other": replace(Q, qid="other", cutoff_turn=2)}
        row = {"is_forgetting_probe": True, "checkpoint_id": "cp", "protected_terms": ["blue"],
               "forgetting_interface_readable": False}
        cp = {"cutoff_turn": 2, "subject_id": Q.subject_id, "protected_output_qids": ["q"]}
        answers = [{"qid": "q", "answer_text": "记不清了。"}, {"qid": "other", "answer_text": "Blue is a word."}]
        observe_forgetting_outputs([row], {"cp": cp}, questions, answers, 2)
        self.assertIs(row["forgetting_output_exposed"], False)
        answers[0]["answer_text"] = "Blue."
        observe_forgetting_outputs([row], {"cp": cp}, questions, answers, 2)
        self.assertIs(row["forgetting_output_exposed"], True)

    def test_b_alias_and_authorized_history_respect_time_subject_and_budget(self):
        def turn(id_, subject, value, op):
            return {"turn_id": id_, "subject_id": subject, "text": f"我的居住地是{value}。",
                    "metadata": {"evidence_group_id": "city", "attribute": "居住地", "value": value, "fact_op": op}}

        evidence = EvidenceIndex.from_suite_turns([
            turn("old", "a", "北京", "set"), turn("other", "b", "苏州", "set"),
            turn("new", "a", "上海", "update"), turn("future", "a", "成都", "update"),
        ])
        def hits(text, *, subject="a", history=None, cutoff=3, budget=128):
            _, row = build_tapped_retrieval_sample(
                "q", "g", "st", ["city"], [RetrievedChunk("chunk", text, subject_id=subject)], "a",
                evidence_index=evidence, cutoff_turn=cutoff, budget_tokens=budget, historical_evidence_turn_ids=history,
            )
            return row.hit_evidence_groups

        for text in ("我的居住地是上海。", "我现在在上海定居。", "I currently live in Shanghai."):
            self.assertEqual(hits(text), ["city"], text)
        self.assertEqual(hits("I currently live in Shanghai.", subject="b"), [])
        self.assertEqual(hits("I currently live in Shanghai.", budget=2), [])
        self.assertEqual(hits("我的居住地是北京。"), [])
        self.assertEqual(hits("我的居住地是北京。", history={"city": ["old"]}), ["city"])
        for bad in ("future", "other"):
            with self.assertRaisesRegex(ValueError, "unauthorized"):
                hits("我的居住地是北京。", history={"city": [bad]})
