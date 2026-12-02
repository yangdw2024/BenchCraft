import json
import math
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable


class CycleError(ValueError):
    """Raised when the task dependency graph contains a cycle."""
    pass


class RunState(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"


@dataclass
class TaskSpec:
    id: str
    deps: list[str] = field(default_factory=list)
    resources: dict[str, int] = field(default_factory=lambda: {"cpu": 1, "mem_mb": 128, "gpu": 0})
    trigger_rule: str = "all_success"  # "all_success" | "one_failed" | "all_done"
    max_retries: int = 0
    backoff_base: float = 0.01
    duration_hint: float = 1.0

    def __post_init__(self):
        if not self.id or not isinstance(self.id, str):
            raise ValueError("Task id must be a non-empty string.")
        if self.trigger_rule not in {"all_success", "one_failed", "all_done"}:
            raise ValueError(f"Invalid trigger_rule: {self.trigger_rule}")
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if self.backoff_base < 0:
            raise ValueError("backoff_base must be >= 0")
        if self.duration_hint < 0:
            raise ValueError("duration_hint must be >= 0")
        for res, val in self.resources.items():
            if val < 0:
                raise ValueError(f"Resource {res} requirement must be >= 0")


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
                raise ValueError(f"Resource capacity for {res} must be >= 0")

        self.tasks: dict[str, TaskSpec] = {}
        task_ids = set()
        for t in tasks:
            if t.id in task_ids:
                raise ValueError(f"Duplicate task id: {t.id}")
            task_ids.add(t.id)
            self.tasks[t.id] = t

        # Validate dependencies and resource limits
        for t in tasks:
            for dep in t.deps:
                if dep not in task_ids:
                    raise ValueError(f"Task {t.id} depends on unknown task {dep}")
            for res, val in t.resources.items():
                cap = capacity.get(res, 0)
                if val > cap:
                    raise ValueError(f"Task {t.id} requires {res}={val}, which exceeds capacity {cap}")

        self.capacity = dict(capacity)
        self.max_parallelism = max_parallelism

        self._check_cycles()

    def _check_cycles(self) -> None:
        # DFS cycle detection
        visited = {}  # 0: unvisited, 1: visiting, 2: visited

        def visit(node_id: str):
            state = visited.get(node_id, 0)
            if state == 1:
                raise CycleError(f"Cycle detected involving task {node_id}")
            if state == 2:
                return
            visited[node_id] = 1
            for dep in self.tasks[node_id].deps:
                visit(dep)
            visited[node_id] = 2

        for tid in self.tasks:
            if visited.get(tid, 0) == 0:
                visit(tid)

    def critical_path(self) -> tuple[float, list[str]]:
        if not self.tasks:
            return 0.0, []

        # Build adjacency list: each edge points from dependency to dependent task
        # To find longest path, we can use memoized DFS or topological DP.
        memo_weight: dict[str, float] = {}
        memo_path: dict[str, list[str]] = {}

        def get_longest(node_id: str) -> tuple[float, list[str]]:
            if node_id in memo_weight:
                return memo_weight[node_id], memo_path[node_id]

            task = self.tasks[node_id]
            # Find all tasks that depend on node_id (children in DAG)
            # Actually, standard critical path: cost of node is duration_hint.
            # Path weight = sum of duration_hints along the path.
            # Let's define longest path ending at node_id, or starting at node_id.
            # Usually, critical path is a path from any entry to any exit.
            # Let's compute for each node: max path weight starting from this node.
            pass

        # Alternatively, compute for all nodes:
        # longest path starting from node:
        # weight(u) = duration[u] + max({weight(v) for v in children} union {0})
        # Let's find children first:
        children: dict[str, list[str]] = {tid: [] for tid in self.tasks}
        for tid, t in self.tasks.items():
            for d in t.deps:
                children[d].append(tid)

        memo_start_weight: dict[str, float] = {}
        memo_start_path: dict[str, list[str]] = {}

        def dfs_start(u: str) -> tuple[float, list[str]]:
            if u in memo_start_weight:
                return memo_start_weight[u], memo_start_path[u]

            max_sub_w = 0.0
            best_sub_path: list[str] = []
            
            # Sort children by ID for deterministic tie-breaking
            sorted_children = sorted(children[u])
            for v in sorted_children:
                w, p = dfs_start(v)
                if w > max_sub_w:
                    max_sub_w = w
                    best_sub_path = p
                elif math.isclose(w, max_sub_w, rel_tol=1e-12, abs_tol=1e-12):
                    if p and (not best_sub_path or p < best_sub_path):
                        max_sub_w = w
                        best_sub_path = p

            total_w = self.tasks[u].duration_hint + max_sub_w
            path = [u] + best_sub_path
            memo_start_weight[u] = total_w
            memo_start_path[u] = path
            return total_w, path

        # Find max over all roots (nodes with no deps, or all nodes)
        overall_max_w = -1.0
        overall_best_path: list[str] = []

        # Sort all task IDs to ensure deterministic iteration order
        all_ids = sorted(self.tasks.keys())
        for tid in all_ids:
            w, p = dfs_start(tid)
            if w > overall_max_w:
                overall_max_w = w
                overall_best_path = p
            elif math.isclose(w, overall_max_w, rel_tol=1e-12, abs_tol=1e-12):
                if overall_best_path and p < overall_best_path:
                    overall_max_w = w
                    overall_best_path = p

        return overall_max_w, overall_best_path

    def run(
        self,
        executor: Callable[[str, int, dict[str, Any]], Any],
        *,
        checkpoint: dict[str, Any] | None = None,
        stop_after_completed: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        states: dict[str, str] = {tid: RunState.PENDING.value for tid in self.tasks}
        outputs: dict[str, Any] = {}
        attempts: dict[str, int] = {tid: 0 for tid in self.tasks}
        errors: dict[str, str] = {}
        backoff_log: dict[str, list[float]] = {tid: [] for tid in self.tasks}
        
        peak_usage = {"parallelism": 0}
        for res in self.capacity:
            peak_usage[res] = 0

        completed_count = 0

        # Restore from checkpoint if provided
        if checkpoint:
            # Deep copy or use as is safely
            states = dict(checkpoint.get("states", states))
            outputs = dict(checkpoint.get("outputs", outputs))
            attempts = dict(checkpoint.get("attempts", attempts))
            errors = dict(checkpoint.get("errors", errors))
            backoff_log = {k: list(v) for k, v in checkpoint.get("backoff_log", backoff_log).items()}
            completed_count = int(checkpoint.get("completed_count", 0))

        # Identify terminal states
        terminal_states = {RunState.SUCCESS.value, RunState.FAILED.value, RunState.SKIPPED.value, RunState.CANCELLED.value}

        lock = threading.Lock()
        current_parallelism = 0
        current_resources = {res: 0 for res in self.capacity}

        def update_peak_usage():
            nonlocal peak_usage, current_parallelism, current_resources
            if current_parallelism > peak_usage["parallelism"]:
                peak_usage["parallelism"] = current_parallelism
            for res, val in current_resources.items():
                if val > peak_usage[res]:
                    peak_usage[res] = val

        # Evaluate trigger rules and dependencies
        def check_task_readiness(tid: str) -> tuple[bool, str | None]:
            """Returns (is_ready, target_state_if_skipped_or_triggered)"""
            t = self.tasks[tid]
            if states[tid] != RunState.PENDING.value:
                return False, None

            # Check if all deps are in terminal states
            all_deps_terminal = True
            for d in t.deps:
                if states[d] not in terminal_states:
                    all_deps_terminal = False
                    break

            if not all_deps_terminal:
                return False, None

            # If cancelled, handle non-all_done immediately
            if cancel_event and cancel_event.is_set():
                if t.trigger_rule != "all_done":
                    return True, RunState.CANCELLED.value

            # Evaluate trigger rules
            if t.trigger_rule == "all_success":
                # All deps must be SUCCESS
                if all(states[d] == RunState.SUCCESS.value for d in t.deps):
                    return True, RunState.RUNNING.value
                else:
                    return True, RunState.SKIPPED.value
            elif t.trigger_rule == "one_failed":
                # At least one dep FAILED, and all deps terminal
                if any(states[d] == RunState.FAILED.value for d in t.deps):
                    return True, RunState.RUNNING.value
                else:
                    return True, RunState.SKIPPED.value
            elif t.trigger_rule == "all_done":
                # Unconditional once all deps terminal (unless cancelled and not even started, but all_done runs even on cancel if deps met)
                return True, RunState.RUNNING.value

            return False, None

        # Build execution loop
        active_threads: list[threading.Thread] = []
        execution_stopped = False

        def run_task_worker(tid: str):
            nonlocal completed_count, current_parallelism, current_resources
            t = self.tasks[tid]
            
            try:
                while True:
                    # Check cancellation before starting attempt
                    if cancel_event and cancel_event.is_set():
                        with lock:
                            states[tid] = RunState.CANCELLED.value
                            completed_count += 1
                        return

                    attempt_num = attempts[tid] + 1
                    attempts[tid] = attempt_num

                    # Gather upstream outputs
                    up_outs = {}
                    for d in t.deps:
                        if states[d] == RunState.SUCCESS.value and d in outputs:
                            up_outs[d] = outputs[d]

                    # Execute
                    success = False
                    res_val: Any = None
                    err_msg = ""
                    try:
                        res_val = executor(tid, attempt_num, up_outs)
                        success = True
                    except Exception as e:
                        err_msg = str(e)

                    if success:
                        with lock:
                            states[tid] = RunState.SUCCESS.value
                            outputs[tid] = res_val
                            completed_count += 1
                        break
                    else:
                        if attempt_num <= t.max_retries:
                            backoff = t.backoff_base * (2 ** (attempt_num - 1))
                            with lock:
                                backoff_log[tid].append(backoff)
                            time.sleep(backoff)
                        else:
                            with lock:
                                states[tid] = RunState.FAILED.value
                                errors[tid] = err_msg
                                completed_count += 1
                            break
            finally:
                # Release resources and parallelism
                with lock:
                    current_parallelism -= 1
                    for res, val in t.resources.items():
                        current_resources[res] -= val

        # Main scheduler loop
        while True:
            with lock:
                if stop_after_completed is not None and completed_count >= stop_after_completed:
                    execution_stopped = True
                    break

                # Check if all tasks are in terminal states
                all_terminal = all(states[tid] in terminal_states for tid in self.tasks)
                if all_terminal and current_parallelism == 0:
                    break

                # If cancelled and no running tasks, cancel remaining PENDING tasks that are not all_done or whose deps aren't met
                if cancel_event and cancel_event.is_set():
                    for tid in sorted(self.tasks.keys()):
                        if states[tid] == RunState.PENDING.value:
                            t = self.tasks[tid]
                            all_deps_terminal = all(states[d] in terminal_states for d in t.deps)
                            if all_deps_terminal:
                                if t.trigger_rule == "all_done":
                                    pass # will be picked up by normal flow
                                else:
                                    states[tid] = RunState.CANCELLED.value
                                    completed_count += 1

                # Scan all PENDING tasks and dispatch runnable ones
                pending_tids = sorted([tid for tid in self.tasks if states[tid] == RunState.PENDING.value])
                
                dispatched_any = False
                for tid in pending_tids:
                    is_ready, target_state = check_task_readiness(tid)
                    if not is_ready:
                        continue

                    if target_state in {RunState.SKIPPED.value, RunState.CANCELLED.value}:
                        states[tid] = target_state
                        completed_count += 1
                        dispatched_any = True
                        continue

                    if target_state == RunState.RUNNING.value:
                        # Check resources and parallelism
                        t = self.tasks[tid]
                        if current_parallelism >= self.max_parallelism:
                            continue
                        
                        # Check capacity
                        can_fit = True
                        for res, req in t.resources.items():
                            if current_resources.get(res, 0) + req > self.capacity.get(res, 0):
                                can_fit = False
                                break
                        
                        if not can_fit:
                            continue

                        # Acquire resources & parallelism
                        states[tid] = RunState.RUNNING.value
                        current_parallelism += 1
                        for res, req in t.resources.items():
                            current_resources[res] += req
                        update_peak_usage()

                        dispatched_any = True

                        # Start worker thread
                        th = threading.Thread(target=run_task_worker, args=(tid,), daemon=True)
                        active_threads.append(th)
                        th.start()

            # If no tasks were dispatched and no tasks are running, and not all terminal, check if deadlock / wait a bit
            if not dispatched_any:
                if all(states[tid] in terminal_states for tid in self.tasks) and current_parallelism == 0:
                    break
                if cancel_event and cancel_event.is_set() and current_parallelism == 0:
                    # Mark any remaining PENDING as CANCELLED
                    with lock:
                        for tid in self.tasks:
                            if states[tid] == RunState.PENDING.value:
                                states[tid] = RunState.CANCELLED.value
                                completed_count += 1
                    break
                time.sleep(0.005)

        # Wait for active threads if we stopped early due to stop_after_completed, or let them finish if naturally done.
        # Wait, if stop_after_completed is hit, we should return control, but currently running threads continue or we let them finish?
        # The prompt says: "在本轮 run() 完成 k 个任务执行后安全暂停，返回 completed=False 与 JSON 可序列化的 checkpoint 字典。"
        # Note: "完成 k 个任务执行" -> completed_count reaches k. Any currently running tasks can either be awaited or left. Usually, we wait for current batch or just snapshot. To be safe and clean, let's join threads if we want, or snapshot current state. Since checkpointing requires JSON serializability, outputs must be serializable or at least we store what we have.

        # Construct checkpoint snapshot
        checkpoint_dict = {
            "states": states,
            "outputs": outputs,
            "attempts": attempts,
            "errors": errors,
            "backoff_log": backoff_log,
            "completed_count": completed_count,
        }

        completed_flag = all(states[tid] in terminal_states for tid in self.tasks)

        return {
            "states": states,
            "outputs": outputs,
            "attempts": attempts,
            "errors": errors,
            "backoff_log": backoff_log,
            "peak_usage": peak_usage,
            "completed": completed_flag,
            "checkpoint": checkpoint_dict,
        }
