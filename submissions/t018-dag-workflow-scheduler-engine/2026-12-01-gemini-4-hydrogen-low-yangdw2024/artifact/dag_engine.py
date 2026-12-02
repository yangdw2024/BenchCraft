from __future__ import annotations

import concurrent.futures
import copy
import threading
import time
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


_TERMINAL_STATES = {
    RunState.SUCCESS.value,
    RunState.FAILED.value,
    RunState.SKIPPED.value,
    RunState.CANCELLED.value,
}

_VALID_TRIGGER_RULES = {"all_success", "one_failed", "all_done"}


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
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("TaskSpec.id must be a non-empty string")
        if self.trigger_rule not in _VALID_TRIGGER_RULES:
            raise ValueError(
                f"Invalid trigger_rule {self.trigger_rule!r}; "
                f"must be one of {sorted(_VALID_TRIGGER_RULES)}"
            )
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if self.backoff_base < 0:
            raise ValueError("backoff_base must be >= 0")
        if self.duration_hint < 0:
            raise ValueError("duration_hint must be >= 0")
        for res, val in self.resources.items():
            if val < 0:
                raise ValueError(f"Resource {res!r} requirement must be >= 0, got {val}")


class DAGScheduler:
    def __init__(
        self,
        tasks: list[TaskSpec],
        capacity: dict[str, int],
        max_parallelism: int = 4,
    ) -> None:
        if max_parallelism < 1:
            raise ValueError("max_parallelism must be >= 1")
        for res, cap in capacity.items():
            if cap < 0:
                raise ValueError(f"Capacity for {res!r} must be >= 0, got {cap}")

        self.capacity: dict[str, int] = dict(capacity)
        self.max_parallelism: int = max_parallelism
        self.tasks: dict[str, TaskSpec] = {}

        for task in tasks:
            if task.id in self.tasks:
                raise ValueError(f"Duplicate task id: {task.id!r}")
            for res, req in task.resources.items():
                if req > self.capacity.get(res, 0):
                    raise ValueError(
                        f"Task {task.id!r} requires {res}={req}, "
                        f"which exceeds capacity {self.capacity.get(res, 0)}"
                    )
            self.tasks[task.id] = task

        for task in tasks:
            for dep in task.deps:
                if dep not in self.tasks:
                    raise ValueError(
                        f"Task {task.id!r} has unknown dependency {dep!r}"
                    )

        self._topo_order: list[str] = self._topological_sort()

    def _topological_sort(self) -> list[str]:
        in_degree: dict[str, int] = {tid: 0 for tid in self.tasks}
        dependents: dict[str, list[str]] = {tid: [] for tid in self.tasks}

        for tid, task in self.tasks.items():
            for dep in task.deps:
                if dep == tid:
                    raise CycleError(f"Self-dependency detected on task {tid!r}")
                in_degree[tid] += 1
                dependents[dep].append(tid)

        queue = sorted(tid for tid, deg in in_degree.items() if deg == 0)
        order: list[str] = []

        while queue:
            curr = queue.pop(0)
            order.append(curr)
            for nxt in dependents[curr]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)
            queue.sort()

        if len(order) != len(self.tasks):
            raise CycleError("Cycle detected in task dependency graph")

        return order

    def critical_path(self) -> tuple[float, list[str]]:
        if not self._topo_order:
            return (0.0, [])

        best_weight: dict[str, float] = {}
        best_path: dict[str, list[str]] = {}

        for tid in self._topo_order:
            task = self.tasks[tid]
            if not task.deps:
                best_weight[tid] = float(task.duration_hint)
                best_path[tid] = [tid]
            else:
                chosen_w = -1.0
                chosen_p: list[str] = []
                for dep in task.deps:
                    cand_w = best_weight[dep] + float(task.duration_hint)
                    cand_p = best_path[dep] + [tid]
                    if not chosen_p:
                        chosen_w, chosen_p = cand_w, cand_p
                    elif cand_w - chosen_w > 1e-12:
                        chosen_w, chosen_p = cand_w, cand_p
                    elif abs(cand_w - chosen_w) <= 1e-12 and cand_p < chosen_p:
                        chosen_w, chosen_p = cand_w, cand_p
                best_weight[tid] = chosen_w
                best_path[tid] = chosen_p

        global_w = -1.0
        global_p: list[str] = []
        for tid in self._topo_order:
            w = best_weight[tid]
            p = best_path[tid]
            if not global_p:
                global_w, global_p = w, p
            elif w - global_w > 1e-12:
                global_w, global_p = w, p
            elif abs(w - global_w) <= 1e-12 and p < global_p:
                global_w, global_p = w, p

        return (global_w, global_p)

    def _execute_task(
        self,
        task: TaskSpec,
        executor: Callable[[str, int, dict[str, Any]], Any],
        upstream_outputs: dict[str, Any],
        initial_attempt: int,
    ) -> tuple[bool, Any, int, str | None, list[float]]:
        attempt = initial_attempt
        backoffs: list[float] = []
        last_error: str | None = None

        while True:
            attempt += 1
            try:
                result = executor(task.id, attempt, upstream_outputs)
                return (True, result, attempt, None, backoffs)
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt <= task.max_retries:
                    delay = task.backoff_base * (2 ** (attempt - 1))
                    backoffs.append(delay)
                    if delay > 0:
                        time.sleep(delay)
                else:
                    return (False, None, attempt, last_error, backoffs)

    def run(
        self,
        executor: Callable[[str, int, dict[str, Any]], Any],
        *,
        checkpoint: dict[str, Any] | None = None,
        stop_after_completed: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        if stop_after_completed is not None and stop_after_completed < 1:
            raise ValueError("stop_after_completed must be >= 1")

        all_res_keys = set(self.capacity.keys())
        for task in self.tasks.values():
            all_res_keys.update(task.resources.keys())

        if checkpoint is not None:
            states: dict[str, str] = {
                tid: checkpoint["states"].get(tid, RunState.PENDING.value)
                for tid in self.tasks
            }
            for tid, st in states.items():
                if st == RunState.RUNNING.value:
                    states[tid] = RunState.PENDING.value
            outputs: dict[str, Any] = copy.deepcopy(checkpoint.get("outputs", {}))
            attempts: dict[str, int] = {
                tid: int(checkpoint.get("attempts", {}).get(tid, 0))
                for tid in self.tasks
            }
            errors: dict[str, str] = dict(checkpoint.get("errors", {}))
            backoff_log: dict[str, list[float]] = {
                tid: list(checkpoint.get("backoff_log", {}).get(tid, []))
                for tid in self.tasks
            }
            peak_usage: dict[str, int] = {
                res: int(checkpoint.get("peak_usage", {}).get(res, 0))
                for res in all_res_keys
            }
            peak_usage["parallelism"] = int(
                checkpoint.get("peak_usage", {}).get("parallelism", 0)
            )
        else:
            states = {tid: RunState.PENDING.value for tid in self.tasks}
            outputs = {}
            attempts = {tid: 0 for tid in self.tasks}
            errors = {}
            backoff_log = {tid: [] for tid in self.tasks}
            peak_usage = {res: 0 for res in all_res_keys}
            peak_usage["parallelism"] = 0

        current_usage: dict[str, int] = {res: 0 for res in all_res_keys}
        current_parallelism = 0
        executed_this_run = 0
        paused = False

        active_futures: dict[concurrent.futures.Future[Any], str] = {}

        def can_fit(task: TaskSpec) -> bool:
            if current_parallelism + 1 > self.max_parallelism:
                return False
            for res, req in task.resources.items():
                if current_usage.get(res, 0) + req > self.capacity.get(res, 0):
                    return False
            return True

        def allocate(task: TaskSpec) -> None:
            nonlocal current_parallelism
            current_parallelism += 1
            if current_parallelism > peak_usage["parallelism"]:
                peak_usage["parallelism"] = current_parallelism
            for res, req in task.resources.items():
                current_usage[res] = current_usage.get(res, 0) + req
                if current_usage[res] > peak_usage[res]:
                    peak_usage[res] = current_usage[res]

        def release(task: TaskSpec) -> None:
            nonlocal current_parallelism
            current_parallelism -= 1
            for res, req in task.resources.items():
                current_usage[res] = current_usage.get(res, 0) - req

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=self.max_parallelism
        ) as pool:
            while True:
                is_cancelled = cancel_event is not None and cancel_event.is_set()

                if is_cancelled:
                    for tid, st in list(states.items()):
                        if st == RunState.PENDING.value:
                            if self.tasks[tid].trigger_rule != "all_done":
                                states[tid] = RunState.CANCELLED.value

                # Evaluate trigger rules for PENDING tasks whose deps are all terminal
                ready_tasks: list[str] = []
                for tid in sorted(self.tasks.keys()):
                    if states[tid] != RunState.PENDING.value:
                        continue
                    task = self.tasks[tid]
                    dep_states = [states[d] for d in task.deps]
                    if not all(ds in _TERMINAL_STATES for ds in dep_states):
                        continue

                    if task.trigger_rule == "all_success":
                        if all(ds == RunState.SUCCESS.value for ds in dep_states):
                            if not is_cancelled:
                                ready_tasks.append(tid)
                            else:
                                states[tid] = RunState.CANCELLED.value
                        else:
                            states[tid] = RunState.SKIPPED.value
                    elif task.trigger_rule == "one_failed":
                        if any(ds == RunState.FAILED.value for ds in dep_states):
                            if not is_cancelled:
                                ready_tasks.append(tid)
                            else:
                                states[tid] = RunState.CANCELLED.value
                        else:
                            states[tid] = RunState.SKIPPED.value
                    elif task.trigger_rule == "all_done":
                        ready_tasks.append(tid)

                # Dispatch ready tasks in deterministic lexicographical order
                if not paused:
                    for tid in ready_tasks:
                        if (
                            stop_after_completed is not None
                            and executed_this_run + len(active_futures)
                            >= stop_after_completed
                        ):
                            paused = True
                            break
                        task = self.tasks[tid]
                        if can_fit(task):
                            allocate(task)
                            states[tid] = RunState.RUNNING.value
                            upstream = {
                                dep: outputs[dep]
                                for dep in task.deps
                                if states[dep] == RunState.SUCCESS.value
                                and dep in outputs
                            }
                            fut = pool.submit(
                                self._execute_task,
                                task,
                                executor,
                                upstream,
                                attempts[tid],
                            )
                            active_futures[fut] = tid

                # Check if all tasks are terminal
                if not active_futures:
                    if all(st in _TERMINAL_STATES for st in states.values()):
                        break
                    if paused:
                        break
                    # If not cancelled and no active futures, loop again in case
                    # trigger rules just marked something SKIPPED/CANCELLED
                    if not any(
                        states[tid] == RunState.PENDING.value
                        and all(
                            states[d] in _TERMINAL_STATES
                            for d in self.tasks[tid].deps
                        )
                        for tid in self.tasks
                    ):
                        break
                    continue

                done, _ = concurrent.futures.wait(
                    active_futures.keys(),
                    timeout=0.02,
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )

                for fut in done:
                    tid = active_futures.pop(fut)
                    task = self.tasks[tid]
                    release(task)
                    success, result, final_attempt, err_msg, backoffs = fut.result()
                    attempts[tid] = final_attempt
                    if backoffs:
                        backoff_log[tid].extend(backoffs)
                    if success:
                        states[tid] = RunState.SUCCESS.value
                        outputs[tid] = result
                    else:
                        states[tid] = RunState.FAILED.value
                        if err_msg is not None:
                            errors[tid] = err_msg
                    executed_this_run += 1
                    if (
                        stop_after_completed is not None
                        and executed_this_run >= stop_after_completed
                    ):
                        paused = True

        all_terminal = all(st in _TERMINAL_STATES for st in states.values())
        checkpoint_data: dict[str, Any] = {
            "states": dict(states),
            "outputs": copy.deepcopy(outputs),
            "attempts": dict(attempts),
            "errors": dict(errors),
            "backoff_log": {k: list(v) for k, v in backoff_log.items()},
            "peak_usage": dict(peak_usage),
        }

        return {
            "states": states,
            "outputs": outputs,
            "attempts": attempts,
            "errors": errors,
            "backoff_log": backoff_log,
            "peak_usage": peak_usage,
            "completed": all_terminal,
            "checkpoint": checkpoint_data,
        }
