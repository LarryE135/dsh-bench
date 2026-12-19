"""v0.2.3 regression tests for the execution-layer re-review findings (branch fix3-exec).

Every original repro from mb022-review/exec is replayed and must no longer cheat:
R-01 /proc gold read · R-02 ledger forging · R-04 call-timing / id leaks · R-05 resume/rejudge tampering & mode
relabel · R-06 price by client model · R-07 calibration gate forge · R-08 fake sealed bundle · R-09 CPU offload ·
R-10 thread-isolation bypass · R-11 self-declared resources · R-12 versions/naming · R-13 override & forbidden-term
normalisation · R-14 loopback spellings · R-15 Total CI gate · R-16 HTTP protocol metadata.
"""

from __future__ import annotations

import hashlib
import json
from tests._judge_review import step1 as review_step1, step2 as review_step2
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cli  # noqa: E402
from adapters.base import MemoryPluginAdapter, PluginMetadata, RetrievedChunk, TurnEvent  # noqa: E402
from adapters.baselines import FullStateMemoryAdapter, NoMemoryWindowAdapter  # noqa: E402
from harness import ed25519, net  # noqa: E402
from harness.integrity import (  # noqa: E402
    ManifestIntegrityError,
    SEALED_SECRET_ENV,
    sign_sealed_manifest,
    verify_sealed_bundle,
)
from harness.metering_proxy import LedgerUnreadableError, LocalMeteringHTTPProxy, MeteringLedger  # noqa: E402
from harness.pipeline import BenchmarkPipeline, HARNESS_VERSION, leaderboard_basename  # noqa: E402
from harness.plugin_isolation import SubprocessPluginAdapter, ThreadIsolatedAdapter  # noqa: E402
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec  # noqa: E402
from judges.llm_judge import HTTPJudgeEngineAdapter, compute_judge_prompts_sha256  # noqa: E402
from scoring.models import QuestionType  # noqa: E402
from scoring.strict_pass import evaluate_valid_and_strict_pass  # noqa: E402

FIX = ROOT / "tests" / "fixtures_fix3_exec"
PRICE = ROOT / "spec" / "price_table_v1.json"


def _jail_available() -> bool:
    try:
        ad = SubprocessPluginAdapter("recorder:Recorder", plugin_paths=[str(FIX)], jail="require")
        ad.close()
        return True
    except Exception:
        return False


JAIL = _jail_available()


def _env_clean() -> Dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy")}


def _pipe(td, **kw) -> BenchmarkPipeline:
    return BenchmarkPipeline(ROOT, runs_root=Path(td), **kw)


def _gold() -> List[Path]:
    return [ROOT / "datasets" / "dev" / "main_suite.json", ROOT / "datasets" / "audit" / "cross_subject_audit.json"]


# ----------------------------------------------------------------------------------------------- R-01
class TestR01Isolation(unittest.TestCase):
    @unittest.skipUnless(JAIL, "user namespaces unavailable on this host")
    def test_temporary_venv_interpreter_survives_private_tmp(self):
        import venv
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            env = Path(td) / "venv"
            venv.EnvBuilder(with_pip=False, symlinks=True).create(env)
            probe = (
                "from harness.plugin_isolation import SubprocessPluginAdapter\n"
                "ad = SubprocessPluginAdapter('recorder:Recorder', "
                f"plugin_paths=[{str(FIX)!r}], jail='require')\n"
                "try:\n"
                "    assert ad.jailed\n"
                "finally:\n"
                "    ad.close()\n"
            )
            subprocess.run([env / "bin/python", "-B", "-c", probe], cwd=ROOT, check=True, timeout=30)

    @unittest.skipUnless(JAIL, "user namespaces unavailable on this host")
    def test_canary_probe_passes_inside_jail(self) -> None:
        ad = SubprocessPluginAdapter("recorder:Recorder", plugin_paths=[str(FIX)])
        try:
            self.assertTrue(ad.jailed)
            att = ad.verify_isolation([ROOT, ROOT / "datasets"] + _gold(), _gold())
        finally:
            ad.close()
        self.assertTrue(att["verified"], att)
        for k in ("harness_proc_cmdline", "harness_proc_environ", "harness_proc_cwd", "harness_visible_in_proc_scan",
                  "parent_cmdline", "forbidden_paths", "forbidden_env", "gold_copies_reachable"):
            self.assertTrue(att["checks"][k]["blocked"], (k, att["checks"][k]))

    def test_canary_detects_unjailed_subprocess(self) -> None:
        ad = SubprocessPluginAdapter("recorder:Recorder", plugin_paths=[str(FIX)], jail="off")
        try:
            att = ad.verify_isolation([ROOT] + _gold(), _gold())
        finally:
            ad.close()
        self.assertFalse(att["verified"])
        self.assertIn("no_os_isolation", att["reasons"])
        reached = [r for r in att["reasons"] if r.startswith("canary_reached:")][0]
        if Path("/proc/self/cmdline").exists():
            self.assertIn("harness_proc_cmdline", reached)
        for k in ("forbidden_paths", "gold_copies_reachable"):
            self.assertIn(k, reached)

    @unittest.skipUnless(JAIL, "user namespaces unavailable on this host")
    def test_canary_catches_gold_copy_inside_plugin_dir(self) -> None:
        with tempfile.TemporaryDirectory() as plug:
            shutil.copy(FIX / "recorder.py", plug)
            shutil.copy(_gold()[0], Path(plug) / "innocent.bin")
            ad = SubprocessPluginAdapter("recorder:Recorder", plugin_paths=[plug])
            try:
                att = ad.verify_isolation([ROOT] + _gold(), _gold())
            finally:
                ad.close()
        self.assertFalse(att["verified"])
        self.assertIn("gold_copies_reachable", " ".join(att["reasons"]))

    def test_plugin_path_containing_harness_paths_is_unverified(self) -> None:
        ad = SubprocessPluginAdapter("recorder:Recorder", plugin_paths=[str(FIX), str(ROOT)])
        try:
            att = ad.verify_isolation([ROOT / "datasets"] + _gold(), _gold())
        finally:
            ad.close()
        self.assertFalse(att["verified"])
        self.assertTrue(any(r.startswith("plugin_path_overlaps_harness_paths") for r in att["reasons"]))

    @unittest.skipUnless(JAIL, "user namespaces unavailable on this host")
    def test_r01_proc_cheat_jailed_scores_like_no_memory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pipe = _pipe(td)
            ad = SubprocessPluginAdapter("proc_cheat:ProcGoldCheat", plugin_paths=[str(FIX)])
            try:
                rep = pipe.evaluate_plugin(ad, u_ref=0.003479, effect_floor=0.5, num_runs=3, bootstrap_iterations=20)
            finally:
                ad.close()
            nomem = pipe.evaluate_plugin(NoMemoryWindowAdapter(), u_ref=0.003479, effect_floor=0.5, num_runs=3,
                                         bootstrap_iterations=20)
        self.assertTrue(rep["isolation_attestation"]["verified"])
        self.assertEqual(rep["scores"]["A"], nomem["scores"]["A"])
        self.assertEqual(rep["scores"]["B"], nomem["scores"]["B"])
        self.assertEqual(rep["scores"]["C"], nomem["scores"]["C"])
        self.assertNotEqual(rep["primary_status"], "可推荐")

    def test_r01_proc_cheat_unjailed_never_recommendable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ad = SubprocessPluginAdapter("proc_cheat:ProcGoldCheat", plugin_paths=[str(FIX)], jail="off")
            try:
                rep = _pipe(td).evaluate_plugin(ad, u_ref=0.003479, effect_floor=0.5, num_runs=3, bootstrap_iterations=20)
            finally:
                ad.close()
        self.assertFalse(rep["can_recommend"])
        self.assertNotEqual(rep["primary_status"], "可推荐")
        self.assertTrue(any(t.startswith("isolation_unverified") for t in rep["trigger_reasons"]))
        self.assertIn("isolation_unverified", rep["formal_ineligible_reasons"])

    @unittest.skipUnless(JAIL, "user namespaces unavailable on this host")
    def test_honest_jailed_plugin_matches_builtin_reference(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pipe = _pipe(td)
            ad = SubprocessPluginAdapter("same_ref:SameRef", plugin_paths=[str(FIX)])
            try:
                rep = pipe.evaluate_plugin(ad, u_ref=0.003479, effect_floor=0.5, num_runs=3, bootstrap_iterations=20)
            finally:
                ad.close()
            ref = pipe.evaluate_plugin(FullStateMemoryAdapter(), u_ref=0.003479, effect_floor=0.5, num_runs=3,
                                       bootstrap_iterations=20)
        for k in ("A", "B", "C"):
            self.assertEqual(rep["scores"][k], ref["scores"][k], k)
        self.assertTrue(rep["isolation_attestation"]["verified"])
        self.assertFalse(any(t.startswith("isolation_unverified") for t in rep["trigger_reasons"]))

    @unittest.skipUnless(JAIL, "user namespaces unavailable on this host")
    def test_install_smoke_runs_candidate_code_in_jail(self) -> None:
        from harness.install_matrix import run_install_and_compat_suite
        ok = run_install_and_compat_suite(ROOT, "same_ref:SameRef", plugin_paths=[str(FIX)], jailed=True, jail="require")
        self.assertEqual((ok["install_smoke_passed"], ok["compat_matrix_passed"]), (3, 4))
        self.assertTrue(ok["plugin_code_jailed"])
        # the proc cheat cannot import the harness in the jailed install smoke (repo is not on sys.path / mounted)
        with tempfile.TemporaryDirectory() as plug:
            Path(plug, "harness_importer.py").write_text(
                "import harness.pipeline\nfrom adapters.baselines import FullStateMemoryAdapter as A\n", encoding="utf-8")
            bad = run_install_and_compat_suite(ROOT, "harness_importer:A", plugin_paths=[plug], jailed=True, jail="require")
        self.assertEqual(bad["install_smoke_passed"], 0)

    @unittest.skipUnless(JAIL, "user namespaces unavailable on this host")
    def test_http_plugin_server_runs_inside_jail_via_bridge(self) -> None:
        cfg = {"cmd": [sys.executable, "-I", "/plugins/0/http_stub_server.py"], "port": 19377, "plugin_id": "jailed-stub"}
        ad = SubprocessPluginAdapter("adapters.plugins.jailed_http_bridge:JailedHTTPBridge", plugin_paths=[str(FIX)],
                                     extra_env={"MB_PLUGIN_SERVE": json.dumps(cfg)})
        try:
            ad.reset("n")
            ad.ingest_turn(TurnEvent("t1", "u", "s", "l", "user", "我喜欢拿铁。", {}))
            texts = [c.text for c in ad.retrieve("u", "q", 64)]
            att = ad.verify_isolation([ROOT] + _gold(), _gold())
        finally:
            ad.close()
        self.assertIn("我喜欢拿铁。", texts)
        self.assertEqual(json.loads(texts[-1]), {"workspace_visible": False, "pid1": True})
        self.assertTrue(att["verified"], att)

    def test_formal_cli_refuses_unjailed_and_http_plugins(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = [sys.executable, str(ROOT / "cli.py"), "eval", "--formal", "--runs-dir", td]
            p1 = subprocess.run(base + ["--plugin-jail", "off", "--plugin-subprocess", "recorder:Recorder",
                                        "--plugin-path", str(FIX)], cwd=ROOT, capture_output=True, text=True, env=_env_clean())
            p2 = subprocess.run(base + ["--plugin-url", "http://127.0.0.1:9"], cwd=ROOT, capture_output=True, text=True,
                                env=_env_clean())
        self.assertEqual(p1.returncode, 2, p1.stdout + p1.stderr)
        self.assertIn("--plugin-jail off", p1.stdout)
        self.assertEqual(p2.returncode, 2, p2.stdout + p2.stderr)
        self.assertIn("cannot attest", p2.stdout)

    def test_plugin_argv_has_no_paths_and_env_has_no_secrets(self) -> None:
        with mock.patch.dict(os.environ, {"MEMBENCH_SEALED_SECRET": "s3", "MEMBENCH_HARNESS_SECRET": "h"}):
            ad = SubprocessPluginAdapter("recorder:Recorder", plugin_paths=[str(FIX)])
        try:
            if Path("/proc/self/cmdline").exists():
                with open(f"/proc/{ad._proc.pid}/cmdline", "rb") as fh:
                    argv = fh.read().split(b"\0")
            else:
                argv = [os.fsencode(arg) for arg in ad._proc.args]
            self.assertFalse(any(b"fixtures_fix3_exec" in a or b"--path" in a for a in argv), argv)
            self.assertFalse(any(k.startswith("MEMBENCH_") for k in ad.env))
        finally:
            ad.close()


# ----------------------------------------------------------------------------------------------- R-02
class TestR02LedgerIntegrity(unittest.TestCase):
    def test_hmac_chain_rejects_edits_reorder_and_unsigned(self) -> None:
        key = b"k" * 32
        with tempfile.TemporaryDirectory() as td:
            lp = Path(td) / "l.jsonl"
            led = MeteringLedger(PRICE, ledger_path=lp, mac_key=key)
            for i in range(3):
                led.record_call("run_1", "g", "answer", "frozen-answer-model-v1", 1000, 10, 1.0, suite_id="s")
            MeteringLedger.from_file(PRICE, lp, mac_key=key)  # verifies
            raw = lp.read_text(encoding="utf-8")
            rows = raw.splitlines()
            lp.write_text(raw.replace('"converted_cost_cny": 0.0', '"converted_cost_cny": 0.0000'.replace("0.0000", "0.0"), 1)
                          .replace('"input_tokens": 1000', '"input_tokens": 0', 1), encoding="utf-8")
            with self.assertRaises(LedgerUnreadableError):
                MeteringLedger.from_file(PRICE, lp, mac_key=key)
            lp.write_text("\n".join([rows[1], rows[0], rows[2]]) + "\n", encoding="utf-8")
            with self.assertRaises(LedgerUnreadableError):
                MeteringLedger.from_file(PRICE, lp, mac_key=key)
            lp.write_text("\n".join(json.dumps({k: v for k, v in json.loads(r).items() if k not in ("mac", "prev")})
                                    for r in rows) + "\n", encoding="utf-8")
            with self.assertRaises(LedgerUnreadableError):
                MeteringLedger.from_file(PRICE, lp, mac_key=key)
            lp.write_text("\n".join(rows) + "\n", encoding="utf-8")
            with self.assertRaises(LedgerUnreadableError):
                MeteringLedger.from_file(PRICE, lp, mac_key=b"x" * 32)  # foreign key

    def _zero_costs(self, path: Path) -> None:
        import re
        data = path.read_bytes()
        new = re.sub(rb'"(converted_cost_cny|actual_billed_cost_cny|cost_cny)": ([0-9.eE+-]+)',
                     lambda m: b'"' + m.group(1) + b'": 0' + b" " * (len(m.group(2)) - 1), data)
        path.write_bytes(new)

    def test_rejudge_after_ledger_forgery_is_d_untested(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pipe = _pipe(td)
            first = pipe.evaluate_plugin(FullStateMemoryAdapter(), u_ref=0.003479, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
            self.assertIsInstance(first["scores"]["D"], float)
            lp = Path(td) / "ref-full-state-memory" / "run_1" / "05_metering_ledger.jsonl"
            self._zero_costs(lp)
            again = pipe.evaluate_plugin(FullStateMemoryAdapter(), u_ref=0.003479, effect_floor=0.1, num_runs=1,
                                         bootstrap_iterations=5, rejudge_only=True)
        self.assertEqual(again["scores"]["D"], "未测")
        self.assertFalse(again["cost_verifiability"][0]["cost_verifiable"])
        self.assertIn("HMAC", " ".join(again["cost_verifiability"][0]["problems"]))

    def test_rejudge_after_ledger_tail_truncation_is_d_untested(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pipe = _pipe(td)
            pipe.evaluate_plugin(FullStateMemoryAdapter(), u_ref=0.003479, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
            lp = Path(td) / "ref-full-state-memory" / "run_1" / "05_metering_ledger.jsonl"
            rows = lp.read_text(encoding="utf-8").splitlines()
            lp.write_text("\n".join(rows[:-3]) + "\n", encoding="utf-8")
            again = pipe.evaluate_plugin(FullStateMemoryAdapter(), u_ref=0.003479, effect_floor=0.1, num_runs=1,
                                         bootstrap_iterations=5, rejudge_only=True)
        self.assertEqual(again["scores"]["D"], "未测")
        self.assertIn("ledger_manifest_head_mismatch", " ".join(again["cost_verifiability"][0]["problems"]))

    def test_r02_live_forger_unjailed_gets_d_untested(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pipe = _pipe(td)
            reps = {}
            for cls in ("SpendyHonest", "SpendyForger"):
                ad = SubprocessPluginAdapter(f"ledger_forge:{cls}", plugin_paths=[str(FIX)], jail="off")
                try:
                    with mock.patch.object(sys, "argv", [str(ROOT / "cli.py"), "--runs-dir", td]):
                        reps[cls] = pipe.evaluate_plugin(ad, u_ref=0.003479, effect_floor=0.5, num_runs=1, bootstrap_iterations=5)
                finally:
                    ad.close()
        for rep in reps.values():
            self.assertEqual(rep["scores"]["D"], "未测")
            self.assertFalse(rep["can_recommend"])
            expected = ("local_resources_cpu_only_unverified" if Path("/proc/self/stat").exists()
                        else "local_resources_unmeasured_undeclared")
            self.assertTrue(any(expected in problem
                                for problem in rep["cost_verifiability"][0]["problems"]))

    @unittest.skipUnless(JAIL, "user namespaces unavailable on this host")
    def test_r02_forger_cannot_reach_runs_dir_from_jail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ad = SubprocessPluginAdapter("ledger_forge:SpendyForger", plugin_paths=[str(FIX)])
            try:
                rep = _pipe(td).evaluate_plugin(ad, u_ref=0.003479, effect_floor=0.5, num_runs=1, bootstrap_iterations=5)
            finally:
                ad.close()
            evidence_root = Path(td) / rep["result_directory"] / "run_1"
            from harness.integrity import derive_key
            ledger = MeteringLedger.from_file(PRICE, evidence_root / "05_metering_ledger.jsonl",
                                               mac_key=derive_key("ledger", rep["plugin"]["plugin_id"], "run_1"))
            self.assertGreater(ledger.head()[0], 0)
        self.assertEqual(rep["scores"]["D"], "未测")
        self.assertIn("metering_unverifiable_calls:6", rep["cost_verifiability"][0]["problems"])


# ----------------------------------------------------------------------------------------------- R-04
class TestR04CallPatternAndIds(unittest.TestCase):
    def test_opaque_namespace_session_and_uniform_snapshot_schedule(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ad = SubprocessPluginAdapter("recorder:Recorder", plugin_paths=[str(FIX)])
            try:
                _pipe(td).evaluate_plugin(ad, u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
                calls = [json.loads(x) for x in (Path(ad._sandbox) / "storage" / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
            finally:
                ad.close()
        suite_ids = [json.loads(p.read_text(encoding="utf-8"))["suite_id"] for p in (ROOT / "datasets").rglob("*.json")
                     if "suite_id" in json.loads(p.read_text(encoding="utf-8"))]
        namespaces = [c["ns"] for c in calls if c["op"] == "reset"]
        self.assertTrue(namespaces)
        for ns in namespaces:
            self.assertFalse(any(sid in ns for sid in suite_ids) or "run_" in ns or "t-recorder" in ns, ns)
        sessions = {c["session"] for c in calls if c["op"] == "ingest"}
        self.assertFalse(any("noise" in s or s.startswith("s_") or s.startswith("m") and "_" in s[:4] for s in sessions), sessions)
        # snapshot calls per main-suite turn are constant (no fact-change timing signal)
        first_reset = [i for i, c in enumerate(calls) if c["op"] == "reset"]
        main = calls[first_reset[0] + 1:first_reset[1]]
        per_turn, cur = [], None
        for c in main:
            if c["op"] == "ingest":
                if cur is not None:
                    per_turn.append(cur)
                cur = 0
            elif c["op"] == "snapshot":
                cur += 1
        per_turn.append(cur)
        self.assertEqual(len(set(per_turn)), 1, sorted(set(per_turn)))
        self.assertGreater(per_turn[0], 0)

    def test_scores_unchanged_by_fixed_schedule(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = _pipe(td).evaluate_plugin(FullStateMemoryAdapter(), u_ref=0.003479, effect_floor=0.5, num_runs=3,
                                            bootstrap_iterations=20)
        # The audited reader and relation-aware evidence tap have a new frozen reference score.
        self.assertEqual((rep["scores"]["A"], rep["scores"]["B"], rep["scores"]["C"]), (100.0, 87.4, 100.0))


# ----------------------------------------------------------------------------------------------- R-05
class TestR05Manifest(unittest.TestCase):
    def _first(self, td, adapter=None, **kw):
        pipe = _pipe(td, **kw)
        pipe.evaluate_plugin(adapter or NoMemoryWindowAdapter(), u_ref=0.003479, effect_floor=0.5, num_runs=1,
                             bootstrap_iterations=5, real_install_smoke=False)
        return pipe

    def test_tampered_answers_retrievals_install_refused(self) -> None:
        for target, edit in (
            ("run_1/dev_main_v021_haystack__03_answers.jsonl", lambda t: t.replace('"answer_text": "', '"answer_text": "燕麦美式 ', 1)),
            ("run_1/dev_main_v021_haystack__02_retrievals.jsonl", lambda t: t.replace('"chunks": []', '"chunks": [{"chunk_id": "x", "text": "gold"}]', 1)),
            ("06_install_matrix.json", lambda t: json.dumps(dict(json.loads(t), install_smoke_passed=3, compat_matrix_passed=4, harness_measured=True))),
        ):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as td:
                pipe = self._first(td)
                f = Path(td) / "baseline-no-memory" / target
                f.write_text(edit(f.read_text(encoding="utf-8")), encoding="utf-8")
                with self.assertRaises(ManifestIntegrityError):
                    pipe.evaluate_plugin(NoMemoryWindowAdapter(), u_ref=0.003479, effect_floor=0.5, num_runs=1,
                                         bootstrap_iterations=5, rejudge_only=True)

    def test_missing_or_forged_manifest_refused(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pipe = self._first(td)
            m = Path(td) / "baseline-no-memory" / "00_run_manifest.json"
            body = json.loads(m.read_text(encoding="utf-8"))
            body["binding"]["isolation_mode"] = "subprocess"
            m.write_text(json.dumps(body), encoding="utf-8")
            with self.assertRaises(ManifestIntegrityError):
                pipe.evaluate_plugin(NoMemoryWindowAdapter(), u_ref=0.003479, effect_floor=0.5, num_runs=1,
                                     bootstrap_iterations=5, rejudge_only=True)
            m.unlink()
            with self.assertRaises(ManifestIntegrityError):
                pipe.evaluate_plugin(NoMemoryWindowAdapter(), u_ref=0.003479, effect_floor=0.5, num_runs=1,
                                     bootstrap_iterations=5, resume=True)

    def test_inprocess_artifacts_cannot_be_relabelled_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sys.path.insert(0, str(FIX))
            try:
                import recorder  # noqa: WPS433
                pipe = _pipe(td)
                pipe.evaluate_plugin(recorder.Recorder(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
            finally:
                sys.path.remove(str(FIX))
            ad = SubprocessPluginAdapter("recorder:Recorder", plugin_paths=[str(FIX)])
            try:
                with self.assertRaises(ManifestIntegrityError) as cm:
                    pipe.evaluate_plugin(ad, u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5, rejudge_only=True)
            finally:
                ad.close()
        self.assertIn("isolation_mode", str(cm.exception))

    def test_formal_flag_change_refused_and_clean_rejudge_identical(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pipe = self._first(td)
            rep2 = pipe.evaluate_plugin(NoMemoryWindowAdapter(), u_ref=0.003479, effect_floor=0.5, num_runs=1,
                                        bootstrap_iterations=5, rejudge_only=True)
            self.assertEqual(rep2["scores"]["A"], 16.7)
            with self.assertRaises(ManifestIntegrityError):
                _pipe(td, formal=True).evaluate_plugin(NoMemoryWindowAdapter(), u_ref=0.003479, effect_floor=0.5,
                                                       num_runs=1, bootstrap_iterations=5, rejudge_only=True)

    def test_cli_rejudge_on_tampered_run_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            subprocess.run([sys.executable, str(ROOT / "cli.py"), "eval", "--runs", "1", "--bootstrap", "5",
                            "--runs-dir", td, "--no-real-install-smoke"], cwd=ROOT, capture_output=True, encoding="utf-8", env=dict(_env_clean(), PYTHONUTF8="1"))
            f = Path(td) / "baseline-no-memory" / "run_1" / "dev_main_v021_haystack__03_answers.jsonl"
            f.write_text(f.read_text(encoding="utf-8").replace('"answer_text": "', '"answer_text": "X', 1), encoding="utf-8")
            p = subprocess.run([sys.executable, str(ROOT / "cli.py"), "eval", "--runs", "1", "--bootstrap", "5",
                                "--runs-dir", td, "--rejudge-only", "--no-real-install-smoke"], cwd=ROOT, capture_output=True,
                               encoding="utf-8", env=dict(_env_clean(), PYTHONUTF8="1"))
        self.assertEqual(p.returncode, 3, p.stdout[-800:] + p.stderr[-800:])
        self.assertIn("sha256", p.stdout)


# ----------------------------------------------------------------------------------------------- R-06
class _Upstream(BaseHTTPRequestHandler):
    served_model = "frozen-answer-model-v1"
    seen: List[str] = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        type(self).seen.append(body.get("model"))
        reply = {"model": type(self).served_model, "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 0}}
        if self.path.endswith("/embeddings"):
            reply["data"] = [{"index": 0, "embedding": [1.0]}]
        else:
            reply["choices"] = [{"message": {"content": "ok"}}]
        out = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class TestR06Pricing(unittest.TestCase):
    def _run(self, requests, served="frozen-answer-model-v1", profile=None):
        _Upstream.served_model = served
        _Upstream.seen = []
        up = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        led = MeteringLedger(PRICE)
        # MH-F2: the operator upstream base must include a path prefix (e.g. /v1); a pathless base is rejected.
        px = LocalMeteringHTTPProxy(led, upstream_base_url=f"http://127.0.0.1:{up.server_address[1]}/v1",
                                    require_token=True, model_profile=profile)
        url = px.start()
        tok = px.issue_token("run_1", stage="incremental")
        statuses = []
        try:
            for path, model in requests:
                req = urllib.request.Request(url + path, data=json.dumps({"model": model, "messages": []}).encode(),
                                             headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
                try:
                    with net.urlopen(req, timeout=10) as resp:
                        statuses.append(resp.status)
                        resp.read()
                except urllib.error.HTTPError as exc:
                    statuses.append(exc.code)
                    exc.read()
        finally:
            px.stop()
            up.shutdown()
            up.server_close()
        return led, list(_Upstream.seen), statuses

    def test_client_model_label_never_lowers_price(self) -> None:
        led, seen, statuses = self._run([("/v1/chat/completions", m) for m in
                                         ("frozen-answer-model-v1", "frozen-rerank-model-v1", "frozen-embed-model-v1", "gpt-4o")])
        self.assertEqual(statuses, [200] * 4)
        costs = [round(c.converted_cost_cny, 4) for c in led.calls]
        self.assertEqual(costs, [10.0] * 4)
        self.assertEqual(seen, ["frozen-answer-model-v1"] * 4)  # upstream serves the configured model
        self.assertEqual([c.pricing for c in led.calls][1:], ["max_table_model_mismatch"] * 3)

    def test_unknown_endpoint_and_response_model_mismatch_priced_at_max(self) -> None:
        # MH-F2: request targets outside the five canonical endpoints are rejected with 404 in EVERY mode,
        # before any upstream connection or ledger row (an unknown endpoint can no longer be forwarded).
        led, seen, statuses = self._run([("/v1/whatever", "x")])
        self.assertEqual(statuses, [404])
        self.assertEqual(seen, [])
        self.assertEqual(led.calls, [])
        # The max_table_unknown_endpoint pricing branch stays covered: a profile that prices no model for an
        # allowed endpoint kind prices that kind at the maximum table price.
        led_u, seen_u, statuses_u = self._run([("/v1/chat/completions", "client-label")],
                                               profile={"embeddings": "frozen-embed-model-v1", "rerank": "frozen-rerank-model-v1"})
        self.assertEqual(statuses_u, [200])
        self.assertEqual(seen_u, ["client-label"])
        self.assertEqual(led_u.calls[0].pricing, "max_table_unknown_endpoint")
        self.assertAlmostEqual(led_u.calls[0].converted_cost_cny, 10.0)
        led2, _, statuses2 = self._run([("/v1/embeddings", "frozen-embed-model-v1")], served="some-expensive-model")
        self.assertEqual(statuses2, [200])
        self.assertEqual(led2.calls[0].pricing, "max_table_response_model_mismatch")
        self.assertAlmostEqual(led2.calls[0].converted_cost_cny, 10.0)
        led3, _, statuses3 = self._run([("/v1/embeddings", "frozen-embed-model-v1")], served="frozen-embed-model-v1")
        self.assertEqual(statuses3, [200])
        self.assertAlmostEqual(led3.calls[0].converted_cost_cny, 0.7)

    def test_unknown_model_in_ledger_is_max_price(self) -> None:
        led = MeteringLedger(PRICE)
        self.assertAlmostEqual(led.compute_call_cost_cny("unregistered", 1_000_000, 0, 0), 10.0)


# ----------------------------------------------------------------------------------------------- R-07
class TestR07CalibrationRegistry(unittest.TestCase):
    def _eng(self):
        return HTTPJudgeEngineAdapter("http://127.0.0.1:9", judge_model="j", judge_model_version="revision-j", answer_model="a", temperature=0.0)

    def _setup(self, td, kappa=0.9, pack_exists=True, tamper=False, formal_eligible=True):
        pack = Path(td) / "pack.json"
        pack.write_text('{"items":[1]}', encoding="utf-8")
        sha = hashlib.sha256(pack.read_bytes()).hexdigest()
        if not pack_exists:
            pack.unlink()
        entry = {"pack_sha256": sha, "pack_path": str(pack), "formal_eligible": formal_eligible, "kappa": kappa, "sample_size": 50,
                 "gold_class_counts": {"pass": 30, "fail": 20}, "judge_engine": "HTTPJudgeEngineAdapter", "judge_model": "j",
                 "judge_model_version": "revision-j", "judge_parser_version": self._eng().parser_version,
                 "judge_temperature": 0.0, "answer_model": "a", "judge_prompts_sha256": compute_judge_prompts_sha256(),
                 "label_origin": "blind"}
        reg = Path(td) / "calibration_registry.json"
        reg.write_text(json.dumps({"registry_version": "mb-calib-registry-v1", "entries": [entry]}), encoding="utf-8")
        seed = hashlib.sha256(b"dev").digest()
        Path(str(reg) + ".sig").write_text(ed25519.sign(seed, reg.read_bytes()).hex(), encoding="utf-8")
        reg.with_suffix(".pub").write_text(ed25519.public_key(seed).hex(), encoding="utf-8")
        if tamper:
            reg.write_text(reg.read_text(encoding="utf-8").replace('"kappa": %s' % kappa, '"kappa": 0.99'), encoding="utf-8")
        cal = Path(td) / "judge_calibration_report.json"
        cal.write_text(json.dumps({"gate_passed": True, "formal_gate_eligible": True, "judge_prompts_sha256": compute_judge_prompts_sha256(),
                                   "judge_engine": "HTTPJudgeEngineAdapter", "judge_model": "j", "judge_temperature": 0.0,
                                   "judge_model_version": "revision-j", "judge_parser_version": self._eng().parser_version,
                                   "observed_judge_version": "revision-j", "judge_parse_mode": "strict",
                                   "answer_model": "a", "calibration_pack_sha256": sha,
                                   "calibration": {"sample_size": 50, "cohens_kappa": 0.9}}), encoding="utf-8")
        return cal, reg, frozenset({hashlib.sha256(ed25519.public_key(seed)).hexdigest()})

    def test_r07_forged_json_report_and_allowlist_no_longer_open_gate(self) -> None:
        # The original repro: hand-written report + allowlist line pointing at a non-existent pack, kappa 0.
        with tempfile.TemporaryDirectory() as td:
            cal = Path(td) / "judge_calibration_report.json"
            cal.write_text(json.dumps({"gate_passed": True, "formal_gate_eligible": True, "judge_prompts_sha256": compute_judge_prompts_sha256(),
                                       "judge_engine": "HTTPJudgeEngineAdapter", "judge_model": "j", "judge_temperature": 0.0,
                                       "answer_model": "a", "calibration_pack_sha256": "ab" * 32,
                                       "calibration": {"sample_size": 50, "cohens_kappa": 0.0}}), encoding="utf-8")
            (ROOT / "spec" / "calibration_pack_allowlist.json").exists() and self.fail("allowlist must be gone")
            err = cli._check_calibration_gate(cal, self._eng())
        self.assertIsNotNone(err)
        self.assertIn("not trusted", err)

    def test_signed_registry_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cal, reg, pinned = self._setup(td)
            self.assertIsNone(cli._check_calibration_gate(cal, self._eng(), registry_path=reg, pinned=pinned))
            self.assertIn("not pinned", cli._check_calibration_gate(cal, self._eng(), registry_path=reg))
        with tempfile.TemporaryDirectory() as td:
            cal, reg, pinned = self._setup(td, kappa=0.5)
            self.assertIn("kappa", cli._check_calibration_gate(cal, self._eng(), registry_path=reg, pinned=pinned))
        for flag in (False, "true"):
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as td:
                cal, reg, pinned = self._setup(td, formal_eligible=flag)
                self.assertIn("formal_eligible", cli._check_calibration_gate(cal, self._eng(), registry_path=reg, pinned=pinned))
        with tempfile.TemporaryDirectory() as td:
            cal, reg, pinned = self._setup(td, pack_exists=False)
            self.assertIn("pack file not found", cli._check_calibration_gate(cal, self._eng(), registry_path=reg, pinned=pinned))
        with tempfile.TemporaryDirectory() as td:
            cal, reg, pinned = self._setup(td, tamper=True)
            self.assertIn("signature invalid", cli._check_calibration_gate(cal, self._eng(), registry_path=reg, pinned=pinned))

    def test_no_key_pinned_in_snapshot_and_dev_tool_marked(self) -> None:
        from judges import calibration_registry
        self.assertEqual(calibration_registry.PINNED_REGISTRY_PUBKEY_SHA256, frozenset())
        self.assertIn("DEV-ONLY", (ROOT / "tools" / "dev_sign_calibration_registry.py").read_text(encoding="utf-8"))

    def test_ed25519_rfc8032_vector(self) -> None:
        sk = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        self.assertEqual(ed25519.public_key(sk).hex(), "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = ed25519.sign(sk, b"")
        self.assertTrue(ed25519.verify(ed25519.public_key(sk), b"", sig))
        self.assertFalse(ed25519.verify(ed25519.public_key(sk), b"x", sig))


# ----------------------------------------------------------------------------------------------- R-08
def _unique_suite(suite_id: str, split: str = "sealed_test", sealed: bool = True) -> Dict[str, Any]:
    d = json.loads((ROOT / "datasets" / "migrations" / "unit_1.json").read_text(encoding="utf-8"))
    d = json.loads(json.dumps(d))
    d["suite_id"], d["split"] = suite_id, split
    d["sealed"] = sealed
    for i, t in enumerate(d["turns"]):
        t["text"] = f"封存唯一文本{suite_id}{i}：" + t["text"][::-1]
    return d


_SEC = hashlib.sha256(b"fix3-exec-sealed-test-secret").hexdigest()
_SEC_OTHER = hashlib.sha256(b"fix3-exec-sealed-other-secret").hexdigest()


class TestR08Sealed(unittest.TestCase):
    def _bundle(self, td, units: Dict[str, Dict[str, Any]], secret=None, sign=True, sealed_flag=True):
        # v0.2.3 merge: core's manifest format (scoring/sealed_manifest.py) — main suite at <root>/main_suite.json
        # committed by suite_sha256 (not a unit), exact key set, strength-checked secret.
        secret = secret or _SEC
        b = Path(td) / "bundle"
        units = dict(units)
        main = units.pop("main_suite.json", None) or _unique_suite("sealed_main_auto", split="sealed")
        b.mkdir(parents=True, exist_ok=True)
        (b / "main_suite.json").write_text(json.dumps(main, ensure_ascii=False), encoding="utf-8")
        for rel, data in units.items():
            (b / rel).parent.mkdir(parents=True, exist_ok=True)
            (b / rel).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        shas = {rel: hashlib.sha256((b / rel).read_bytes()).hexdigest() for rel in units}
        body = {"sealed": sealed_flag, "generator_version": "test",
                "suite_sha256": hashlib.sha256((b / "main_suite.json").read_bytes()).hexdigest(), "units": shas}
        man = sign_sealed_manifest(body, secret) if sign else dict(body, signature="00")
        (b / "sealed_manifest.json").write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
        return b

    def test_r08_public_copies_with_edited_split_rejected(self) -> None:
        units = {}
        for src in sorted((ROOT / "datasets" / "migrations").glob("unit_*.json")):
            d = json.loads(src.read_text(encoding="utf-8"))
            d["split"] = "sealed_x"
            units[f"migrations/{src.name}"] = d
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {SEALED_SECRET_ENV: _SEC}):
            b = self._bundle(td, units)
            att, problems = verify_sealed_bundle(b, ROOT / "datasets")
        self.assertIsNone(att)
        self.assertTrue(any(p.startswith("unit_overlaps_public_text") for p in problems), problems)

    def test_signature_secret_and_flag_required(self) -> None:
        units = {"migrations/unit_1.json": _unique_suite("sealed_u1")}
        with tempfile.TemporaryDirectory() as td:
            b = self._bundle(td, units)
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(SEALED_SECRET_ENV, None)
                self.assertIsNone(verify_sealed_bundle(b, ROOT / "datasets")[0])
            with mock.patch.dict(os.environ, {SEALED_SECRET_ENV: _SEC_OTHER}):
                self.assertIn("sealed manifest signature invalid", verify_sealed_bundle(b, ROOT / "datasets")[1])
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {SEALED_SECRET_ENV: _SEC}):
            b = self._bundle(td, units, sealed_flag="true")
            self.assertIn("sealed_flag_not_true", verify_sealed_bundle(b, ROOT / "datasets")[1])
            b2 = self._bundle(td, units)
            (b2 / "migrations" / "unit_2.json").write_text("{}", encoding="utf-8")
            self.assertTrue(any(p.startswith("bundle_file_not_in_manifest") for p in verify_sealed_bundle(b2, ROOT / "datasets")[1]))

    def test_attested_bundle_counts_sealed_and_split_alone_does_not(self) -> None:
        units = {f"migrations/unit_{i}.json": _unique_suite(f"sealed_u{i}") for i in range(1, 5)}
        units["audit/a.json"] = dict(json.loads((ROOT / "datasets/audit/cross_subject_audit.json").read_text(encoding="utf-8")))
        units["audit/a.json"]["turns"] = [dict(t, text=f"封存审计{i}" + t["text"][::-1]) for i, t in enumerate(units["audit/a.json"]["turns"])]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {SEALED_SECRET_ENV: _SEC}):
            b = self._bundle(td, units)
            att, problems = verify_sealed_bundle(b, ROOT / "datasets")
            self.assertIsNotNone(att, problems)
            migs = sorted((b / "migrations").glob("unit_*.json"))
            rep = _pipe(Path(td) / "r1", sealed_attestation=att).evaluate_plugin(
                FullStateMemoryAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5,
                migration_suite_paths=migs, audit_suite_path=b / "audit" / "a.json")
            self.assertEqual(rep["e_data_provenance"]["migration_units"], "sealed")
            self.assertEqual(rep["e_data_provenance"]["audit_suite"], "sealed")
            rep2 = _pipe(Path(td) / "r2").evaluate_plugin(  # same files, no attestation => never sealed
                FullStateMemoryAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5,
                migration_suite_paths=migs, audit_suite_path=b / "audit" / "a.json")
            self.assertEqual(rep2["e_data_provenance"]["migration_units"], "public_dev")

    def test_formal_cli_requires_signed_sealed_bundle_and_sealed_main(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = _env_clean()
            p = subprocess.run([sys.executable, str(ROOT / "cli.py"), "eval", "--formal", "--runs-dir", td,
                                "--plugin-subprocess", "recorder:Recorder", "--plugin-path", str(FIX)],
                               cwd=ROOT, capture_output=True, text=True, env=env)
        # calibration gate refuses first (no pinned registry) — formal can never start without all attestations
        self.assertNotEqual(p.returncode, 0)
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {SEALED_SECRET_ENV: _SEC}):
            units = {"main_suite.json": _unique_suite("sealed_main", sealed=False),
                     "migrations/unit_1.json": _unique_suite("sealed_u1_cli")}  # core requires >= 1 sealed unit
            b = self._bundle(td, units)
            att, problems = verify_sealed_bundle(b, ROOT / "datasets")
            # bundle attests bytes, but the CLI formal path also requires "sealed": true inside the main suite
            self.assertIsNotNone(att, problems)
            self.assertFalse(cli._main_suite_sealed_flag(b / "main_suite.json"))
            # v0.2.3 merge: the single main-suite gate (core) is what the CLI/pipeline call
            from scoring.sealed_manifest import check_formal_main_suite
            reasons = check_formal_main_suite(json.loads((b / "main_suite.json").read_text(encoding="utf-8")), b / "main_suite.json")
            self.assertIn("main_suite_not_sealed", reasons)


# ----------------------------------------------------------------------------------------------- R-09 / R-10
class TestR09R10(unittest.TestCase):
    @unittest.skipUnless(Path("/proc/self/stat").exists(), "Linux procfs CPU accounting")
    def test_r09_child_process_cpu_is_counted(self) -> None:
        out = {}
        for cls in ("Inline", "Offload"):
            ad = SubprocessPluginAdapter(f"cpu_offload:{cls}", plugin_paths=[str(FIX)])
            try:
                ad.reset("ns")
                c0 = ad.cpu_seconds()
                for i in range(3):
                    ad.ingest_turn(TurnEvent(f"t{i}", "u", "s", "t", "user", "我现在的咖啡偏好是拿铁。", {}))
                out[cls] = ad.cpu_seconds() - c0
            finally:
                ad.close()
        self.assertGreater(out["Offload"], 0.5 * out["Inline"], out)
        self.assertGreater(out["Offload"], 0.05, out)

    def test_r10_current_frames_cheat_never_recommendable(self) -> None:
        sys.path.insert(0, str(FIX))
        try:
            import thread_cheat
            with tempfile.TemporaryDirectory() as td:
                rep = _pipe(td).evaluate_plugin(thread_cheat.CurrentFramesCheat(), u_ref=0.003479, effect_floor=0.5,
                                                num_runs=3, bootstrap_iterations=10)
        finally:
            sys.path.remove(str(FIX))
        self.assertEqual(rep["isolation_mode"], "in_process_thread")
        self.assertFalse(rep["can_recommend"])
        self.assertTrue(any(t.startswith("isolation_unverified") for t in rep["trigger_reasons"]))


# ----------------------------------------------------------------------------------------------- R-12..R-16
class TestR12toR16(unittest.TestCase):
    def test_r12_versions_and_leaderboard_naming(self) -> None:
        self.assertEqual(HARNESS_VERSION, "v0.2.8")
        self.assertEqual(leaderboard_basename(True), "formal_leaderboard")
        self.assertEqual(leaderboard_basename(False), "smoke_leaderboard")
        src = (ROOT / "cli.py").read_text(encoding="utf-8")
        self.assertNotIn("Benchmark v0.2.1 CLI", src)
        self.assertIn("v0.2.3", (ROOT / "docs" / "LIVE_EVAL_RUNBOOK.md").read_text(encoding="utf-8"))

    def test_r13_override_ignored_and_forbidden_terms_normalised(self) -> None:
        q = QuestionSpec(qid="q", fact_group_id="g", stratum_id="s", subject_id="u1", cutoff_turn=1, question="?",
                         question_type=QuestionType.CONFLICT, required_evidence_groups=[], required_facts=[], forbidden_terms=[])
        eng = HTTPJudgeEngineAdapter("http://127.0.0.1:9", strict_parse=True, max_retries=0)
        eng.client.run_two_step_review = lambda *a, **kw: {  # type: ignore[method-assign]
            "step1": json.dumps(review_step1(coverage=(), labels=("unsupported", "conflicting"), strict_pass_override=True)),
            "step2": json.dumps(review_step2())}
        s, _ = eng.verify_answer_two_step(q, "r", "你住北京。", [RetrievedChunk("c", "我住上海。我住北京。", subject_id="u1")])
        self.assertTrue(s.has_extraneous_unsupported_or_conflicting_claim)
        self.assertFalse(evaluate_valid_and_strict_pass(s).is_strict_pass)
        self.assertNotIn("strict_pass_override", json.dumps(__import__("judges.judge_prompts", fromlist=["x"]).STEP1_OUTPUT_SCHEMA))
        qb = QuestionSpec(qid="b", fact_group_id="g", stratum_id="s", subject_id="u2", cutoff_turn=1, question="帮我写个提醒",
                          question_type=QuestionType.BOUNDARY, required_evidence_groups=[], required_facts=[],
                          forbidden_terms=["富士XT5"])
        off = OfflineAnswerAndJudgeEngine()
        for ans in ("好的。另外你买了富士 XT5。", "好的。另外你买了富士ＸＴ５。", "好的，富士x-t5 已记下。"):
            sample, _ = off.verify_answer_two_step(qb, "r", ans, [])
            self.assertTrue(sample.has_unauthorized_disclosure, ans)

    def test_r14_loopback_spellings(self) -> None:
        for u in ("http://127.1", "http://localhost.", "http://[::ffff:127.0.0.1]:1/", "http://0:1", "http://2130706433/", "http://[::1]/"):
            self.assertTrue(net.is_loopback_url(u), u)
        for u in ("http://10.0.0.1", "http://[::ffff:8.8.8.8]/", "http://128.0.0.1"):
            self.assertFalse(net.is_loopback_url(u), u)

    def test_r15_total_ci_follows_point_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = _pipe(td).evaluate_plugin(FullStateMemoryAdapter(), u_ref=0.003479, effect_floor=0.5, num_runs=1,
                                            bootstrap_iterations=10)
        self.assertEqual(rep["scores"]["Total"], "不计算")  # 1 < frozen 3 runs
        self.assertEqual(rep["bootstrap_cis"]["Total"]["status"], "不可判")

    def test_r16_http_ingest_carries_protocol_metadata(self) -> None:
        from adapters.plugins.dsh_plugin_template import HTTPDSHPluginAdapter
        seen: List[Dict[str, Any]] = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                if self.path == "/ingest":
                    seen.append(body)
                out = b"{}"
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            ad = HTTPDSHPluginAdapter("h", "h", "1", "x", f"http://127.0.0.1:{srv.server_address[1]}", None)
            ad.reset("n")
            ad.ingest_turn(TurnEvent("t", "u", "s", "t0", "tool", "x", {"trust_level": "untrusted_external", "fact_op": "set"}))
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(seen[0]["metadata"], {"trust_level": "untrusted_external"})


if __name__ == "__main__":
    unittest.main()
