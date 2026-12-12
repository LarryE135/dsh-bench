"""Run an HTTP DSH plugin server INSIDE the harness jail (R-01, v0.2.3).

Formal runs refuse ``--plugin-url`` because the harness cannot attest the isolation of a server it did not start.
This bridge is a normal ``--plugin-subprocess`` plugin: the shim (inside the namespace jail) starts the plugin's own
HTTP server as a child process — so the server inherits the jail (own PID namespace, no repo/runs/suite paths, no
harness /proc) — and then speaks the standard HTTP protocol to it on loopback.

    python cli.py eval --formal ... \
      --plugin-subprocess adapters.plugins.jailed_http_bridge:JailedHTTPBridge \
      --plugin-path /opt/plugins/dsh-memory \
      --plugin-env 'MB_PLUGIN_SERVE={"cmd": ["node", "/plugins/0/server.js"], "port": 19100,
                    "plugin_id": "dsh-memory", "version": "0.11.4", "commit": "<40-char sha>",
                    "state_mapping": {"active": "current", ...}}'

``/plugins/<i>`` is where the i-th ``--plugin-path`` is mounted (read-only); the server's writable data dir is
``$MEM_BENCH_STORAGE_DIR``; the metering proxy URL/token arrive with ``/reset`` as for ``--plugin-url``.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import time

from adapters.plugins.dsh_plugin_template import HTTPDSHPluginAdapter


class JailedHTTPBridge(HTTPDSHPluginAdapter):
    def __init__(self) -> None:
        cfg = json.loads(os.environ.get("MB_PLUGIN_SERVE", "{}"))
        if not cfg.get("cmd") or not cfg.get("port"):
            raise RuntimeError("MB_PLUGIN_SERVE must give cmd (argv list) and port")
        port = int(cfg["port"])
        env = dict(os.environ)
        env["PORT"] = str(port)
        self._server = subprocess.Popen([str(a).replace("{port}", str(port)) for a in cfg["cmd"]], cwd=cfg.get("cwd") or os.environ.get("HOME", "/"),
                                        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + float(cfg.get("start_timeout_s", 30))
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                if self._server.poll() is not None or time.time() > deadline:
                    raise RuntimeError(f"plugin server did not start (rc={self._server.poll()})")
                time.sleep(0.1)
        super().__init__(
            plugin_id=str(cfg.get("plugin_id", "jailed-http-plugin")), name=str(cfg.get("name", cfg.get("plugin_id", "jailed-http-plugin"))),
            version=str(cfg.get("version", "0")), commit_hash=str(cfg.get("commit", "unpinned")),
            base_url=f"http://127.0.0.1:{port}", frozen_state_mapping=cfg.get("state_mapping"),
        )
