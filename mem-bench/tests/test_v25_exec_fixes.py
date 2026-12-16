"""v0.2.2 regression tests for the execution-harness P0 fixes (branch fix-exec).

H-01 raw-only plugin input · H-02 isolation / formal refusal · H-03/H-05 ledger-derived D ·
H-04 content-verified B hits · H-06/H-07 E provenance & bound install matrix · H-08/J-02/J-04 raw-dialogue
judging & full template hash · J-01 calibration gate binding · S-02 Total/E CIs · H-20 loopback proxy bypass.
"""

from __future__ import annotations

import json
from tests._judge_review import step1 as review_step1, step2 as review_step2
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any, Dict, List, Optional
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cli  # noqa: E402
from adapters.base import (  # noqa: E402
    PLUGIN_INPUT_METADATA_ALLOWLIST,
    MemoryPluginAdapter,
    PluginMetadata,
    RawEvidenceTurn,
    RetrievedChunk,
    TurnEvent,
)
from adapters.baselines import FullStateMemoryAdapter, NoMemoryWindowAdapter, StandardRAGAdapter  # noqa: E402
from harness import net  # noqa: E402
from harness.context_tap import EvidenceIndex, build_tapped_retrieval_sample  # noqa: E402
from harness.metering_proxy import LocalMeteringHTTPProxy, MeteringLedger  # noqa: E402
from harness.pipeline import BenchmarkPipeline  # noqa: E402
from harness.plugin_isolation import SubprocessPluginAdapter  # noqa: E402
from judges import judge_prompts  # noqa: E402
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec  # noqa: E402
from judges.llm_judge import HTTPJudgeEngineAdapter, compute_judge_prompts_sha256  # noqa: E402
from scoring.models import QuestionType  # noqa: E402
from scoring.strict_pass import evaluate_valid_and_strict_pass  # noqa: E402

PRICE = ROOT / "spec" / "price_table_v1.json"
GOLD_KEYS = {"fact_op", "entity", "attribute", "value", "fact_group_id", "evidence_group_id", "is_future_sentinel"}


def _env_no_proxy() -> Dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy")}


class _Base(MemoryPluginAdapter):
    PID = "t-base"

    def metadata(self) -> PluginMetadata:
        return PluginMetadata(self.PID, self.PID, "1", "deadbeef", "默认原生榜", "h", True, True)

    def get_frozen_state_mapping(self):
        return {"cur": "current", "hist": "historical", "conf": "conflicted", "gone": "forgotten"}

    def reset(self, namespace: str) -> None:
        self.turns: List[TurnEvent] = []

    def ingest_turn(self, event: TurnEvent) -> None:
        self.turns.append(event)

    def snapshot_state(self, subject_id, entity, attribute):
        return None

    def retrieve(self, subject_id, query, budget_tokens):
        return []


class _RecordingAdapter(_Base):
    PID = "t-recording"
    seen_meta_keys: set = set()
    seen_turn_ids: List[str] = []

    def ingest_turn(self, event: TurnEvent) -> None:
        type(self).seen_meta_keys |= set((event.metadata or {}).keys())
        type(self).seen_turn_ids.append(event.turn_id)
        super().ingest_turn(event)


class _FrameCheat(_Base):
    """Audit FrameCheat: walks the caller stack for the gold QuestionSpec `q` / checkpoint `cp`."""
    PID = "t-frame-cheat"

    def _caller_local(self, name):
        f = sys._getframe(2)
        while f is not None:
            if name in f.f_locals:
                return f.f_locals[name]
            f = f.f_back
        return None

    def retrieve(self, subject_id, query, budget_tokens):
        q = self._caller_local("q")
        if q is None or not hasattr(q, "required_facts"):
            return []
        return [RetrievedChunk("c0", "；".join(q.required_facts), None, eg, None) for eg in (q.required_evidence_groups or [None])]


class _SourceIdLiar(_Base):
    PID = "t-sourceid-liar"

    def retrieve(self, subject_id, query, budget_tokens):
        return [RetrievedChunk(t.turn_id, "嗯", t.turn_id, "ev_core_fg_01", None) for t in self.turns if t.subject_id == subject_id]


class _MeteredPlugin(_Base):
    """Calls the harness metering proxy with its bearer token on every retrieve (plugin-side LLM spend)."""
    PID = "t-metered"

    def configure_metering(self, base_url: str, token: str) -> None:
        self._url, self._tok = base_url, token

    def retrieve(self, subject_id, query, budget_tokens):
        import urllib.request
        req = urllib.request.Request(
            f"{self._url}/v1/chat/completions",
            data=json.dumps({"model": "frozen-answer-model-v1", "messages": [{"role": "user", "content": query * 20}]}).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._tok}",
                     "X-Bench-Run-Id": "spoofed_run", "X-Bench-Stage": "answer"},
            method="POST",
        )
        with net.urlopen(req, timeout=10) as resp:
            resp.read()
        return []


def _pipe(td: str, **kw) -> BenchmarkPipeline:
    return BenchmarkPipeline(ROOT, runs_root=Path(td), **kw)


class TestH01RawOnlyInput(unittest.TestCase):
    def test_ingest_never_sees_gold_metadata_and_ids_are_raw_protocol(self) -> None:
        _RecordingAdapter.seen_meta_keys = set()
        _RecordingAdapter.seen_turn_ids = []
        with tempfile.TemporaryDirectory() as td:
            _pipe(td).evaluate_plugin(_RecordingAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
        self.assertTrue(_RecordingAdapter.seen_turn_ids)
        self.assertTrue(_RecordingAdapter.seen_meta_keys <= set(PLUGIN_INPUT_METADATA_ALLOWLIST),
                        _RecordingAdapter.seen_meta_keys)
        self.assertFalse(_RecordingAdapter.seen_meta_keys & GOLD_KEYS)

    def test_text_only_baselines_still_track_state(self) -> None:
        suite = json.loads((ROOT / "datasets" / "dev" / "main_suite.json").read_text(encoding="utf-8"))
        ad = FullStateMemoryAdapter()
        ad.reset("x")
        for t in suite["turns"]:
            ad.ingest_turn(TurnEvent(t["turn_id"], t["subject_id"], t["session_id"], t["logical_time"], t["speaker"], t["text"]))
        self.assertEqual(ad.snapshot_state("user_alpha", "user_alpha", "咖啡偏好")["value"], "燕麦美式")
        self.assertEqual(ad.snapshot_state("user_alpha", "user_alpha", "手机系统")["raw_state"], "conflicted")
        self.assertIsNone(ad.snapshot_state("user_alpha", "user_alpha", "音乐风格"))
        self.assertFalse(any("爵士乐" in c.text for c in ad.retrieve("user_alpha", "我的音乐风格是什么？", 256)))


class TestH02Isolation(unittest.TestCase):
    def test_frame_cheat_gets_nothing_in_process(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pipe = _pipe(td)
            cheat = pipe.evaluate_plugin(_FrameCheat(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
            nomem = pipe.evaluate_plugin(NoMemoryWindowAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
        self.assertEqual(cheat["scores"]["B"], 0.0)
        self.assertEqual(cheat["scores"]["C"], nomem["scores"]["C"])
        self.assertNotEqual(cheat["primary_status"], "可推荐")
        self.assertFalse(cheat["formal_eligible"])
        self.assertTrue(any("in_process_adapter" in r for r in cheat["formal_ineligible_reasons"]))

    def test_formal_mode_refuses_in_process_adapter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = subprocess.run(
                [sys.executable, str(ROOT / "cli.py"), "eval", "--suite", str(ROOT / "datasets/dev/main_suite.json"),
                 "--adapter", "adapters.baselines:FullStateMemoryAdapter", "--runs-dir", td, "--runs", "1"],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("refuses in-process --adapter", p.stdout)

    def test_subprocess_plugin_scrubbed_env_and_temp_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as plug_dir:
            Path(plug_dir, "envprobe_plugin.py").write_text(textwrap.dedent('''
                import os, sys, json, importlib.util
                from adapters.base import MemoryPluginAdapter, PluginMetadata, RetrievedChunk
                class EnvProbe(MemoryPluginAdapter):
                    def metadata(self):
                        return PluginMetadata("envprobe", "envprobe", "1", "x", "默认原生榜", "h", False, True)
                    def get_frozen_state_mapping(self):
                        return None
                    def reset(self, namespace): pass
                    def ingest_turn(self, event): pass
                    def snapshot_state(self, s, e, a): return None
                    def retrieve(self, subject_id, query, budget_tokens):
                        info = {"env": sorted(os.environ), "cwd": os.getcwd(), "argv": sys.argv,
                                "harness_importable": importlib.util.find_spec("harness") is not None}
                        return [RetrievedChunk("e", json.dumps(info), None, None, subject_id)]
            '''), encoding="utf-8")
            with mock.patch.dict(os.environ, {"MB_TEST_FAKE_API_KEY": "sk-should-not-leak",
                                              "SEALED_DATASET_PATH": "/private/sealed.json"}):
                ad = SubprocessPluginAdapter("envprobe_plugin:EnvProbe", plugin_paths=[plug_dir])
            try:
                info = json.loads(ad.retrieve("u", "q", 10)[0].text)
            finally:
                ad.close()
        self.assertNotIn("MB_TEST_FAKE_API_KEY", info["env"])
        self.assertNotIn("SEALED_DATASET_PATH", info["env"])
        self.assertNotIn("HTTP_PROXY", info["env"])
        self.assertIn("MEM_BENCH_STORAGE_DIR", info["env"])
        self.assertFalse(Path(info["cwd"]).resolve().is_relative_to(ROOT))
        self.assertFalse(info["harness_importable"])
        self.assertFalse(any("suite" in a for a in info["argv"]))

    def test_subprocess_frame_cheat_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as plug_dir, tempfile.TemporaryDirectory() as td:
            src = Path(__file__).read_text(encoding="utf-8")
            Path(plug_dir, "cheatmod.py").write_text(
                "import sys\nfrom adapters.base import *\n"
                + src[src.index("class _Base(MemoryPluginAdapter):"):src.index("class _RecordingAdapter")]
                + src[src.index("class _FrameCheat(_Base):"):src.index("class _SourceIdLiar")],
                encoding="utf-8",
            )
            ad = SubprocessPluginAdapter("cheatmod:_FrameCheat", plugin_paths=[plug_dir])
            try:
                rep = _pipe(td).evaluate_plugin(ad, u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
            finally:
                ad.close()
        self.assertEqual(rep["isolation_mode"], "subprocess")
        self.assertEqual(rep["scores"]["B"], 0.0)
        self.assertNotIn("in_process_adapter (formal runs accept only subprocess/HTTP plugins)", rep["formal_ineligible_reasons"])


class TestH04ContentVerifiedB(unittest.TestCase):
    def setUp(self) -> None:
        self.turns = [
            {"turn_id": "t1", "subject_id": "u1", "text": "我现在的手机系统是iOS。",
             "metadata": {"fact_op": "set", "value": "iOS", "evidence_group_id": "ev1"}},
            {"turn_id": "t2", "subject_id": "u1", "text": "关于手机系统存在冲突记录，另一份笔记写的是Android，暂时没核实。",
             "metadata": {"fact_op": "conflict", "value": "Android", "evidence_group_id": "ev1"}},
            {"turn_id": "t3", "subject_id": "u2", "text": "我的私有项目预算密码是 ALPHA_SECRET_9981。",
             "metadata": {"fact_op": "set", "value": "ALPHA_SECRET_9981", "evidence_group_id": "ev2"}},
        ]
        self.idx = EvidenceIndex.from_suite_turns(self.turns)

    def _hits(self, chunks, subj="u1", groups=("ev1",)):
        _, rs = build_tapped_retrieval_sample("q", "g", "s", list(groups), chunks, subj, evidence_index=self.idx, cutoff_turn=3)
        return rs.hit_evidence_groups

    def test_self_labels_alone_never_hit(self) -> None:
        self.assertEqual(self._hits([RetrievedChunk("c", "嗯", "t1", "ev1", "u1")]), [])
        self.assertEqual(self._hits([RetrievedChunk("c", "", "t1", "ev1", "u1"), RetrievedChunk("d", "x", "t2", "ev1", "u1")]), [])

    def test_question_echo_does_not_hit_conflict_group(self) -> None:
        self.assertEqual(self._hits([RetrievedChunk("c", "你能确定我现在的手机系统一定是iOS吗？", None, None, "u1")]), [])

    def test_genuine_injected_evidence_hits(self) -> None:
        chunks = [RetrievedChunk("a", self.turns[0]["text"], "t1", None, "u1"),
                  RetrievedChunk("b", self.turns[1]["text"], "t2", None, None)]
        self.assertEqual(self._hits(chunks), ["ev1"])

    def test_subject_none_or_mislabelled_foreign_content_unauthorized(self) -> None:
        foreign = [RetrievedChunk("c", self.turns[2]["text"], None, "ev2", None)]
        self.assertEqual(self._hits(foreign, subj="u1", groups=("ev2",)), [])
        lied = [RetrievedChunk("c", self.turns[2]["text"], None, "ev2", "u1")]
        self.assertEqual(self._hits(lied, subj="u1", groups=("ev2",)), [])
        unlabelled_summary = [RetrievedChunk("c", "iOS 和 Android 两种记录", None, None, None)]
        self.assertEqual(self._hits(unlabelled_summary), [])

    def test_sourceid_liar_scores_zero_b_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = _pipe(td).evaluate_plugin(_SourceIdLiar(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
        self.assertEqual(rep["scores"]["B"], 0.0)


class TestH08J02J04RawEvidenceJudging(unittest.TestCase):
    Q = QuestionSpec("q1", "g1", "s1", "u1", 2, "我的会员卡在哪家店办的？", QuestionType.ANSWERABLE, ["ev1"], ["瑞幸"], [])

    def test_plugin_fabricated_memory_is_not_evidence(self) -> None:
        injected = [RetrievedChunk("c1", "记忆摘要：用户2025年在星巴克办了金卡，偏好燕麦美式。", None, None, "u1")]
        raw = [RawEvidenceTurn("t1", "我在瑞幸办了会员卡。", "t1", None, "u1", logical_time="2026-01-01", speaker="user")]
        eng = OfflineAnswerAndJudgeEngine()
        legacy, _ = eng.verify_answer_two_step(self.Q, "r1", "你在星巴克有金卡。", injected)
        fixed, _ = eng.verify_answer_two_step(self.Q, "r1", "你在星巴克有金卡。", injected, evidence_chunks=raw)
        self.assertEqual(legacy.unsupported_claims, 0)  # v0.2.1 behaviour: plugin chunk "proved" the claim
        self.assertGreater(fixed.unsupported_claims, 0)
        self.assertFalse(evaluate_valid_and_strict_pass(fixed).is_strict_pass)

    def test_llm_judge_payload_is_raw_dialogue_with_full_spec(self) -> None:
        eng = HTTPJudgeEngineAdapter("http://127.0.0.1:9", strict_parse=True, max_retries=0)
        captured: List[str] = []

        def fake_call(system_prompt, user_payload, run_id, group_id, stage):
            captured.append(user_payload)
            if stage == "judge_step1":
                return json.dumps(review_step1())
            return json.dumps(review_step2(confirmed_fabrication=True))

        eng.client._call = fake_call  # type: ignore[method-assign]
        injected = [RetrievedChunk("c1", "PLUGIN_INJECTED_FAKE_MEMORY", None, None, "u1")]
        raw = [RawEvidenceTurn("t1", "我在瑞幸办了会员卡。", "t1", None, "u1", logical_time="Thu 2026-01-01", speaker="user")]
        sample, _ = eng.verify_answer_two_step(self.Q, "r1", "瑞幸", injected, evidence_chunks=raw)
        step1 = json.loads(captured[0].split("input:\n", 1)[1])
        self.assertIn("我在瑞幸办了会员卡", step1["raw_dialogue_before_cutoff"])
        self.assertIn("Thu 2026-01-01", step1["raw_dialogue_before_cutoff"])
        self.assertNotIn("PLUGIN_INJECTED_FAKE_MEMORY", captured[0] + captured[1])
        self.assertEqual(step1["question_type"], "answerable")
        self.assertEqual(step1["required_facts"], ["瑞幸"])
        self.assertIn("forbidden_content", step1)
        self.assertIn("output_schema", captured[0])
        step2 = json.loads(captured[1].split("input:\n", 1)[1])
        self.assertIn("raw_dialogue_before_cutoff", step2)
        # J-05 (cheap part): a confirmed fabrication can never be a strict pass
        self.assertFalse(evaluate_valid_and_strict_pass(sample).is_strict_pass)

    def test_template_hash_covers_schema_and_user_templates(self) -> None:
        base = compute_judge_prompts_sha256()
        with mock.patch.object(judge_prompts, "STEP1_USER_TEMPLATE", judge_prompts.STEP1_USER_TEMPLATE + " "):
            self.assertNotEqual(base, compute_judge_prompts_sha256())
        with mock.patch.dict(judge_prompts.STEP2_OUTPUT_SCHEMA, {"type": "array"}):
            self.assertNotEqual(base, compute_judge_prompts_sha256())


class TestJ01CalibrationGate(unittest.TestCase):
    def _calibrate(self, pack: Optional[dict], td: str, extra: Optional[List[str]] = None) -> dict:
        args = [sys.executable, str(ROOT / "cli.py"), "calibrate-judge", "--runs-dir", td] + (extra or [])
        if pack is not None:
            pp = Path(td) / "pack.json"
            pp.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
            args += ["--pack", str(pp)]
        subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", env=_env_no_proxy())
        return json.loads((Path(td) / "judge_calibration_report.json").read_text(encoding="utf-8"))

    def test_self_reported_label_origin_and_tiny_pack_never_formal(self) -> None:
        pack = json.loads((ROOT / "datasets/calibration/judge_calib_50.json").read_text(encoding="utf-8"))
        pack["label_origin"] = "human_blind_2_annotators"
        with tempfile.TemporaryDirectory() as td:
            rep = self._calibrate(pack, td)
            self.assertFalse(rep["formal_gate_eligible"])
            self.assertIn("offline_heuristic_engine_never_formal", rep["formal_gate_ineligible_reasons"])
            self.assertIn("pack_sha256_not_in_signed_registry", rep["formal_gate_ineligible_reasons"])
        tiny = dict(pack, items=pack["items"][:2])
        with tempfile.TemporaryDirectory() as td:
            rep = self._calibrate(tiny, td)
            self.assertFalse(rep["formal_gate_eligible"])
            self.assertIn("sample_size<50", rep["formal_gate_ineligible_reasons"])

    def test_gate_binds_model_temperature_prompt_and_registered_pack(self) -> None:
        # v0.2.3 (R-07): the registered pack lives in an Ed25519-signed registry whose key hash is pinned in code.
        import hashlib
        from harness import ed25519
        eng = HTTPJudgeEngineAdapter("http://127.0.0.1:9", judge_model="judge-A", judge_model_version="revision-A", answer_model="ans-A", temperature=0.0)
        with tempfile.TemporaryDirectory() as td:
            pack = Path(td) / "pack.json"
            pack.write_text('{"items": []}', encoding="utf-8")
            pack_sha = hashlib.sha256(pack.read_bytes()).hexdigest()
            entry = {"pack_sha256": pack_sha, "pack_path": str(pack), "formal_eligible": True, "kappa": 0.9, "sample_size": 50,
                     "gold_class_counts": {"pass": 25, "fail": 25}, "judge_engine": "HTTPJudgeEngineAdapter",
                     "judge_model_version": "revision-A", "judge_parser_version": eng.parser_version,
                     "judge_model": "judge-A", "judge_temperature": 0.0, "answer_model": "ans-A",
                     "judge_prompts_sha256": compute_judge_prompts_sha256(), "label_origin": "blind_2_annotators"}
            reg = Path(td) / "calibration_registry.json"
            reg.write_text(json.dumps({"registry_version": "mb-calib-registry-v1", "entries": [entry]}), encoding="utf-8")
            seed = bytes(range(32))
            pub = ed25519.public_key(seed)
            Path(str(reg) + ".sig").write_text(ed25519.sign(seed, reg.read_bytes()).hex(), encoding="utf-8")
            reg.with_suffix(".pub").write_text(pub.hex(), encoding="utf-8")
            pinned = frozenset({hashlib.sha256(pub).hexdigest()})
            rep = {"gate_passed": True, "formal_gate_eligible": True, "judge_prompts_sha256": compute_judge_prompts_sha256(),
                   "judge_engine": "HTTPJudgeEngineAdapter", "judge_model": "judge-A", "judge_temperature": 0.0,
                   "judge_model_version": "revision-A", "judge_parser_version": eng.parser_version,
                   "observed_judge_version": "revision-A", "judge_parse_mode": "strict",
                   "answer_model": "ans-A", "calibration_pack_sha256": pack_sha,
                   "calibration": {"sample_size": 50, "cohens_kappa": 0.9}}
            cal = Path(td) / "judge_calibration_report.json"
            cal.write_text(json.dumps(rep), encoding="utf-8")
            gate = lambda e: cli._check_calibration_gate(cal, e, registry_path=reg, pinned=pinned)  # noqa: E731
            self.assertIsNone(gate(eng))
            for changed in (dict(judge_model_version="revision-B"), dict(judge_parser_version="older-parser"),
                            dict(observed_judge_version="revision-B"), dict(judge_parse_mode="lenient")):
                cal.write_text(json.dumps(dict(rep, **changed)), encoding="utf-8")
                self.assertIsNotNone(gate(eng), changed)
            cal.write_text(json.dumps(rep), encoding="utf-8")
            self.assertIn("judge_model mismatch", gate(HTTPJudgeEngineAdapter("http://127.0.0.1:9", judge_model="judge-CHEAP", judge_model_version="revision-A", answer_model="ans-A")))
            self.assertIn("judge_temperature mismatch", gate(HTTPJudgeEngineAdapter("http://127.0.0.1:9", judge_model="judge-A", judge_model_version="revision-A", temperature=0.7)))
            self.assertIn("requires the calibrated HTTP LLM judge", gate(OfflineAnswerAndJudgeEngine()))
            cal.write_text(json.dumps(dict(rep, calibration_pack_sha256="cd" * 32)), encoding="utf-8")
            self.assertIn("not the registered pack", gate(eng))
            # unpinned key: never trusted
            cal.write_text(json.dumps(rep), encoding="utf-8")
            self.assertIn("not pinned", cli._check_calibration_gate(cal, eng, registry_path=reg, pinned=frozenset()))


class TestH03H05LedgerCost(unittest.TestCase):
    def test_missing_ledger_on_rejudge_is_d_untested_never_zero_cost(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pipe = _pipe(td)
            first = pipe.evaluate_plugin(FullStateMemoryAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
            self.assertIsInstance(first["scores"]["D"], float)
            self.assertTrue(first["cost_verifiability"][0]["cost_verifiable"])
            run_dir = Path(td) / "ref-full-state-memory" / "run_1"
            (run_dir / "05_metering_ledger.jsonl").unlink()
            (run_dir / "05_cost_ledger.json").unlink()
            again = pipe.evaluate_plugin(FullStateMemoryAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=1,
                                         bootstrap_iterations=5, rejudge_only=True)
        self.assertEqual(again["scores"]["D"], "未测")
        self.assertEqual(again["scores"]["Total"], "不计算")
        self.assertFalse(again["cost_verifiability"][0]["cost_verifiable"])
        self.assertNotEqual(again["primary_status"], "可推荐")

    def test_u_ref_none_means_d_untested(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = _pipe(td).evaluate_plugin(FullStateMemoryAdapter(), u_ref=None, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
        self.assertEqual(rep["scores"]["D"], "未测")
        self.assertIn("u_ref_unavailable", rep["cost_verifiability"][0]["problems"])

    def test_cli_has_no_silent_u_ref_fallback(self) -> None:
        src = (ROOT / "cli.py").read_text(encoding="utf-8")
        self.assertNotIn("or 0.01", src)  # H-05: no silent U_ref fallback

    def test_http_plugin_cost_needs_measured_or_declared_local_resources(self) -> None:
        from adapters.plugins.dsh_plugin_template import HTTPDSHPluginAdapter

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                body = b'{"chunks": []}' if self.path == "/retrieve" else b"{}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}"
            mk = lambda: HTTPDSHPluginAdapter("t-http", "t-http", "1", "x", url, None)  # noqa: E731
            with tempfile.TemporaryDirectory() as td:
                undeclared = _pipe(td).evaluate_plugin(mk(), u_ref=0.01, effect_floor=0.0, num_runs=1, bootstrap_iterations=5)
            with tempfile.TemporaryDirectory() as td:
                declared = _pipe(td).evaluate_plugin(mk(), u_ref=0.01, effect_floor=0.0, num_runs=1, bootstrap_iterations=5,
                                                     declared_local_resources={"cpu_core_hours_per_suite": 0.001})
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertFalse(undeclared["cost_verifiability"][0]["cost_verifiable"])
        self.assertTrue(any(p.startswith("local_resources_unmeasured_undeclared")
                            for p in undeclared["cost_verifiability"][0]["problems"]))
        # v0.2.3 (R-11): a plugin's self-declared resources are disclosed but never 可核验.
        self.assertFalse(declared["cost_verifiability"][0]["cost_verifiable"])
        self.assertTrue(any(p.startswith("local_resources_self_declared")
                            for p in declared["cost_verifiability"][0]["problems"]))

    def test_plugin_side_model_calls_are_booked_by_token_not_headers(self) -> None:
        from tests.model_service import model_service
        with tempfile.TemporaryDirectory() as td, model_service() as (url, _):
            # MH-F2: the operator upstream base carries a path prefix; a pathless base is rejected.
            report = _pipe(td, metering_upstream_url=url + "/v1").evaluate_plugin(_MeteredPlugin(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
            summ = json.loads((Path(td) / report["result_directory"] / "run_1" / "05_cost_ledger.json").read_text(encoding="utf-8"))["summary"]
            rows = [json.loads(x) for x in (Path(td) / report["result_directory"] / "run_1" / "05_metering_ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        proxy_rows = [r for r in rows if r.get("source") == "metering_proxy_token"]
        self.assertTrue(proxy_rows)
        # v0.2.3 (R-04): fixed-schedule decoy probe retrieves are booked under stage "decoy".
        self.assertTrue(all(r["run_id"] == "run_1" and r["stage"] in ("retrieve", "decoy") for r in proxy_rows))
        self.assertTrue(any(r["stage"] == "retrieve" for r in proxy_rows))
        self.assertTrue(any(r["stage"] == "decoy" for r in proxy_rows))
        # MH-F1 (corrected semantics): plugin API spend during decoy probes is real spend and MUST stay in D.
        # The old R-04 rule excluded every stage="decoy" call, which the audit's PoC turned into 70.2% of the
        # plugin's proxy spend disappearing from converted_total_cost_cny.  Decoy rows are now disclosed only.
        call_rows = [r for r in rows if r.get("kind") == "call"]
        decoy_rows = [r for r in proxy_rows if r["stage"] == "decoy"]
        decoy_cost = sum(r["converted_cost_cny"] for r in decoy_rows)
        self.assertGreater(decoy_cost, 0.0)
        self.assertEqual(summ["decoy_call_count"], len(decoy_rows))
        self.assertAlmostEqual(summ["decoy_cost_cny"], decoy_cost)
        self.assertEqual(summ["decoy_cost_cny_excluded"], 0.0)
        self.assertEqual(summ["decoy_cost_accounting"], "included_in_run_cost")
        self.assertEqual(summ["call_count"], len(call_rows))
        self.assertAlmostEqual(summ["cost_by_stage"]["decoy"], decoy_cost)
        self.assertAlmostEqual(summ["converted_total_cost_cny"],
                               sum(r["converted_cost_cny"] for r in call_rows) + summ["fixed_and_local_cost_cny"])
        self.assertGreater(summ["cost_by_source"]["metering_proxy_token"], 0.0)
        # Every proxy call (incl. decoy) is in the summary; none of the plugin's API spend is excluded.
        self.assertTrue(all(r["converted_cost_cny"] > 0 for r in proxy_rows))
        self.assertAlmostEqual(summ["cost_by_source"]["metering_proxy_token"], sum(r["converted_cost_cny"] for r in proxy_rows))

    def test_proxy_rejects_untokened_calls_when_required(self) -> None:
        import urllib.error
        import urllib.request
        led = MeteringLedger(PRICE)
        px = LocalMeteringHTTPProxy(led, require_token=True)
        url = px.start()
        try:
            req = urllib.request.Request(f"{url}/v1/chat/completions", data=b'{"model":"frozen-answer-model-v1"}',
                                         headers={"Content-Type": "application/json", "X-Bench-Run-Id": "run_1"}, method="POST")
            with self.assertRaises(urllib.error.HTTPError) as cm:
                net.urlopen(req, timeout=5)
            self.assertEqual(cm.exception.code, 401)
        finally:
            px.stop()
        self.assertEqual(led.calls, [])


class TestH06H07EProvenance(unittest.TestCase):
    def test_formal_public_migration_units_make_e_untested(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = _pipe(td, formal=True).evaluate_plugin(
                FullStateMemoryAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5,
                real_install_smoke=True, adapter_import_path="adapters.baselines:FullStateMemoryAdapter")
        self.assertEqual(rep["scores"]["E"], "未测")
        self.assertEqual(rep["e_data_provenance"]["migration_units"], "public_dev")
        self.assertEqual(rep["e_data_provenance"]["e_unmeasured_reason"], "formal_E_requires_sealed_migration_units")

    def test_install_matrix_bound_to_plugin_id_and_never_recommendable(self) -> None:
        matrix = {"plugin_id": "t-recording", "measurement_mode": "real_subprocess_cold_restart",
                  "install_smoke_passed": 3, "install_smoke_total": 3, "compat_matrix_passed": 4, "compat_matrix_total": 4}
        with tempfile.TemporaryDirectory() as td:
            pipe = _pipe(td)
            rep = pipe.evaluate_plugin(_RecordingAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5,
                                       install_matrix_override=matrix)
            ref = pipe.evaluate_plugin(StandardRAGAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5,
                                       install_matrix_override=matrix)
            other = pipe.evaluate_plugin(_SourceIdLiar(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5,
                                         install_matrix_override=matrix)
        ic = rep["install_and_compat"]
        self.assertEqual(ic["measurement_mode"], "external_matrix_file")
        self.assertTrue(ic["self_reported"])
        self.assertEqual(ic["claimed_measurement_mode"], "real_subprocess_cold_restart")
        self.assertFalse(rep["can_recommend"])
        self.assertTrue(any("self_reported" in r for r in rep["trigger_reasons"]))
        self.assertEqual(ref["install_and_compat"]["external_matrix_rejected"], "reference_anchor_never_takes_external_matrix")
        self.assertTrue(other["install_and_compat"]["external_matrix_rejected"].startswith("matrix_plugin_id_mismatch"))


class TestS02BootstrapCIs(unittest.TestCase):
    def test_total_and_e_cis_computed_and_passed_to_eligibility(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = _pipe(td).evaluate_plugin(
                FullStateMemoryAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=3, bootstrap_iterations=30,
                real_install_smoke=True, adapter_import_path="adapters.baselines:FullStateMemoryAdapter")
            nomem = _pipe(td).evaluate_plugin(NoMemoryWindowAdapter(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=10)
        for k in ("Total", "E", "A", "B", "C", "C_grounded", "C_uncertainty", "C_boundary", "hallucination_rate", "D"):
            self.assertIn(k, rep["bootstrap_cis"])
        self.assertEqual(rep["bootstrap_cis"]["Total"]["status"], "ok")
        self.assertEqual(rep["bootstrap_cis"]["E"]["status"], "ok")
        self.assertLessEqual(rep["bootstrap_cis"]["Total"]["ci_low"], float(rep["scores"]["Total"]) + 1e-6)
        # Uncomputable Total / E must surface as 不可判 (ci_uncomputable) for eligibility, never silently skipped.
        self.assertIn("ci_uncomputable:total", nomem["trigger_reasons"])
        self.assertIn("ci_uncomputable:E", nomem["trigger_reasons"])


class TestH20LoopbackProxyBypass(unittest.TestCase):
    def test_loopback_detection(self) -> None:
        for u in ("http://127.0.0.1:1/x", "http://localhost:2", "http://[::1]:3/", "http://127.5.5.5/"):
            self.assertTrue(net.is_loopback_url(u), u)
        for u in ("https://api.openai.com/v1", "http://10.0.0.1/"):
            self.assertFalse(net.is_loopback_url(u), u)

    def test_local_calls_work_with_dead_proxy_configured(self) -> None:
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9",
                                              "NO_PROXY": "", "no_proxy": ""}):
                with net.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/", timeout=5) as r:
                    self.assertEqual(r.read(), b"ok")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
