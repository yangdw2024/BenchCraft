# BenchCraft T-006: 零依赖确定性令牌桶限流器 (`TokenBucketLimiter`)

请仅使用 Python 3.11+ 标准库，在 `rate_limiter.py` 中实现线程安全/状态确定、支持 LRU 键淘汰的令牌桶限流器 `TokenBucketLimiter`。

## 接口契约 (`rate_limiter.py`)

```python
class TokenBucketLimiter:
    def __init__(
        self,
        rate: float,
        capacity: float,
        max_keys: int = 1000,
        clock: Callable[[], float] | None = None,
    ) -> None: ...

    def allow(self, key: str, cost: float = 1.0) -> bool: ...
    def remaining(self, key: str) -> float: ...
    def retry_after(self, key: str, cost: float = 1.0) -> float: ...
```

## 必须满足的语义与边界条件

1. **构造参数校验**：
   - `rate <= 0` 或 `capacity <= 0` 或 `max_keys < 1` 或非有限浮点值（NaN/Inf）时必须抛出 `ValueError`。
   - `clock` 默认使用 `time.monotonic`。
2. **令牌语义**：
   - 新 key 初始拥有满桶令牌 `capacity`。
   - 随时间流逝按 `delta_t * rate` 补充令牌，上限为 `capacity`。
   - 若外部时钟发生回拨（`now < last_ts`），将 `delta_t` 视为 `0.0`（不扣减已有令牌，并将时间戳钳制或保持单调），绝不产生负数令牌。
3. **`allow(key, cost=1.0)`**：
   - `cost < 0` 或非有限值时抛出 `ValueError`。
   - `cost > capacity` 永远无法满足：返回 `False`，且不扣减已有令牌。
   - `cost == 0`：刷新/建立该 key 并返回 `True`。
   - 当当前可用令牌 `>= cost` 时扣减 `cost` 并返回 `True`；否则不扣减并返回 `False`。
4. **`remaining(key)` & `retry_after(key, cost=1.0)`**：
   - `remaining(key)` 返回补充并封顶后的当前令牌数（尚未见过的 key 返回 `capacity`）。
   - `retry_after(key, cost=1.0)` 校验 `cost >= 0`（负数抛出 `ValueError`）；若 `cost > capacity` 返回 `float("inf")`；若当前令牌已足够则返回 `0.0`；否则返回精确等待秒数 `(cost - avail) / rate`。
5. **多键隔离与 LRU 淘汰**：
   - 不同 `key` 互不干扰；每次访问（`allow` / `remaining` / `retry_after` 更新活跃顺序或新建桶）需确保活跃追踪 key 数不超过 `max_keys`，超出时淘汰最久未使用的 key。
   - 不得引入任何第三方依赖，5000 次调用须在 150ms 内完成。
