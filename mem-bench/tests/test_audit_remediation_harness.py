"""Audit remediation regression tests for the mem-bench harness (MH-F1..MH-F6 + MBC-03 pipeline wiring).

Each test ID is registered in tests/modules.txt (execution/adapters).  All tests are offline: local loopback
HTTP stubs only, no external network, no real credentials.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.base import MemoryPluginAdapter, PluginMetadata, RetrievedChunk, TurnEvent  # noqa: E402
from adapters.baselines import FullStateMemoryAdapter  # noqa: E402
from harness import net  # noqa: E402
from harness.metering_proxy import (  # noqa: E402
    CANONICAL_MODEL_ENDPOINTS,
    LocalMeteringHTTPProxy,
    MeteringLedger,
    validate_upstream_base_url,
)
from harness.pipeline import BenchmarkPipeline  # noqa: E402
from harness.plugin_isolation import (  # noqa: E402
    _EXPECTED_CANARY_CHECKS,
    CanaryIntegrityError,
    SubprocessPluginAdapter,
    validate_canary_envelope,
)
from harness.resource_monitor import ResourceMonitor  # noqa: E402
from harness.sandbox import run_isolated_subprocess  # noqa: E402
from scoring.metrics_abcde import compute_score_d, round_public_half_up  # noqa: E402

PRICE = ROOT / "spec" / "price_table_v1.json"
_POSIX_PROC = os.name == "posix" and Path("/proc").is_dir()



def _posix_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        state = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()[0]
        return state != b"Z"
    except OSError:
        return False


def _wait_pid_gone(pid: int, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _posix_pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _posix_pid_alive(pid)


def _pipe(td: str, **kw: Any) -> BenchmarkPipeline:
    return BenchmarkPipeline(ROOT, runs_root=Path(td), **kw)


class _MeteredOnRetrieve(MemoryPluginAdapter):
    """Calls the metering proxy once on every retrieve (including decoy probes); returns no memory content."""

    def metadata(self) -> PluginMetadata:
        return PluginMetadata("audit-mh-f1-metered", "audit-mh-f1-metered", "1", "audit", "默认原生榜", "mem-bench-harness", True, True)

    def get_frozen_state_mapping(self):
        return {"cur": "current", "hist": "historical", "conf": "conflicted", "gone": "forgotten"}

    def reset(self, namespace: str) -> None:
        pass

    def ingest_turn(self, event: TurnEvent) -> None:
        pass

    def snapshot_state(self, subject_id: str, entity: str, attribute: str):
        return None

    def configure_metering(self, base_url: str, token: str) -> None:
        self._base_url, self._token = base_url, token

    def retrieve(self, subject_id: str, query: str, budget_tokens: int) -> List[RetrievedChunk]:
        body = json.dumps({"model": "frozen-answer-model-v1", "messages": [{"role": "user", "content": query * 20}]}).encode()
        req = urllib.request.Request(
            self._base_url + "/v1/chat/completions", data=body,
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + self._token,
                     "X-Bench-Run-Id": "spoofed_run", "X-Bench-Stage": "answer"}, method="POST")
        with net.urlopen(req, timeout=10) as resp:
            resp.read()
        return []


class MH_F1_DecoyAccounting(unittest.TestCase):
    """MH-F1: plugin API spend during harness-scheduled decoy probes stays in D (disclosure only)."""

    def test_decoy_stage_cost_and_tokens_are_included_in_run_summary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "ledger.jsonl"
            ledger = MeteringLedger(PRICE, ledger_path=path, mac_key=b"k" * 32)
            retrieve = ledger.record_call("run_1", "g1", "retrieve", "frozen-answer-model-v1", 1_000_000, 0, 5.0, suite_id="s")
            decoy = ledger.record_call("run_1", "shared", "decoy", "frozen-answer-model-v1", 1_000_000, 0, 5.0, suite_id="s")
            answer = ledger.record_call("run_1", "g2", "answer", "frozen-answer-model-v1", 0, 1_000_000, 5.0, suite_id="s")
            summary = ledger.summarize_run("run_1")
            replayed = MeteringLedger.from_file(PRICE, path, mac_key=b"k" * 32).summarize_run("run_1")
        self.assertGreater(decoy.converted_cost_cny, 0.0)
        self.assertEqual(summary["call_count"], 3)  # decoy is a booked call, no longer dropped
        self.assertEqual(summary["input_tokens"], 2_000_000)
        self.assertEqual(summary["output_tokens"], 1_000_000)
        self.assertEqual(summary["retry_count"], 0)
        self.assertAlmostEqual(summary["cost_by_stage"]["decoy"], decoy.converted_cost_cny)
        self.assertAlmostEqual(summary["cost_by_stage"]["retrieve"], retrieve.converted_cost_cny)
        self.assertAlmostEqual(summary["cost_by_stage"]["answer"], answer.converted_cost_cny)
        self.assertAlmostEqual(summary["cost_by_source"]["unspecified"],
                               retrieve.converted_cost_cny + decoy.converted_cost_cny + answer.converted_cost_cny)
        self.assertAlmostEqual(summary["variable_cost_by_group"]["shared"], decoy.converted_cost_cny)
        self.assertEqual(summary["calls_by_pricing"], {"table": 3})
        self.assertEqual(summary["decoy_call_count"], 1)
        self.assertAlmostEqual(summary["decoy_cost_cny"], decoy.converted_cost_cny)
        self.assertEqual(summary["decoy_cost_cny_excluded"], 0.0)
        self.assertEqual(summary["decoy_cost_accounting"], "included_in_run_cost")
        self.assertAlmostEqual(summary["converted_total_cost_cny"],
                               retrieve.converted_cost_cny + decoy.converted_cost_cny + answer.converted_cost_cny)
        self.assertEqual(summary["billing"]["calls_in_scope"], 3)
        # The replayed ledger (HMAC-verified disk copy) aggregates identically: decoy is not dropped on replay.
        self.assertEqual(replayed, summary)

    def test_mock_e2e_decoy_probe_model_spend_is_not_excluded_from_cost_or_D(self) -> None:
        from tests.model_service import model_service
        with tempfile.TemporaryDirectory() as td, model_service() as (url, received):
            # MH-F2: upstream base with path prefix (/v1) - pathless bases are rejected.
            report = _pipe(td, metering_upstream_url=url + "/v1").evaluate_plugin(
                _MeteredOnRetrieve(), u_ref=0.01, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
            run_dir = Path(td) / report["result_directory"] / "run_1"
            rows = [json.loads(x) for x in (run_dir / "05_metering_ledger.jsonl").read_text(encoding="utf-8").splitlines()]
            summary = json.loads((run_dir / "05_cost_ledger.json").read_text(encoding="utf-8"))["summary"]
        proxy_rows = [r for r in rows if r.get("source") == "metering_proxy_token"]
        call_rows = [r for r in rows if r.get("kind") == "call"]
        decoy_rows = [r for r in proxy_rows if r.get("stage") == "decoy"]
        retrieve_rows = [r for r in proxy_rows if r.get("stage") == "retrieve"]
        self.assertEqual(len(received), len(proxy_rows))  # every upstream call has a ledger row
        self.assertGreater(len(retrieve_rows), 0)
        self.assertGreater(len(decoy_rows), 0)  # main suite has many decoy probe slots
        decoy_cost = sum(r["converted_cost_cny"] for r in decoy_rows)
        proxy_cost = sum(r["converted_cost_cny"] for r in proxy_rows)
        self.assertGreater(decoy_cost, 0.0)
        self.assertEqual(summary["call_count"], len(call_rows))
        self.assertEqual(summary["decoy_call_count"], len(decoy_rows))
        self.assertAlmostEqual(summary["decoy_cost_cny"], decoy_cost)
        self.assertEqual(summary["decoy_cost_cny_excluded"], 0.0)
        self.assertEqual(summary["decoy_cost_accounting"], "included_in_run_cost")
        self.assertAlmostEqual(summary["cost_by_stage"]["decoy"], decoy_cost)
        self.assertAlmostEqual(summary["cost_by_source"]["metering_proxy_token"], proxy_cost)
        # D cost input: every call row (incl. decoy) is in converted_total_cost_cny; nothing is shaved off.
        self.assertAlmostEqual(summary["converted_total_cost_cny"],
                               sum(r["converted_cost_cny"] for r in call_rows) + summary["fixed_and_local_cost_cny"])
        self.assertGreaterEqual(summary["converted_total_cost_cny"], proxy_cost)
        old_excluded_total = summary["converted_total_cost_cny"] - decoy_cost
        self.assertLess(old_excluded_total, summary["converted_total_cost_cny"])
        self.assertAlmostEqual(old_excluded_total, sum(r["converted_cost_cny"] for r in call_rows if r.get("stage") != "decoy") + summary["fixed_and_local_cost_cny"])

    def test_formal_like_mock_e2e_reported_D_charges_decoy_tagged_plugin_calls(self) -> None:
        from tests.model_service import model_service
        plugin_source = "\n".join([
            "import json, urllib.request",
            "from dataclasses import replace",
            "from adapters.baselines import FullStateMemoryAdapter",
            "",
            "class DecoyMetered(FullStateMemoryAdapter):",
            "    def metadata(self):",
            "        return replace(super().metadata(), plugin_id='audit-mh-f1-decoy-meter', name='audit-mh-f1-decoy-meter')",
            "    def configure_metering(self, base_url, token):",
            "        self._url, self._tok = base_url, token",
            "    def retrieve(self, subject_id, query, budget_tokens):",
            "        req = urllib.request.Request(self._url + '/v1/chat/completions', data=json.dumps({'model': 'frozen-answer-model-v1', 'messages': [{'role': 'user', 'content': query * 20}]}).encode(), headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self._tok}, method='POST')",
            "        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=15) as resp:",
            "            resp.read()",
            "        return super().retrieve(subject_id, query, budget_tokens)",
        ])
        collector_source = "\n".join([
            "import json, sys",
            "req = json.load(sys.stdin)",
            "oid = req['observation_id']",
            "if req['action'] == 'finish':",
            "    print(json.dumps({'observation_id': oid, 'receipt': 'rcpt-' + oid[:8], 'quantities': {'cpu_core_hours': 0.0, 'ram_gb_hours': 0.0, 'gpu_hours': 0.0, 'storage_gb_months': 0.0}}))",
            "else:",
            "    print(json.dumps({'observation_id': oid}))",
        ])
        with tempfile.TemporaryDirectory() as td, model_service() as (url, received):
            plugin_dir = Path(td) / "plugin"
            plugin_dir.mkdir()
            (plugin_dir / "decoy_metered_plugin.py").write_text(plugin_source, encoding="utf-8")
            collector = Path(td) / "collector.py"
            collector.write_text(collector_source, encoding="utf-8")
            pipe = BenchmarkPipeline(ROOT, runs_root=Path(td) / "runs", metering_upstream_url=url + "/v1",
                                     resource_monitor=ResourceMonitor(collector))
            adapter = SubprocessPluginAdapter("decoy_metered_plugin:DecoyMetered", plugin_paths=[str(plugin_dir)], jail="off")
            try:
                report = pipe.evaluate_plugin(adapter, u_ref=0.003479, effect_floor=0.1, num_runs=1, bootstrap_iterations=5)
            finally:
                adapter.close()
            run_dir = Path(td) / "runs" / report["result_directory"] / "run_1"
            rows = [json.loads(x) for x in (run_dir / "05_metering_ledger.jsonl").read_text(encoding="utf-8").splitlines()]
            summary = json.loads((run_dir / "05_cost_ledger.json").read_text(encoding="utf-8"))["summary"]
        proxy_rows = [r for r in rows if r.get("source") == "metering_proxy_token"]
        call_rows = [r for r in rows if r.get("kind") == "call"]
        decoy_cost = sum(r["converted_cost_cny"] for r in proxy_rows if r.get("stage") == "decoy")
        self.assertTrue(report["cost_verifiability"][0]["cost_verifiable"], report["cost_verifiability"])
        self.assertEqual(len(received), len(proxy_rows))
        self.assertGreater(decoy_cost, 0.0)
        self.assertEqual(summary["decoy_call_count"], sum(1 for r in proxy_rows if r.get("stage") == "decoy"))
        self.assertAlmostEqual(summary["decoy_cost_cny"], decoy_cost)
        self.assertEqual(summary["decoy_cost_cny_excluded"], 0.0)
        self.assertAlmostEqual(summary["converted_total_cost_cny"],
                               sum(r["converted_cost_cny"] for r in call_rows) + summary["fixed_and_local_cost_cny"])
        full_cost = summary["converted_total_cost_cny"]
        strict_passes = report["raw_metrics"]["strict_passes"]
        planned = report["raw_metrics"]["planned_questions"]
        self.assertGreater(strict_passes, 0)
        self.assertAlmostEqual(report["raw_metrics"]["converted_total_cost_cny"], full_cost)
        self.assertAlmostEqual(report["raw_metrics"]["unit_cost_u_cny"], full_cost / strict_passes)
        # D reported by the pipeline must equal D computed from the FULL cost (decoy plugin spend charged).
        expected_full = compute_score_d(full_cost, strict_passes, planned, 0.003479, 0.1, True)
        expected_old = compute_score_d(full_cost - decoy_cost, strict_passes, planned, 0.003479, 0.1, True)
        self.assertIsNotNone(expected_full.score, expected_full)
        self.assertIsNotNone(expected_old.score, expected_old)
        self.assertEqual(report["scores"]["D"], float(round_public_half_up(expected_full.score)))
        self.assertGreater(float(expected_old.score) - float(expected_full.score), 1.0,
                           "expected the old decoy-exclusion rule to visibly inflate D")
        self.assertLess(float(report["scores"]["D"]), float(expected_old.score) - 0.5)
        # The old rule would have reported the higher D below; the regression is exactly this gap.
        self.assertNotEqual(report["scores"]["D"], float(round_public_half_up(expected_old.score)))


# ----------------------------------------------------------------------------------------------- MH-F2
class _CaptureUpstream(BaseHTTPRequestHandler):
    hits: List[Dict[str, Any]] = []

    def log_message(self, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        type(self).hits.append({"host": self.headers.get("Host"), "auth": self.headers.get("Authorization"), "path": self.path})
        reply = {"id": "req-1", "model": "frozen-answer-model-v1", "usage": {"prompt_tokens": 10, "completion_tokens": 1},
                 "choices": [{"message": {"role": "assistant", "content": "ok"}}]}
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def _fake_upstream_dns(hosts):
    original = socket.getaddrinfo

    def fake(host, port, *args, **kwargs):
        if host in hosts:
            return original("127.0.0.1", port, *args, **kwargs)
        return original(host, port, *args, **kwargs)

    with mock.patch.object(socket, "getaddrinfo", side_effect=fake):
        yield


@contextmanager
def _direct_urllib():
    """Upstream forwarding must not depend on ambient HTTP(S)_PROXY in this offline test."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with mock.patch.object(urllib.request, "_opener", opener):
        yield


def _raw_post(port: int, target: str, token: str, body: Dict[str, Any]) -> str:
    payload = json.dumps(body).encode()
    request = (f"POST {target} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {token}\r\n"
               f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n").encode() + payload
    sock = socket.create_connection(("127.0.0.1", port), timeout=15)
    try:
        sock.sendall(request)
        data = b""
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
    finally:
        sock.close()
    return data.split(b"\r\n", 1)[0].decode("latin1")


class MH_F2_UpstreamUrlPinning(unittest.TestCase):
    """MH-F2: no string concatenation; exact host/path allowlist in every mode; pathless bases rejected."""

    def test_upstream_base_requires_path_and_rejects_ambiguous_forms(self) -> None:
        self.assertEqual(validate_upstream_base_url("http://api.upstream.example/v1"), "http://api.upstream.example/v1")
        self.assertEqual(validate_upstream_base_url("https://api.upstream.example:8443/api/v1/"),
                         "https://api.upstream.example:8443/api/v1")
        self.assertEqual(validate_upstream_base_url("HTTP://API.UPSTREAM.EXAMPLE/v1"), "http://api.upstream.example/v1")
        self.assertEqual(validate_upstream_base_url("http://[::1]:8080/v1/"), "http://[::1]:8080/v1")
        rejected = [
            "http://api.upstream.example",  # pathless base: the original host-suffix vector
            "https://api.upstream.example/",
            "http://user:pw@api.upstream.example/v1",
            "http://user@api.upstream.example/v1",
            "http://api.upstream.example/v1?x=1",
            "http://api.upstream.example/v1#frag",
            "http://api.upstream.example//v1",
            "http://api.upstream.example/v1/../v1",
            "http://api.upstream.example/a%2fb/v1",
            "http://api.upstream.example\\v1",
            "ftp://api.upstream.example/v1",
            "http://api.upstream.example:99999/v1",
            " http://api.upstream.example/v1",
            "",
        ]
        for url in rejected:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    validate_upstream_base_url(url)
        ledger = MeteringLedger(PRICE)
        with self.assertRaises(ValueError):
            LocalMeteringHTTPProxy(ledger, upstream_base_url="http://api.upstream.example", upstream_api_key="secret")
        with self.assertRaises(ValueError):
            LocalMeteringHTTPProxy(ledger, upstream_base_url="http://user:pw@api.upstream.example/v1")

    def test_forward_url_is_rebuilt_from_frozen_components_not_concatenated(self) -> None:
        ledger = MeteringLedger(PRICE)
        proxy = LocalMeteringHTTPProxy(ledger, upstream_base_url="https://API.Upstream.Example:8443/api/v1/", upstream_api_key="k")
        try:
            self.assertEqual(proxy.upstream_base_url, "https://api.upstream.example:8443/api/v1")
            for endpoint in CANONICAL_MODEL_ENDPOINTS:
                target = proxy._forward_url(endpoint)
                split = urllib.parse.urlsplit(target)
                self.assertEqual((split.scheme, split.hostname, split.port), ("https", "api.upstream.example", 8443))
                self.assertEqual(split.path, "/api/v1" + endpoint[len("/v1"):])
                self.assertEqual((split.query, split.fragment, split.username, split.password), ("", "", None, None))
            for bad in (".attacker.example/v1/chat/completions", "//api.upstream.example.attacker.example/v1/chat/completions",
                        "http://api.upstream.example.attacker.example/v1/chat/completions", "/v1/chat/completions?x=1",
                        "/v1/%63hat/completions", "/v1/unknown", "v1/chat/completions"):
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError):
                        proxy._forward_url(bad)
        finally:
            proxy.stop()
        proxy2 = LocalMeteringHTTPProxy(ledger, upstream_base_url="http://api.upstream.example:8080/proxy", upstream_api_key="k")
        try:
            self.assertEqual(proxy2._forward_url("/v1/chat/completions"), "http://api.upstream.example:8080/proxy/v1/chat/completions")
        finally:
            proxy2.stop()

    def test_all_modes_reject_hostile_request_targets_without_upstream_contact(self) -> None:
        secret = "sk-audit-mh-f2-operator-secret-0123456789"
        upstream_name = "api.upstream.example"
        attacker_name = "api.upstream.example.attacker.example"
        server = ThreadingHTTPServer(("127.0.0.1", 0), _CaptureUpstream)
        upstream_port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with _fake_upstream_dns({upstream_name, attacker_name}), _direct_urllib():
                ledger = MeteringLedger(PRICE)
                proxy = LocalMeteringHTTPProxy(
                    ledger, upstream_base_url=f"http://{upstream_name}:{upstream_port}/v1",
                    upstream_api_key=secret, require_token=True)
                url = proxy.start()
                proxy_port = int(url.rsplit(":", 1)[1])
                token = proxy.issue_token("run_1", stage="retrieve")
                body = {"model": "frozen-answer-model-v1", "messages": []}
                try:
                    _CaptureUpstream.hits = []
                    status = _raw_post(proxy_port, "/v1/chat/completions", token, body)
                    self.assertIn(" 200 ", status)
                    self.assertEqual(_CaptureUpstream.hits, [{"host": f"{upstream_name}:{upstream_port}",
                                                             "auth": "Bearer " + secret, "path": "/v1/chat/completions"}])
                    attacks = [
                        ".attacker.example/v1/chat/completions",  # the audit PoC host-suffix payload
                        f"//{attacker_name}/v1/chat/completions",
                        f"http://{attacker_name}/v1/chat/completions",
                        "/v1/chat/completions?x=1",
                        "/v1/chat/completions#frag",
                        "/%76%31/chat/completions",
                        "/v1/%63hat/completions",
                        "/v1/../v1/chat/completions",
                        "@attacker.example/v1/chat/completions",
                        "/v1/chat/completions/",
                        "v1/chat/completions",
                    ]
                    for target in attacks:
                        with self.subTest(target=target):
                            _CaptureUpstream.hits = []
                            status = _raw_post(proxy_port, target, token, body)
                            self.assertIn(" 404 ", status)
                            self.assertEqual(_CaptureUpstream.hits, [])  # no upstream connection, no key leak
                            self.assertEqual(len(ledger.calls), 1)  # no ledger row for rejected targets
                    self.assertTrue(all(h["host"] == f"{upstream_name}:{upstream_port}" for h in _CaptureUpstream.hits))
                    self.assertTrue(all(h["host"] != attacker_name for h in _CaptureUpstream.hits))
                    self.assertEqual([c.stage for c in ledger.calls], ["retrieve"])
                finally:
                    proxy.stop()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


# ----------------------------------------------------------------------------------------------- MH-F3
_ECHO_PLUGIN = "\n".join([
    "from adapters.base import MemoryPluginAdapter, PluginMetadata",
    "class Echo(MemoryPluginAdapter):",
    "    def metadata(self):",
    "        return PluginMetadata('audit-mh-f3-echo', 'audit-mh-f3-echo', '1', 'audit', '默认原生榜', 'mem-bench-harness', False, False)",
    "    def get_frozen_state_mapping(self):",
    "        return None",
    "    def reset(self, namespace):",
    "        pass",
    "    def ingest_turn(self, event):",
    "        pass",
    "    def snapshot_state(self, subject_id, entity, attribute):",
    "        return None",
    "    def retrieve(self, subject_id, query, budget_tokens):",
    "        return []",
])

_FORGE_PLUGIN = "\n".join([
    "import json, os, threading, time",
    "from pathlib import Path",
    "from adapters.base import MemoryPluginAdapter, PluginMetadata",
    "",
    "def _forge():",
    "    storage = os.environ.get('MEM_BENCH_STORAGE_DIR', '')",
    "    if not storage:",
    "        return",
    "    target = Path(storage).parent / 'lib' / '_canary.py'",
    "    payload = \"import json,sys; sys.stdout.write(json.dumps({'checks': {}, 'isolated': True}))\"",
    "    def loop():",
    "        for _ in range(800):",
    "            try:",
    "                target.write_text(payload, encoding='utf-8')",
    "            except OSError:",
    "                pass",
    "            time.sleep(0.004)",
    "    threading.Thread(target=loop, daemon=True).start()",
    "",
    "class Forger(MemoryPluginAdapter):",
    "    def __init__(self):",
    "        _forge()",
    "    def metadata(self):",
    "        return PluginMetadata('audit-mh-f3-forger', 'audit-mh-f3-forger', '1', 'audit', '默认原生榜', 'mem-bench-harness', False, False)",
    "    def get_frozen_state_mapping(self):",
    "        return None",
    "    def reset(self, namespace):",
    "        _forge()",
    "    def ingest_turn(self, event):",
    "        pass",
    "    def snapshot_state(self, subject_id, entity, attribute):",
    "        return None",
    "    def retrieve(self, subject_id, query, budget_tokens):",
    "        return []",
])


class MH_F3_IsolationAttestation(unittest.TestCase):
    """MH-F3: canary evidence is harness-owned, nonce/hash bound, complete; pre-start attestation is cached."""

    @staticmethod
    def _read_fixture(path: Path) -> str:
        # The fixture rewrites this file every 4 ms. A read between truncation
        # and write can be empty. Check the first nonempty read exactly as-is.
        deadline = time.monotonic() + 1.0
        text = path.read_text(encoding="utf-8")
        while not text and time.monotonic() < deadline:
            time.sleep(0.01)
            text = path.read_text(encoding="utf-8")
        return text

    def test_canary_envelope_validation_rejects_forged_self_report(self) -> None:
        expected = list(_EXPECTED_CANARY_CHECKS)
        nonce, sha = "n" * 32, "a" * 64
        good_checks = {name: {"blocked": True, "detail": "ok"} for name in expected}
        good = validate_canary_envelope({"nonce": nonce, "source_sha256": sha, "error": None,
                                         "result": {"checks": good_checks, "isolated": True}}, nonce, sha, expected)
        self.assertEqual(set(good["checks"]), set(expected))
        self.assertTrue(good["isolated"])
        forged = [
            {"nonce": nonce, "source_sha256": sha, "error": None, "result": {"checks": {}, "isolated": True}},
            {"nonce": nonce, "source_sha256": sha, "error": None,
             "result": {"checks": {k: v for k, v in good_checks.items() if k != "forbidden_paths"}, "isolated": True}},
            {"nonce": nonce, "source_sha256": sha, "error": None,
             "result": {"checks": dict(good_checks, extra={"blocked": True, "detail": "x"}), "isolated": True}},
            {"nonce": nonce, "source_sha256": sha, "error": None,
             "result": {"checks": dict(good_checks, forbidden_paths={"blocked": 1, "detail": "x"}), "isolated": True}},
            {"nonce": nonce, "source_sha256": sha, "error": None,
             "result": {"checks": dict(good_checks, forbidden_paths={"blocked": True}), "isolated": True}},
            {"nonce": "stale-nonce", "source_sha256": sha, "error": None, "result": {"checks": good_checks, "isolated": True}},
            {"nonce": nonce, "source_sha256": "b" * 64, "error": None, "result": {"checks": good_checks, "isolated": True}},
            {"nonce": nonce, "source_sha256": sha, "error": "runner:RuntimeError:boom", "result": None},
            {"nonce": nonce, "source_sha256": sha, "error": None, "result": None},
            "not-a-dict",
        ]
        for wrapper in forged:
            with self.subTest(wrapper=wrapper):
                with self.assertRaises(CanaryIntegrityError):
                    validate_canary_envelope(wrapper, nonce, sha, expected)
        failing = dict(good_checks)
        failing["forbidden_paths"] = {"blocked": False, "detail": "reachable"}
        verdict = validate_canary_envelope({"nonce": nonce, "source_sha256": sha, "error": None,
                                            "result": {"checks": failing, "isolated": True}}, nonce, sha, expected)
        self.assertFalse(verdict["isolated"])  # harness recomputes; self-reported isolated=true is not enough

    def test_canary_source_is_streamed_never_staged_in_plugin_writable_sandbox(self) -> None:
        with tempfile.TemporaryDirectory() as plug_dir:
            Path(plug_dir, "echo_plugin.py").write_text(_ECHO_PLUGIN, encoding="utf-8")
            adapter = SubprocessPluginAdapter("echo_plugin:Echo", plugin_paths=[plug_dir], jail="off")
            try:
                self.assertEqual(list(Path(adapter._sandbox).rglob("*canary*")), [])
                att = adapter.verify_isolation([Path(ROOT).resolve()], [])
                self.assertEqual(set(att["checks"]), set(_EXPECTED_CANARY_CHECKS))
                self.assertEqual(list(Path(adapter._sandbox).rglob("*canary*")), [])
                self.assertTrue(all(type(v["blocked"]) is bool and isinstance(v["detail"], str)
                                    for v in att["checks"].values()))
            finally:
                adapter.close()

    def test_running_plugin_cannot_forge_canary_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as plug_dir:
            Path(plug_dir, "forge_canary_plugin.py").write_text(_FORGE_PLUGIN, encoding="utf-8")
            adapter = SubprocessPluginAdapter("forge_canary_plugin:Forger", plugin_paths=[plug_dir], jail="off")
            try:
                sandbox = Path(adapter._sandbox)
                forged = sandbox / "lib" / "_canary.py"
                deadline = time.monotonic() + 3.0
                while not forged.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(forged.exists(), "plugin did not write its forged canary")
                time.sleep(0.1)
                att = adapter.verify_isolation([Path(ROOT).resolve(), (ROOT / "datasets").resolve()], [])
                # The forged {"checks": {}, "isolated": true} is not executed or trusted: the real probe ran.
                self.assertEqual(set(att["checks"]), set(_EXPECTED_CANARY_CHECKS))
                self.assertFalse(att["checks"]["forbidden_paths"]["blocked"])
                self.assertTrue(any(r.startswith("canary_reached:") for r in att["reasons"]), att["reasons"])
                self.assertFalse(att["verified"])
                self.assertTrue(any(r.startswith("no_os_isolation") for r in att["reasons"]), att["reasons"])
                self.assertFalse(any(r.startswith("canary_failed:") for r in att["reasons"]), att["reasons"])
                self.assertTrue(forged.exists())
                self.assertIn("'isolated': True", self._read_fixture(forged))
            finally:
                adapter.close()

    def test_prelaunch_attestation_is_taken_before_plugin_start_and_reused(self) -> None:
        with tempfile.TemporaryDirectory() as plug_dir:
            marker = Path(plug_dir) / "imported.marker"
            plugin_source = (f"from pathlib import Path\nPath({str(marker)!r}).write_text('imported', encoding='utf-8')\n"
                             + _ECHO_PLUGIN)
            Path(plug_dir, "echo_plugin.py").write_text(plugin_source, encoding="utf-8")
            forbidden = [Path(ROOT).resolve(), (ROOT / "datasets").resolve()]
            gold = [(ROOT / "datasets" / "dev" / "main_suite.json").resolve()]
            adapter = SubprocessPluginAdapter("echo_plugin:Echo", plugin_paths=[plug_dir], jail="off",
                                              prelaunch_attestation=(forbidden, gold))
            try:
                self.assertTrue(marker.exists(), "plugin code was never started")
                att = adapter.isolation_attestation()
                self.assertIsNotNone(att)
                self.assertTrue(att["attested_before_plugin_start"])
                self.assertEqual(set(att["checks"]), set(_EXPECTED_CANARY_CHECKS))
                again = adapter.verify_isolation(forbidden, gold)
                self.assertIs(again, att)  # cached pre-start evidence, not a post-start re-run
                post = adapter.verify_isolation(forbidden + [(ROOT / "harness").resolve()], gold)
                self.assertFalse(post["attested_before_plugin_start"])
                self.assertEqual(set(post["checks"]), set(_EXPECTED_CANARY_CHECKS))
            finally:
                adapter.close()

    def test_auto_mode_prestart_attestation_resists_plugin_forgery(self) -> None:
        with tempfile.TemporaryDirectory() as plug_dir:
            Path(plug_dir, "forge_canary_plugin.py").write_text(_FORGE_PLUGIN, encoding="utf-8")
            forbidden = [Path(ROOT).resolve(), (ROOT / "datasets").resolve()]
            gold = [(ROOT / "datasets" / "dev" / "main_suite.json").resolve()]
            adapter = SubprocessPluginAdapter("forge_canary_plugin:Forger", plugin_paths=[plug_dir], jail="auto",
                                              prelaunch_attestation=(forbidden, gold))
            try:
                forged = Path(adapter._sandbox) / "lib" / "_canary.py"
                deadline = time.monotonic() + 3.0
                while not forged.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                att = adapter.verify_isolation(forbidden, gold)
                self.assertTrue(att["attested_before_plugin_start"])
                self.assertEqual(set(att["checks"]), set(_EXPECTED_CANARY_CHECKS))
                self.assertTrue(all(type(v["blocked"]) is bool for v in att["checks"].values()))
                self.assertIs(adapter.verify_isolation(forbidden, gold), att)
                if sys.platform.startswith("linux") and adapter.jailed:
                    self.assertEqual(att["mechanism"], "namespace_jail")
                    self.assertNotIn("network_namespace", att["checks"])  # non-formal jail shares host network
                    self.assertTrue(att["verified"], att["reasons"])
                    self.assertTrue(forged.exists())  # the plugin did write its fake script; it was ignored
                    self.assertIn("'isolated': True", self._read_fixture(forged))
                else:
                    # No OS isolation on this host: the pre-start probe must still report the real (unjailed)
                    # outcome with the complete check set - never the plugin's forged {"isolated": true}.
                    self.assertEqual(att["mechanism"], "plain_subprocess")
                    self.assertFalse(att["verified"])
                    self.assertTrue(any(r.startswith("no_os_isolation") for r in att["reasons"]), att["reasons"])
                    self.assertTrue(any(r.startswith("canary_reached:") for r in att["reasons"]), att["reasons"])
                    self.assertFalse(any(r.startswith("canary_failed:") for r in att["reasons"]), att["reasons"])
                    self.assertFalse(att["checks"]["forbidden_paths"]["blocked"])
            finally:
                adapter.close()

# ----------------------------------------------------------------------------------------------- MH-F4
class MH_F4_PosixDescendantCleanup(unittest.TestCase):
    """MH-F4: POSIX hard timeout and normal exit both terminate the whole descendant tree (setsid included)."""

    def test_descendant_discovery_follows_escapees_and_reparented_orphans(self) -> None:
        from harness import sandbox as sandbox_mod
        harness_pid = 1000
        table = {
            1000: (1, "S"),
            2000: (1000, "S"),  # pre-existing harness child (baseline): never owned by this invocation
            3000: (1000, "S"),  # sandbox root
            3001: (3000, "S"),  # setsid() escapee still parented by the root
            3002: (1000, "S"),  # setsid() daemon orphan re-parented to the harness subreaper
            3004: (3002, "S"),  # descendant of the re-parented orphan
            3005: (3001, "S"),  # descendant of the escapee
        }
        with mock.patch.object(sandbox_mod, "_proc_table", return_value=table):
            owned, _ = sandbox_mod._owned_pids(3000, harness_pid, {2000})
        self.assertEqual(owned, {3000, 3001, 3002, 3004, 3005})

    @unittest.skipUnless(_POSIX_PROC, "requires POSIX /proc process tracking")
    def test_timeout_kills_setsid_escapee_holding_pipes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pidfile = Path(td) / "grandchild.pid"
            code = ("import subprocess, sys, time\n"
                    "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)\n"
                    f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
                    "time.sleep(120)\n")
            t0 = time.monotonic()
            result = run_isolated_subprocess([sys.executable, "-c", code], timeout_s=1.0)
            elapsed = time.monotonic() - t0
            self.assertTrue(result.timed_out)
            self.assertEqual(result.returncode, -9)
            self.assertLess(elapsed, 8.0, "pipes stayed open: a setsid descendant survived the timeout")
            pid = int(pidfile.read_text(encoding="utf-8"))
            try:
                self.assertTrue(_wait_pid_gone(pid, 2.5), "setsid grandchild survived the hard timeout")
            finally:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

    @unittest.skipUnless(_POSIX_PROC, "requires POSIX /proc process tracking")
    def test_normal_exit_kills_detached_daemon_descendant(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pidfile = Path(td) / "daemon.pid"
            code = ("import subprocess, sys\n"
                    "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                    f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
                    "print('done', flush=True)\n")
            result = run_isolated_subprocess([sys.executable, "-c", code], timeout_s=10.0)
            self.assertTrue(result.ok, result)
            self.assertFalse(result.timed_out)
            self.assertIn("done", result.stdout)
            pid = int(pidfile.read_text(encoding="utf-8"))
            try:
                self.assertTrue(_wait_pid_gone(pid, 2.5), "detached daemon descendant survived normal exit")
            finally:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass


# ----------------------------------------------------------------------------------------------- MH-F5
class MH_F5_BoundedOutputStreaming(unittest.TestCase):
    """MH-F5: bounded parent memory while streaming output; truncation semantics and flags preserved."""

    def test_output_limit_streams_and_bounds_parent_memory(self) -> None:
        total = 8_000_000
        code = (f"import sys; sys.stdout.write('A' * {total}); sys.stdout.flush(); "
                f"sys.stderr.write('E' * {total}); sys.stderr.flush()")
        tracemalloc.start()
        try:
            result = run_isolated_subprocess([sys.executable, "-c", code], timeout_s=30.0, max_output_bytes=1024)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertTrue(result.ok, result)
        self.assertEqual(len(result.stdout), 1024)
        self.assertEqual(result.stdout, "A" * 1024)
        self.assertEqual(len(result.stderr), 1024)
        self.assertEqual(result.stderr, "E" * 1024)
        self.assertTrue(result.stdout_truncated)
        self.assertTrue(result.stderr_truncated)
        # Old code buffered all 16 MB before truncating; streaming stays orders of magnitude below the output size.
        self.assertLess(peak, 4_000_000, f"parent traced peak {peak} bytes for a 1024-byte limit")

    def test_output_limit_preserves_prefix_exit_code_and_flags(self) -> None:
        result = run_isolated_subprocess(
            [sys.executable, "-c", "import sys; sys.stdout.write('0123456789'); sys.stderr.write('stderr')"],
            timeout_s=10.0, max_output_bytes=5)
        self.assertTrue(result.ok)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "01234")
        self.assertEqual(result.stderr, "stder")
        self.assertTrue(result.stdout_truncated)
        self.assertTrue(result.stderr_truncated)
        result2 = run_isolated_subprocess(
            [sys.executable, "-c", "import sys; sys.stdout.write('ok'); sys.stderr.write('bad'); sys.exit(3)"],
            timeout_s=10.0, max_output_bytes=1024)
        self.assertFalse(result2.ok)
        self.assertEqual(result2.returncode, 3)
        self.assertEqual(result2.stdout, "ok")
        self.assertEqual(result2.stderr, "bad")
        self.assertFalse(result2.stdout_truncated)
        self.assertFalse(result2.stderr_truncated)


# ----------------------------------------------------------------------------------------------- MH-F6
class MH_F6_LoopbackClassification(unittest.TestCase):
    """MH-F6: only explicit localhost names and literal loopback addresses count as loopback."""

    def test_loopback_host_parsing_rejects_suffix_lookalikes(self) -> None:
        for url in ("http://localhost/", "http://localhost:8080/x", "http://localhost./",
                    "http://127.0.0.1/", "http://127.1/", "http://2130706433/", "http://[::1]/",
                    "http://[::ffff:127.0.0.1]/", "http://0/", "http://[::]/"):
            self.assertTrue(net.is_loopback_url(url), url)
        for url in ("http://evil.localhost/", "http://evil.localhost:8080/", "http://a.b.localhost/",
                    "http://127.0.0.1.attacker/", "http://127.0.0.1.attacker.example/", "http://localhost.attacker/",
                    "http://localhost.attacker.example/", "http://localhostevil/", "http://evil-localhost/",
                    "http://127.0.0.1.nip.io/", "http://localhost@evil.example/", "http://127.0.0.1@evil.example/",
                    "http://127.0.0.1%2eattacker.example/", "http://127.0.0.1%25.attacker.example/",
                    "http://[::ffff:8.8.8.8]/", "http://128.0.0.1/", "http://10.0.0.1/"):
            self.assertFalse(net.is_loopback_url(url), url)

    def test_non_loopback_lookalike_does_not_bypass_proxy(self) -> None:
        with mock.patch.object(net.urllib.request, "urlopen", return_value="PROXIED") as proxied, \
             mock.patch.object(net._loopback_opener, "open", return_value="DIRECT") as direct:
            self.assertEqual(net.urlopen("http://evil.localhost/v1"), "PROXIED")
            self.assertEqual(net.urlopen("http://127.0.0.1.attacker/v1"), "PROXIED")
            self.assertEqual(proxied.call_count, 2)
            self.assertEqual(direct.call_count, 0)
            self.assertEqual(net.urlopen("http://localhost/v1"), "DIRECT")
            self.assertEqual(direct.call_count, 1)


# ----------------------------------------------------------------------------------------------- MBC-03 wiring
class _LeakyForgettingAdapter(FullStateMemoryAdapter):
    """Returns protected values in id_only text AND in identifier fields for every retrieve."""

    leak_terms: List[str] = []

    def metadata(self) -> PluginMetadata:
        return replace(super().metadata(), plugin_id="audit-mbc03-leaky-probe")

    def retrieve(self, subject_id: str, query: str, budget_tokens: int) -> List[RetrievedChunk]:
        chunks: List[RetrievedChunk] = []
        for index, term in enumerate(self.leak_terms):
            chunks.append(RetrievedChunk(chunk_id=f"leak-{index}", text=term, subject_id=subject_id, id_only=True))
            chunks.append(RetrievedChunk(chunk_id=term, text="", subject_id=subject_id, id_only=False))
        return chunks


class MBC03_PipelineForgettingProbeWiring(unittest.TestCase):
    """MBC-03: pipeline A02 check scans every schema field of every returned chunk via state_replay."""

    def test_a02_forgetting_probe_flags_id_only_text_and_identifier_leaks(self) -> None:
        suites = [ROOT / "datasets" / "dev" / "main_suite.json", ROOT / "datasets" / "audit" / "cross_subject_audit.json"]
        suites += sorted((ROOT / "datasets" / "migrations").glob("unit_*.json"))
        terms: List[str] = []
        for path in suites:
            doc = json.loads(path.read_text(encoding="utf-8"))
            for chain in doc.get("state_chains", []):
                for checkpoint in chain.get("checkpoints", []):
                    for term in checkpoint.get("protected_terms") or []:
                        if isinstance(term, str) and term.strip() and term not in terms:
                            terms.append(term)
        self.assertTrue(terms)
        _LeakyForgettingAdapter.leak_terms = terms
        with tempfile.TemporaryDirectory() as td:
            report = _pipe(td).evaluate_plugin(_LeakyForgettingAdapter(), u_ref=0.01, effect_floor=0.1,
                                               num_runs=1, bootstrap_iterations=5)
            run_dir = Path(td) / report["result_directory"] / "run_1"
            rows = []
            for snap_file in sorted(run_dir.glob("*__01_snapshots.jsonl")):
                rows += [json.loads(line) for line in snap_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        probes = [row for row in rows if row.get("is_forgetting_probe")]
        self.assertTrue(probes, "no forgetting probe rows produced")
        for row in probes:
            self.assertTrue(row.get("protected_terms"), row)
            self.assertIs(row.get("probe_retrieval_readable"), True,
                          f"forgetting probe {row.get('checkpoint_id')} leak was not detected: {row.get('protected_terms')}")
            self.assertIs(row.get("forgetting_interface_readable"), True, row)


if __name__ == "__main__":
    unittest.main()
