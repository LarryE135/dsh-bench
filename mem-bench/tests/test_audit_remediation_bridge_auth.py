"""Regression tests for mem-bench callers authenticating to mem-lab services (ML-F01/F02)."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import service_auth
from harness.install_matrix import _http_post_json
from adapters.plugins import dsh_plugin_template


class BridgeAuthRegression(unittest.TestCase):
    def setUp(self):
        for name in (*service_auth.TOKEN_ENV_VARS, *service_auth.TOKEN_FILE_ENV_VARS):
            self.addCleanup(os.environ.pop, name, None)
            os.environ.pop(name, None)

    def test_env_token_takes_precedence_and_file_fallback(self):
        os.environ["MEM_LAB_BRIDGE_TOKEN"] = "a" * 32
        self.assertEqual(service_auth.service_auth_headers("http://127.0.0.1:18900")["Authorization"], "Bearer " + "a" * 32)
        os.environ.pop("MEM_LAB_BRIDGE_TOKEN")
        with tempfile.TemporaryDirectory() as td:
            token_file = Path(td) / "t.token"
            token_file.write_text("b" * 32 + "\n", encoding="utf-8")
            os.environ["MEM_LAB_BRIDGE_TOKEN_FILE"] = str(token_file)
            self.assertEqual(service_auth.resolve_service_token(), "b" * 32)

    def test_token_is_not_sent_to_non_loopback_or_without_configuration(self):
        self.assertIsNone(service_auth.resolve_service_token("http://127.0.0.1:9"))
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "t.token"
            path.write_text("c" * 32, encoding="utf-8")
            os.environ["MEM_BENCH_BRIDGE_TOKEN_FILE"] = str(path)
            # Explicit env token file applies to the configured URL only.
            self.assertEqual(service_auth.resolve_service_token("http://example.invalid:9"), "c" * 32)

    def test_http_dsh_plugin_adapter_adds_bearer_header(self):
        os.environ["MEM_LAB_BRIDGE_TOKEN"] = "d" * 32
        captured = {}
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"{}"
        def fake_urlopen(req, timeout=30.0):
            captured["auth"] = req.get_header("Authorization")
            return Resp()
        with mock.patch.object(dsh_plugin_template._net, "urlopen", side_effect=fake_urlopen):
            ad = dsh_plugin_template.HTTPDSHPluginAdapter("p", "p", "1", "0" * 40, "http://127.0.0.1:19100", None)
            ad._post("/retrieve", {"namespace": "n"})
        self.assertEqual(captured["auth"], "Bearer " + "d" * 32)

    def test_install_matrix_post_adds_bearer_header(self):
        os.environ["MEM_LAB_BRIDGE_TOKEN"] = "e" * 32
        captured = {}
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"{}"
        def fake_urlopen(req, timeout=15.0):
            captured["auth"] = req.get_header("Authorization")
            return Resp()
        with mock.patch("harness.install_matrix._net.urlopen", side_effect=fake_urlopen):
            _http_post_json("http://127.0.0.1:19100", "/retrieve", "n", {"namespace": "n"})
        self.assertEqual(captured["auth"], "Bearer " + "e" * 32)


if __name__ == "__main__":
    unittest.main()
