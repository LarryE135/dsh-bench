"""Loopback transport for the original DSH launcher. One active namespace per run."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import sys
import threading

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

    def reply(self, result, status=200, headers=None):
        body = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self):
        auth = self.server.auth
        rejected = auth.admit(self.headers)
        if rejected:
            status, reason, headers = rejected
            return self.reply({"ok": False, "error": reason}, status, headers)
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
            return self.reply({"ok": False, "error": "json_required"}, 415)
        try:
            if "Transfer-Encoding" in self.headers or len(self.headers.get_all("Content-Length", [])) != 1:
                raise ValueError()
            size = int(self.headers["Content-Length"] or 0)
            if size > self.server.auth.max_body_bytes:
                return self.reply({"ok": False, "error": "body_too_large"}, 413)
            if size < 2:
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError()
            result = self.server.session.request(self.path, data)
        except (KeyError, TypeError, ValueError):
            return self.reply(dict(ok=False, status="ERROR", reason="invalid_request"), 400)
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
