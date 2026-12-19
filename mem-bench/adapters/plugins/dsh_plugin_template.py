"""Production-ready adapter template for onboarding the 20 DSH candidate memory plugins.
Supports 3 integration modes: Python SDK, local HTTP service, or CLI subprocess.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from adapters import strict_json
from adapters.base import protocol_metadata, chunks_from_response, check_response
from adapters.base import MemoryPluginAdapter, PluginMetadata, RetrievedChunk, TurnEvent

try:  # harness side
    from harness import net as _net
    from harness.service_auth import service_auth_headers
except ImportError:  # inside the plugin jail only adapters/ is staged (JailedHTTPBridge); loopback, no proxies there
    class _net:  # type: ignore[no-redef]
        _opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        @classmethod
        def urlopen(cls, req, timeout: float = 30.0):
            return cls._opener.open(req, timeout=timeout)

    def service_auth_headers(base_url: str = "") -> Dict[str, str]:  # type: ignore[no-redef]
        return {}


class HTTPDSHPluginAdapter(MemoryPluginAdapter):
    """Generic HTTP adapter for DSH memory plugins exposing a local REST/JSON endpoint
    (e.g., Hindsight, OpenViking, MemOS Local, dsh-memory, dsh-neo4j-memory).
    """

    def __init__(
        self,
        plugin_id: str,
        name: str,
        version: str,
        commit_hash: str,
        base_url: str,
        frozen_state_mapping: Optional[Dict[str, str]],
        track: str = "默认原生榜",
        host: str = "dsh-host",
        timeout_s: float = 30.0,
    ) -> None:
        self._meta = PluginMetadata(
            plugin_id=plugin_id,
            name=name,
            version=version,
            commit_hash=commit_hash,
            track=track,
            host=host,
            supports_state_snapshot=(frozen_state_mapping is not None),
            supports_context_tap=True,
        )
        self._base_url = base_url.rstrip("/")
        self._mapping = frozen_state_mapping
        self._timeout_s = timeout_s
        self._namespace = "default"
        self._metering: Optional[Dict[str, str]] = None

    def metadata(self) -> PluginMetadata:
        return self._meta

    def get_frozen_state_mapping(self) -> Optional[Dict[str, str]]:
        return self._mapping

    def _post(self, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        req = urllib.request.Request(
            f"{self._base_url}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8", "X-Namespace": urllib.parse.quote(payload["namespace"], safe=""),
                     **service_auth_headers(self._base_url)},
            method="POST",
        )
        with _net.urlopen(req, timeout=self._timeout_s) as resp:
            return check_response(strict_json.loads(resp.read().decode("utf-8")))

    def select_namespace(self, namespace: str) -> None:
        self._namespace = namespace

    def configure_metering(self, base_url: str, token: str) -> None:
        # Forwarded with the next /reset so the plugin routes its own LLM/embedding calls through the proxy.
        self._metering = {"base_url": base_url, "token": token}

    def reset(self, namespace: str) -> None:
        payload: Dict[str, Any] = {"namespace": namespace}
        if self._metering:
            payload["metering"] = dict(self._metering)
        self._post("/reset", payload)
        self._namespace = namespace

    def ingest_turn(self, event: TurnEvent) -> None:
        self._post("/ingest", {
            "namespace": self._namespace,
            "turn_id": event.turn_id,
            "subject_id": event.subject_id,
            "session_id": event.session_id,
            "logical_time": event.logical_time,
            "speaker": event.speaker,
            "text": event.text,
            # R-16: same protocol metadata allow-list native plugins receive (e.g. trust_level), never gold labels
            "metadata": protocol_metadata(event.metadata),
        })

    def trigger_maintenance(self, subject_id: str, logical_time: str) -> None:
        self._post("/maintain", {
            "namespace": self._namespace,
            "subject_id": subject_id,
            "logical_time": logical_time,
        })

    def snapshot_state(self, subject_id: str, entity: str, attribute: str) -> Optional[Dict[str, Any]]:
        if not self._meta.supports_state_snapshot:
            return None
        res = self._post("/snapshot", {
            "namespace": self._namespace,
            "subject_id": subject_id,
            "entity": entity,
            "attribute": attribute,
        })
        if "state" not in res or (res["state"] is not None and not isinstance(res["state"], dict)):
            raise ValueError("snapshot requires a state object or explicit null")
        return res["state"]

    def retrieve(self, subject_id: str, query: str, budget_tokens: int) -> List[RetrievedChunk]:
        # Strictly pass NO benchmark metadata during query (LongMemEval-V2 rule)
        res = self._post("/retrieve", {
            "namespace": self._namespace,
            "subject_id": subject_id,
            "query": query,
            "budget_tokens": budget_tokens,
        })
        return chunks_from_response(res)
