"""Fixed AsyncTaskQueue for BenchCraft T-003."""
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
        self._heap: list[tuple[int, int, str, Callable[[], Coroutine[Any, Any, Any]]]] = []
        self._seq: int = 0
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._results: dict[str, Any] = {}
        self._closed = False
        self._sem = asyncio.Semaphore(max_concurrency)

    async def enqueue(
        self, task_id: str, fn: Callable[[], Coroutine[Any, Any, Any]], priority: int = 10
    ) -> None:
        # Strict lock order: _state_lock -> _queue_lock
        async with self._state_lock:
            if self._closed:
                raise QueueClosedError("Cannot enqueue into a closed AsyncTaskQueue")
            async with self._queue_lock:
                seq = self._seq
                self._seq += 1
                heapq.heappush(self._heap, (priority, seq, task_id, fn))

    async def run_next(self) -> str | None:
        # Strict lock order: _state_lock -> _queue_lock
        async with self._state_lock:
            async with self._queue_lock:
                if not self._heap:
                    return None
                _, _, task_id, fn = heapq.heappop(self._heap)
            task = asyncio.create_task(self._exec(task_id, fn))
            self._active_tasks[task_id] = task
            task.add_done_callback(
                lambda t, tid=task_id: self._cleanup_task(tid, t)
            )
            return task_id

    def _cleanup_task(self, task_id: str, task: asyncio.Task[Any]) -> None:
        if self._active_tasks.get(task_id) is task:
            self._active_tasks.pop(task_id, None)

    async def _exec(self, task_id: str, fn: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
        try:
            async with self._sem:
                res = await fn()
                self._results[task_id] = res
                return res
        finally:
            self._active_tasks.pop(task_id, None)

    async def cancel_task(self, task_id: str) -> bool:
        async with self._state_lock:
            t = self._active_tasks.get(task_id)
            if t is None:
                return False
            t.cancel()
            return True

    async def drain(self) -> None:
        # Strict lock order: _state_lock -> _queue_lock (idempotent)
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
