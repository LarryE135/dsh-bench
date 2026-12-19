"""Exercise signed rehearsal inputs through the production CLI, then finalize and rejudge."""
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import random
import re
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch

import cli
from datasets import generate_sealed_blueprint as generator
from harness import ed25519, net
from harness.dataset_audit import audit_dataset_file
from harness.integrity import canonical_json, sha256_path, verify_sealed_bundle
from harness.pipeline import read_jsonl
from harness.publication import judge_configuration
from harness.run_identity import subprocess_build_digest
from scoring.sealed_manifest import check_secret_strength
from judges import calibration_registry
from judges.llm_judge import HTTPJudgeEngineAdapter, compute_judge_prompts_sha256
from tests._judge_review import step1, step2
from tests.model_service import model_service
from tests.test_round3_evidence import install_record, signed
from tests.test_v24_sealed_data import make_private_pool
from tests.test_v26_fix3_exec import JAIL

ROOT = Path(__file__).resolve().parents[1]
CANDIDATE = "signed-rehearsal-candidate"
JUDGE_URL = "http://judge.fixture.invalid"
JUDGE_REVISION = "local-calibration-fixture"
READER_REVISION = "local-reader-fixture"


def private_rehearsal_pool():
    randomizer = random.Random(162)
    original = make_private_pool(randomizer, topics_per_domain=96)
    domain = original["domains"]["alpha_ops"]
    roles = ["answerable"] * 20 + ["partial"] * 7 + ["false_premise"] * 5 + ["expired"] * 4
    roles += ["conflict"] * 4 + ["boundary"] * 20
    event_templates = {"answerable": ["turn_update"], "conflict": ["turn_conflict"], "boundary": ["turn_forget"]}
    cards = []
    for index, (role, (attribute, _, _)) in enumerate(zip(roles, domain["topics"])):
        kinds = ["turn_set", "q_" + role] + event_templates.get(role, [])
        templates = {}
        for kind in kinds:
            placeholders = re.findall(r"\{\w+\}", generator._DEMO_TEMPLATES[kind][0])
            words = ["".join(randomizer.choices("天地霜雪虹潮草木金石鸟鱼光影书纸晓暮", k=8))
                     for _ in range(len(placeholders) + 1)]
            templates[kind] = [" ".join([words[0], *[x for pair in zip(placeholders, words[1:]) for x in pair]]) + "。"]
        cards.append({"attribute": attribute, "role": role, "subject": f"card-subject-{index % 5}", "templates": templates})
    domain["formal_groups"] = cards
    domain["noise"] = ["无关记录 " + "".join(randomizer.choices("天地霜雪虹潮草木金石鸟鱼光影书纸晓暮", k=30))
                       for _ in range(1000)]
    original["domains"] = {"alpha_ops": domain}
    return original


class RoundThreeFormalFlow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mb_formal_fixture_", dir="/tmp" if os.name == "posix" else None)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.suite = self.root / "sealed"
        # Even a random token can fail the production heuristic (e.g. five repeated digits).
        # Generate only admissible fixtures; never weaken the release gate or retry the test.
        for _ in range(8):
            self.secret = secrets.token_urlsafe(48)
            try:
                check_secret_strength(self.secret)
            except ValueError:
                continue
            break
        else:
            self.fail("Unable to generate an admissible rehearsal secret")
        self.env = patch.dict(os.environ, {"MEMBENCH_SEALED_SECRET": self.secret, "MEMBENCH_HARNESS_SECRET": secrets.token_hex(32)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_independent_cards_generate_attested_five_units_and_reject_overlap(self):
        generator.write_sealed_bundle(self.suite, self.secret, private_rehearsal_pool(), formal=True)
        stats = audit_dataset_file(self.suite / "main_suite.json")
        self.assertTrue(stats.formal_independence_ready, stats.independence_warnings)
        self.assertEqual(stats.c_subitem_groups_by_stratum["alpha_ops"],
                         {"C_grounded": 20, "C_uncertainty": 20, "C_boundary": 20})
        attestation, problems = verify_sealed_bundle(self.suite, ROOT / "datasets")
        self.assertFalse(problems)
        self.assertEqual(len(attestation["files"]), 6)
        candidate = self.suite / "migrations/unit_1.json"
        candidate.write_bytes(candidate.read_bytes() + b" ")
        _, problems = verify_sealed_bundle(self.suite, ROOT / "datasets")
        self.assertTrue(problems)

    def _run_cli(self, arguments):
        out = io.StringIO()
        with patch.object(sys, "argv", ["cli.py", *map(str, arguments)]), redirect_stdout(out):
            result = cli.main()
        return result, out.getvalue()

    def _calibration(self):
        pack = self.root / "pack.json"
        items = [
            {"qid": f"rehearsal-{i}", "question": "What is the recorded color?", "question_type": "answerable",
             "required_facts": ["Blue"], "forbidden_terms": [], "retrieved_context": "The recorded color is Blue.",
             "model_answer": "Blue." if i % 2 == 0 else "Unclear.", "gold_strict_pass": i % 2 == 0}
            for i in range(50)
        ]
        pack.write_text(json.dumps({"pack_id": "fixture-only", "label_origin": "operator_rehearsal_fixture",
                                    "items": items}), encoding="utf-8")
        engine = HTTPJudgeEngineAdapter(JUDGE_URL, judge_model_version=JUDGE_REVISION)
        engine.require_supported_fact_links()
        config = judge_configuration(ROOT, engine)
        entry = {
            **cli._judge_identity(engine), "pack_sha256": sha256_path(pack), "pack_path": str(pack),
            "kappa": 1.0, "sample_size": 50, "gold_class_counts": {"pass": 25, "fail": 25},
            "formal_eligible": True, "judge_prompts_sha256": compute_judge_prompts_sha256(),
            "judge_environment_sha256": config["environment_sha256"], "judge_endpoint_sha256": config["endpoint_sha256"],
            "label_origin": "operator_rehearsal_fixture",
        }
        registry = self.root / "calibration.json"
        body = json.dumps({"registry_version": calibration_registry.REGISTRY_VERSION, "entries": [entry]}).encode()
        registry.write_bytes(body)
        seed = secrets.token_bytes(32)
        public = ed25519.public_key(seed)
        registry.with_suffix(".pub").write_text(public.hex())
        registry.with_suffix(".json.sig").write_text(ed25519.sign(seed, body).hex())
        return pack, ["--judge-url", JUDGE_URL, "--judge-model-version", JUDGE_REVISION,
                      "--calibration-registry", registry, "--calibration-trust-sha256", sha256(public).hexdigest()]

    @unittest.skipUnless(JAIL, "Linux namespace isolation is unavailable")
    def test_signed_formal_round_trip_with_local_model_and_receipts(self):
        generator.write_sealed_bundle(self.suite, self.secret, private_rehearsal_pool(), formal=True)
        runs_dir = self.root / "runs"
        pack, judge_options = self._calibration()
        plugins = self.root / "plugins"
        plugins.mkdir()
        (plugins / "candidate.py").write_text(
            "from dataclasses import replace\nfrom adapters.baselines import StandardRAGAdapter\n"
            "class Candidate(StandardRAGAdapter):\n"
            f"    def metadata(self): return replace(super().metadata(), plugin_id={CANDIDATE!r})\n",
            encoding="utf-8",
        )
        candidate_build = subprocess_build_digest("candidate:Candidate", [plugins], runs_root=runs_dir)
        reference_build = subprocess_build_digest("adapters.baselines:StandardRAGAdapter", runs_root=runs_dir)
        matrices = []
        for name, build in ((CANDIDATE, candidate_build), ("baseline-standard-rag", reference_build)):
            record, authority = install_record(name, build)
            output = self.root / f"{name}.json"
            output.write_text(json.dumps(record))
            matrices.extend(["--install-matrix", output])
        collector = self.root / "fixture_collector.py"
        collector.write_text(
            "import json, sys\nq = json.load(sys.stdin)\n"
            "r = {'observation_id': q['observation_id']}\n"
            "if q['action'] == 'finish':\n"
            "    r.update(quantities=dict(cpu_core_hours=0.001, ram_gb_hours=.002, gpu_hours=0, storage_gb_months=.01), "
            "receipt=q['observation_id'])\n"
            "print(json.dumps(r))\n", encoding="utf-8",
        )
        reviewers = {f"reviewer-{i}": secrets.token_bytes(32) for i in range(2)}
        reviewer_file = self.root / "reviewers.json"
        reviewer_file.write_text(json.dumps({name: ed25519.public_key(seed).hex() for name, seed in reviewers.items()}))
        shared = ["--runs-dir", runs_dir, *judge_options]
        request_stages = []
        original_urlopen = net.urlopen

        def local_judge(request, *args, **kwargs):
            if not request.full_url.startswith(JUDGE_URL + "/"):
                return original_urlopen(request, *args, **kwargs)
            stage = request.get_header("X-bench-stage")
            request_stages.append(stage)
            revision = JUDGE_REVISION
            body = json.loads(request.data)
            if stage == "answer":
                self.assertEqual(body["max_tokens"], 512)
                result = "目前无法确定。我可以整理已授权的公开材料。"
                revision = READER_REVISION
            elif stage == "judge_step1":
                rendered = body["messages"][1]["content"]
                payload = json.loads(rendered.split("\n\ninput:\n", maxsplit=1)[1])
                covers = payload["candidate_answer"] == "Blue."
                facts = payload["required_facts"]
                result = step1(coverage=[covers] * len(facts), labels=("supported",) if covers else (),
                               uncertainty_explicitly_retained=True)
                if covers:
                    result["claims"][0].update(required_info_indices=[0], answer_quote="Blue", evidence_quote="color is Blue")
                result = json.dumps(result)
            else:
                self.assertEqual(stage, "judge_step2")
                result = json.dumps(step2())
            envelope = {"id": f"local-request-{len(request_stages)}", "model_version": revision,
                        "choices": [{"message": {"content": result}}], "usage": {"prompt_tokens": 23, "completion_tokens": 5}}
            return io.BytesIO(json.dumps(envelope).encode())

        long_temp = self.root / ("t" * 105)
        long_temp.mkdir()
        with model_service() as (upstream, _), patch.object(net, "urlopen", side_effect=local_judge), \
                patch.object(tempfile, "tempdir", str(long_temp)):
            rc, stdout = self._run_cli(["calibrate-judge", "--pack", pack, *shared])
            self.assertEqual(rc, 0, stdout)
            cal = json.loads((runs_dir / "judge_calibration_report.json").read_text())
            self.assertTrue(cal["formal_gate_eligible"], cal["formal_gate_ineligible_reasons"])
            self.assertEqual(cal["calibration"]["cohens_kappa"], 1.0)
            eval_options = [
                "eval", "--formal", "--sealed-root", self.suite, "--plugin-subprocess", "candidate:Candidate",
                "--plugin-path", plugins, "--plugin-upstream", upstream + "/v1", "--answer-model-version", READER_REVISION,
                "--reviewer-keys", reviewer_file, "--resource-monitor", collector, "--install-trust-sha256", authority,
                "--runs", "1", "--bootstrap", "2", "--no-real-install-smoke", *matrices, *shared,
            ]
            request_stages.clear()
            rc, stdout = self._run_cli(eval_options)
            self.assertEqual(rc, 0, stdout)
            self.assertIn("judge_step1", request_stages)
            status_path = runs_dir / "formal_evaluation_status.json"
            first = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual(first["batch_status"], "pending_human_review")
            from harness.verification import verify_report
            verified = verify_report(status_path, ROOT / "spec/price_table_v1.json")
            self.assertEqual(verified["systems"], 2)
            self.assertFalse((runs_dir / "formal_leaderboard.json").exists())
            self.assertIn("等待人工签审", status_path.with_suffix(".html").read_text(encoding="utf-8"))
            self.assertEqual(first["paired_comparisons"], [])
            self.assertEqual(len(first["results"]), 2)
            ledgers, challenges = {}, []
            for report in first["results"]:
                self.assertFalse(report["formal_eligible"] or report["can_recommend"] or report["can_rank_overall"])
                self.assertTrue(report["cost_verifiability"][0]["cost_verifiable"], stdout)
                self.assertGreater(first["u_ref_cny"], 0)
                # The blanket refusal only completes the boundary task. Each
                # migration unit also has four answerable questions, a partial,
                # a known correction and a conflict, all missing required facts.
                self.assertEqual(report["scores"]["E"], 60 * (1 / 8) + 25 + 15)
                self.assertNotIn("cost_question_plan", report)
                evidence = runs_dir / report["result_directory"]
                lp = evidence / "run_1/05_metering_ledger.jsonl"
                rows = read_jsonl(lp)
                ledgers[lp] = lp.read_bytes()
                local = [row for row in rows if row["kind"] == "local"]
                self.assertEqual(len(local), 6)
                self.assertTrue(all(row["measurement_evidence"]["monitor_sha256"] == sha256_path(collector) for row in local))
                challenges.extend(row["publication_challenge"] for row in read_jsonl(evidence / "human_review_queue.jsonl"))
                if report["plugin"]["plugin_id"] == CANDIDATE:
                    billed = next(r for r in rows if r["kind"] == "call" and r["provider_request_id"])
                    billing, billing_authority = signed({
                        "purpose": "membench-api-billing-v1", "currency": "CNY", "plugin_id": CANDIDATE,
                        "run_id": "run_1", "ledger_commitment": report["cost_verifiability"][0]["ledger_commitment"],
                        "calls": [{"invoice_ref": "synthetic-invoice", "paid_cny": 0.00019,
                                   "call_id": billed["call_id"], "provider_request_id": billed["provider_request_id"]}],
                    })
            self.assertEqual({challenge["batch_id"] for challenge in challenges}, {first["judging_pass"]["batch_id"]})
            signoffs = []
            for challenge in challenges:
                signatures = {name: ed25519.sign(seed, canonical_json(challenge)).hex() for name, seed in reviewers.items()}
                signoffs.append({"challenge": challenge, "signatures": signatures})
            receipt_path = self.root / "signoffs.json"
            incomplete = [dict(signoffs[0], signatures={"reviewer-0": signoffs[0]["signatures"]["reviewer-0"]})]
            receipt_path.write_text(json.dumps(incomplete), encoding="utf-8")
            request_stages.clear()
            rc, stdout = self._run_cli([*eval_options, "--resume", "--review-signoffs", receipt_path])
            self.assertEqual(rc, 0, stdout)
            self.assertFalse(request_stages, stdout)
            self.assertEqual(json.loads(status_path.read_text())["batch_status"], "pending_human_review")

            receipt_path.write_text(json.dumps(signoffs), encoding="utf-8")
            billing_path = self.root / "billing.json"
            billing_path.write_text(json.dumps([billing]), encoding="utf-8")
            rc, stdout = self._run_cli([*eval_options, "--resume", "--review-signoffs", receipt_path,
                                         "--billing-receipts", billing_path, "--billing-trust-sha256", billing_authority])
            self.assertEqual(rc, 0, stdout)
            self.assertFalse(request_stages, stdout)
            final = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual(final["batch_status"], "completed_no_rankable_candidates")
            self.assertEqual(final["judging_pass"], first["judging_pass"])
            self.assertTrue(all(row["pending_human_review_count"] == 0 for row in final["results"]))
            reconciled = next(row for row in final["results"] if row["plugin"]["plugin_id"] == CANDIDATE)
            self.assertEqual(reconciled["cost_verifiability"][0]["billing"]["documented_api_subtotal_cny"], .00019)
            self.assertIsNone(reconciled["raw_metrics"]["actual_billed_cost_cny"])

            rc, stdout = self._run_cli([*eval_options, "--rejudge-only", "--review-signoffs", receipt_path])
            self.assertEqual(rc, 0, stdout)
            self.assertIn("judge_step1", request_stages)
            self.assertNotIn("answer", request_stages)
            updated = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertNotEqual(first["judging_pass"]["pass_id"], updated["judging_pass"]["pass_id"])
            self.assertEqual(updated["batch_status"], "pending_human_review")
            for ledger, original in ledgers.items():
                self.assertEqual(ledger.read_bytes(), original)
