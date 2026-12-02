from __future__ import annotations

import copy
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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


TERMINAL_STATES: frozenset[RunState] = frozenset(
    {
        RunState.SUCCESS,
        RunState.FAILED,
        RunState.SKIPPED,
        RunState.CANCELLED,
    }
)

VALID_TRIGGER_RULES: frozenset[str] = frozenset(
    {
        "all_success",
        "one_failed",
        "all_done",
    }
)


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
                f"Invalid trigger_rule {self.trigger_rule!r}; must be one of {sorted(VALID_TRIGGER_RULES)}."
            )
        if isinstance(self.max_retries, bool) or not isinstance(self.max_retries, int) or self.max_retries < 0:
            raise ValueError("max_retries must be a non-negative integer.")
        if isinstance(self.backoff_base, bool) or not isinstance(self.backoff_base, (int, float)) or self.backoff_base < 0:
            raise ValueError("backoff_base must be a non-negative number.")
        if isinstance(self.duration_hint, bool) or not isinstance(self.duration_hint, (int, float)) or self.duration_hint < 0:
            raise ValueError("duration_hint must be a non-negative number.")
        if not isinstance(self.deps, list):
            raise ValueError("deps must be a list of task ids.")
        if not isinstance(self.resources, dict):
            raise ValueError("resources must be a dictionary.")
        for res_name, amount in self.resources.items():
            if not isinstance(res_name, str) or not res_name:
                raise ValueError("Resource dimension names must be non-empty strings.")
            if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
                raise ValueError(f"Resource requirement for {res_name!r} must be >= 0.")


class DAGScheduler:
    def __init__(
        self,
        tasks: list[TaskSpec],
        capacity: dict[str, int],
        max_parallelism: int = 4,
    ) -> None:
        if isinstance(max_parallelism, bool) or not isinstance(max_parallelism, int) or max_parallelism < 1:
            raise ValueError("max_parallelism must be an integer >= 1.")
        if not isinstance(capacity, dict):
            raise ValueError("capacity must be a dictionary.")
        for res_name, cap_val in capacity.items():
            if not isinstance(res_name, str) or not res_name:
                raise ValueError("Capacity dimension names must be non-empty strings.")
            if isinstance(cap_val, bool) or not isinstance(cap_val, int) or cap_val < 0:
                raise ValueError(f"Capacity for {res_name!r} must be >= 0.")

        self._max_parallelism: int = max_parallelism
        self._capacity: dict[str, int] = dict(capacity)
        self._tasks: dict[str, TaskSpec] = {}

        for spec in tasks:
            if not isinstance(spec, TaskSpec):
                raise ValueError("All elements in tasks must be TaskSpec instances.")
            if spec.id in self._tasks:
                raise ValueError(f"Duplicate task id: {spec.id!r}")
            # Normalize unique deps while preserving order
            dedup_deps: list[str] = list(dict.fromkeys(spec.deps))
            copied_spec = TaskSpec(
                id=spec.id,
                deps=dedup_deps,
                resources=dict(spec.resources),
                trigger_rule=spec.trigger_rule,
                max_retries=spec.max_retries,
                backoff_base=float(spec.backoff_base),
                duration_hint=float(spec.duration_hint),
            )
            self._tasks[spec.id] = copied_spec

        # Validate dependencies exist and resource feasibility
        all_dims: set[str] = set(self._capacity.keys())
        for task_id, spec in self._tasks.items():
            for dep in spec.deps:
                if dep not in self._tasks:
                    raise ValueError(f"Task {task_id!r} has unknown dependency {dep!r}.")
                if dep == task_id:
                    raise CycleError(f"Self-dependency cycle detected on task {task_id!r}.")
            for res_name, req in spec.resources.items():
                all_dims.add(res_name)
                avail = self._capacity.get(res_name, 0)
                if req > avail:
                    raise ValueError(
                        f"Task {task_id!r} requires {res_name}={req}, exceeding capacity {avail}."
                    )

        self._resource_dims: tuple[str, ...] = tuple(sorted(all_dims))
        for dim in self._resource_dims:
            self._capacity.setdefault(dim, 0)

        # Build adjacency and topological sort (Kahn's algorithm)
        self._children: dict[str, list[str]] = {tid: [] for tid in self._tasks}
        in_degree: dict[str, int] = {tid: len(spec.deps) for tid, spec in self._tasks.items()}
        for tid, spec in self._tasks.items():
            for dep in spec.deps:
                self._children[dep].append(tid)
        for tid in self._children:
            self._children[tid].sort()

        ready = sorted([tid for tid, deg in in_degree.items() if deg == 0])
        topo_order: list[str] = []
        while ready:
            curr = ready.pop(0)
            topo_order.append(curr)
            for child in self._children[curr]:
                in_degree[child] -= 1
                if in_degree[child] == 0:
                    ready.append(child)
            ready.sort()

        if len(topo_order) != len(self._tasks):
            raise CycleError("Cycle detected in task dependency graph.")

        self._topo_order: list[str] = topo_order
        self._sorted_task_ids: list[str] = sorted(self._tasks.keys())

    def critical_path(self) -> tuple[float, list[str]]:
        if not self._tasks:
            return (0.0, [])

        eps = 1e-12
        # Compute longest path starting at each node (reverse topological DP)
        # so tie-breaking on full node_id_list lexicographical order is exact.
        best_from: dict[str, tuple[float, list[str]]] = {}

        for u in reversed(self._topo_order):
            u_weight = float(self._tasks[u].duration_hint)
            children = self._children[u]
            if not children:
                best_from[u] = (u_weight, [u])
                continue

            best_sub_weight = -1.0
            best_sub_path: list[str] | None = None
            for v in children:
                v_weight, v_path = best_from[v]
                cand_weight = u_weight + v_weight
                cand_path = [u] + v_path
                if best_sub_path is None:
                    best_sub_weight = cand_weight
                    best_sub_path = cand_path
                else:
                    diff = cand_weight - best_sub_weight
                    if diff > eps:
                        best_sub_weight = cand_weight
                        best_sub_path = cand_path
                    elif abs(diff) <= eps and cand_path < best_sub_path:
                        # Keep deterministic weight or higher precision average
                        best_sub_path = cand_path

            assert best_sub_path is not None
            best_from[u] = (best_sub_weight, best_sub_path)

        global_weight = -1.0
        global_path: list[str] = []
        for u in self._sorted_task_ids:
            w, p = best_from[u]
            if not global_path:
                global_weight = w
                global_path = p
            else:
                diff = w - global_weight
                if diff > eps:
                    global_weight = w
                    global_path = p
                elif abs(diff) <= eps and p < global_path:
                    global_path = p

        # Recompute exact sum from chosen path to avoid float drift
        exact_weight = float(sum(self._tasks[tid].duration_hint for tid in global_path))
        return (exact_weight, global_path)

    def _validate_and_load_checkpoint(
        self, checkpoint: dict[str, Any] | None
    ) -> tuple[
        dict[str, RunState],
        dict[str, Any],
        dict[str, int],
        dict[str, str],
        dict[str, list[float]],
        dict[str, int],
    ]:
        states: dict[str, RunState] = {tid: RunState.PENDING for tid in self._sorted_task_ids}
        outputs: dict[str, Any] = {}
        attempts: dict[str, int] = {tid: 0 for tid in self._sorted_task_ids}
        errors: dict[str, str] = {}
        backoff_log: dict[str, list[float]] = {tid: [] for tid in self._sorted_task_ids}
        peak_usage: dict[str, int] = {dim: 0 for dim in self._resource_dims}
        peak_usage["parallelism"] = 0

        if checkpoint is None:
            return states, outputs, attempts, errors, backoff_log, peak_usage

        if not isinstance(checkpoint, dict):
            raise ValueError("checkpoint must be a dictionary.")

        cp_states = checkpoint.get("states", {})
        cp_outputs = checkpoint.get("outputs", {})
        cp_attempts = checkpoint.get("attempts", {})
        cp_errors = checkpoint.get("errors", {})
        cp_backoff = checkpoint.get("backoff_log", {})
        cp_peak = checkpoint.get("peak_usage", {})

        for tid in self._sorted_task_ids:
            if tid in cp_states:
                raw_st = cp_states[tid]
                st = RunState(raw_st)
                # Any task that was somehow saved as RUNNING should be safely reset to PENDING
                if st == RunState.RUNNING:
                    st = RunState.PENDING
                states[tid] = st
            if tid in cp_attempts:
                attempts[tid] = int(cp_attempts[tid])
            if tid in cp_backoff:
                backoff_log[tid] = [float(x) for x in cp_backoff[tid]]

        for tid, val in cp_outputs.items():
            if tid in self._tasks and states[tid] == RunState.SUCCESS:
                outputs[tid] = copy.deepcopy(val)

        for tid, err in cp_errors.items():
            if tid in self._tasks and states[tid] == RunState.FAILED:
                errors[tid] = str(err)

        if isinstance(cp_peak, dict):
            for k, v in cp_peak.items():
                if k in peak_usage:
                    peak_usage[k] = max(peak_usage[k], int(v))

        return states, outputs, attempts, errors, backoff_log, peak_usage

    def _should_trigger(self, spec: TaskSpec, states: dict[str, RunState]) -> bool:
        rule = spec.trigger_rule
        if rule == "all_success":
            return all(states[dep] == RunState.SUCCESS for dep in spec.deps)
        if rule == "one_failed":
            if not spec.deps:
                return False
            return any(states[dep] == RunState.FAILED for dep in spec.deps)
        if rule == "all_done":
            return True
        raise ValueError(f"Unsupported trigger rule: {rule!r}")

    def _can_fit(self, spec: TaskSpec, current_usage: dict[str, int], running_count: int) -> bool:
        if running_count >= self._max_parallelism:
            return False
        for dim, req in spec.resources.items():
            if current_usage.get(dim, 0) + req > self._capacity.get(dim, 0):
                return False
        return True

    def run(
        self,
        executor: Callable[[str, int, dict[str, Any]], Any],
        *,
        checkpoint: dict[str, Any] | None = None,
        stop_after_completed: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        if stop_after_completed is not None:
            if (
                isinstance(stop_after_completed, bool)
                or not isinstance(stop_after_completed, int)
                or stop_after_completed < 1
            ):
                raise ValueError("stop_after_completed must be a positive integer or None.")

        states, outputs, attempts, errors, backoff_log, peak_usage = (
            self._validate_and_load_checkpoint(checkpoint)
        )

        if not self._tasks:
            snap = {
                "states": {},
                "outputs": {},
                "attempts": {},
                "errors": {},
                "backoff_log": {},
                "peak_usage": dict(peak_usage),
            }
            return {
                "states": {},
                "outputs": {},
                "attempts": {},
                "errors": {},
                "backoff_log": {},
                "peak_usage": dict(peak_usage),
                "completed": True,
                "checkpoint": copy.deepcopy(snap),
            }

        cond = threading.Condition()
        current_usage: dict[str, int] = {dim: 0 for dim in self._resource_dims}
        running_count = 0
        # Tasks waiting for backoff timer before becoming eligible again: task_id -> ready_monotonic_ts
        retry_ready_at: dict[str, float] = {}
        # Number of executed tasks (dispatched to executor and reached terminal state, or dispatched budget)
        dispatched_budget_used = 0
        completed_executions_this_run = 0
        pause_requested = False

        def is_cancelled() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        def allocate_resources(spec: TaskSpec) -> None:
            nonlocal running_count
            running_count += 1
            if running_count > peak_usage["parallelism"]:
                peak_usage["parallelism"] = running_count
            for dim, req in spec.resources.items():
                current_usage[dim] = current_usage.get(dim, 0) + req
                if current_usage[dim] > peak_usage[dim]:
                    peak_usage[dim] = current_usage[dim]

        def release_resources(spec: TaskSpec) -> None:
            nonlocal running_count
            running_count -= 1
            for dim, req in spec.resources.items():
                current_usage[dim] -= req

        def worker_fn(task_id: str, attempt_num: int, upstream_data: dict[str, Any]) -> None:
            nonlocal completed_executions_this_run, pause_requested
            spec = self._tasks[task_id]
            try:
                result = executor(task_id, attempt_num, upstream_data)
                exc: BaseException | None = None
            except BaseException as e:  # noqa: BLE001
                result = None
                exc = e

            with cond:
                release_resources(spec)
                if exc is None:
                    states[task_id] = RunState.SUCCESS
                    outputs[task_id] = result
                    errors.pop(task_id, None)
                    completed_executions_this_run += 1
                    if (
                        stop_after_completed is not None
                        and completed_executions_this_run >= stop_after_completed
                    ):
                        pause_requested = True
                else:
                    # Failed attempt
                    if attempt_num <= spec.max_retries and not is_cancelled():
                        delay = float(spec.backoff_base * (2 ** (attempt_num - 1)))
                        backoff_log[task_id].append(delay)
                        states[task_id] = RunState.PENDING
                        retry_ready_at[task_id] = time.monotonic() + delay
                    else:
                        states[task_id] = RunState.FAILED
                        errors[task_id] = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                        completed_executions_this_run += 1
                        if (
                            stop_after_completed is not None
                            and completed_executions_this_run >= stop_after_completed
                        ):
                            pause_requested = True

                cond.notify_all()

        with ThreadPoolExecutor(max_workers=self._max_parallelism) as pool:
            with cond:
                while True:
                    cancelled = is_cancelled()
                    if stop_after_completed is not None and completed_executions_this_run >= stop_after_completed:
                        pause_requested = True

                    # Step 1: Propagate immediate state transitions (CANCELLED / SKIPPED) to fixed point
                    changed = True
                    while changed:
                        changed = False
                        for tid in self._topo_order:
                            if states[tid] != RunState.PENDING:
                                continue
                            # If task is currently mid-retry backoff and cancellation hits
                            spec = self._tasks[tid]
                            if cancelled and spec.trigger_rule != "all_done":
                                retry_ready_at.pop(tid, None)
                                states[tid] = RunState.CANCELLED
                                changed = True
                                continue

                            # Only evaluate trigger rules if not pausing (or if cancelled for non-all_done handled above)
                            # Wait: if pause_requested is True, we shouldn't advance downstream tasks if we want clean pause,
                            # except waiting for running tasks to finish. Let's avoid mutating new tasks once pause_requested,
                            # unless all tasks are already terminal.
                            if pause_requested:
                                continue

                            if tid in retry_ready_at:
                                continue

                            if all(states[dep] in TERMINAL_STATES for dep in spec.deps):
                                if not self._should_trigger(spec, states):
                                    states[tid] = RunState.SKIPPED
                                    changed = True

                    # Check termination conditions
                    all_terminal = all(st in TERMINAL_STATES for st in states.values())
                    if all_terminal:
                        break

                    if pause_requested and running_count == 0 and not retry_ready_at:
                        break

                    # If pause_requested while some tasks were in retry backoff, let in-flight retries finish or
                    # wait? Note: dispatched_budget_used prevented over-dispatching, so retry_ready_at tasks
                    # are part of the budget if stop_after_completed wasn't reached yet. If pause_requested is True,
                    # completed_executions_this_run already hit stop_after_completed! Any remaining retry_ready_at
                    # tasks haven't completed, we can clear their backoff timer and leave them PENDING for checkpoint.
                    if pause_requested and running_count == 0:
                        retry_ready_at.clear()
                        break

                    # Step 2: Find ready tasks and pack deterministically in task.id lexicographical order
                    now = time.monotonic()
                    earliest_wakeup: float | None = None

                    if not pause_requested:
                        for tid in self._sorted_task_ids:
                            if states[tid] != RunState.PENDING:
                                continue
                            spec = self._tasks[tid]

                            if cancelled and spec.trigger_rule != "all_done":
                                continue

                            if not all(states[dep] in TERMINAL_STATES for dep in spec.deps):
                                continue

                            if not self._should_trigger(spec, states):
                                continue

                            if tid in retry_ready_at:
                                ready_ts = retry_ready_at[tid]
                                if now < ready_ts:
                                    if earliest_wakeup is None or ready_ts < earliest_wakeup:
                                        earliest_wakeup = ready_ts
                                    continue
                                else:
                                    del retry_ready_at[tid]

                            # Enforce stop_after_completed budget so concurrent tasks don't exceed k completions
                            # Note: in-flight tasks (running_count + len(retry_ready_at)) + completed_executions_this_run
                            if stop_after_completed is not None:
                                in_flight_logical = running_count + len(retry_ready_at)
                                if completed_executions_this_run + in_flight_logical >= stop_after_completed:
                                    break

                            if self._can_fit(spec, current_usage, running_count):
                                states[tid] = RunState.RUNNING
                                attempts[tid] += 1
                                attempt_num = attempts[tid]
                                allocate_resources(spec)
                                upstream_outputs = {
                                    dep: outputs[dep]
                                    for dep in spec.deps
                                    if states[dep] == RunState.SUCCESS and dep in outputs
                                }
                                dispatched_budget_used += 1
                                pool.submit(worker_fn, tid, attempt_num, upstream_outputs)

                    # Re-check if everything finished without needing to wait
                    if all(st in TERMINAL_STATES for st in states.values()):
                        break
                    if pause_requested and running_count == 0:
                        retry_ready_at.clear()
                        break

                    # Step 3: Wait for task completion, backoff expiry, or external cancel_event
                    wait_timeout: float = 0.005
                    if earliest_wakeup is not None:
                        rem = max(0.0, earliest_wakeup - time.monotonic())
                        if cancel_event is not None:
                            wait_timeout = min(rem, 0.005)
                        else:
                            wait_timeout = rem
                    elif cancel_event is None:
                        wait_timeout = 0.05

                    cond.wait(timeout=wait_timeout)

        all_done_now = all(st in TERMINAL_STATES for st in states.values())
        serialized_states = {tid: states[tid].value for tid in self._sorted_task_ids}
        checkpoint_data: dict[str, Any] = {
            "states": dict(serialized_states),
            "outputs": copy.deepcopy(outputs),
            "attempts": dict(attempts),
            "errors": dict(errors),
            "backoff_log": {tid: list(backoff_log[tid]) for tid in self._sorted_task_ids},
            "peak_usage": dict(peak_usage),
        }

        return {
            "states": serialized_states,
            "outputs": outputs,
            "attempts": attempts,
            "errors": errors,
            "backoff_log": backoff_log,
            "peak_usage": peak_usage,
            "completed": all_done_now,
            "checkpoint": checkpoint_data,
        }
