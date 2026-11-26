"""TokenBucketLimiter with O(1) LRU eviction and rollback safety (Claude 4.5 Sonnet)."""
from __future__ import annotations

import math
import time
from collections import OrderedDict
from typing import Callable


def _positive_finite(val: float, label: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{label} must be numeric")
    f = float(val)
    if not math.isfinite(f) or f <= 0.0:
        raise ValueError(f"{label} must be > 0 and finite")
    return f


class TokenBucketLimiter:
    def __init__(
        self,
        rate: float,
        capacity: float,
        max_keys: int = 1000,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.rate = _positive_finite(rate, "rate")
        self.capacity = _positive_finite(capacity, "capacity")
        if isinstance(max_keys, bool) or not isinstance(max_keys, int) or max_keys < 1:
            raise ValueError("max_keys must be int >= 1")
        self.max_keys = max_keys
        self._clock = clock or time.monotonic
        self._buckets: OrderedDict[str, list[float]] = OrderedDict()

    def _refill(self, key: str) -> list[float]:
        now = float(self._clock())
        entry = self._buckets.get(key)
        if entry is None:
            while len(self._buckets) >= self.max_keys:
                self._buckets.popitem(last=False)
            entry = [self.capacity, now]
            self._buckets[key] = entry
            return entry

        if now > entry[1]:
            entry[0] = min(self.capacity, entry[0] + (now - entry[1]) * self.rate)
            entry[1] = now
        self._buckets.move_to_end(key, last=True)
        return entry

    @staticmethod
    def _valid_cost(cost: float) -> float:
        if isinstance(cost, bool) or not isinstance(cost, (int, float)):
            raise ValueError("cost must be numeric")
        c = float(cost)
        if not math.isfinite(c) or c < 0.0:
            raise ValueError("cost must be >= 0 and finite")
        return c

    def allow(self, key: str, cost: float = 1.0) -> bool:
        c = self._valid_cost(cost)
        bucket = self._refill(key)
        if c > self.capacity:
            return False
        if c == 0.0:
            return True
        if bucket[0] + 1e-12 >= c:
            bucket[0] = max(0.0, bucket[0] - c)
            return True
        return False

    def remaining(self, key: str) -> float:
        return self._refill(key)[0]

    def retry_after(self, key: str, cost: float = 1.0) -> float:
        c = self._valid_cost(cost)
        if c > self.capacity:
            return float("inf")
        bucket = self._refill(key)
        if bucket[0] + 1e-12 >= c:
            return 0.0
        return (c - bucket[0]) / self.rate
