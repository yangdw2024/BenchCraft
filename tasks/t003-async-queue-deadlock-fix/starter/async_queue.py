"""Starter (buggy) AsyncTaskQueue for BenchCraft T-003."""
from __future__ import annotations

import asyncio
import heapq
from typing import Any, Callable, Coroutine


class QueueClosedError(RuntimeError):
    pass


class AsyncTaskQueue:
    def __init__(self, max_concurrency: int = 4) -> None:
        self._state_lock = asyncio.Lock()
        self._queue_lock = asyncio.Lock()
        self._heap: list[tuple[int, Any]] = []
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._results: dict[str, Any] = {}
        self._closed = False
        self._sem = asyncio.Semaphore(max_concurrency)

    async def enqueue(
        self, task_id: str, fn: Callable[[], Coroutine[Any, Any, Any]], priority: int = 10
    ) -> None:
        # BUG 1: Does not reject when closed; BUG 2: no sequence tie-breaker (broken FIFO & TypeError)
        async with self._queue_lock:
            heapq.heappush(self._heap, (priority, (task_id, fn)))

    async def run_next(self) -> str | None:
        # BUG 3: Acquires _queue_lock then _state_lock (opposite of drain!)
        async with self._queue_lock:
            if not self._heap:
                return None
            _, (task_id, fn) = heapq.heappop(self._heap)
            async with self._state_lock:
                task = asyncio.create_task(self._exec(task_id, fn))
                self._active_tasks[task_id] = task
                return task_id

    async def _exec(self, task_id: str, fn: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
        async with self._sem:
            res = await fn()
            self._results[task_id] = res
            # BUG 4: Never removes task_id on exception or cancellation
            self._active_tasks.pop(task_id, None)
            return res

    async def cancel_task(self, task_id: str) -> bool:
        async with self._state_lock:
            t = self._active_tasks.get(task_id)
            if t is None:
                return False
            t.cancel()
            return True

    async def drain(self) -> None:
        # Acquires _state_lock then _queue_lock -> AB-BA deadlock with run_next()
        async with self._state_lock:
            async with self._queue_lock:
                self._closed = True
            pending = list(self._active_tasks.values())
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    @property
    def active_count(self) -> int:
        return len(self._active_tasks)

    @property
    def pending_count(self) -> int:
        return len(self._heap)

    def get_result(self, task_id: str) -> Any:
        return self._results.get(task_id)
