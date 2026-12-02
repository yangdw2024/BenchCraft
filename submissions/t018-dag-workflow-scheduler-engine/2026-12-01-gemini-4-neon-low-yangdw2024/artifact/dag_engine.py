from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
import threading
import time
from typing import Any, Callable


class CycleError(ValueError):
    """Raised when a cycle (including self-dependency) is detected in the DAG."""


class RunState(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"


TERMINAL_STATES = frozenset(
    {
        RunState.SUCCESS,
        RunState.FAILED,
        RunState.SKIPPED,
        RunState.CANCELLED,
    }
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
            raise ValueError("Task id must be a non-empty string.")
        if self.trigger_rule not in VALID_TRIGGER_RULES:
            raise ValueError(
                f"Invalid trigger_rule '{self.trigger_rule}'. "
                f"Must be one of {sorted(VALID_TRIGGER_RULES)}."
            )
        if not isinstance(self.max_retries, int) or self.max_retries < 0:
            raise ValueError("max_retries must be an integer >= 0.")
        if self.backoff_base < 0:
            raise ValueError("backoff_base must be >= 0.")
        if self.duration_hint < 0:
            raise ValueError("duration_hint must be >= 0.")
        if not isinstance(self.resources, dict):
            raise ValueError("resources must be a dict.")
        for res_name, amount in self.resources.items():
            if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
                raise ValueError(
                    f"Resource demand for '{res_name}' must be an integer >= 0."
                )


class DAGScheduler:
    def __init__(
        self,
        tasks: list[TaskSpec],
        capacity: dict[str, int],
        max_parallelism: int = 4,
    ) -> None:
        if not isinstance(max_parallelism, int) or max_parallelism < 1:
            raise ValueError("max_parallelism must be an integer >= 1.")
        if not isinstance(capacity, dict):
            raise ValueError("capacity must be a dict.")
        for res_name, cap_val in capacity.items():
            if not isinstance(cap_val, int) or isinstance(cap_val, bool) or cap_val < 0:
                raise ValueError(
                    f"Capacity for '{res_name}' must be an integer >= 0."
                )

        self._capacity: dict[str, int] = dict(capacity)
        self._max_parallelism: int = max_parallelism
        self._tasks: dict[str, TaskSpec] = {}
        self._deps: dict[str, list[str]] = {}
        self._children: dict[str, list[str]] = {}

        for task in tasks:
            if task.id in self._tasks:
                raise ValueError(f"Duplicate task id: '{task.id}'.")
            self._tasks[task.id] = task
            self._children[task.id] = []

        for task in tasks:
            seen_deps: set[str] = set()
            unique_deps: list[str] = []
            for dep in task.deps:
                if dep not in self._tasks:
                    raise ValueError(
                        f"Task '{task.id}' has unknown dependency '{dep}'."
                    )
                if dep not in seen_deps:
                    seen_deps.add(dep)
                    unique_deps.append(dep)
                    self._children[dep].append(task.id)
            self._deps[task.id] = unique_deps

            for res_name, demand in task.resources.items():
                avail = self._capacity.get(res_name, 0)
                if demand > avail:
                    raise ValueError(
                        f"Task '{task.id}' requires {demand} of '{res_name}', "
                        f"exceeding capacity {avail}."
                    )

        self._topo_order: list[str] = self._compute_topological_order()
        self._sorted_task_ids: list[str] = sorted(self._tasks.keys())

    def _compute_topological_order(self) -> list[str]:
        in_degree: dict[str, int] = {
            tid: len(deps) for tid, deps in self._deps.items()
        }
        queue: deque[str] = deque(
            sorted(tid for tid, deg in in_degree.items() if deg == 0)
        )
        order: list[str] = []

        while queue:
            u = queue.popleft()
            order.append(u)
            for v in sorted(self._children[u]):
                in_degree[v] -= 1
                if in_degree[v] == 0:
                    queue.append(v)

        if len(order) != len(self._tasks):
            raise CycleError("Cycle detected in DAG.")
        return order

    def critical_path(self) -> tuple[float, list[str]]:
        if not self._tasks:
            return (0.0, [])

        eps = 1e-12
        best_weight: dict[str, float] = {}
        best_path: dict[str, list[str]] = {}

        for tid in self._topo_order:
            dur = float(self._tasks[tid].duration_hint)
            deps = self._deps[tid]
            if not deps:
                best_weight[tid] = dur
                best_path[tid] = [tid]
            else:
                cur_w = -1.0
                cur_p: list[str] = []
                for dep in deps:
                    cand_w = best_weight[dep] + dur
                    cand_p = best_path[dep] + [tid]
                    if cur_w < 0.0 or cand_w > cur_w + eps:
                        cur_w = cand_w
                        cur_p = cand_p
                    elif abs(cand_w - cur_w) <= eps and cand_p < cur_p:
                        cur_w = cand_w
                        cur_p = cand_p
                best_weight[tid] = cur_w
                best_path[tid] = cur_p

        global_w = -1.0
        global_p: list[str] = []
        for tid in self._topo_order:
            w = best_weight[tid]
            p = best_path[tid]
            if global_w < 0.0 or w > global_w + eps:
                global_w = w
                global_p = p
            elif abs(w - global_w) <= eps and p < global_p:
                global_w = w
                global_p = p

        return (global_w, global_p)

    def _can_fit(
        self, task: TaskSpec, current_usage: dict[str, int]
    ) -> bool:
        for res_name, demand in task.resources.items():
            if current_usage.get(res_name, 0) + demand > self._capacity.get(res_name, 0):
                return False
        return True

    def _evaluate_trigger(
        self, task: TaskSpec, states: dict[str, RunState]
    ) -> str:
        """Return 'run', 'skip', or 'wait' based on dependency states and trigger_rule."""
        deps = self._deps[task.id]
        if any(states[d] not in TERMINAL_STATES for d in deps):
            return "wait"

        rule = task.trigger_rule
        if rule == "all_success":
            if all(states[d] == RunState.SUCCESS for d in deps):
                return "run"
            return "skip"
        if rule == "one_failed":
            if any(states[d] == RunState.FAILED for d in deps):
                return "run"
            return "skip"
        # rule == "all_done"
        return "run"

    def run(
        self,
        executor: Callable[[str, int, dict[str, Any]], Any],
        *,
        checkpoint: dict[str, Any] | None = None,
        stop_after_completed: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        if stop_after_completed is not None and (
            not isinstance(stop_after_completed, int) or stop_after_completed < 1
        ):
            raise ValueError("stop_after_completed must be a positive integer or None.")

        states: dict[str, RunState] = {
            tid: RunState.PENDING for tid in self._sorted_task_ids
        }
        outputs: dict[str, Any] = {}
        attempts: dict[str, int] = {tid: 0 for tid in self._sorted_task_ids}
        errors: dict[str, str] = {}
        backoff_log: dict[str, list[float]] = {
            tid: [] for tid in self._sorted_task_ids
        }

        all_res_keys: set[str] = set(self._capacity.keys())
        for task in self._tasks.values():
            all_res_keys.update(task.resources.keys())

        current_usage: dict[str, int] = {k: 0 for k in all_res_keys}
        peak_usage: dict[str, int] = {k: 0 for k in all_res_keys}
        peak_usage["parallelism"] = 0

        if checkpoint is not None:
            cp_states = checkpoint.get("states", {})
            for tid in self._sorted_task_ids:
                if tid in cp_states:
                    restored = RunState(cp_states[tid])
                    states[tid] = (
                        RunState.PENDING if restored == RunState.RUNNING else restored
                    )
            for tid, val in checkpoint.get("outputs", {}).items():
                if tid in self._tasks:
                    outputs[tid] = val
            for tid, cnt in checkpoint.get("attempts", {}).items():
                if tid in self._tasks:
                    attempts[tid] = int(cnt)
            for tid, err in checkpoint.get("errors", {}).items():
                if tid in self._tasks:
                    errors[tid] = str(err)
            for tid, logs in checkpoint.get("backoff_log", {}).items():
                if tid in self._tasks:
                    backoff_log[tid] = [float(x) for x in logs]
            for k, v in checkpoint.get("peak_usage", {}).items():
                if k in peak_usage:
                    peak_usage[k] = max(peak_usage[k], int(v))

        cond = threading.Condition()
        running_tasks: set[str] = set()
        completed_in_this_run = 0

        def worker(task_id: str, upstream_outputs: dict[str, Any]) -> None:
            nonlocal completed_in_this_run
            task = self._tasks[task_id]
            max_attempts = 1 + task.max_retries
            final_state = RunState.FAILED
            result_val: Any = None
            last_error = ""

            for attempt in range(1, max_attempts + 1):
                with cond:
                    attempts[task_id] += 1
                try:
                    result_val = executor(task_id, attempt, dict(upstream_outputs))
                    final_state = RunState.SUCCESS
                    break
                except Exception as exc:
                    last_error = str(exc)
                    if attempt <= task.max_retries:
                        delay = task.backoff_base * (2 ** (attempt - 1))
                        with cond:
                            backoff_log[task_id].append(delay)
                        if delay > 0:
                            time.sleep(delay)

            with cond:
                states[task_id] = final_state
                if final_state == RunState.SUCCESS:
                    outputs[task_id] = result_val
                else:
                    errors[task_id] = last_error

                for res_name, demand in task.resources.items():
                    current_usage[res_name] -= demand
                running_tasks.discard(task_id)
                completed_in_this_run += 1
                cond.notify_all()

        with ThreadPoolExecutor(max_workers=self._max_parallelism) as pool:
            with cond:
                while True:
                    # 1. Propagate cancellations and skips until fixed point
                    changed = True
                    while changed:
                        changed = False
                        cancelled = (
                            cancel_event is not None and cancel_event.is_set()
                        )
                        for tid in self._sorted_task_ids:
                            if states[tid] != RunState.PENDING:
                                continue
                            task = self._tasks[tid]
                            if cancelled and task.trigger_rule != "all_done":
                                states[tid] = RunState.CANCELLED
                                changed = True
                                continue
                            decision = self._evaluate_trigger(task, states)
                            if decision == "skip":
                                states[tid] = RunState.SKIPPED
                                changed = True

                    # 2. Check if all tasks reached terminal states
                    if all(
                        states[tid] in TERMINAL_STATES
                        for tid in self._sorted_task_ids
                    ):
                        break

                    # 3. Check stop_after_completed pause condition
                    if (
                        stop_after_completed is not None
                        and completed_in_this_run >= stop_after_completed
                    ):
                        if not running_tasks:
                            break
                        cond.wait(timeout=0.02)
                        continue

                    # 4. Find runnable tasks in deterministic task.id order
                    cancelled = cancel_event is not None and cancel_event.is_set()
                    runnable: list[TaskSpec] = []
                    for tid in self._sorted_task_ids:
                        if states[tid] != RunState.PENDING:
                            continue
                        task = self._tasks[tid]
                        if cancelled and task.trigger_rule != "all_done":
                            continue
                        if self._evaluate_trigger(task, states) == "run":
                            runnable.append(task)

                    # 5. Bin-pack and dispatch runnable tasks
                    for task in runnable:
                        if len(running_tasks) >= self._max_parallelism:
                            break
                        if (
                            stop_after_completed is not None
                            and completed_in_this_run + len(running_tasks)
                            >= stop_after_completed
                        ):
                            break
                        if not self._can_fit(task, current_usage):
                            continue

                        for res_name, demand in task.resources.items():
                            current_usage[res_name] += demand
                            if current_usage[res_name] > peak_usage[res_name]:
                                peak_usage[res_name] = current_usage[res_name]

                        states[task.id] = RunState.RUNNING
                        running_tasks.add(task.id)
                        if len(running_tasks) > peak_usage["parallelism"]:
                            peak_usage["parallelism"] = len(running_tasks)

                        upstream_outputs = {
                            dep: outputs[dep]
                            for dep in self._deps[task.id]
                            if states[dep] == RunState.SUCCESS
                        }
                        pool.submit(worker, task.id, upstream_outputs)

                    # 6. Wait for running tasks or exit if nothing can progress
                    if running_tasks:
                        timeout = 0.01 if cancel_event is not None else None
                        cond.wait(timeout=timeout)
                    else:
                        break

        all_completed = all(
            states[tid] in TERMINAL_STATES for tid in self._sorted_task_ids
        )
        state_strings = {tid: states[tid].value for tid in self._sorted_task_ids}
        checkpoint_snapshot: dict[str, Any] = {
            "states": dict(state_strings),
            "outputs": dict(outputs),
            "attempts": dict(attempts),
            "errors": dict(errors),
            "backoff_log": {tid: list(logs) for tid, logs in backoff_log.items()},
            "peak_usage": dict(peak_usage),
        }

        return {
            "states": state_strings,
            "outputs": outputs,
            "attempts": attempts,
            "errors": errors,
            "backoff_log": backoff_log,
            "peak_usage": peak_usage,
            "completed": all_completed,
            "checkpoint": checkpoint_snapshot,
        }
