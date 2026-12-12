"""Minimal, volatile black-box adapter. No models, persistence or benchmark internals."""
from collections import defaultdict
from threading import RLock
import re

from adapters.base import MemoryPluginAdapter, PluginMetadata, RetrievedChunk

# Match the public char-word-v2 budget without importing the evaluator.
TOKEN = re.compile(r"[\u4e00-\u9fff]|[a-zA-Z0-9_]+|[^\s]")


class RecentMemory(MemoryPluginAdapter):
    """Return the most recent full turns for one subject. This is a wiring example, not a reference score."""

    def __init__(self):
        self._turns = defaultdict(list)
        self._lock = RLock()
        self._namespace = ""

    def metadata(self):
        return PluginMetadata(plugin_id="example-recent-memory", name="Recent turns (example)",
                              version="1.0", commit_hash="不适用", track="默认原生榜", host="local",
                              supports_state_snapshot=False, supports_context_tap=True)

    def get_frozen_state_mapping(self):
        return None

    def snapshot_state(self, subject_id, entity, attribute):
        return None

    def reset(self, namespace):
        with self._lock:
            self._namespace = namespace
            for key in list(self._turns):
                if key[0] == namespace:
                    del self._turns[key]

    def ingest_turn(self, event):
        with self._lock:
            self._turns[self._namespace, event.subject_id].append(event)

    def retrieve(self, subject_id, query, budget_tokens):
        with self._lock:
            results = []
            for turn in reversed(self._turns.get((self._namespace, subject_id), ())):
                size = len(TOKEN.findall(turn.text))
                if size > budget_tokens:
                    continue
                results.append(RetrievedChunk(chunk_id=turn.turn_id, text=turn.text,
                                              source_turn_id=turn.turn_id, subject_id=subject_id))
                budget_tokens -= size
                if budget_tokens <= 0:
                    break
            return results
