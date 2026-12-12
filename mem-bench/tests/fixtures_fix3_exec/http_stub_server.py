"""Minimal HTTP memory server used to test JailedHTTPBridge (stdlib only)."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STORE = {}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
        ns = body.get("namespace", "")
        if self.path == "/reset":
            STORE[ns] = []
            out = {"ok": True, "pid": os.getpid(), "proc": sorted(d for d in os.listdir("/proc") if d.isdigit()),
                   "workspace_visible": os.path.exists("/workspace")}
        elif self.path == "/ingest":
            STORE.setdefault(ns, []).append(body)
            out = {"ok": True}
        elif self.path == "/retrieve":
            rows = [r for r in STORE.get(ns, []) if r.get("subject_id") == body.get("subject_id")]
            out = {"chunks": [{"id": r["turn_id"], "text": r["text"]} for r in rows[-3:]] +
                   [{"id": "probe", "text": json.dumps({"workspace_visible": os.path.exists("/workspace"), "pid1": os.path.exists("/proc/1")})}]}
        else:
            out = {}
        raw = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), H).serve_forever()
