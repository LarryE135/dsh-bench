"""Loopback-only plugin model gateway. Its only downstream is the harness metering socket."""
import http.client
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class MeteringConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/sandbox/metering.sock")


def start_gateway():
    class Gateway(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            conn = MeteringConnection("localhost", timeout=65)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                headers = {"Content-Type": "application/json", "Authorization": self.headers.get("Authorization", "")}
                conn.request("POST", self.path, self.rfile.read(size), headers)
                resp = conn.getresponse()
                data = resp.read()
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.getheader("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (OSError, http.client.HTTPException, ValueError):
                self.send_error(502, "Metering service unavailable")
            finally:
                conn.close()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"
