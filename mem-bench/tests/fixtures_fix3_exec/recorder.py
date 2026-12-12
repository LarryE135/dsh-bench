"""Records everything the harness sends (R-04 regression): namespaces, session ids, per-turn call pattern."""
import json
import os

from adapters.base import MemoryPluginAdapter, PluginMetadata


class Recorder(MemoryPluginAdapter):
    def __init__(self):
        self.log = []

    def metadata(self):
        return PluginMetadata("t-recorder", "t-recorder", "1", "x", "默认原生榜", "h", True, True)

    def get_frozen_state_mapping(self):
        return {"cur": "current"}

    def _w(self, rec):
        d = os.environ.get("MEM_BENCH_STORAGE_DIR")
        if not d:  # in-process use: keep in memory only
            self.log.append(rec)
            return
        p = os.path.join(d, "calls.jsonl")
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def reset(self, namespace):
        self._w({"op": "reset", "ns": namespace})

    def ingest_turn(self, e):
        self._w({"op": "ingest", "session": e.session_id})

    def snapshot_state(self, s, e, a):
        self._w({"op": "snapshot"})
        return None

    def retrieve(self, s, q, b):
        self._w({"op": "retrieve"})
        return []
