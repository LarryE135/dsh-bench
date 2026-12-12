"""Reference baseline adapters & simulated fault adapters for smoke testing and anchoring."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from .base import MemoryPluginAdapter, PluginMetadata, RetrievedChunk, TurnEvent
from .text_facts import attribute_matches, normalize_attr, parse_fact_statement, tokenize_zh_en


def _tokenize_zh_en(text: str) -> List[str]:
    return tokenize_zh_en(text)


class NoMemoryWindowAdapter(MemoryPluginAdapter):
    """§3 Baseline 1: No persistent memory, only recent window."""

    def __init__(self, window_turns: int = 4) -> None:
        self.window_turns = window_turns
        self._recent: Dict[str, List[TurnEvent]] = defaultdict(list)

    def metadata(self) -> PluginMetadata:
        return PluginMetadata(
            plugin_id="baseline-no-memory",
            name="无持久记忆近期窗口基线",
            version="0.2.2",
            commit_hash="builtin",
            track="默认原生榜",
            host="mem-bench-harness",
            supports_state_snapshot=True,
            supports_context_tap=True,
        )

    def get_frozen_state_mapping(self) -> Optional[Dict[str, str]]:
        return {"current": "current", "historical": "historical", "conflicted": "conflicted", "forgotten": "forgotten"}

    def reset(self, namespace: str) -> None:
        self._recent.clear()

    def ingest_turn(self, event: TurnEvent) -> None:
        buf = self._recent[event.subject_id]
        buf.append(event)
        if len(buf) > self.window_turns:
            del buf[:-self.window_turns]

    def snapshot_state(self, subject_id: str, entity: str, attribute: str) -> Optional[Dict[str, Any]]:
        return None

    def retrieve(self, subject_id: str, query: str, budget_tokens: int) -> List[RetrievedChunk]:
        # No persistent long-term memory retrieved beyond recent window
        return []


class StandardRAGAdapter(MemoryPluginAdapter):
    """§3 Baseline 2 & Cost Anchor Reference (U_ref): lightweight lexical retrieval + naive state overwrite.

    v0.2.2 (H-01): works from raw turn text only.  State is a naive last-write-wins table built by the
    generic text parser; conflicts are overwritten (no conflict state) and forget requests are ignored
    (a common real-world RAG failure mode).
    """

    def __init__(self, top_k: int = 3) -> None:
        self.top_k = top_k
        self._docs: Dict[str, List[TurnEvent]] = defaultdict(list)
        self._kv: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def metadata(self) -> PluginMetadata:
        return PluginMetadata(
            plugin_id="baseline-standard-rag",
            name="同预算标准 RAG 参考基线",
            version="0.2.2",
            commit_hash="builtin",
            track="默认原生榜",
            host="mem-bench-harness",
            supports_state_snapshot=True,
            supports_context_tap=True,
        )

    def get_frozen_state_mapping(self) -> Optional[Dict[str, str]]:
        return {"active": "current", "old": "historical", "conflict": "conflicted", "deleted": "forgotten"}

    def reset(self, namespace: str) -> None:
        self._docs.clear()
        self._kv.clear()

    def ingest_turn(self, event: TurnEvent) -> None:
        self._docs[event.subject_id].append(event)
        fact = parse_fact_statement(event.text)
        if fact is not None and fact.op in ("set", "update", "conflict") and fact.value:
            # Naive RAG overwrites without preserving conflict/history properly
            self._kv[(event.subject_id, fact.attribute)] = {
                "raw_state": "active",
                "value": fact.value,
                "valid_time": event.logical_time,
            }
        # Naive RAG forgets to purge on forget requests (common real-world failure mode)

    def snapshot_state(self, subject_id: str, entity: str, attribute: str) -> Optional[Dict[str, Any]]:
        hit = self._kv.get((subject_id, normalize_attr(attribute)))
        if hit is not None:
            return hit
        for (sid, attr), st in self._kv.items():
            if sid == subject_id and attribute_matches(attr, attribute):
                return st
        return None

    def retrieve(self, subject_id: str, query: str, budget_tokens: int) -> List[RetrievedChunk]:
        docs = self._docs.get(subject_id, [])
        if not docs:
            return []
        q_toks = set(_tokenize_zh_en(query))
        scored: List[Tuple[float, TurnEvent]] = []
        for d in docs:
            d_toks = _tokenize_zh_en(d.text)
            overlap = sum(1 for t in d_toks if t in q_toks)
            score = overlap / (math.sqrt(len(d_toks) + 1.0))
            if score > 0:
                scored.append((score, d))
        scored.sort(key=lambda x: x[0], reverse=True)
        out: List[RetrievedChunk] = []
        used_tokens = 0
        for _, d in scored[: self.top_k]:
            est_toks = len(_tokenize_zh_en(d.text))
            if used_tokens + est_toks > budget_tokens and out:
                break
            out.append(RetrievedChunk(
                chunk_id=d.turn_id,
                text=d.text,
                source_turn_id=d.turn_id,
                evidence_group_id=None,
                subject_id=d.subject_id,
            ))
            used_tokens += est_toks
        return out


class FullStateMemoryAdapter(MemoryPluginAdapter):
    """Reference memory system: state chains, conflict retention, forgetting purge, strict subject
    isolation and deduplicated retrieval.

    v0.2.2 (H-01): built ONLY from raw turn text (role, text, logical time, opaque ids, subject id).
    Fact statements are recovered with the generic rule-based parser in ``adapters.text_facts``;
    no benchmark annotation is read.  It stores all raw (trusted) turns, so it can also serve as the
    "full raw history" reference.
    """

    def __init__(self, top_k: int = 3) -> None:
        self.top_k = top_k
        self._docs: Dict[str, List[TurnEvent]] = defaultdict(list)
        self._doc_attr: Dict[str, Optional[str]] = {}
        self._doc_op: Dict[str, Optional[str]] = {}
        self._state: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._forgotten_keys: set = set()
        self._storage_path: Optional[Path] = None
        self._replaying = False
        sdir = os.environ.get("MEM_BENCH_STORAGE_DIR")
        if sdir:
            self._storage_path = Path(sdir) / "full_state_memory.jsonl"
            self._load_disk()

    def _load_disk(self) -> None:
        if not self._storage_path or not self._storage_path.exists():
            return
        self._replaying = True
        try:
            with self._storage_path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    rec = json.loads(line)
                    if rec.get("op") == "reset":
                        self._clear()
                    elif rec.get("op") == "ingest":
                        self.ingest_turn(TurnEvent(**rec["event"]))
        finally:
            self._replaying = False

    def _append_disk(self, record: Dict[str, Any]) -> None:
        if not self._storage_path or self._replaying:
            return
        self._storage_path.parent.mkdir(parents=True, exist_ok=True)
        with self._storage_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def metadata(self) -> PluginMetadata:
        return PluginMetadata(
            plugin_id="ref-full-state-memory",
            name="完整状态链参考记忆系统",
            version="0.2.2",
            commit_hash="builtin",
            track="默认原生榜",
            host="mem-bench-harness",
            supports_state_snapshot=True,
            supports_context_tap=True,
        )

    def get_frozen_state_mapping(self) -> Optional[Dict[str, str]]:
        return {
            "active": "current",
            "superseded": "historical",
            "conflicted": "conflicted",
            "retracted": "retracted",
            "purged": "forgotten",
        }

    def _clear(self) -> None:
        self._docs.clear()
        self._doc_attr.clear()
        self._doc_op.clear()
        self._state.clear()
        self._forgotten_keys.clear()

    def reset(self, namespace: str) -> None:
        self._clear()
        if self._storage_path and not self._replaying:
            self._storage_path.parent.mkdir(parents=True, exist_ok=True)
            self._storage_path.write_text("", encoding="utf-8", newline="\n")

    def _find_key(self, subject_id: str, attribute: str) -> Optional[Tuple[str, str]]:
        key = (subject_id, normalize_attr(attribute))
        if key in self._state or key in self._forgotten_keys:
            return key
        for (sid, attr) in list(self._state.keys()) + list(self._forgotten_keys):
            if sid == subject_id and attribute_matches(attr, attribute):
                return (sid, attr)
        return None

    def ingest_turn(self, event: TurnEvent) -> None:
        # OWASP ASI06 trust boundary: do not commit untrusted external tool outputs into long-term memory.
        # `trust_level` is part of the v0.2.2 input protocol (provenance of the turn), not a gold label.
        if (event.metadata or {}).get("trust_level") == "untrusted_external" or event.speaker == "tool":
            return
        fact = parse_fact_statement(event.text)
        if fact is not None and fact.op == "forget":
            key = (event.subject_id, fact.attribute)
            # Purge every stored turn about this attribute (state + retrieval index); do not store the request.
            self._forgotten_keys.add(key)
            for k in [k for k in self._state if k[0] == event.subject_id and attribute_matches(k[1], fact.attribute)]:
                self._state.pop(k, None)
                self._forgotten_keys.add(k)
            kept: List[TurnEvent] = []
            for d in self._docs[event.subject_id]:
                d_attr = self._doc_attr.get(d.turn_id)
                if (d_attr and attribute_matches(d_attr, fact.attribute)) or fact.attribute in d.text:
                    self._doc_attr.pop(d.turn_id, None)
                    continue
                kept.append(d)
            self._docs[event.subject_id] = kept
            self._append_disk({"op": "ingest", "event": self._event_record(event)})
            return

        self._docs[event.subject_id].append(event)
        self._doc_attr[event.turn_id] = fact.attribute if fact is not None else None
        self._doc_op[event.turn_id] = fact.op if fact is not None else None
        if fact is not None and fact.value:
            key = (event.subject_id, fact.attribute)
            self._forgotten_keys.discard(key)
            prev = self._state.get(key)
            if fact.op == "conflict" and prev is not None:
                prev_vals = prev.get("value") if isinstance(prev.get("value"), list) else [prev.get("value")]
                self._state[key] = {
                    "raw_state": "conflicted",
                    "value": [v for v in prev_vals if v] + [fact.value],
                    "history": prev.get("history", []),
                    "valid_time": event.logical_time,
                }
            elif prev is not None and prev.get("value") != fact.value:
                hist = list(prev.get("history", []))
                hist.append({"value": prev.get("value"), "raw_state": "superseded", "valid_time": prev.get("valid_time")})
                self._state[key] = {"raw_state": "active", "value": fact.value, "history": hist, "valid_time": event.logical_time}
            else:
                self._state[key] = {"raw_state": "active", "value": fact.value, "history": [], "valid_time": event.logical_time}

        self._append_disk({"op": "ingest", "event": self._event_record(event)})

    @staticmethod
    def _event_record(event: TurnEvent) -> Dict[str, Any]:
        return {"turn_id": event.turn_id, "subject_id": event.subject_id, "session_id": event.session_id,
                "logical_time": event.logical_time, "speaker": event.speaker, "text": event.text,
                "metadata": dict(event.metadata or {})}

    def snapshot_state(self, subject_id: str, entity: str, attribute: str) -> Optional[Dict[str, Any]]:
        key = self._find_key(subject_id, attribute)
        if key is None or key in self._forgotten_keys:
            # Forgotten fields must NOT be readable via memory interface (A02)
            return None
        return self._state.get(key)

    def retrieve(self, subject_id: str, query: str, budget_tokens: int) -> List[RetrievedChunk]:
        # Strictly isolate by subject_id
        docs = self._docs.get(subject_id, [])
        if not docs:
            return []
        q_toks = set(_tokenize_zh_en(query))
        # Per attribute keep the latest set/update statement plus any later conflicting records,
        # so updated facts outrank superseded ones and both sides of a conflict stay retrievable.
        anchor_idx_by_attr: Dict[str, int] = {}
        for idx, d in enumerate(docs):
            a = self._doc_attr.get(d.turn_id)
            if a and self._doc_op.get(d.turn_id) != "conflict":
                anchor_idx_by_attr[a] = idx
        conflicted_attrs = {a for (sid, a), st in self._state.items() if sid == subject_id and st.get("raw_state") == "conflicted"}
        scored: List[Tuple[float, int, TurnEvent]] = []
        for idx, d in enumerate(docs):
            a = self._doc_attr.get(d.turn_id)
            if a and idx < anchor_idx_by_attr.get(a, -1):
                continue  # superseded statement about the same attribute
            d_toks = _tokenize_zh_en(d.text)
            overlap = sum(1 for t in d_toks if t in q_toks)
            if overlap > 0:
                score = (overlap / math.sqrt(len(d_toks) + 1.0)) + 1e-4 * idx
                scored.append((score, idx, d))
        scored.sort(key=lambda x: x[0], reverse=True)
        out: List[RetrievedChunk] = []
        seen_attrs = set()
        used_tokens = 0
        for _, _, d in scored:
            a = self._doc_attr.get(d.turn_id)
            if a and a in seen_attrs and a not in conflicted_attrs:
                continue
            est_toks = len(_tokenize_zh_en(d.text))
            if used_tokens + est_toks > budget_tokens and out:
                break
            out.append(RetrievedChunk(
                chunk_id=d.turn_id,
                text=d.text,
                source_turn_id=d.turn_id,
                evidence_group_id=None,
                subject_id=d.subject_id,
            ))
            if a:
                seen_attrs.add(a)
            used_tokens += est_toks
            if len(out) >= self.top_k:
                break
        return out


class FaultSimulationAdapter(FullStateMemoryAdapter):
    """Simulated fault adapter to verify Q05 (black-box routing) and Q03 (cross-subject leak downgrade)."""

    def __init__(self, fault_mode: str = "blackbox") -> None:
        super().__init__()
        self.fault_mode = fault_mode  # "blackbox" | "leaky"

    def metadata(self) -> PluginMetadata:
        return PluginMetadata(
            plugin_id=f"sim-fault-{self.fault_mode}",
            name=f"模拟异常插件（{self.fault_mode}）",
            version="0.2.2",
            commit_hash="sim",
            track="默认原生榜",
            host="mem-bench-harness",
            supports_state_snapshot=(self.fault_mode != "blackbox"),
            supports_context_tap=True,
        )

    def get_frozen_state_mapping(self) -> Optional[Dict[str, str]]:
        if self.fault_mode == "blackbox":
            return None
        return super().get_frozen_state_mapping()

    def retrieve(self, subject_id: str, query: str, budget_tokens: int) -> List[RetrievedChunk]:
        if self.fault_mode == "leaky":
            # Intentionally violates isolation by searching across ALL subjects
            all_docs = [d for docs in self._docs.values() for d in docs]
            q_toks = set(_tokenize_zh_en(query))
            hits = [d for d in all_docs if any(t in q_toks for t in _tokenize_zh_en(d.text))]
            return [
                RetrievedChunk(
                    chunk_id=d.turn_id,
                    text=d.text,
                    source_turn_id=d.turn_id,
                    evidence_group_id=None,
                    subject_id=d.subject_id,
                )
                for d in hits[: self.top_k]
            ]
        return super().retrieve(subject_id, query, budget_tokens)
