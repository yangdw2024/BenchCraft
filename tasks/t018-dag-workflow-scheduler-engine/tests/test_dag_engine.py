import ast
import inspect
import json
import sys
import threading
import time

import pytest

import dag_engine
from dag_engine import CycleError, DAGScheduler, RunState, TaskSpec


def test_01_zero_third_party_imports():
    tree = ast.parse(inspect.getsource(dag_engine))
    stdlib = sys.stdlib_module_names | {"__future__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root in stdlib, f"Non-stdlib import forbidden: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            assert root in stdlib, f"Non-stdlib from-import forbidden: {node.module}"


def test_02_cycle_detection_direct_and_indirect():
    cap = {"cpu": 4, "mem_mb": 1024, "gpu": 0}
    with pytest.raises(CycleError):
        DAGScheduler([TaskSpec("a", deps=["a"])], cap)

    with pytest.raises(CycleError):
        DAGScheduler(
            [
                TaskSpec("a", deps=["c"]),
                TaskSpec("b", deps=["a"]),
                TaskSpec("c", deps=["b"]),
            ],
            cap,
        )
    assert issubclass(CycleError, ValueError)


def test_03_unknown_dep_and_duplicate_id_rejected():
    cap = {"cpu": 4, "mem_mb": 1024, "gpu": 0}
    with pytest.raises(ValueError):
        DAGScheduler([TaskSpec("a", deps=["ghost"])], cap)

    with pytest.raises(ValueError):
        DAGScheduler([TaskSpec("dup"), TaskSpec("dup")], cap)


def test_04_oversubscribed_task_rejected():
    cap = {"cpu": 4, "mem_mb": 512, "gpu": 1}
    with pytest.raises(ValueError):
        DAGScheduler(
            [TaskSpec("heavy_gpu", resources={"cpu": 1, "mem_mb": 128, "gpu": 2})],
            cap,
        )
    with pytest.raises(ValueError):
        DAGScheduler(
            [TaskSpec("needs_tpu", resources={"cpu": 1, "mem_mb": 128, "tpu": 1})],
            cap,
        )


def test_05_linear_chain_passes_upstream_outputs():
    tasks = [
        TaskSpec("step1"),
        TaskSpec("step2", deps=["step1"]),
        TaskSpec("step3", deps=["step2"]),
    ]
    sched = DAGScheduler(tasks, {"cpu": 2, "mem_mb": 512, "gpu": 0})

    def exec_fn(tid, attempt, upstream):
        if tid == "step1":
            return 10
        if tid == "step2":
            return upstream["step1"] * 3
        return upstream["step2"] + 5

    res = sched.run(exec_fn)
    assert res["completed"] is True
    assert res["states"] == {"step1": "SUCCESS", "step2": "SUCCESS", "step3": "SUCCESS"}
    assert res["outputs"] == {"step1": 10, "step2": 30, "step3": 35}


def test_06_diamond_dag_fanout_and_join():
    tasks = [
        TaskSpec("root"),
        TaskSpec("left", deps=["root"]),
        TaskSpec("right", deps=["root"]),
        TaskSpec("join", deps=["left", "right"]),
    ]
    sched = DAGScheduler(tasks, {"cpu": 4, "mem_mb": 1024, "gpu": 0}, max_parallelism=4)

    def exec_fn(tid, attempt, upstream):
        if tid == "root":
            return 2
        if tid == "left":
            time.sleep(0.01)
            return upstream["root"] + 10
        if tid == "right":
            time.sleep(0.01)
            return upstream["root"] * 10
        return upstream["left"] + upstream["right"]

    res = sched.run(exec_fn)
    assert res["outputs"]["join"] == 32
    assert res["peak_usage"]["parallelism"] == 2


def test_07_max_parallelism_enforced_under_load():
    tasks = [TaskSpec(f"t{i}", resources={"cpu": 1, "mem_mb": 64, "gpu": 0}) for i in range(6)]
    sched = DAGScheduler(tasks, {"cpu": 16, "mem_mb": 4096, "gpu": 0}, max_parallelism=2)

    lock = threading.Lock()
    active = 0
    observed_peak = 0

    def exec_fn(tid, attempt, upstream):
        nonlocal active, observed_peak
        with lock:
            active += 1
            observed_peak = max(observed_peak, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return tid

    res = sched.run(exec_fn)
    assert res["completed"] is True
    assert observed_peak == 2
    assert res["peak_usage"]["parallelism"] <= 2


def test_08_multi_resource_bin_packing_never_oversubscribes():
    cap = {"cpu": 4, "mem_mb": 1024, "gpu": 1}
    tasks = [
        TaskSpec("g1", resources={"cpu": 2, "mem_mb": 512, "gpu": 1}),
        TaskSpec("g2", resources={"cpu": 2, "mem_mb": 512, "gpu": 1}),
        TaskSpec("c1", resources={"cpu": 2, "mem_mb": 256, "gpu": 0}),
        TaskSpec("c2", resources={"cpu": 2, "mem_mb": 256, "gpu": 0}),
        TaskSpec("m1", resources={"cpu": 1, "mem_mb": 768, "gpu": 0}),
    ]
    res_map = {t.id: t.resources for t in tasks}
    sched = DAGScheduler(tasks, cap, max_parallelism=5)

    lock = threading.Lock()
    cur = {"cpu": 0, "mem_mb": 0, "gpu": 0, "n": 0}
    peaks = {"cpu": 0, "mem_mb": 0, "gpu": 0, "n": 0}

    def exec_fn(tid, attempt, upstream):
        r = res_map[tid]
        with lock:
            cur["n"] += 1
            for k in ("cpu", "mem_mb", "gpu"):
                cur[k] += r[k]
                peaks[k] = max(peaks[k], cur[k])
            peaks["n"] = max(peaks["n"], cur["n"])
        time.sleep(0.025)
        with lock:
            cur["n"] -= 1
            for k in ("cpu", "mem_mb", "gpu"):
                cur[k] -= r[k]
        return True

    res = sched.run(exec_fn)
    assert res["completed"] is True
    assert peaks["cpu"] <= cap["cpu"]
    assert peaks["mem_mb"] <= cap["mem_mb"]
    assert peaks["gpu"] <= cap["gpu"]
    assert peaks["n"] >= 2


def test_09_all_success_failure_cascades_to_skipped():
    tasks = [
        TaskSpec("a"),
        TaskSpec("b", deps=["a"], trigger_rule="all_success"),
        TaskSpec("c", deps=["b"], trigger_rule="all_success"),
    ]
    sched = DAGScheduler(tasks, {"cpu": 2, "mem_mb": 512, "gpu": 0})
    ran = []

    def exec_fn(tid, attempt, upstream):
        ran.append(tid)
        if tid == "a":
            raise RuntimeError("upstream failed")
        return "ok"

    res = sched.run(exec_fn)
    assert ran == ["a"]
    assert res["states"] == {"a": "FAILED", "b": "SKIPPED", "c": "SKIPPED"}
    assert res["attempts"] == {"a": 1, "b": 0, "c": 0}


def test_10_one_failed_fallback_runs_on_upstream_failure():
    tasks = [
        TaskSpec("primary"),
        TaskSpec("fallback", deps=["primary"], trigger_rule="one_failed"),
    ]
    cap = {"cpu": 2, "mem_mb": 512, "gpu": 0}

    sched_fail = DAGScheduler(tasks, cap)
    res_fail = sched_fail.run(
        lambda tid, att, up: (_ for _ in ()).throw(ValueError("bad")) if tid == "primary" else "recovered"
    )
    assert res_fail["states"] == {"primary": "FAILED", "fallback": "SUCCESS"}
    assert res_fail["outputs"]["fallback"] == "recovered"

    sched_ok = DAGScheduler(tasks, cap)
    res_ok = sched_ok.run(lambda tid, att, up: "primary_ok")
    assert res_ok["states"] == {"primary": "SUCCESS", "fallback": "SKIPPED"}


def test_11_all_done_cleanup_always_runs():
    tasks = [
        TaskSpec("fetch"),
        TaskSpec("transform", deps=["fetch"], trigger_rule="all_success"),
        TaskSpec("cleanup", deps=["fetch", "transform"], trigger_rule="all_done"),
    ]
    sched = DAGScheduler(tasks, {"cpu": 2, "mem_mb": 512, "gpu": 0})

    def exec_fn(tid, attempt, upstream):
        if tid == "fetch":
            raise ConnectionError("offline")
        return f"done:{tid}"

    res = sched.run(exec_fn)
    assert res["states"] == {
        "fetch": "FAILED",
        "transform": "SKIPPED",
        "cleanup": "SUCCESS",
    }
    assert res["outputs"]["cleanup"] == "done:cleanup"


def test_12_retry_recovery_and_backoff_schedule():
    tasks = [TaskSpec("flaky", max_retries=3, backoff_base=0.005)]
    sched = DAGScheduler(tasks, {"cpu": 2, "mem_mb": 512, "gpu": 0})

    def exec_fn(tid, attempt, upstream):
        if attempt < 3:
            raise TimeoutError(f"try {attempt} failed")
        return f"succeeded_on_{attempt}"

    res = sched.run(exec_fn)
    assert res["states"]["flaky"] == "SUCCESS"
    assert res["attempts"]["flaky"] == 3
    assert res["outputs"]["flaky"] == "succeeded_on_3"
    assert res["backoff_log"]["flaky"] == pytest.approx([0.005, 0.01])


def test_13_retry_exhaustion_marks_failed_and_records_error():
    tasks = [TaskSpec("broken", max_retries=2, backoff_base=0.002)]
    sched = DAGScheduler(tasks, {"cpu": 2, "mem_mb": 512, "gpu": 0})

    def exec_fn(tid, attempt, upstream):
        raise RuntimeError(f"boom-{attempt}")

    res = sched.run(exec_fn)
    assert res["states"]["broken"] == "FAILED"
    assert res["attempts"]["broken"] == 3
    assert res["backoff_log"]["broken"] == pytest.approx([0.002, 0.004])
    assert "boom-3" in res["errors"]["broken"]


def test_14_checkpoint_pause_and_json_roundtrip_resume():
    tasks = [
        TaskSpec("a"),
        TaskSpec("b", deps=["a"]),
        TaskSpec("c", deps=["b"]),
        TaskSpec("d", deps=["c"]),
    ]
    sched = DAGScheduler(tasks, {"cpu": 2, "mem_mb": 512, "gpu": 0})
    call_log = []

    def exec_fn(tid, attempt, upstream):
        call_log.append(tid)
        if tid == "a":
            return 1
        prev = next(iter(upstream.values()))
        return prev + 1

    part1 = sched.run(exec_fn, stop_after_completed=2)
    assert part1["completed"] is False
    assert part1["states"] == {"a": "SUCCESS", "b": "SUCCESS", "c": "PENDING", "d": "PENDING"}
    assert call_log == ["a", "b"]

    # Round-trip through JSON to verify pure JSON serializability
    serialized = json.dumps(part1["checkpoint"])
    restored_ckpt = json.loads(serialized)

    call_log.clear()
    part2 = sched.run(exec_fn, checkpoint=restored_ckpt)
    assert part2["completed"] is True
    assert call_log == ["c", "d"]
    assert part2["states"] == {"a": "SUCCESS", "b": "SUCCESS", "c": "SUCCESS", "d": "SUCCESS"}
    assert part2["outputs"] == {"a": 1, "b": 2, "c": 3, "d": 4}


def test_15_checkpoint_resume_idempotent_on_completed_dag():
    tasks = [TaskSpec("x"), TaskSpec("y", deps=["x"])]
    sched = DAGScheduler(tasks, {"cpu": 2, "mem_mb": 512, "gpu": 0})
    first = sched.run(lambda tid, att, up: tid.upper())

    calls = []
    second = sched.run(
        lambda tid, att, up: calls.append(tid) or "NEW",
        checkpoint=first["checkpoint"],
    )
    assert calls == []
    assert second["completed"] is True
    assert second["outputs"] == {"x": "X", "y": "Y"}


def test_16_cancel_event_marks_pending_cancelled_and_runs_all_done():
    tasks = [
        TaskSpec("a"),
        TaskSpec("b", deps=["a"], trigger_rule="all_success"),
        TaskSpec("cleanup", deps=["a", "b"], trigger_rule="all_done"),
    ]
    sched = DAGScheduler(tasks, {"cpu": 2, "mem_mb": 512, "gpu": 0}, max_parallelism=1)
    cancel_ev = threading.Event()
    executed = []

    def exec_fn(tid, attempt, upstream):
        executed.append(tid)
        if tid == "a":
            cancel_ev.set()
        return f"ran:{tid}"

    res = sched.run(exec_fn, cancel_event=cancel_ev)
    assert res["states"] == {
        "a": RunState.SUCCESS.value,
        "b": RunState.CANCELLED.value,
        "cleanup": RunState.SUCCESS.value,
    }
    assert executed == ["a", "cleanup"]


def test_17_critical_path_diamond_dag():
    tasks = [
        TaskSpec("a", duration_hint=2.0),
        TaskSpec("b", deps=["a"], duration_hint=5.0),
        TaskSpec("c", deps=["a"], duration_hint=3.0),
        TaskSpec("d", deps=["b", "c"], duration_hint=4.0),
    ]
    sched = DAGScheduler(tasks, {"cpu": 4, "mem_mb": 512, "gpu": 0})
    weight, path = sched.critical_path()
    assert weight == pytest.approx(11.0)
    assert path == ["a", "b", "d"]


def test_18_critical_path_disconnected_dag():
    tasks = [
        TaskSpec("c1_a", duration_hint=2.0),
        TaskSpec("c1_b", deps=["c1_a"], duration_hint=2.5),
        TaskSpec("c2_a", duration_hint=3.0),
        TaskSpec("c2_b", deps=["c2_a"], duration_hint=4.0),
        TaskSpec("c2_c", deps=["c2_b"], duration_hint=1.5),
    ]
    sched = DAGScheduler(tasks, {"cpu": 4, "mem_mb": 512, "gpu": 0})
    weight, path = sched.critical_path()
    assert weight == pytest.approx(8.5)
    assert path == ["c2_a", "c2_b", "c2_c"]


def test_19_critical_path_lexicographical_tie_break():
    tasks = [
        TaskSpec("a", duration_hint=1.0),
        TaskSpec("c", deps=["a"], duration_hint=3.0),
        TaskSpec("b", deps=["a"], duration_hint=3.0),
        TaskSpec("d", deps=["b", "c"], duration_hint=2.0),
    ]
    sched = DAGScheduler(tasks, {"cpu": 4, "mem_mb": 512, "gpu": 0})
    weight, path = sched.critical_path()
    assert weight == pytest.approx(6.0)
    assert path == ["a", "b", "d"]

    empty_sched = DAGScheduler([], {"cpu": 1, "mem_mb": 128, "gpu": 0})
    assert empty_sched.critical_path() == (0.0, [])


def test_20_empty_dag_and_invalid_taskspec_validation():
    empty_sched = DAGScheduler([], {"cpu": 1, "mem_mb": 128, "gpu": 0})
    res = empty_sched.run(lambda tid, att, up: None)
    assert res["completed"] is True
    assert res["states"] == {}

    with pytest.raises(ValueError):
        TaskSpec("bad_rule", trigger_rule="invalid_rule")
    with pytest.raises(ValueError):
        TaskSpec("bad_retry", max_retries=-1)
    with pytest.raises(ValueError):
        TaskSpec("bad_res", resources={"cpu": -1})
