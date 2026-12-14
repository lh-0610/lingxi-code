"""In-memory cache for task lists fetched from the server."""
import threading
import time
from collections import OrderedDict


class LRUCache:
    """Least-recently-used cache with an optional time-to-live per entry."""

    def __init__(self, capacity: int = 256, ttl_s: float | None = 300):
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self.capacity = capacity
        self.ttl_s = ttl_s
        self._items: OrderedDict = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key, default=None):
        with self._lock:
            entry = self._items.get(key)
            if entry is None or self._expired(entry):
                self._items.pop(key, None)
                self.misses += 1
                return default
            self._items.move_to_end(key)
            self.hits += 1
            return entry[0]

    def put(self, key, value) -> None:
        with self._lock:
            self._items[key] = (value, time.monotonic())
            self._items.move_to_end(key)
            while len(self._items) > self.capacity:
                self._evict_oldest()

    def _evict_oldest(self) -> None:
        # 容量满了：踢掉最久没被访问的那一条（OrderedDict 的队头）
        self._items.popitem(last=False)

    def _expired(self, entry) -> bool:
        return self.ttl_s is not None and time.monotonic() - entry[1] > self.ttl_s

    def invalidate(self, key) -> None:
        with self._lock:
            self._items.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def stats(self) -> dict:
        total = self.hits + self.misses
        return {"size": len(self._items), "hit_rate": self.hits / total if total else 0.0}
