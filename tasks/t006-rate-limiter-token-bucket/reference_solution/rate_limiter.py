"""Official Reference Solution for BenchCraft T-006 (passes 16/16 tests)."""
from __future__ import annotations

import math
import time
from collections import OrderedDict
from typing import Callable


def _check_positive_finite(val: float, name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be a number")
    f = float(val)
    if not math.isfinite(f) or f <= 0.0:
        raise ValueError(f"{name} must be finite and > 0")
    return f


class TokenBucketLimiter:
    def __init__(
        self,
        rate: float,
        capacity: float,
        max_keys: int = 1000,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.rate = _check_positive_finite(rate, "rate")
        self.capacity = _check_positive_finite(capacity, "capacity")
        if isinstance(max_keys, bool) or not isinstance(max_keys, int) or max_keys < 1:
            raise ValueError("max_keys must be an int >= 1")
        self.max_keys = max_keys
        self._clock = clock if clock is not None else time.monotonic
        # maps key -> [tokens, last_ts]
        self._buckets: OrderedDict[str, list[float]] = OrderedDict()

    def _touch_and_refill(self, key: str) -> list[float]:
        now = float(self._clock())
        bucket = self._buckets.get(key)
        if bucket is None:
            while len(self._buckets) >= self.max_keys:
                self._buckets.popitem(last=False)
            bucket = [self.capacity, now]
            self._buckets[key] = bucket
            return bucket

        tokens, last_ts = bucket
        if now > last_ts:
            tokens = min(self.capacity, tokens + (now - last_ts) * self.rate)
            bucket[0] = tokens
            bucket[1] = now
        self._buckets.move_to_end(key, last=True)
        return bucket

    @staticmethod
    def _validate_cost(cost: float) -> float:
        if isinstance(cost, bool) or not isinstance(cost, (int, float)):
            raise ValueError("cost must be a number")
        c = float(cost)
        if not math.isfinite(c) or c < 0.0:
            raise ValueError("cost must be finite and >= 0")
        return c

    def allow(self, key: str, cost: float = 1.0) -> bool:
        c = self._validate_cost(cost)
        bucket = self._touch_and_refill(key)
        if c > self.capacity:
            return False
        if c == 0.0:
            return True
        if bucket[0] + 1e-12 >= c:
            bucket[0] = max(0.0, bucket[0] - c)
            return True
        return False

    def remaining(self, key: str) -> float:
        bucket = self._touch_and_refill(key)
        return bucket[0]

    def retry_after(self, key: str, cost: float = 1.0) -> float:
        c = self._validate_cost(cost)
        if c > self.capacity:
            return float("inf")
        bucket = self._touch_and_refill(key)
        if bucket[0] + 1e-12 >= c:
            return 0.0
        return (c - bucket[0]) / self.rate
