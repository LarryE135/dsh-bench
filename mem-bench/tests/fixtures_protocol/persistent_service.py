"""Minimal persistent loopback HTTP service for the cold-restart contract."""
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

store = Path(os.environ["MEM_BENCH_STORAGE_DIR"]) / "rows.json"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ns = req["namespace"]
        rows = json.loads(store.read_text()) if store.exists() else {}
        result = {}
        if self.path == "/reset":
            rows[ns] = []
        elif self.path == "/ingest":
            rows[ns].append({"id":req["turn_id"], "text":req["text"], "subject_id":req["subject_id"]})
        elif self.path == "/retrieve":
            result = {"chunks": rows.get(ns, [])}
        store.write_text(json.dumps(rows))
        reply = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
