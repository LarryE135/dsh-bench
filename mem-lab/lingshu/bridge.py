"""Loopback transport for the original DSH launcher. One active namespace per run."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import socket
import sys
import threading
import time

from lab_auth import ServiceAuth
from .adapter import Adapter


class Session:
    def __init__(self, adapter):
        self.adapter = adapter
        self.namespace = None

    def health(self):
        state = self.adapter.health()
        return {"ok": state.get("ok") is True and state.get("boundary_ok", True) is True,
                "plugin": "lingshu", "liveLlm": False, "stats": state.get("bridgeStats", {})}

    def request(self, path, data):
        ns = data["namespace"]
        if not isinstance(ns, str) or not ns.strip():
            raise ValueError("Missing namespace")
        if path == "/reset":
            self.namespace = None
            receipt = self.adapter.reset()
            if receipt.get("ok") is True:
                self.namespace = ns
            return receipt
        if ns != self.namespace:
            raise ValueError("Reset before using a namespace")
        if path == "/ingest":
            return self.adapter.ingest(data)
        if path == "/maintain":
            return self.adapter.maintain(data["subject_id"], data["logical_time"], session_id=data.get("session_id"))
        if path == "/retrieve":
            result = self.adapter.retrieve(data["subject_id"], data["query"], data["budget_tokens"],
                                           session_id=data.get("session_id"))
            # Keep raw candidates for local inspection only. Even a budget-trimmed
            # peer candidate invalidates the entire response.
            if result.get("ok") is not True or result.get("boundary_ok") is not True:
                return dict(ok=False, status="ERROR", reason=result.get("reason", "boundary"), chunks=[])
            return {key: value for key, value in result.items() if key != "raw_chunks"}
        if path == "/snapshot":
            return {"state": None}
        raise ValueError("Unknown route")


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args):
        pass

    def _graceful_close_unread(self):
        # RFC 9112 §9.6: half-close write end and drain a bounded prefix (up to
        # 256 KiB within a cumulative 50 ms wall-clock deadline) of any unread
        # request body so Windows Winsock does not emit TCP RST (WinError 10053)
        # on close() before the client reads a 4xx rejection (e.g. 401/403/413/415).
        # Note: synchronous uploads >256 KiB without Expect: 100-continue may still reset.
        try:
            self.connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        old_timeout = None
        try:
            old_timeout = self.connection.gettimeout()
            deadline = time.monotonic() + 0.05
            remaining = 262144
            while remaining > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.connection.settimeout(left)
                chunk = self.connection.recv(min(4096, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass
        finally:
            try:
                self.connection.settimeout(old_timeout)
            except OSError:
                pass

    def reply(self, result, status=200, headers=None, drain_unread=False):
        body = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if drain_unread:
            self.send_header("Connection", "close")
        for key, value in (headers or {}).items():
            if drain_unread and key.lower() == "connection":
                continue
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        if drain_unread:
            self._graceful_close_unread()

    def dispatch(self):
        auth = self.server.auth
        rejected = auth.admit(self.headers)
        if rejected:
            status, reason, headers = rejected
            return self.reply({"ok": False, "error": reason}, status, headers, drain_unread=(self.command == "POST"))
        try:
            if self.command == "GET":
                if self.path != "/health":
                    return self.reply({"ok": False}, 404)
                return self.reply(self.server.session.health())
            return self.handle_post()
        finally:
            auth.release()

    do_GET = do_POST = dispatch

    def handle_post(self):
        if self.headers.get_content_type() != "application/json":
            return self.reply({"ok": False, "error": "json_required"}, 415, drain_unread=True)
        body_read = False
        try:
            if "Transfer-Encoding" in self.headers or len(self.headers.get_all("Content-Length", [])) != 1:
                raise ValueError()
            raw_len = (self.headers["Content-Length"] or "").strip()
            if not raw_len.isascii() or not raw_len.isdigit():
                raise ValueError()
            size = int(raw_len)
            if size > self.server.auth.max_body_bytes:
                return self.reply({"ok": False, "error": "body_too_large"}, 413, drain_unread=True)
            if size < 2:
                raise ValueError()
            raw = self.rfile.read(size)
            body_read = True
            if len(raw) != size:
                return self.reply({"ok": False, "error": "truncated_body"}, 400, drain_unread=False)
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError()
            result = self.server.session.request(self.path, data)
        except (KeyError, TypeError, ValueError):
            return self.reply(dict(ok=False, status="ERROR", reason="invalid_request"), 400, drain_unread=not body_read)
        self.reply(result)


def serve(home, port, mode):
    settings = json.loads(sys.stdin.buffer.readline())
    token_file = settings.pop("token_file")
    with Adapter(home, mode=mode) as adapter, HTTPServer(("127.0.0.1", int(port)), Handler) as server:
        server.auth = ServiceAuth(port=server.server_port, **settings)
        server.session = Session(adapter)
        if not server.session.health()["ok"]:
            raise RuntimeError("Could not initialize the isolated Lingshu host")
        # The Node launcher owns the write end. Do not leave a listener behind.
        def watch_parent():
            sys.stdin.buffer.read()
            server.shutdown()

        threading.Thread(target=watch_parent, daemon=True).start()
        print(json.dumps(dict(ready=True, url=f"http://127.0.0.1:{server.server_port}", plugin="lingshu",
                              token_file=token_file, liveLlm=False, nonce=secrets.token_hex(4))), flush=True)
        server.serve_forever(poll_interval=0.1)


if __name__ == "__main__":
    serve(*sys.argv[1:])
