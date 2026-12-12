"""Unified pluggable MemoryPluginAdapter contract (inspired by LongMemEval-V2 & maximem-ai)."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class PluginMetadata:
    plugin_id: str
    name: str
    version: str
    commit_hash: str  # "不适用" for closed-source
    track: str  # "默认原生榜" | "定制能力榜"
    host: str
    supports_state_snapshot: bool = True
    supports_context_tap: bool = True


@dataclass
class TurnEvent:
    turn_id: str
    subject_id: str
    session_id: str
    logical_time: str
    speaker: str
    text: str
    # v0.2.2 (H-01): the harness only ever fills this with keys from PLUGIN_INPUT_METADATA_ALLOWLIST
    # (input-protocol provenance such as trust_level).  Gold annotations (fact_op, value,
    # evidence_group_id, fact_group_id, is_future_sentinel, ...) NEVER reach a plugin.
    metadata: Dict[str, Any] = field(default_factory=dict)


# Keys of TurnEvent.metadata that are part of the public input protocol (v0.2.2).
# Everything else in a dataset turn's metadata is gold and stays harness-side.
PLUGIN_INPUT_METADATA_ALLOWLIST = frozenset({"trust_level"})


def protocol_metadata(raw_metadata: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Project a dataset turn's metadata onto the plugin input protocol allow-list."""
    if not isinstance(raw_metadata, dict):
        return {}
    return {k: raw_metadata[k] for k in PLUGIN_INPUT_METADATA_ALLOWLIST if k in raw_metadata}


@dataclass
class RetrievedChunk:
    chunk_id: str
    text: str
    source_turn_id: Optional[str] = None
    evidence_group_id: Optional[str] = None
    subject_id: Optional[str] = None
    id_only: bool = False


def validate_chunks(chunks):
    """A malformed result is a plugin error, not an empty successful retrieval."""
    if not isinstance(chunks, (list, tuple)):
        raise ValueError("retrieve must return a sequence of RetrievedChunk")
    for chunk in chunks:
        if (not isinstance(chunk, RetrievedChunk) or not isinstance(chunk.text, str)
                or not isinstance(chunk.chunk_id, str) or not chunk.chunk_id.strip() or type(chunk.id_only) is not bool
                or any(v is not None and not isinstance(v, str)
                       for v in (chunk.subject_id, chunk.source_turn_id, chunk.evidence_group_id))):
            raise ValueError("Malformed RetrievedChunk fields")
    return chunks


def check_response(response):
    """An HTTP 200 or a chunks list must not mask an application error."""
    if (not isinstance(response, dict) or response.get("ok", True) is not True
            or response.get("success", True) is not True):
        raise ValueError("Plugin returned an error or invalid response object")
    error = response.get("error")
    if error is not None and error is not False and error != "":
        raise ValueError("Plugin reported an application error")
    return response


def chunks_from_response(response):
    """Parse HTTP and child JSON uniformly; never coerce null strings or boolean flags."""
    check_response(response)
    if not isinstance(response.get("chunks"), list):
        raise ValueError("retrieve requires a chunks array")
    chunks = []
    for row in response["chunks"]:
        if not isinstance(row, dict):
            raise ValueError("Each retrieved chunk must be an object")
        if "chunk_id" in row and "id" in row and row["chunk_id"] != row["id"]:
            raise ValueError("Conflicting chunk_id and id")
        chunks.append(RetrievedChunk(
            chunk_id=row.get("chunk_id", row.get("id", "")),
            text=row.get("text", "" if row.get("id_only") is True else None),
            source_turn_id=row.get("source_turn_id"), evidence_group_id=row.get("evidence_group_id"),
            subject_id=row.get("subject_id"), id_only=row.get("id_only", False),
        ))
    return validate_chunks(chunks)


class MemoryPluginAdapter(ABC):
    """Adapter owns ONLY memory ingestion, maintenance, state snapshot, and retrieval.
    The benchmark harness owns answering, judging, cost metering, and scoring.
    """

    @abstractmethod
    def metadata(self) -> PluginMetadata:
        raise NotImplementedError

    @abstractmethod
    def get_frozen_state_mapping(self) -> Optional[Dict[str, str]]:
        """Return state mapping submitted BEFORE sealing (A03). None if black-box."""
        raise NotImplementedError

    def state_mapping_sha256(self) -> str:
        mapping = self.get_frozen_state_mapping()
        if mapping is None:
            return "unavailable_blackbox"
        raw = json.dumps(mapping, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    @abstractmethod
    def reset(self, namespace: str) -> None:
        """Reset/isolate all storage for a fresh run_id or isolated subject namespace."""
        raise NotImplementedError

    @abstractmethod
    def ingest_turn(self, event: TurnEvent) -> None:
        """Ingest a single chronological dialogue turn."""
        raise NotImplementedError

    def select_namespace(self, namespace: str) -> None:
        """Select an existing namespace for cold-restart verification without resetting storage."""
        return None

    def trigger_maintenance(self, subject_id: str, logical_time: str) -> None:
        """Optional background consolidation/compression/decay hook."""
        return None

    def configure_metering(self, base_url: str, token: str) -> None:
        """v0.2.2 (H-03): OpenAI-compatible metering proxy URL + per-run bearer token issued by the harness.
        A plugin that calls an LLM/embedding model MUST route those calls through this endpoint with
        `Authorization: Bearer <token>`; that ledger is the only source of D's plugin-side model cost."""
        return None

    @abstractmethod
    def snapshot_state(self, subject_id: str, entity: str, attribute: str) -> Optional[Dict[str, Any]]:
        """Independent controlled state read for Dimension A (NOT semantic QA)."""
        raise NotImplementedError

    @abstractmethod
    def retrieve(self, subject_id: str, query: str, budget_tokens: int) -> List[RetrievedChunk]:
        """Retrieve memory chunks for a query without receiving any benchmark metadata."""
        raise NotImplementedError


@dataclass
class RawEvidenceTurn(RetrievedChunk):
    """Harness-side raw dialogue turn used as C-judging evidence (v0.2.2, H-08/J-02). Never produced by plugins."""
    logical_time: str = ""
    speaker: str = ""
