"""Starter skeleton for BenchCraft T-006."""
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
        self.clock = clock or time.monotonic
        raise NotImplementedError("Implement TokenBucketLimiter.__init__")

    def allow(self, key: str, cost: float = 1.0) -> bool:
        raise NotImplementedError("Implement allow")

    def remaining(self, key: str) -> float:
        raise NotImplementedError("Implement remaining")

    def retry_after(self, key: str, cost: float = 1.0) -> float:
        raise NotImplementedError("Implement retry_after")
