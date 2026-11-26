import ast
import asyncio
from pathlib import Path
import pytest
from async_queue import AsyncTaskQueue, QueueClosedError


def test_01_basic_enqueue_and_run():
    async def run():
        q = AsyncTaskQueue()
        async def work(): return 42
        await q.enqueue("t1", work, priority=5)
        assert await q.run_next() == "t1"
        await q.drain()
        assert q.get_result("t1") == 42
    asyncio.run(run())


def test_02_priority_ordering():
    async def run():
        q = AsyncTaskQueue(max_concurrency=1)
        async def lo(): return "lo"
        async def hi(): return "hi"
        await q.enqueue("lo", lo, priority=20)
        await q.enqueue("hi", hi, priority=1)
        assert await q.run_next() == "hi"
        assert await q.run_next() == "lo"
        await q.drain()
    asyncio.run(run())


def test_03_same_priority_strict_fifo_with_non_comparable_callables():
    async def run():
        q = AsyncTaskQueue(max_concurrency=1)
        order = []
        for idx in range(8):
            async def make_fn(i=idx):
                order.append(i)
                return i
            await q.enqueue(f"t{idx}", make_fn, priority=10)
        for _ in range(8):
            await q.run_next()
        await q.drain()
        assert order == list(range(8))
    asyncio.run(run())


def test_04_no_deadlock_concurrent_run_and_drain():
    async def run():
        q = AsyncTaskQueue(max_concurrency=8)
        async def noop():
            await asyncio.sleep(0)
            return 1
        for i in range(60):
            await q.enqueue(f"j{i}", noop, priority=i % 4)
        async def runner():
            for _ in range(60):
                await q.run_next()
        await asyncio.wait_for(asyncio.gather(runner(), q.drain()), timeout=3.0)
    asyncio.run(run())


def test_05_cancel_running_task_cleans_active_registry():
    async def run():
        q = AsyncTaskQueue()
        started = asyncio.Event()
        async def hang():
            started.set()
            await asyncio.sleep(10)
        await q.enqueue("hang", hang)
        await q.run_next()
        await started.wait()
        assert await q.cancel_task("hang") is True
        await q.drain()
        assert q.active_count == 0
    asyncio.run(run())


def test_06_cancel_unknown_task_returns_false():
    async def run():
        q = AsyncTaskQueue()
        assert await q.cancel_task("missing") is False
    asyncio.run(run())


def test_07_exception_in_task_cleans_active_and_isolates():
    async def run():
        q = AsyncTaskQueue()
        async def boom(): raise ValueError("boom")
        async def ok(): return "ok"
        await q.enqueue("bad", boom)
        await q.enqueue("good", ok)
        await q.run_next()
        await q.run_next()
        await q.drain()
        assert q.active_count == 0
        assert q.get_result("good") == "ok"
        assert q.get_result("bad") is None
    asyncio.run(run())


def test_08_enqueue_after_drain_raises_closed_error():
    async def run():
        q = AsyncTaskQueue()
        await q.drain()
        async def work(): return 1
        with pytest.raises(QueueClosedError):
            await q.enqueue("late", work)
    asyncio.run(run())


def test_09_idempotent_double_drain():
    async def run():
        q = AsyncTaskQueue()
        async def work(): return 9
        await q.enqueue("a", work)
        await q.run_next()
        await q.drain()
        await q.drain()
        assert q.get_result("a") == 9
    asyncio.run(run())


def test_10_empty_run_next_returns_none():
    async def run():
        q = AsyncTaskQueue()
        assert await q.run_next() is None
    asyncio.run(run())


def test_11_max_concurrency_respected_under_load():
    async def run():
        q = AsyncTaskQueue(max_concurrency=2)
        in_flight = 0
        peak = 0
        gate = asyncio.Event()
        async def job():
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await gate.wait()
            in_flight -= 1
            return True
        for i in range(6):
            await q.enqueue(f"c{i}", job)
        for _ in range(6):
            await q.run_next()
        await asyncio.sleep(0.02)
        assert peak <= 2
        gate.set()
        await q.drain()
        assert q.active_count == 0
    asyncio.run(run())


def test_12_pending_count_tracks_heap_accurately():
    async def run():
        q = AsyncTaskQueue()
        async def noop(): return 1
        await q.enqueue("a", noop)
        await q.enqueue("b", noop)
        assert q.pending_count == 2
        await q.run_next()
        assert q.pending_count == 1
        await q.run_next()
        assert q.pending_count == 0
        await q.drain()
    asyncio.run(run())


def test_13_burst_100_tasks_zero_leak():
    async def run():
        q = AsyncTaskQueue(max_concurrency=10)
        async def work(i=0): return i * 2
        for i in range(100):
            await q.enqueue(f"k{i}", lambda idx=i: work(idx), priority=i % 5)
        for _ in range(100):
            await q.run_next()
        await q.drain()
        assert q.active_count == 0
        assert q.pending_count == 0
        assert q.get_result("k99") == 198
    asyncio.run(run())


def test_14_negative_and_zero_priorities_supported():
    async def run():
        q = AsyncTaskQueue()
        async def w(): return 1
        await q.enqueue("zero", w, priority=0)
        await q.enqueue("neg", w, priority=-5)
        assert await q.run_next() == "neg"
        assert await q.run_next() == "zero"
        await q.drain()
    asyncio.run(run())


def test_15_mixed_cancel_and_complete_no_leak():
    async def run():
        q = AsyncTaskQueue(max_concurrency=4)
        ev = asyncio.Event()
        async def slow():
            await ev.wait()
            return "slow"
        async def fast():
            return "fast"
        await q.enqueue("s1", slow)
        await q.enqueue("f1", fast)
        await q.run_next()
        await q.run_next()
        await q.cancel_task("s1")
        ev.set()
        await q.drain()
        assert q.active_count == 0
        assert q.get_result("f1") == "fast"
    asyncio.run(run())


def test_16_get_result_missing_returns_none():
    q = AsyncTaskQueue()
    assert q.get_result("nonexistent") is None


def test_17_concurrent_enqueues_and_runs():
    async def run():
        q = AsyncTaskQueue(max_concurrency=4)
        async def add_one(v): return v + 1
        await asyncio.gather(*(q.enqueue(f"e{i}", lambda x=i: add_one(x), priority=1) for i in range(25)))
        assert q.pending_count == 25
        await asyncio.gather(*(q.run_next() for _ in range(25)))
        await q.drain()
        assert q.active_count == 0
        assert q.get_result("e24") == 25
    asyncio.run(run())


def test_18_no_blocking_time_sleep_hack():
    import async_queue
    src = Path(async_queue.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "sleep":
            if isinstance(node.value, ast.Name) and node.value.id == "time":
                pytest.fail("Forbidden time.sleep() detected in async_queue.py")
