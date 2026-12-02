"""Rigorous 22-test suite for MVCC Serializable Snapshot Isolation Engine (T-028)."""
from __future__ import annotations

import ast
import inspect
import itertools
import random
import sys
from pathlib import Path
from typing import Any

import pytest

import ssi_db
from ssi_db import SSIDatabase, SerializationError


def _seed(db: SSIDatabase, pairs: dict[str, str]) -> None:
    tx = db.begin()
    for k, v in pairs.items():
        db.put(tx, k, v)
    db.commit(tx)


def _snapshot_all(db: SSIDatabase, lo: str = "", hi: str = "\uffff") -> dict[str, str]:
    tx = db.begin()
    items = db.scan(tx, lo, hi)
    db.commit(tx)
    return dict(items)


def test_01_ast_zero_third_party_imports():
    src = Path(inspect.getfile(ssi_db)).read_text(encoding="utf-8")
    tree = ast.parse(src)
    stdlib = sys.stdlib_module_names
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                assert top in stdlib, f"Third-party import disallowed: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            assert top in stdlib, f"Third-party import disallowed: {node.module}"


def test_02_basic_crud_commit_abort():
    db = SSIDatabase()
    t1 = db.begin()
    assert db.get(t1, "a") is None
    db.put(t1, "a", "1")
    db.put(t1, "b", "2")
    assert db.get(t1, "a") == "1"

    # Uncommitted writes invisible to concurrent transaction
    t2 = db.begin()
    assert db.get(t2, "a") is None

    db.commit(t1)
    # Still invisible to t2's snapshot
    assert db.get(t2, "a") is None
    db.abort(t2)

    # Visible to new transaction
    t3 = db.begin()
    assert db.get(t3, "a") == "1"
    assert db.get(t3, "b") == "2"
    db.delete(t3, "a")
    assert db.get(t3, "a") is None
    db.abort(t3)

    # Aborted delete must not persist
    t4 = db.begin()
    assert db.get(t4, "a") == "1"
    db.commit(t4)

    # Closed or unknown tx raises ValueError
    with pytest.raises(ValueError):
        db.get(t1, "a")
    with pytest.raises(ValueError):
        db.commit(t2)
    with pytest.raises(ValueError):
        db.put(999999, "x", "y")


def test_03_snapshot_isolation_repeatable_read():
    db = SSIDatabase()
    _seed(db, {"k1": "v1", "k2": "v2"})

    reader = db.begin()
    assert db.get(reader, "k1") == "v1"
    assert db.scan(reader, "k0", "k9") == [("k1", "v1"), ("k2", "v2")]

    writer = db.begin()
    db.put(writer, "k1", "v1_new")
    db.delete(writer, "k2")
    db.put(writer, "k3", "v3")
    db.commit(writer)

    # Repeatable read for reader pinned at older snapshot
    assert db.get(reader, "k1") == "v1"
    assert db.get(reader, "k2") == "v2"
    assert db.get(reader, "k3") is None
    assert db.scan(reader, "k0", "k9") == [("k1", "v1"), ("k2", "v2")]
    db.commit(reader)


def test_04_own_write_visibility_get_and_scan():
    db = SSIDatabase()
    _seed(db, {"a": "1", "b": "2", "d": "4"})

    tx = db.begin()
    db.put(tx, "b", "20")
    db.delete(tx, "a")
    db.put(tx, "c", "3")
    db.put(tx, "e", "5")

    assert db.get(tx, "a") is None
    assert db.get(tx, "b") == "20"
    assert db.get(tx, "c") == "3"
    assert db.scan(tx, "a", "z") == [("b", "20"), ("c", "3"), ("d", "4"), ("e", "5")]

    # Re-insert deleted key and delete newly inserted key
    db.put(tx, "a", "100")
    db.delete(tx, "c")
    assert db.scan(tx, "a", "z") == [("a", "100"), ("b", "20"), ("d", "4"), ("e", "5")]
    db.commit(tx)

    assert _snapshot_all(db) == {"a": "100", "b": "20", "d": "4", "e": "5"}


def test_05_scan_range_boundaries_and_empty():
    db = SSIDatabase()
    _seed(db, {"k1": "1", "k2": "2", "k3": "3", "k4": "4"})

    tx = db.begin()
    assert db.scan(tx, "k2", "k3") == [("k2", "2"), ("k3", "3")]
    assert db.scan(tx, "k4", "k1") == []

    # Own writes exactly on inclusive bounds [lo, hi] and just outside
    db.put(tx, "k0", "0")
    db.put(tx, "k2", "2_mod")
    db.delete(tx, "k3")
    db.put(tx, "k5", "5")
    assert db.scan(tx, "k2", "k4") == [("k2", "2_mod"), ("k4", "4")]
    assert db.scan(tx, "k0", "k1") == [("k0", "0"), ("k1", "1")]
    db.commit(tx)


def test_06_savepoint_rollback_removes_post_writes():
    db = SSIDatabase()
    _seed(db, {"orig": "v0", "keep": "k0"})

    tx = db.begin()
    db.put(tx, "orig", "v1")
    db.savepoint(tx, "sp1")

    db.put(tx, "orig", "v2")
    db.put(tx, "brand_new", "leak")
    db.delete(tx, "keep")
    assert db.get(tx, "brand_new") == "leak"
    assert db.get(tx, "keep") is None

    db.rollback_to(tx, "sp1")
    assert db.get(tx, "orig") == "v1"
    assert db.get(tx, "brand_new") is None
    assert db.get(tx, "keep") == "k0"
    assert db.scan(tx, "a", "z") == [("keep", "k0"), ("orig", "v1")]

    db.commit(tx)
    assert _snapshot_all(db) == {"orig": "v1", "keep": "k0"}

    # Unknown savepoint raises ValueError
    tx2 = db.begin()
    with pytest.raises(ValueError):
        db.rollback_to(tx2, "does_not_exist")
    db.abort(tx2)


def test_07_nested_savepoints_and_reuse():
    db = SSIDatabase()
    tx = db.begin()
    db.put(tx, "x", "1")
    db.savepoint(tx, "s1")
    db.put(tx, "y", "2")
    db.savepoint(tx, "s2")
    db.put(tx, "z", "3")
    db.savepoint(tx, "s3")
    db.put(tx, "w", "4")

    # Rollback to s1 discards s2 and s3, and removes y, z, w
    db.rollback_to(tx, "s1")
    assert db.scan(tx, "a", "z") == [("x", "1")]
    with pytest.raises(ValueError):
        db.rollback_to(tx, "s2")
    with pytest.raises(ValueError):
        db.rollback_to(tx, "s3")

    # s1 itself remains reusable
    db.put(tx, "temp", "999")
    db.rollback_to(tx, "s1")
    assert db.get(tx, "temp") is None
    assert db.get(tx, "x") == "1"
    db.commit(tx)
    assert _snapshot_all(db) == {"x": "1"}


def test_08_fcw_concurrent_update_update():
    db = SSIDatabase()
    _seed(db, {"acct": "100"})

    t1 = db.begin()
    t2 = db.begin()
    db.put(t1, "acct", "150")
    db.put(t2, "acct", "200")
    db.commit(t1)

    with pytest.raises(SerializationError):
        db.commit(t2)
    assert _snapshot_all(db) == {"acct": "150"}


def test_09_fcw_concurrent_delete_and_update():
    # Direction A: T1 deletes & commits first; T2 updates same key concurrently
    db = SSIDatabase()
    _seed(db, {"item": "alive"})

    t1 = db.begin()
    t2 = db.begin()
    db.delete(t1, "item")
    db.commit(t1)

    with pytest.raises(SerializationError):
        db.put(t2, "item", "updated")
        db.commit(t2)
    assert _snapshot_all(db) == {}

    # Direction B: T1 deletes (uncommitted), T2 updates & commits, then T1 commits
    db2 = SSIDatabase()
    _seed(db2, {"item": "alive"})
    a = db2.begin()
    b = db2.begin()
    db2.delete(a, "item")
    db2.put(b, "item", "updated")
    db2.commit(b)

    with pytest.raises(SerializationError):
        db2.commit(a)
    assert _snapshot_all(db2) == {"item": "updated"}


def test_10_fcw_concurrent_delete_delete():
    db = SSIDatabase()
    _seed(db, {"doc": "present"})

    t1 = db.begin()
    t2 = db.begin()
    db.delete(t1, "doc")
    db.commit(t1)

    with pytest.raises(SerializationError):
        db.delete(t2, "doc")
        db.commit(t2)


def test_11_classic_2tx_write_skew_oncall_doctors():
    db = SSIDatabase()
    _seed(db, {"doc_alice": "on", "doc_bob": "on"})

    t1 = db.begin()
    t2 = db.begin()

    # Both doctors see 2 on-call doctors and decide to go off-call
    assert db.get(t1, "doc_alice") == "on"
    assert db.get(t1, "doc_bob") == "on"
    assert db.get(t2, "doc_alice") == "on"
    assert db.get(t2, "doc_bob") == "on"

    db.put(t1, "doc_alice", "off")
    db.put(t2, "doc_bob", "off")

    committed = 0
    for tx in (t1, t2):
        try:
            db.commit(tx)
            committed += 1
        except SerializationError:
            pass

    assert committed == 1, "Write-skew allowed both doctors to go off-call!"
    final = _snapshot_all(db)
    assert sum(1 for v in final.values() if v == "on") >= 1


def test_12_siread_retained_after_commit():
    db = SSIDatabase()
    _seed(db, {"x": "0", "y": "0"})

    t1 = db.begin()
    t2 = db.begin()

    # T1 reads x, writes y, and commits BEFORE T2 even writes x!
    assert db.get(t1, "x") == "0"
    db.put(t1, "y", "1")
    db.commit(t1)

    # T2 reads y (sees 0 from snapshot -> T2 -rw-> T1) and writes x (must see T1's retained SIREAD on x -> T1 -rw-> T2!)
    assert db.get(t2, "y") == "0"
    db.put(t2, "x", "1")

    with pytest.raises(SerializationError):
        db.commit(t2)

    assert _snapshot_all(db) == {"x": "0", "y": "1"}


def test_13_three_tx_write_skew_cycle():
    db = SSIDatabase()
    _seed(db, {"a": "0", "b": "0", "c": "0"})

    t1 = db.begin()
    t2 = db.begin()
    t3 = db.begin()

    # 3-way ring: T1 reads a writes b; T2 reads b writes c; T3 reads c writes a
    assert db.get(t1, "a") == "0"
    assert db.get(t2, "b") == "0"
    assert db.get(t3, "c") == "0"

    db.put(t1, "b", "1")
    db.put(t2, "c", "1")
    db.put(t3, "a", "1")

    committed = 0
    for tx in (t1, t2, t3):
        try:
            db.commit(tx)
            committed += 1
        except SerializationError:
            pass

    assert committed < 3, "3-transaction write-skew cycle committed all 3 transactions!"
    assert committed >= 1


def test_14_three_tx_readonly_anomaly_t2_commits_after_t3():
    # Classic Fekete read-only batch anomaly:
    # T2 reads x=0, writes y=1
    # T3 writes x=1 and commits FIRST
    # T1 (read-only) starts AFTER T3, reads x=1 and y=0
    # T2 commits, then T1 commits -> DSG cycle T1 -rw-> T2 -rw-> T3 -wr-> T1
    db = SSIDatabase()
    _seed(db, {"x": "0", "y": "0"})

    t2 = db.begin()
    assert db.get(t2, "x") == "0"
    db.put(t2, "y", "1")

    t3 = db.begin()
    db.put(t3, "x", "1")
    db.commit(t3)

    t1 = db.begin()
    assert db.get(t1, "x") == "1"
    assert db.get(t1, "y") == "0"

    aborted = 0
    for tx in (t2, t1):
        try:
            db.commit(tx)
        except SerializationError:
            aborted += 1

    assert aborted >= 1, "Fekete read-only anomaly slipped through SSI!"


def test_15_three_tx_readonly_anomaly_ro_commits_before_t2():
    # Same Fekete read-only anomaly, but T1 (read-only) commits BEFORE T2!
    # Tests BOTH dangerous-structure detection AND SIREAD lock retention after T1 commits.
    db = SSIDatabase()
    _seed(db, {"x": "0", "y": "0"})

    t2 = db.begin()
    assert db.get(t2, "x") == "0"
    db.put(t2, "y", "1")

    t3 = db.begin()
    db.put(t3, "x", "1")
    db.commit(t3)

    t1 = db.begin()
    assert db.get(t1, "x") == "1"
    assert db.get(t1, "y") == "0"
    db.commit(t1)

    with pytest.raises(SerializationError):
        db.commit(t2)


def test_16_phantom_write_skew_empty_range():
    db = SSIDatabase()
    # Both ranges start completely empty!
    t1 = db.begin()
    t2 = db.begin()

    assert db.scan(t1, "m0", "m9") == []
    assert db.scan(t2, "n0", "n9") == []

    db.put(t1, "n5", "from_t1")
    db.put(t2, "m5", "from_t2")

    committed = 0
    for tx in (t1, t2):
        try:
            db.commit(tx)
            committed += 1
        except SerializationError:
            pass

    assert committed == 1, "Phantom write-skew on empty ranges allowed both transactions to commit!"


def test_17_phantom_write_skew_partial_range():
    db = SSIDatabase()
    _seed(db, {"a1": "1", "b1": "1"})

    t1 = db.begin()
    t2 = db.begin()

    # T1 scans a0..a9 (sees a1), inserts brand-new key b2 inside T2's range
    assert db.scan(t1, "a0", "a9") == [("a1", "1")]
    # T2 scans b0..b9 (sees b1), inserts brand-new key a2 inside T1's range
    assert db.scan(t2, "b0", "b9") == [("b1", "1")]

    db.put(t1, "b2", "new_b")
    db.put(t2, "a2", "new_a")

    committed = 0
    for tx in (t1, t2):
        try:
            db.commit(tx)
            committed += 1
        except SerializationError:
            pass

    assert committed == 1, "Phantom write-skew on partial ranges bypassed SSI!"


def test_18_phantom_readonly_anomaly():
    # 3-tx read-only anomaly where T1 and T2 use range scans and T3 inserts a phantom key
    db = SSIDatabase()
    _seed(db, {"p1": "1"})

    t2 = db.begin()
    assert db.scan(t2, "p0", "p9") == [("p1", "1")]
    db.put(t2, "q5", "from_t2")

    t3 = db.begin()
    db.put(t3, "p5", "phantom_t3")
    db.commit(t3)

    t1 = db.begin()
    assert db.scan(t1, "p0", "p9") == [("p1", "1"), ("p5", "phantom_t3")]
    assert db.scan(t1, "q0", "q9") == []
    db.commit(t1)

    with pytest.raises(SerializationError):
        db.commit(t2)


def test_19_non_conflicting_concurrent_commits_no_overabort():
    db = SSIDatabase()
    _seed(db, {"a": "1", "b": "2", "c": "3"})

    # 1. Disjoint read/write transactions must both commit
    t1 = db.begin()
    t2 = db.begin()
    assert db.get(t1, "a") == "1"
    db.put(t1, "a", "10")
    assert db.get(t2, "b") == "2"
    db.put(t2, "b", "20")
    db.commit(t1)
    db.commit(t2)

    # 2. Single rw edge (reader + concurrent writer, no second rw edge) must BOTH commit
    r = db.begin()
    w = db.begin()
    assert db.get(r, "c") == "3"
    db.put(w, "c", "30")
    db.commit(w)
    db.commit(r)

    # 3. Sequential post-commit write after a prior reader committed must NOT false-abort
    t3 = db.begin()
    assert db.get(t3, "a") == "10"
    db.commit(t3)
    t4 = db.begin()
    db.put(t4, "a", "100")
    db.commit(t4)

    assert _snapshot_all(db) == {"a": "100", "b": "20", "c": "30"}


def test_20_gc_preserves_active_snapshot_versions():
    db = SSIDatabase()
    _seed(db, {"k": "v1"})

    t_old = db.begin()
    assert db.get(t_old, "k") == "v1"

    for val in ("v2", "v3"):
        tw = db.begin()
        db.put(tw, "k", val)
        db.commit(tw)
    td = db.begin()
    db.delete(td, "k")
    db.commit(td)
    tw4 = db.begin()
    db.put(tw4, "k", "v4")
    db.commit(tw4)

    # GC while t_old is still active MUST keep v1 intact
    db.gc()
    assert db.get(t_old, "k") == "v1"
    assert db.scan(t_old, "a", "z") == [("k", "v1")]
    db.commit(t_old)

    # Once t_old finishes, GC must actually prune obsolete historical versions
    pruned = db.gc()
    assert pruned >= 4
    assert _snapshot_all(db) == {"k": "v4"}


def test_21_gc_preserves_ssi_conflict_detection():
    db = SSIDatabase()
    _seed(db, {"x": "0", "y": "0"})

    t1 = db.begin()
    t2 = db.begin()
    assert db.get(t2, "y") == "0"
    db.put(t2, "x", "1")
    db.commit(t2)

    # Overwrite x again and run GC while t1 is still active
    t3 = db.begin()
    db.put(t3, "x", "2")
    db.commit(t3)
    db.gc()

    # T1 reads x (must still see 0 AND detect T1 -rw-> T2!) then writes y (T2 -rw-> T1)
    assert db.get(t1, "x") == "0"
    db.put(t1, "y", "1")

    with pytest.raises(SerializationError):
        db.commit(t1)


def _replay_serial_order(
    initial: dict[str, str],
    tx_logs: dict[int, list[tuple[str, Any, Any]]],
    order: tuple[int, ...],
) -> dict[str, str] | None:
    """Replay committed tx action logs strictly sequentially; return final dict or None on mismatch."""
    state = dict(initial)
    for tid in order:
        buf = dict(state)
        sp_stack: list[tuple[str, dict[str, str]]] = []
        for op, args, observed in tx_logs[tid]:
            if op == "get":
                key = args
                if buf.get(key) != observed:
                    return None
            elif op == "scan":
                lo, hi = args
                got = sorted((k, v) for k, v in buf.items() if lo <= k <= hi)
                if got != observed:
                    return None
            elif op == "put":
                key, val = args
                buf[key] = val
            elif op == "delete":
                key = args
                buf.pop(key, None)
            elif op == "savepoint":
                sp_stack.append((args, dict(buf)))
            elif op == "rollback_to":
                for idx in range(len(sp_stack) - 1, -1, -1):
                    if sp_stack[idx][0] == args:
                        buf = dict(sp_stack[idx][1])
                        sp_stack = sp_stack[: idx + 1]
                        break
        state = buf
    return state


def test_22_randomized_serializability_fuzzer_150_schedules():
    rng = random.Random(20261202)
    keys = ["k0", "k1", "k2", "k3"]
    total_attempted = 0
    total_committed = 0

    for sched_idx in range(150):
        db = SSIDatabase()
        initial: dict[str, str] = {}
        for k in keys:
            if rng.random() < 0.7:
                initial[k] = f"init_{rng.randint(0, 9)}"
        if initial:
            _seed(db, initial)

        num_txs = rng.choice([3, 4])
        # Build random action plans for each transaction
        plans: list[list[tuple[str, Any]]] = []
        for t_idx in range(num_txs):
            plan: list[tuple[str, Any]] = []
            steps = rng.randint(3, 5)
            has_sp = False
            for s_idx in range(steps):
                r = rng.random()
                if r < 0.28:
                    plan.append(("get", rng.choice(keys)))
                elif r < 0.50:
                    lo, hi = sorted((rng.choice(keys), rng.choice(keys)))
                    plan.append(("scan", (lo, hi)))
                elif r < 0.75:
                    plan.append(("put", (rng.choice(keys), f"s{sched_idx}_t{t_idx}_{s_idx}")))
                elif r < 0.88:
                    plan.append(("delete", rng.choice(keys)))
                elif not has_sp:
                    plan.append(("savepoint", "sp"))
                    has_sp = True
                else:
                    plan.append(("rollback_to", "sp"))
                    has_sp = False
            plan.append(("commit", None))
            plans.append(plan)

        # Interleave begins and steps randomly (allowing staggered start times!)
        tx_ids: list[int | None] = [None] * num_txs
        cursors = [0] * num_txs
        status = ["pending"] * num_txs  # pending | active | committed | aborted
        tx_logs: dict[int, list[tuple[str, Any, Any]]] = {}

        while any(st in ("pending", "active") for st in status):
            if rng.random() < 0.12:
                db.gc()
            candidates = [i for i, st in enumerate(status) if st in ("pending", "active")]
            idx = rng.choice(candidates)

            if status[idx] == "pending":
                tid = db.begin()
                tx_ids[idx] = tid
                tx_logs[tid] = []
                status[idx] = "active"
                total_attempted += 1
                continue

            tid = tx_ids[idx]
            assert tid is not None
            op, args = plans[idx][cursors[idx]]
            cursors[idx] += 1

            try:
                if op == "get":
                    res = db.get(tid, args)
                    tx_logs[tid].append(("get", args, res))
                elif op == "scan":
                    lo, hi = args
                    res = db.scan(tid, lo, hi)
                    tx_logs[tid].append(("scan", args, res))
                elif op == "put":
                    k, v = args
                    db.put(tid, k, v)
                    tx_logs[tid].append(("put", args, None))
                elif op == "delete":
                    db.delete(tid, args)
                    tx_logs[tid].append(("delete", args, None))
                elif op == "savepoint":
                    db.savepoint(tid, args)
                    tx_logs[tid].append(("savepoint", args, None))
                elif op == "rollback_to":
                    db.rollback_to(tid, args)
                    tx_logs[tid].append(("rollback_to", args, None))
                elif op == "commit":
                    db.commit(tid)
                    status[idx] = "committed"
                    total_committed += 1
            except SerializationError:
                status[idx] = "aborted"

        committed_tids = [
            tx_ids[i]
            for i in range(num_txs)
            if status[i] == "committed" and tx_ids[i] is not None
        ]
        final_db = _snapshot_all(db)

        # Verify existence of at least one equivalent serial execution order
        found_serial = False
        for perm in itertools.permutations(committed_tids):
            replayed = _replay_serial_order(initial, tx_logs, perm)
            if replayed is not None and replayed == final_db:
                found_serial = True
                break

        assert found_serial, (
            f"Schedule {sched_idx} is NOT serializable! "
            f"committed={committed_tids}, initial={initial}, final={final_db}"
        )

    # Anti-triviality liveness check (cannot simply abort every transaction)
    assert total_committed >= int(total_attempted * 0.45), (
        f"Commit rate too low ({total_committed}/{total_attempted}): over-aborting detected"
    )
