"""Local protocol fixture with synthetic data and provider-style usage."""
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@contextmanager
def model_service(broken=False):
    received = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, body, self.headers.get("Authorization")))
            reply = {"model": body["model"], "usage": {"prompt_tokens": 12, "completion_tokens": 2}}
            if self.path == "/v1/embeddings":
                reply.update(data=[{"index": 0, "embedding": [0.25, -0.75]}])
                del reply["usage"]["completion_tokens"]
            else:
                reply.update(choices=[{"message": {"content": "本机协议回执"}}])
            if broken:
                reply.pop("data", None)
                reply.pop("choices", None)
            raw = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", received
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
