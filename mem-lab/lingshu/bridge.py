"""Loopback transport for the original DSH launcher. One active namespace per run."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import sys
import threading

from .adapter import Adapter


class Session:
    def __init__(self, adapter):
        self.adapter = adapter
        self.namespace = None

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

    def reply(self, result, status=200):
        body = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/health" or "Origin" in self.headers:
            return self.reply({"ok": False}, 404)
        self.reply(self.server.session.adapter.health())

    def do_POST(self):
        try:
            if ("Origin" in self.headers or self.headers.get_content_type() != "application/json"
                    or self.headers.get("Transfer-Encoding")):
                raise ValueError()
            size = int(self.headers["Content-Length"] or 0)
            if not 2 <= size <= 2097152:
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError()
            result = self.server.session.request(self.path, data)
        except (KeyError, TypeError, ValueError):
            return self.reply(dict(ok=False, status="ERROR", reason="invalid_request"), 400)
        self.reply(result)


def serve(home, port, mode):
    with Adapter(home, mode=mode) as adapter, HTTPServer(("127.0.0.1", int(port)), Handler) as server:
        server.session = Session(adapter)
        if not adapter.health()["ok"]:
            raise RuntimeError("Could not initialize the isolated Lingshu host")
        # The Node launcher owns the write end. Do not leave a listener behind.
        def watch_parent():
            sys.stdin.buffer.read()
            server.shutdown()

        threading.Thread(target=watch_parent, daemon=True).start()
        print(json.dumps(dict(ready=True, url=f"http://127.0.0.1:{server.server_port}", plugin="lingshu",
                              home=home, liveLlm=False, nonce=secrets.token_hex(4))), flush=True)
        server.serve_forever(poll_interval=0.1)


if __name__ == "__main__":
    serve(*sys.argv[1:])
