"""Volatile latest-value index. Deliberately small, not a general NLP or deletion system."""
import re
from threading import RLock

from adapters.base import MemoryPluginAdapter, PluginMetadata, RetrievedChunk
from adapters.text_facts import parse_fact_statement

TOKEN = re.compile(r"[\u4e00-\u9fff]|[a-zA-Z0-9_]+|[^\s]")


class IndexedMemory(MemoryPluginAdapter):
    def __init__(self):
        self._lock = RLock()
        self._spaces = {}
        self._index = {}

    def metadata(self):
        return PluginMetadata("example-indexed-memory", "Latest values (example)", "1.0", "不适用",
                              "默认原生榜", "local", supports_state_snapshot=False)

    def get_frozen_state_mapping(self):
        return None

    def snapshot_state(self, subject_id, entity, attribute):
        return None

    def reset(self, namespace):
        with self._lock:
            self._index = self._spaces[namespace] = {}

    def ingest_turn(self, event):
        if event.speaker != "user" or event.metadata.get("trust_level") == "untrusted_external":
            return
        fact = parse_fact_statement(event.text)
        if not fact:
            return
        with self._lock:
            values = self._index.setdefault(event.subject_id, {})
            if fact.op in ("forget", "conflict"):
                values.pop(fact.attribute, None)
            elif fact.value:
                values[fact.attribute] = (event.turn_id, fact.value)

    def retrieve(self, subject_id, query, budget_tokens):
        with self._lock:
            values = self._index.get(subject_id, {})
            results = []
            for attr in sorted(values, key=len, reverse=True):
                if attr not in query:
                    continue
                source, value = values[attr]
                text = f"{attr}：{value}。"
                size = len(TOKEN.findall(text))
                if size <= budget_tokens:
                    results.append(RetrievedChunk(source, text, source_turn_id=source, subject_id=subject_id))
                    budget_tokens -= size
            return results
