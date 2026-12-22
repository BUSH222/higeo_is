"""Per-IP request rate limiting, in memory and per process (like the login throttle)."""

from __future__ import annotations

import threading
import time
from typing import Dict, Optional, Tuple


class TokenBucketLimiter:
    """A bucket of tokens per key: `max_requests` per `window_seconds`, with at most `burst` stored at once.

    A fresh key starts with the whole burst, so short bursts pass and are then refilled at the steady rate.
    """

    def __init__(self, max_requests: int, window_seconds: float = 60.0, *, burst: Optional[int] = None):
        self.rate = max_requests / window_seconds  # tokens per second
        self.capacity = float(burst if burst is not None else max_requests)
        self._buckets: Dict[str, Tuple[float, float]] = {}  # key -> (tokens, last time)
        self._lock = threading.Lock()

    def allow(self, key: str, now: Optional[float] = None) -> Tuple[bool, float]:
        """Take one token for `key`; returns (allowed, seconds to wait when not allowed)."""
        now = time.monotonic() if now is None else now
        with self._lock:
            self._drop_stale(now)
            tokens, last = self._buckets.get(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            if tokens >= 1:
                self._buckets[key] = (tokens - 1, now)
                return True, 0.0
            self._buckets[key] = (tokens, now)
            return False, (1 - tokens) / self.rate

    def reset(self) -> None:
        """Forget every bucket (tests, or an explicit reset)."""
        with self._lock:
            self._buckets.clear()

    def _drop_stale(self, now: float) -> None:
        if len(self._buckets) < 4096:
            return
        stale_before = now - max(600.0, 2 * self.capacity / self.rate)
        self._buckets = {key: bucket for key, bucket in self._buckets.items() if bucket[1] >= stale_before}
