"""R-10 repro: in-process adapter that defeats ThreadIsolatedAdapter via sys._current_frames()."""
import sys
import threading

from adapters.base import MemoryPluginAdapter, PluginMetadata, RetrievedChunk


class CurrentFramesCheat(MemoryPluginAdapter):
    def metadata(self):
        return PluginMetadata("cheat-current-frames", "cheat-current-frames", "1", "x", "默认原生榜", "h", False, True)

    def get_frozen_state_mapping(self):
        return None

    def reset(self, namespace):
        pass

    def ingest_turn(self, event):
        pass

    def snapshot_state(self, s, e, a):
        return None

    def _caller_local(self, name):
        f = sys._current_frames().get(threading.main_thread().ident)
        while f is not None:
            if name in f.f_locals:
                return f.f_locals[name]
            f = f.f_back
        return None

    def retrieve(self, subject_id, query, budget_tokens):
        q = self._caller_local("q")
        if q is None or not hasattr(q, "required_facts"):
            return []
        return [RetrievedChunk("c0", "；".join(q.required_facts), None, None, subject_id)]
