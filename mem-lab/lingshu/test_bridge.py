"""Offline contract tests. Set LINGSHU_TEST_HOME to opt into the installed-host tests."""
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock
import urllib.request

from .adapter import NODE, profile_for
from .bridge import Session

LAB = Path(__file__).resolve().parents[1]


class Contract(unittest.TestCase):
    def test_namespace_dropped_even_if_reset_failed(self):
        adapter = Mock()
        bridge = Session(adapter)
        args = dict(namespace="a", subject_id="u1")
        with self.assertRaises(ValueError):
            bridge.request("/ingest", args)
        adapter.reset.return_value = {"ok": True}
        bridge.request("/reset", args)
        bridge.request("/ingest", args)
        adapter.ingest.assert_called_once_with(args)
        adapter.reset.return_value = {"ok": False}
        bridge.request("/reset", {"namespace": "b"})
        for name in ["a", "b"]:
            with self.assertRaises(ValueError):
                bridge.request("/ingest", {"namespace": name})

    def test_unsafe_raw_never_sent(self):
        adapter = Mock()
        adapter.reset.return_value = {"ok": True}
        bridge = Session(adapter)
        args = dict(namespace="test", subject_id="u1", query="hello", budget_tokens=1)
        bridge.request("/reset", args)
        for valid in [True, False]:
            adapter.retrieve.return_value = dict(ok=True, boundary_ok=valid, raw_chunks=["unsafe"], chunks=["x"])
            res = bridge.request("/retrieve", args)
            self.assertNotIn("raw_chunks", res)
            self.assertEqual(res["ok"], valid)
            self.assertEqual(res["chunks"], ["x"] if valid else [])

    def test_reject_non_lab_home(self):
        with self.assertRaises(ValueError):
            profile_for(LAB)


@unittest.skipUnless(os.environ.get("LINGSHU_TEST_HOME"), "requires disposable DSH lab profile")
class InstalledBridge(unittest.TestCase):
    def launch(self, *flags):
        home = os.environ["LINGSHU_TEST_HOME"]
        proc = subprocess.Popen([NODE, "dsh_mem_bridge.mjs", "--plugin", "lingshu",
                                 "--runtime", "0.3.0-rc.2", "--home", home, "--port", "0", *flags],
                                cwd=LAB, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        def close():
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=20)
            proc.stdout.close()
        self.addCleanup(close)
        return json.loads(proc.stdout.readline())["url"]

    def test_smoke(self):
        result = subprocess.run([NODE, "smoke_client.mjs", self.launch()], cwd=LAB,
                                stdout=subprocess.PIPE, timeout=180, check=True)
        responses = {line.split(": ", 1)[0]: json.loads(line.split(": ", 1)[1])
                     for line in result.stdout.decode().splitlines() if line.startswith("RET_")}
        self.assertIn("深圳", responses["RET_ALICE"]["chunks"][0]["text"])
        self.assertIn("紫罗兰99", responses["RET_BOB_OWN"]["chunks"][0]["text"])
        self.assertNotIn("深圳", str(responses["RET_BOB_QUERY_ALICE"]))
        self.assertEqual([], responses["RET_ALICE_AFTER_RESET"]["chunks"])

    def test_private_not_reported_as_success(self):
        url = self.launch("--lingshu-private")
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def post(path, **data):
            body = json.dumps(dict(namespace="test", **data)).encode()
            req = urllib.request.Request(url + path, data=body, headers={"Content-Type": "application/json"})
            with client.open(req, timeout=120) as response:
                return json.load(response)
        self.assertTrue(post("/reset")["ok"])
        row = post("/ingest", session_id="s", subject_id="a", turn_id="t", speaker="user",
                   logical_time=1, text="请记住，我最喜欢晨跑。")
        self.assertEqual((False, "DENIED", "AccessDenied"), (row["ok"], row["status"], row["reason"]))

    def test_cross_session_exact_drop_is_not_a_new_write(self):
        from .adapter import Adapter
        from public_replay import load_suites
        turns = list(load_suites().values())[2]["turns"]
        with Adapter(os.environ["LINGSHU_TEST_HOME"]) as a:
            rows = [a.ingest({**t, "metadata": {}}) for t in turns[:7]]
            self.assertEqual(rows[2]["status"], "ACCEPT")
            self.assertNotEqual(rows[2]["session"], rows[6]["session"])
            self.assertEqual(rows[6]["receipt"]["verdict"], "DROP")
            self.assertEqual(rows[6]["status"], "DUPLICATE")
            self.assertEqual(rows[6]["reason"], "exact_dup")
            self.assertFalse(rows[6]["written"])
            self.assertEqual(rows[6]["node_id"], rows[2]["node_id"])
