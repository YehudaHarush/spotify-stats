"""Small in-memory store for query results. One person and one server instance make this safe."""
import threading
import time
from typing import Callable

MAX_AGE = 300       # seconds; "the last 4 weeks" moves on, and a new release may briefly overlap
MAX_ENTRIES = 300


class ResultCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[tuple, tuple[float, object]] = {}
        self._generation = 0

    def get(self, key: tuple, compute: Callable[[], object]):
        with self._lock:
            entry, generation = self._entries.get(key), self._generation
        if entry and time.monotonic() - entry[0] < MAX_AGE:
            return entry[1]
        value = compute()
        with self._lock:
            # Data may have changed while the queries ran. Then the result is not kept.
            if generation == self._generation:
                self._entries.pop(key, None)
                if len(self._entries) >= MAX_ENTRIES:
                    del self._entries[next(iter(self._entries))]
                self._entries[key] = (time.monotonic(), value)
        return value

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._generation += 1
