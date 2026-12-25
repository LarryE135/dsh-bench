"""Offline contract tests. Set LINGSHU_TEST_HOME to opt into the installed-host tests."""
from http.server import HTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
import urllib.error
import urllib.request

from lab_auth import ServiceAuth
from .adapter import NODE, profile_for
from .bridge import Handler, Session

LAB = Path(__file__).resolve().parents[1]


class Contract(unittest.TestCase):
    def test_health_only_exposes_summary(self):
        adapter = Mock()
        adapter.health.return_value = dict(ok=True, boundary_ok=False, root="private", globalTools=["cg"],
                                           instances=[{"pid": 1}], bridgeStats={"retrieve": 2})
        self.assertEqual(Session(adapter).health(),
                         dict(ok=False, plugin="lingshu", liveLlm=False, stats={"retrieve": 2}))

    def test_bridge_authenticates_before_accessing_the_adapter(self):
        token = secrets.token_hex(16)
        adapter = Mock()
        adapter.health.return_value = adapter.reset.return_value = {"ok": True}
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            server.session = Session(adapter)
            server.auth = ServiceAuth(token, server.server_port, max_body_bytes=64, max_concurrent=1)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def request(path, data=None, **headers):
                url = f"http://127.0.0.1:{server.server_port}" + path
                req = urllib.request.Request(url, data, {"Content-Type": "application/json", **headers})
                try:
                    with client.open(req, timeout=5) as response:
                        return response.status
                except urllib.error.HTTPError as exc:
                    exc.close()
                    return exc.code

            try:
                auth = {"Authorization": "Bearer " + token}
                body = b'{"namespace":"test"}'
                self.assertEqual(request("/health"), 401)
                self.assertEqual(request("/reset", body), 401)
                self.assertEqual(request("/reset", body, Origin="https://example.invalid", **auth), 403)
                self.assertEqual(request("/reset", body + b" " * 65, **auth), 413)
                self.assertEqual(request("/reset", body + b" " * 8192, **auth), 413)
                adapter.health.assert_not_called()
                adapter.reset.assert_not_called()
                self.assertEqual(request("/health", **auth), 200)
                self.assertEqual(request("/reset", body, **auth), 200)
                adapter.reset.assert_called_once_with()
            finally:
                server.shutdown()
                thread.join()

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

    def test_r14_framing_truncation_slowloris_and_256k_rejection(self):
        token = secrets.token_hex(16)
        adapter = Mock()
        adapter.health.return_value = adapter.reset.return_value = {"ok": True}
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            server.session = Session(adapter)
            server.auth = ServiceAuth(token, server.server_port, max_body_bytes=64, max_concurrent=2)
            port = server.server_port
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def raw_exchange(raw_req: bytes, half_close: bool = True):
                with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                    sock.sendall(raw_req)
                    if half_close:
                        sock.shutdown(socket.SHUT_WR)
                    chunks = []
                    while True:
                        data = sock.recv(4096)
                        if not data:
                            break
                        chunks.append(data)
                    return b"".join(chunks)

            try:
                # 1. Signed Content-Length (+18), Transfer-Encoding, duplicate Content-Length -> 400
                body = b'{"namespace":"test"}'
                for bad_headers in (
                    f"Content-Length: +{len(body)}\r\n",
                    f"Transfer-Encoding: chunked\r\nContent-Length: {len(body)}\r\n",
                    f"Content-Length: {len(body)}\r\nContent-Length: {len(body)}\r\n",
                ):
                    req = (
                        f"POST /reset HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                        f"Authorization: Bearer {token}\r\nContent-Type: application/json\r\n"
                        f"{bad_headers}\r\n"
                    ).encode("ascii") + body
                    resp = raw_exchange(req)
                    self.assertTrue(resp.startswith(b"HTTP/1.0 400"), resp[:120])

                # 2. Truncated POST body (CL=60, only 20 B valid JSON sent) -> 400 truncated_body
                trunc_req = (
                    f"POST /reset HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                    f"Authorization: Bearer {token}\r\nContent-Type: application/json\r\n"
                    f"Content-Length: 60\r\n\r\n"
                ).encode("ascii") + body
                resp = raw_exchange(trunc_req)
                self.assertTrue(resp.startswith(b"HTTP/1.0 400"), resp[:120])
                payload = json.loads(resp.split(b"\r\n\r\n", 1)[1].decode("utf-8"))
                self.assertEqual(payload, {"ok": False, "error": "truncated_body"})

                # 3. Slowloris 1 B / 25 ms drip during 413 unread-body drain must finish within ~0.15s
                t0 = time.monotonic()
                with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                    hdr = (
                        f"POST /reset HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                        f"Authorization: Bearer {token}\r\nContent-Type: application/json\r\n"
                        f"Content-Length: 4096\r\n\r\n"
                    ).encode("ascii")
                    sock.sendall(hdr)
                    first = sock.recv(4096)
                    self.assertTrue(first.startswith(b"HTTP/1.0 413"), first[:120])
                    stop_drip = threading.Event()

                    def drip():
                        while not stop_drip.is_set():
                            time.sleep(0.025)
                            try:
                                sock.sendall(b" ")
                            except OSError:
                                break

                    dt = threading.Thread(target=drip, daemon=True)
                    dt.start()
                    try:
                        # Single-threaded HTTPServer can only serve /health once _graceful_close_unread() exits!
                        req_h = urllib.request.Request(
                            f"http://127.0.0.1:{port}/health",
                            headers={"Authorization": "Bearer " + token},
                        )
                        with client.open(req_h, timeout=2) as r:
                            self.assertEqual(r.status, 200)
                        elapsed = time.monotonic() - t0
                        self.assertLess(elapsed, 0.35, f"Slowloris drip stalled server for {elapsed:.3f}s")
                    finally:
                        stop_drip.set()
                        dt.join(timeout=1)

                # 4. Synchronous 256 KiB POST rejection via urllib returns 413 cleanly (no WinError 10053)
                big_body = b'{"namespace":"test"}' + b" " * (256 * 1024 - 20)
                self.assertEqual(len(big_body), 262144)
                req_big = urllib.request.Request(
                    f"http://127.0.0.1:{port}/reset",
                    data=big_body,
                    headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    client.open(req_big, timeout=5)
                self.assertEqual(ctx.exception.code, 413)
                ctx.exception.close()

                adapter.reset.assert_not_called()
            finally:
                server.shutdown()
                thread.join()


@unittest.skipUnless(os.environ.get("LINGSHU_TEST_HOME"), "requires disposable DSH lab profile")
class InstalledBridge(unittest.TestCase):
    def launch(self, *flags):
        home = os.environ["LINGSHU_TEST_HOME"]
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.token_file = Path(temp.name) / "bridge.token"
        proc = subprocess.Popen([NODE, "dsh_mem_bridge.mjs", "--plugin", "lingshu",
                                 "--runtime", "0.3.0-rc.2", "--home", home, "--port", "0",
                                 "--token-file", self.token_file, *flags],
                                cwd=LAB, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        def close():
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=20)
            proc.stdout.close()
        self.addCleanup(close)
        ready = json.loads(proc.stdout.readline())
        self.assertEqual(Path(ready["token_file"]), self.token_file)
        self.assertNotIn("token", ready)
        return ready["url"]

    def test_smoke(self):
        result = subprocess.run([NODE, "smoke_client.mjs", self.launch(), "--token-file", self.token_file], cwd=LAB,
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
        token = self.token_file.read_text(encoding="utf-8").strip()
        def post(path, **data):
            body = json.dumps(dict(namespace="test", **data)).encode()
            req = urllib.request.Request(url + path, data=body, headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + token})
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
