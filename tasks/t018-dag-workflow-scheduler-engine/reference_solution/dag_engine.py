"""
Zero-dependency multi-resource DAG workflow scheduler with trigger rules,
exponential backoff retries, cancellation, idempotent checkpoint/resume,
and exact critical-path analytics.
"""
from __future__ import annotations

import concurrent.futures
import copy
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable


class CycleError(ValueError):
    """Raised when the task dependency graph contains a cycle."""


class RunState(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"


TERMINAL_STATES = frozenset(
    {RunState.SUCCESS, RunState.FAILED, RunState.SKIPPED, RunState.CANCELLED}
)
VALID_TRIGGER_RULES = frozenset({"all_success", "one_failed", "all_done"})


@dataclass
class TaskSpec:
    id: str
    deps: list[str] = field(default_factory=list)
    resources: dict[str, int] = field(
        default_factory=lambda: {"cpu": 1, "mem_mb": 128, "gpu": 0}
    )
    trigger_rule: str = "all_success"
    max_retries: int = 0
    backoff_base: float = 0.01
    duration_hint: float = 1.0

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("TaskSpec.id must be a non-empty string")
        self.deps = list(self.deps)
        self.resources = dict(self.resources)
        if self.trigger_rule not in VALID_TRIGGER_RULES:
            raise ValueError(
                f"Invalid trigger_rule {self.trigger_rule!r}; expected one of {sorted(VALID_TRIGGER_RULES)}"
            )
        if not isinstance(self.max_retries, int) or isinstance(self.max_retries, bool) or self.max_retries < 0:
            raise ValueError("TaskSpec.max_retries must be an int >= 0")
        if self.backoff_base < 0:
            raise ValueError("TaskSpec.backoff_base must be >= 0")
        if self.duration_hint < 0:
            raise ValueError("TaskSpec.duration_hint must be >= 0")
        for res_name, amount in self.resources.items():
            if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
                raise ValueError(f"TaskSpec.resources[{res_name!r}] must be an int >= 0")


class DAGScheduler:
    """Multi-dimensional resource-constrained DAG workflow scheduler."""

    def __init__(
        self,
        tasks: list[TaskSpec],
        capacity: dict[str, int],
        max_parallelism: int = 4,
    ) -> None:
        if not isinstance(max_parallelism, int) or isinstance(max_parallelism, bool) or max_parallelism < 1:
            raise ValueError("max_parallelism must be an int >= 1")
        for res_name, cap in capacity.items():
            if not isinstance(cap, int) or isinstance(cap, bool) or cap < 0:
                raise ValueError(f"capacity[{res_name!r}] must be an int >= 0")

        self.capacity: dict[str, int] = dict(capacity)
        self.max_parallelism: int = max_parallelism
        self.tasks: dict[str, TaskSpec] = {}

        for task in tasks:
            if task.id in self.tasks:
                raise ValueError(f"Duplicate task id: {task.id!r}")
            self.tasks[task.id] = task

        # Validate dependencies & resource bounds
        for tid, task in self.tasks.items():
            for dep in task.deps:
                if dep == tid:
                    raise CycleError(f"Self-dependency cycle detected on task {tid!r}")
                if dep not in self.tasks:
                    raise ValueError(f"Task {tid!r} depends on unknown task {dep!r}")
            for res_name, req in task.resources.items():
                avail = self.capacity.get(res_name, 0)
                if req > avail:
                    raise ValueError(
                        f"Task {tid!r} requires {res_name}={req}, exceeding capacity {avail}"
                    )

        self._topo_order: list[str] = self._compute_topological_order()

    def _compute_topological_order(self) -> list[str]:
        in_degree: dict[str, int] = {tid: 0 for tid in self.tasks}
        children: dict[str, list[str]] = {tid: [] for tid in self.tasks}
        for tid, task in self.tasks.items():
            unique_deps = set(task.deps)
            in_degree[tid] = len(unique_deps)
            for dep in unique_deps:
                children[dep].append(tid)

        queue: deque[str] = deque(sorted(tid for tid, deg in in_degree.items() if deg == 0))
        order: list[str] = []
        while queue:
            u = queue.popleft()
            order.append(u)
            for v in sorted(children[u]):
                in_degree[v] -= 1
                if in_degree[v] == 0:
                    queue.append(v)

        if len(order) != len(self.tasks):
            raise CycleError("Cycle detected in DAG task dependencies")
        return order

    def critical_path(self) -> tuple[float, list[str]]:
        """Compute exact longest weighted path using duration_hint with lexicographical tie-break."""
        if not self._topo_order:
            return (0.0, [])

        best_ending: dict[str, tuple[float, list[str]]] = {}
        eps = 1e-12

        for tid in self._topo_order:
            task = self.tasks[tid]
            if not task.deps:
                best_ending[tid] = (float(task.duration_hint), [tid])
                continue

            best_w = -1.0
            best_p: list[str] = []
            for dep in task.deps:
                dep_w, dep_p = best_ending[dep]
                cand_w = dep_w + float(task.duration_hint)
                cand_p = dep_p + [tid]
                if cand_w > best_w + eps or (abs(cand_w - best_w) <= eps and (not best_p or cand_p < best_p)):
                    best_w = cand_w
                    best_p = cand_p
            best_ending[tid] = (best_w, best_p)

        global_w = -1.0
        global_p: list[str] = []
        for tid in self._topo_order:
            w, p = best_ending[tid]
            if w > global_w + eps or (abs(w - global_w) <= eps and (not global_p or p < global_p)):
                global_w = w
                global_p = p

        return (global_w, global_p)

    def _fits_resources(self, task: TaskSpec, used: dict[str, int]) -> bool:
        for res_name, req in task.resources.items():
            if used.get(res_name, 0) + req > self.capacity.get(res_name, 0):
                return False
        return True

    def _allocate(self, task: TaskSpec, used: dict[str, int], peak: dict[str, int], in_flight_count: int) -> None:
        for res_name, req in task.resources.items():
            new_val = used.get(res_name, 0) + req
            used[res_name] = new_val
            if new_val > peak.get(res_name, 0):
                peak[res_name] = new_val
        if in_flight_count > peak.get("parallelism", 0):
            peak["parallelism"] = in_flight_count

    def _release(self, task: TaskSpec, used: dict[str, int]) -> None:
        for res_name, req in task.resources.items():
            used[res_name] = used.get(res_name, 0) - req

    def run(
        self,
        executor: Callable[[str, int, dict[str, Any]], Any],
        *,
        checkpoint: dict[str, Any] | None = None,
        stop_after_completed: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        if stop_after_completed is not None:
            if not isinstance(stop_after_completed, int) or isinstance(stop_after_completed, bool) or stop_after_completed < 1:
                raise ValueError("stop_after_completed must be a positive int or None")

        states: dict[str, RunState] = {tid: RunState.PENDING for tid in self.tasks}
        outputs: dict[str, Any] = {}
        attempts: dict[str, int] = {tid: 0 for tid in self.tasks}
        errors: dict[str, str] = {}
        backoff_log: dict[str, list[float]] = {tid: [] for tid in self.tasks}

        if checkpoint is not None:
            saved_states = checkpoint.get("states", {})
            for tid in self.tasks:
                raw_state = saved_states.get(tid, RunState.PENDING.value)
                st = RunState(raw_state)
                states[tid] = RunState.PENDING if st == RunState.RUNNING else st
            outputs = copy.deepcopy(checkpoint.get("outputs", {}))
            saved_attempts = checkpoint.get("attempts", {})
            for tid in self.tasks:
                attempts[tid] = int(saved_attempts.get(tid, 0))
            errors = dict(checkpoint.get("errors", {}))
            saved_backoff = checkpoint.get("backoff_log", {})
            for tid in self.tasks:
                backoff_log[tid] = list(saved_backoff.get(tid, []))

        used: dict[str, int] = {res: 0 for res in self.capacity}
        peak: dict[str, int] = {res: 0 for res in self.capacity}
        peak["parallelism"] = 0

        retry_ready_at: dict[str, float] = {}
        in_flight: dict[concurrent.futures.Future[Any], str] = {}
        executed_in_run = 0

        def evaluate_triggers() -> None:
            changed = True
            while changed:
                changed = False
                cancelled = cancel_event is not None and cancel_event.is_set()
                for tid in self._topo_order:
                    if states[tid] != RunState.PENDING:
                        continue
                    task = self.tasks[tid]
                    if cancelled and task.trigger_rule != "all_done":
                        retry_ready_at.pop(tid, None)
                        states[tid] = RunState.CANCELLED
                        changed = True
                        continue
                    if tid in retry_ready_at:
                        continue
                    dep_states = [states[d] for d in task.deps]
                    if not all(s in TERMINAL_STATES for s in dep_states):
                        continue
                    if task.trigger_rule == "all_success":
                        if any(s != RunState.SUCCESS for s in dep_states):
                            states[tid] = RunState.SKIPPED
                            changed = True
                    elif task.trigger_rule == "one_failed":
                        if not any(s == RunState.FAILED for s in dep_states):
                            states[tid] = RunState.SKIPPED
                            changed = True

        def find_ready_tasks(now: float) -> list[str]:
            ready: list[str] = []
            cancelled = cancel_event is not None and cancel_event.is_set()
            for tid in sorted(self.tasks.keys()):
                if states[tid] != RunState.PENDING:
                    continue
                task = self.tasks[tid]
                if cancelled and task.trigger_rule != "all_done":
                    continue
                if tid in retry_ready_at:
                    if retry_ready_at[tid] <= now:
                        ready.append(tid)
                    continue
                dep_states = [states[d] for d in task.deps]
                if not all(s in TERMINAL_STATES for s in dep_states):
                    continue
                if task.trigger_rule == "all_success" and all(s == RunState.SUCCESS for s in dep_states):
                    ready.append(tid)
                elif task.trigger_rule == "one_failed" and any(s == RunState.FAILED for s in dep_states):
                    ready.append(tid)
                elif task.trigger_rule == "all_done":
                    ready.append(tid)
            return ready

        with concurrent.futures.ThreadPoolExecutor(max_workers=self.max_parallelism) as pool:
            while True:
                evaluate_triggers()

                stop_reached = (
                    stop_after_completed is not None
                    and executed_in_run >= stop_after_completed
                )

                if not stop_reached:
                    now = time.monotonic()
                    ready = find_ready_tasks(now)
                    for tid in ready:
                        if len(in_flight) >= self.max_parallelism:
                            break
                        if (
                            stop_after_completed is not None
                            and executed_in_run + len(in_flight) >= stop_after_completed
                        ):
                            break
                        task = self.tasks[tid]
                        if not self._fits_resources(task, used):
                            continue
                        retry_ready_at.pop(tid, None)
                        states[tid] = RunState.RUNNING
                        attempts[tid] += 1
                        attempt_num = attempts[tid]
                        upstream = {
                            d: outputs[d]
                            for d in task.deps
                            if states[d] == RunState.SUCCESS and d in outputs
                        }
                        self._allocate(task, used, peak, len(in_flight) + 1)
                        fut = pool.submit(executor, tid, attempt_num, upstream)
                        in_flight[fut] = tid

                if in_flight:
                    timeout: float | None = None
                    if retry_ready_at and not stop_reached:
                        next_due = min(retry_ready_at.values()) - time.monotonic()
                        timeout = max(0.001, next_due)
                    done, _ = concurrent.futures.wait(
                        in_flight.keys(),
                        timeout=timeout,
                        return_when=concurrent.futures.FIRST_COMPLETED,
                    )
                    for fut in done:
                        tid = in_flight.pop(fut)
                        task = self.tasks[tid]
                        self._release(task, used)
                        try:
                            res = fut.result()
                        except Exception as exc:  # noqa: BLE001
                            if attempts[tid] <= task.max_retries:
                                delay = float(task.backoff_base * (2 ** (attempts[tid] - 1)))
                                backoff_log[tid].append(delay)
                                states[tid] = RunState.PENDING
                                retry_ready_at[tid] = time.monotonic() + delay
                            else:
                                states[tid] = RunState.FAILED
                                errors[tid] = f"{type(exc).__name__}: {exc}"
                                executed_in_run += 1
                        else:
                            states[tid] = RunState.SUCCESS
                            outputs[tid] = res
                            executed_in_run += 1
                elif retry_ready_at and not stop_reached:
                    next_due = min(retry_ready_at.values()) - time.monotonic()
                    if next_due > 0:
                        time.sleep(next_due)
                else:
                    break

        evaluate_triggers()
        state_values = {tid: st.value for tid, st in states.items()}
        completed = all(st in TERMINAL_STATES for st in states.values())
        snap = {
            "states": dict(state_values),
            "outputs": copy.deepcopy(outputs),
            "attempts": dict(attempts),
            "errors": dict(errors),
            "backoff_log": {tid: list(vals) for tid, vals in backoff_log.items()},
        }
        return {
            "states": state_values,
            "outputs": outputs,
            "attempts": attempts,
            "errors": errors,
            "backoff_log": backoff_log,
            "peak_usage": peak,
            "completed": completed,
            "checkpoint": snap,
        }
