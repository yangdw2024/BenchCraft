"""Rigorous 22-test suite for Leveled LSM-Tree Storage Engine (T-023)."""
from __future__ import annotations

import ast
import inspect
import json
import random
import sys
from pathlib import Path

import pytest

import lsm_store
from lsm_store import LSMStore


def _assert_level_non_overlapping(store: LSMStore) -> None:
    for lvl in (1, 2):
        metas = store._levels[lvl]
        for i in range(len(metas) - 1):
            assert metas[i].max_key < metas[i + 1].min_key, (
                f"Level {lvl} overlap: {metas[i].min_key}..{metas[i].max_key} "
                f"vs {metas[i + 1].min_key}..{metas[i + 1].max_key}"
            )


def test_01_ast_zero_third_party_imports():
    src = Path(inspect.getfile(lsm_store)).read_text(encoding="utf-8")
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


def test_02_basic_put_get_overwrite_delete(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=16)
    s1 = store.put("alpha", "1")
    s2 = store.put("beta", "2")
    assert s2 > s1
    assert store.get("alpha") == "1"
    assert store.get("beta") == "2"
    assert store.get("missing") is None

    s3 = store.put("alpha", "1-updated")
    assert s3 > s2
    assert store.get("alpha") == "1-updated"

    s4 = store.delete("alpha")
    assert s4 > s3
    assert store.get("alpha") is None
    assert store.get("beta") == "2"


def test_03_l0_lookup_newest_table_wins(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=4, l0_compaction_trigger=10)
    store.put("k1", "v_old")
    store.flush()
    store.put("k1", "v_mid")
    store.flush()
    store.put("k1", "v_new")
    store.flush()

    assert len(store._levels[0]) == 3
    assert store.get("k1") == "v_new"


def test_04_l0_delete_shadows_older_l0_table(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=4, l0_compaction_trigger=10)
    store.put("k1", "alive")
    store.put("k2", "stay")
    store.flush()

    store.delete("k1")
    store.flush()

    assert store.get("k1") is None
    assert store.get("k2") == "stay"


def test_05_non_bottommost_compaction_preserves_tombstone(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=4, l0_compaction_trigger=10, l1_max_tables=2)
    store.put("ghost", "old_value_in_l2")
    store.put("anchor", "keep_me")
    store.flush()
    store.compact(force_l1_to_l2=True)
    assert len(store._levels[2]) >= 1

    # Delete in L0 and compact L0 -> L1 only (L2 still has old_value_in_l2)
    store.delete("ghost")
    store.flush()
    store.compact(force_l1_to_l2=False)

    assert store.get("ghost") is None, "Deleted key resurrected from L2 after non-bottommost compaction"
    assert store.get("anchor") == "keep_me"


def test_06_non_bottommost_tombstone_scan_no_resurrection(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=4, l0_compaction_trigger=10, l1_max_tables=2)
    for i in range(6):
        store.put(f"k{i:02d}", f"v{i}")
    store.flush()
    store.compact(force_l1_to_l2=True)

    store.delete("k02")
    store.delete("k04")
    store.flush()
    store.compact(force_l1_to_l2=False)

    got = store.scan("k00", "k09")
    assert got == [("k00", "v0"), ("k01", "v1"), ("k03", "v3"), ("k05", "v5")]


def test_07_bottommost_compaction_garbage_collects_tombstones(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=4, l0_compaction_trigger=10)
    store.put("temp", "val")
    store.flush()
    store.delete("temp")
    store.flush()
    # L2 is empty, no active snapshots -> L0->L1 is bottommost
    store.compact()
    assert store.get("temp") is None
    assert store.scan("a", "z") == []
    assert len(store._levels[1]) == 0


def test_08_snapshot_isolation_survives_l0_to_l1_compaction(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=4, l0_compaction_trigger=10)
    store.put("acct", "100")
    store.flush()
    snap = store.create_snapshot()

    store.put("acct", "250")
    store.flush()
    store.compact()

    assert store.get("acct", snapshot=snap) == "100"
    assert store.get("acct") == "250"
    store.release_snapshot(snap)


def test_09_snapshot_isolation_survives_delete_and_bottommost_compaction(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=4, l0_compaction_trigger=10)
    store.put("secret", "before_delete")
    store.flush()
    snap = store.create_snapshot()

    store.delete("secret")
    store.flush()
    store.compact()

    assert store.get("secret", snapshot=snap) == "before_delete"
    assert store.get("secret") is None
    assert store.scan("a", "z", snapshot=snap) == [("secret", "before_delete")]
    assert store.scan("a", "z") == []
    store.release_snapshot(snap)


def test_10_multiple_snapshots_pinned_across_compactions(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=3, l0_compaction_trigger=2)
    store.put("x", "v1")
    s1 = store.create_snapshot()

    store.put("x", "v2")
    store.flush()
    s2 = store.create_snapshot()

    store.put("x", "v3")
    store.flush()
    store.compact(force_l1_to_l2=True)
    s3 = store.create_snapshot()

    store.delete("x")
    store.flush()
    store.compact()

    assert store.get("x", snapshot=s1) == "v1"
    assert store.get("x", snapshot=s2) == "v2"
    assert store.get("x", snapshot=s3) == "v3"
    assert store.get("x") is None

    store.release_snapshot(s2)
    store.compact(force_l1_to_l2=True)
    assert store.get("x", snapshot=s1) == "v1"
    assert store.get("x", snapshot=s3) == "v3"


def test_11_released_and_unknown_snapshot_raises_keyerror(tmp_path: Path):
    store = LSMStore(tmp_path / "db")
    store.put("a", "1")
    snap = store.create_snapshot()
    store.release_snapshot(snap)

    with pytest.raises(KeyError):
        store.get("a", snapshot=snap)
    with pytest.raises(KeyError):
        store.scan("a", "z", snapshot=snap)
    with pytest.raises(KeyError):
        store.release_snapshot(9999)


def test_12_boundary_touching_l1_compaction_max_equals_lo(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=2, l0_compaction_trigger=10, l1_max_tables=10)
    # Create L1 tables: [k01..k04], [k05..k08]
    for i in range(1, 9):
        store.put(f"k{i:02d}", f"old_{i}")
    store.flush()
    store.compact()
    assert len(store._levels[1]) == 2
    first_max = store._levels[1][0].max_key  # k04

    # Write L0 touching exact max_key of first L1 table (lo_key == first_max)
    store.put(first_max, "updated_boundary")
    store.put("k04z", "after_boundary")
    store.flush()
    store.compact()

    _assert_level_non_overlapping(store)
    assert store.get(first_max) == "updated_boundary"
    assert store.get("k04z") == "after_boundary"


def test_13_boundary_touching_l1_compaction_min_equals_hi(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=2, l0_compaction_trigger=10, l1_max_tables=10)
    for i in range(1, 9):
        store.put(f"k{i:02d}", f"old_{i}")
    store.flush()
    store.compact()
    assert len(store._levels[1]) == 2
    second_min = store._levels[1][1].min_key  # k05

    # Write L0 touching exact min_key of second L1 table (hi_key == second_min)
    store.put("k00", "before_all")
    store.put(second_min, "updated_min_boundary")
    store.flush()
    store.compact()

    _assert_level_non_overlapping(store)
    assert store.get(second_min) == "updated_min_boundary"
    assert store.get("k00") == "before_all"


def test_14_bloom_filter_utf8_multibyte_keys_after_flush(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=16, l0_compaction_trigger=10)
    utf8_pairs = [
        ("用户:张三", "活跃"),
        ("模型/评测/基准", "通过"),
        ("café_latte", "espresso"),
        ("naïve_bayes", "classifier"),
        ("🚀rocket", "launch"),
        ("🔬lab_αβγ", "quantum"),
    ]
    for k, v in utf8_pairs:
        store.put(k, v)
    store.flush()

    for k, v in utf8_pairs:
        assert store.get(k) == v, f"False negative on UTF-8 key {k!r}"

    store.compact(force_l1_to_l2=True)
    for k, v in utf8_pairs:
        assert store.get(k) == v, f"False negative after L2 compaction on UTF-8 key {k!r}"


def test_15_bloom_filter_utf8_keys_after_reopen(tmp_path: Path):
    db_dir = tmp_path / "utf8_db"
    store = LSMStore(db_dir, memtable_limit=8)
    keys = {"中文键": "值1", "日本語キー": "値2", "🔥fire": "hot", "über": "alles"}
    for k, v in keys.items():
        store.put(k, v)
    store.close()

    reopened = LSMStore(db_dir, memtable_limit=8)
    for k, v in keys.items():
        assert reopened.get(k) == v
    assert reopened.get("不存在的键") is None


def test_16_scan_keeps_newest_version_across_memtable_l0_l1_l2(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=8, l0_compaction_trigger=10, l1_max_tables=10)
    # L2 layer
    for k in ("a", "b", "c", "d"):
        store.put(k, f"{k}_L2")
    store.flush()
    store.compact(force_l1_to_l2=True)

    # L1 layer updates b, c
    store.put("b", "b_L1")
    store.put("c", "c_L1")
    store.flush()
    store.compact(force_l1_to_l2=False)

    # L0 layer updates c
    store.put("c", "c_L0")
    store.flush()

    # Memtable updates d
    store.put("d", "d_MEM")

    assert store.scan("a", "d") == [
        ("a", "a_L2"),
        ("b", "b_L1"),
        ("c", "c_L0"),
        ("d", "d_MEM"),
    ]


def test_17_scan_suppresses_tombstones_and_respects_bounds_and_snapshot(tmp_path: Path):
    store = LSMStore(tmp_path / "db", memtable_limit=4, l0_compaction_trigger=10)
    for k, v in [("k1", "1"), ("k2", "2"), ("k3", "3"), ("k4", "4")]:
        store.put(k, v)
    store.flush()
    snap = store.create_snapshot()

    store.delete("k2")
    store.put("k3", "3_new")
    store.flush()

    assert store.scan("k4", "k1") == []
    assert store.scan("k1", "k4") == [("k1", "1"), ("k3", "3_new"), ("k4", "4")]
    assert store.scan("k2", "k3") == [("k3", "3_new")]
    assert store.scan("k1", "k4", snapshot=snap) == [("k1", "1"), ("k2", "2"), ("k3", "3"), ("k4", "4")]


def test_18_reopen_preserves_next_seq_no_write_shadowing(tmp_path: Path):
    db_dir = tmp_path / "restart_db"
    store = LSMStore(db_dir, memtable_limit=4, l0_compaction_trigger=10)
    for i in range(10):
        store.put(f"k{i}", f"before_{i}")
    store.close()

    reopened = LSMStore(db_dir, memtable_limit=4, l0_compaction_trigger=10)
    s_new = reopened.put("k0", "after_0")
    s_del = reopened.delete("k1")
    assert s_new > 10
    assert s_del > s_new
    reopened.flush()

    assert reopened.get("k0") == "after_0"
    assert reopened.get("k1") is None
    assert ("k0", "after_0") in reopened.scan("k0", "k9")
    assert all(k != "k1" for k, _ in reopened.scan("k0", "k9"))


def test_19_reopen_after_multiple_restarts_monotonic_seq(tmp_path: Path):
    db_dir = tmp_path / "multi_restart"
    prev_seq = 0
    for cycle in range(4):
        store = LSMStore(db_dir, memtable_limit=3, l0_compaction_trigger=2)
        seq = store.put("counter", f"cycle_{cycle}")
        assert seq > prev_seq, f"Sequence regressed on cycle {cycle}: {seq} <= {prev_seq}"
        prev_seq = seq
        store.put(f"c{cycle}", "ok")
        store.close()

    final = LSMStore(db_dir, memtable_limit=3, l0_compaction_trigger=2)
    assert final.get("counter") == "cycle_3"
    for cycle in range(4):
        assert final.get(f"c{cycle}") == "ok"


def test_20_manifest_atomic_persistence_and_contents(tmp_path: Path):
    db_dir = tmp_path / "manifest_db"
    store = LSMStore(db_dir, memtable_limit=3, l0_compaction_trigger=2)
    store.put("a", "1")
    store.put("b", "2")
    store.flush()
    store.close()

    manifest = json.loads((db_dir / "MANIFEST.json").read_text(encoding="utf-8"))
    assert "next_seq" in manifest and int(manifest["next_seq"]) >= 3
    assert "next_table_id" in manifest and int(manifest["next_table_id"]) >= 2
    assert not (db_dir / "MANIFEST.json.tmp").exists()


def test_21_l1_l2_non_overlap_invariant_under_heavy_churn(tmp_path: Path):
    store = LSMStore(tmp_path / "churn_db", memtable_limit=3, l0_compaction_trigger=2, l1_max_tables=2)
    rng = random.Random(777)
    keys = [f"key_{i:02d}" for i in range(25)]
    for step in range(80):
        k = rng.choice(keys)
        if rng.random() < 0.7:
            store.put(k, f"v_{step}")
        else:
            store.delete(k)
        if step % 9 == 0:
            store.compact()
        _assert_level_non_overlapping(store)


def test_22_randomized_200_op_differential_fuzzer(tmp_path: Path):
    db_dir = tmp_path / "fuzz_db"
    rng = random.Random(20261201)
    key_pool = [
        "k00", "k01", "k02", "k03", "k04", "k05", "k06", "k07",
        "k08", "k09", "k10", "k11", "café", "用户A", "🚀x",
    ]

    store = LSMStore(db_dir, memtable_limit=4, l0_compaction_trigger=2, l1_max_tables=2)
    oracle: dict[str, str] = {}
    snap_oracles: dict[int, dict[str, str]] = {}

    for op_idx in range(200):
        action = rng.choices(
            ["put", "delete", "flush", "compact", "compact_l2", "snap_create", "snap_release", "reopen"],
            weights=[35, 20, 8, 8, 6, 8, 7, 8],
            k=1,
        )[0]

        if action == "put":
            k = rng.choice(key_pool)
            v = f"val_{op_idx}_{rng.randint(0, 999)}"
            store.put(k, v)
            oracle[k] = v
        elif action == "delete":
            k = rng.choice(key_pool)
            store.delete(k)
            oracle.pop(k, None)
        elif action == "flush":
            store.flush()
        elif action == "compact":
            store.compact(force_l1_to_l2=False)
        elif action == "compact_l2":
            store.compact(force_l1_to_l2=True)
        elif action == "snap_create" and len(snap_oracles) < 4:
            sid = store.create_snapshot()
            snap_oracles[sid] = dict(oracle)
        elif action == "snap_release" and snap_oracles:
            sid = rng.choice(sorted(snap_oracles))
            store.release_snapshot(sid)
            del snap_oracles[sid]
        elif action == "reopen":
            store.close()
            store = LSMStore(db_dir, memtable_limit=4, l0_compaction_trigger=2, l1_max_tables=2)
            snap_oracles.clear()

        _assert_level_non_overlapping(store)

        # Verify every key via get()
        for k in key_pool:
            assert store.get(k) == oracle.get(k), f"op={op_idx} ({action}) get({k!r}) mismatch"

        # Verify range scan against oracle
        lo, hi = sorted([rng.choice(key_pool), rng.choice(key_pool)])
        expected_scan = sorted((k, v) for k, v in oracle.items() if lo <= k <= hi)
        assert store.scan(lo, hi) == expected_scan, f"op={op_idx} ({action}) scan({lo!r}, {hi!r}) mismatch"

        # Verify all active snapshots
        for sid, s_oracle in snap_oracles.items():
            probe_k = rng.choice(key_pool)
            assert store.get(probe_k, snapshot=sid) == s_oracle.get(probe_k), (
                f"op={op_idx} ({action}) snap={sid} get({probe_k!r}) mismatch"
            )
            expected_snap_scan = sorted((k, v) for k, v in s_oracle.items() if lo <= k <= hi)
            assert store.scan(lo, hi, snapshot=sid) == expected_snap_scan, (
                f"op={op_idx} ({action}) snap={sid} scan mismatch"
            )
