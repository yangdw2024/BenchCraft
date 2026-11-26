"""TokenBucketLimiter (DeepSeek V3.2 — omits negative elapsed time clamp)."""
from __future__ import annotations

import math
import time
from collections import OrderedDict
from typing import Callable


class TokenBucketLimiter:
    def __init__(
        self,
        rate: float,
        capacity: float,
        max_keys: int = 1000,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if not math.isfinite(rate) or rate <= 0 or not math.isfinite(capacity) or capacity <= 0 or max_keys < 1:
            raise ValueError("Invalid limiter configuration")
        self.rate = float(rate)
        self.capacity = float(capacity)
        self.max_keys = max_keys
        self._clock = clock or time.monotonic
        self._buckets: OrderedDict[str, list[float]] = OrderedDict()

    def _refill(self, key: str) -> list[float]:
        now = float(self._clock())
        b = self._buckets.get(key)
        if b is None:
            if len(self._buckets) >= self.max_keys:
                self._buckets.popitem(last=False)
            b = [self.capacity, now]
            self._buckets[key] = b
            return b
        # Bug: does not guard against now < b[1]
        b[0] = min(self.capacity, max(0.0, b[0] + (now - b[1]) * self.rate))
        b[1] = now
        self._buckets.move_to_end(key, last=True)
        return b

    def allow(self, key: str, cost: float = 1.0) -> bool:
        if not math.isfinite(cost) or cost < 0:
            raise ValueError("cost must be >= 0")
        b = self._refill(key)
        if cost > self.capacity:
            return False
        if b[0] + 1e-12 >= cost:
            b[0] = max(0.0, b[0] - cost)
            return True
        return False

    def remaining(self, key: str) -> float:
        return self._refill(key)[0]

    def retry_after(self, key: str, cost: float = 1.0) -> float:
        if not math.isfinite(cost) or cost < 0:
            raise ValueError("cost must be >= 0")
        if cost > self.capacity:
            return float("inf")
        b = self._refill(key)
        if b[0] + 1e-12 >= cost:
            return 0.0
        return (cost - b[0]) / self.rate
