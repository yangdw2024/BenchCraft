import math
import time
import pytest
from rate_limiter import TokenBucketLimiter


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def test_01_invalid_init_params_raise_value_error():
    with pytest.raises(ValueError):
        TokenBucketLimiter(rate=0, capacity=5)
    with pytest.raises(ValueError):
        TokenBucketLimiter(rate=1, capacity=-2)
    with pytest.raises(ValueError):
        TokenBucketLimiter(rate=1, capacity=5, max_keys=0)
    with pytest.raises(ValueError):
        TokenBucketLimiter(rate=float("nan"), capacity=5)


def test_02_initial_full_burst_capacity():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=2.0, capacity=5.0, clock=clk)
    assert lim.remaining("u1") == pytest.approx(5.0)
    for _ in range(5):
        assert lim.allow("u1") is True
    assert lim.allow("u1") is False


def test_03_refill_over_elapsed_time():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=2.0, capacity=4.0, clock=clk)
    assert lim.allow("k", 4.0) is True
    assert lim.remaining("k") == pytest.approx(0.0)
    clk.advance(1.25)
    assert lim.remaining("k") == pytest.approx(2.5)
    assert lim.allow("k", 2.0) is True
    assert lim.remaining("k") == pytest.approx(0.5)


def test_04_refill_clamped_at_capacity():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=10.0, capacity=5.0, clock=clk)
    assert lim.allow("k", 3.0) is True
    clk.advance(100.0)
    assert lim.remaining("k") == pytest.approx(5.0)


def test_05_fractional_cost_and_insufficient_does_not_drain():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=1.0, capacity=2.0, clock=clk)
    assert lim.allow("k", 1.5) is True
    assert lim.allow("k", 1.0) is False
    assert lim.remaining("k") == pytest.approx(0.5)


def test_06_cost_exceeding_capacity_rejected_and_retry_inf():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=5.0, capacity=3.0, clock=clk)
    assert lim.allow("k", 4.0) is False
    assert lim.remaining("k") == pytest.approx(3.0)
    assert math.isinf(lim.retry_after("k", 4.0))


def test_07_invalid_cost_raises_value_error():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=1.0, capacity=5.0, clock=clk)
    with pytest.raises(ValueError):
        lim.allow("k", -0.5)
    with pytest.raises(ValueError):
        lim.retry_after("k", -1.0)


def test_08_zero_cost_allowed():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=1.0, capacity=1.0, clock=clk)
    assert lim.allow("k", 1.0) is True
    assert lim.allow("k", 0.0) is True
    assert lim.remaining("k") == pytest.approx(0.0)


def test_09_retry_after_exact_math():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=4.0, capacity=4.0, clock=clk)
    assert lim.retry_after("k", 2.0) == pytest.approx(0.0)
    assert lim.allow("k", 4.0) is True
    assert lim.retry_after("k", 2.0) == pytest.approx(0.5)
    clk.advance(0.25)
    assert lim.retry_after("k", 2.0) == pytest.approx(0.25)


def test_10_per_key_isolation():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=1.0, capacity=2.0, clock=clk)
    assert lim.allow("alice", 2.0) is True
    assert lim.allow("alice", 1.0) is False
    assert lim.allow("bob", 2.0) is True


def test_11_clock_rollback_safety():
    clk = FakeClock(start=200.0)
    lim = TokenBucketLimiter(rate=2.0, capacity=5.0, clock=clk)
    assert lim.allow("k", 3.0) is True  # 2.0 left at t=200
    clk.t = 190.0  # clock goes backward!
    assert lim.remaining("k") == pytest.approx(2.0)
    assert lim.allow("k", 2.0) is True
    assert lim.allow("k", 0.5) is False


def test_12_lru_eviction_on_max_keys():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=1.0, capacity=2.0, max_keys=2, clock=clk)
    assert lim.allow("a", 2.0) is True  # a exhausted, order: [a]
    assert lim.allow("b", 2.0) is True  # b exhausted, order: [a, b]
    assert lim.allow("a", 0.0) is True  # touch a -> order: [b, a]
    assert lim.allow("c", 1.0) is True  # evicts b!
    # b was evicted so its next call gets a fresh full bucket (2.0)
    assert lim.remaining("b") == pytest.approx(2.0)


def test_13_remaining_does_not_mutate_tokens():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=1.0, capacity=3.0, clock=clk)
    assert lim.allow("x", 1.0) is True
    assert lim.remaining("x") == pytest.approx(2.0)
    assert lim.remaining("x") == pytest.approx(2.0)


def test_14_unseen_key_remaining_and_retry_after():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=2.0, capacity=4.0, clock=clk)
    assert lim.remaining("new_key") == pytest.approx(4.0)
    assert lim.retry_after("new_key", 3.0) == pytest.approx(0.0)


def test_15_max_keys_one_works_cleanly():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=1.0, capacity=1.0, max_keys=1, clock=clk)
    assert lim.allow("k1") is True
    assert lim.allow("k1") is False
    assert lim.allow("k2") is True
    assert lim.allow("k1") is True


def test_16_performance_5000_ops():
    clk = FakeClock()
    lim = TokenBucketLimiter(rate=100.0, capacity=1000.0, max_keys=500, clock=clk)
    t0 = time.perf_counter()
    for i in range(5000):
        clk.advance(0.001)
        lim.allow(f"user:{i % 700}", 1.0)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 150.0
