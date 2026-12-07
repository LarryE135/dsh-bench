from .clock import ManualClock
from .entry import Entry
from .lru import LRUBucket
from .namespace import match_namespace

class CacheService:
    def __init__(self, capacity=64, clock=None):
        self.clock = clock or ManualClock()
        self.bucket = LRUBucket(capacity)

    def _expired(self, entry):
        return entry.expires_at is not None and entry.expires_at < self.clock.now()

    def set(self, key, value, ttl=None):
        exp = (self.clock.now() + float(ttl)) if ttl is not None else None
        self.bucket.put(key, Entry(value=value, expires_at=exp))

    def get(self, key):
        entry = self.bucket.get(key)
        if entry is None:
            return None
        if self._expired(entry):
            self.bucket.delete(key)
            return None
        return entry.value

    def invalidate_namespace(self, ns):
        removed = 0
        for k in self.bucket.keys():
            if match_namespace(k, ns):
                if self.bucket.delete(k):
                    removed += 1
        return removed
