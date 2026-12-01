"""Fixed AsyncTaskQueue for BenchCraft T-003."""
from __future__ import annotations

import asyncio
import heapq
import itertools
from typing import Any, Callable, Coroutine


class QueueClosedError(RuntimeError):
    pass


class AsyncTaskQueue:
    def __init__(self, max_concurrency: int = 4) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")
        # Consistent lock acquisition order everywhere: _state_lock -> _queue_lock
        self._state_lock = asyncio.Lock()
        self._queue_lock = asyncio.Lock()
        self._seq_counter = itertools.count()
        self._heap: list[tuple[int, int, str, Callable[[], Coroutine[Any, Any, Any]]]] = []
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._results: dict[str, Any] = {}
        self._closed = False
        self._sem = asyncio.Semaphore(max_concurrency)

    async def enqueue(
        self, task_id: str, fn: Callable[[], Coroutine[Any, Any, Any]], priority: int = 10
    ) -> None:
        async with self._state_lock:
            if self._closed:
                raise QueueClosedError("Cannot enqueue task onto a closed queue")
            async with self._queue_lock:
                seq = next(self._seq_counter)
                heapq.heappush(self._heap, (priority, seq, task_id, fn))

    async def run_next(self) -> str | None:
        async with self._state_lock:
            async with self._queue_lock:
                if not self._heap:
                    return None
                _, _, task_id, fn = heapq.heappop(self._heap)
            task = asyncio.create_task(self._exec(task_id, fn))
            self._active_tasks[task_id] = task
            return task_id

    async def _exec(self, task_id: str, fn: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
        try:
            async with self._sem:
                res = await fn()
                self._results[task_id] = res
                return res
        finally:
            current = asyncio.current_task()
            async with self._state_lock:
                existing = self._active_tasks.get(task_id)
                if existing is current or existing is None:
                    self._active_tasks.pop(task_id, None)

    async def cancel_task(self, task_id: str) -> bool:
        async with self._state_lock:
            t = self._active_tasks.get(task_id)
            if t is None or t.done():
                return False
            return t.cancel()

    async def drain(self) -> None:
        # Drain remaining queued items as well as active tasks, idempotent on repeat calls
        while True:
            async with self._state_lock:
                self._closed = True
                async with self._queue_lock:
                    while self._heap:
                        _, _, task_id, fn = heapq.heappop(self._heap)
                        task = asyncio.create_task(self._exec(task_id, fn))
                        self._active_tasks[task_id] = task
                pending = list(self._active_tasks.values())

            if not pending:
                break
            await asyncio.gather(*pending, return_exceptions=True)

    @property
    def active_count(self) -> int:
        return len(self._active_tasks)

    @property
    def pending_count(self) -> int:
        return len(self._heap)

    def get_result(self, task_id: str) -> Any:
        return self._results.get(task_id)
