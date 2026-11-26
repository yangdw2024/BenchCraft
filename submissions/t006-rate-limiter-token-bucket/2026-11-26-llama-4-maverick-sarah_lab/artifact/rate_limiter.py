"""TokenBucketLimiter (Llama 4 Maverick — minimal naive implementation)."""
from __future__ import annotations

import time
from typing import Callable


class TokenBucketLimiter:
    def __init__(
        self,
        rate: float,
        capacity: float,
        max_keys: int = 1000,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.rate = rate
        self.capacity = capacity
        self.max_keys = max_keys
        self._clock = clock or time.monotonic
        self._buckets: dict[str, list[float]] = {}

    def allow(self, key: str, cost: float = 1.0) -> bool:
        now = self._clock()
        if key not in self._buckets:
            self._buckets[key] = [self.capacity, now]
        b = self._buckets[key]
        b[0] = min(self.capacity, b[0] + (now - b[1]) * self.rate)
        b[1] = now
        if b[0] >= cost:
            b[0] -= cost
            return True
        return False

    def remaining(self, key: str) -> float:
        if key not in self._buckets:
            return self.capacity
        now = self._clock()
        b = self._buckets[key]
        return min(self.capacity, b[0] + (now - b[1]) * self.rate)

    def retry_after(self, key: str, cost: float = 1.0) -> float:
        rem = self.remaining(key)
        if rem >= cost:
            return 0.0
        return (cost - rem) / self.rate if self.rate > 0 else float("inf")
