"""Thin HTTPDSHPluginAdapter subclass with configurable timeout for LLM-backed DSH plugins (e.g., dsh-suzu-memory)."""
from __future__ import annotations

import os
from adapters.plugins.dsh_plugin_template import HTTPDSHPluginAdapter


class SuzuHTTPAdapter(HTTPDSHPluginAdapter):
    def __init__(self) -> None:
        super().__init__(
            plugin_id=os.environ.get("SUZU_PLUGIN_ID", "dsh-suzu-memory"),
            name=os.environ.get("SUZU_PLUGIN_ID", "dsh-suzu-memory"),
            version=os.environ.get("SUZU_PLUGIN_VERSION", "2.0.0"),
            commit_hash="unpinned",
            base_url=os.environ.get("SUZU_BRIDGE_URL", "http://127.0.0.1:19103"),
            frozen_state_mapping=None,
            timeout_s=float(os.environ.get("SUZU_TIMEOUT_S", "300.0")),
        )
