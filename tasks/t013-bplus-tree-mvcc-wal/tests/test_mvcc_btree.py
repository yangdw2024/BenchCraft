import ast
import inspect
import random
import struct
import sys
from pathlib import Path

import pytest

import mvcc_btree
from mvcc_btree import ConflictError, MVCCBPlusTree


def _commit_kv(db: MVCCBPlusTree, items: dict[str, object]) -> int:
    tx = db.begin()
    for k, v in items.items():
        db.put(tx, k, v)
    return db.commit(tx)


def test_01_empty_tree_and_order_validation():
    with pytest.raises(ValueError):
        MVCCBPlusTree(order=2)
    with pytest.raises(ValueError):
        MVCCBPlusTree(order=0)

    db = MVCCBPlusTree(order=4)
    inv = db.debug_invariants()
    assert inv == {"height": 1, "leaf_count": 1, "sorted_keys": []}

    tx = db.begin()
    assert db.get(tx, "missing") is None
    assert db.range_scan(tx, "a", "z") == []
    ts = db.commit(tx)
    assert ts == 0


def test_02_invalid_tx_and_key_type_errors():
    db = MVCCBPlusTree(order=4)
    with pytest.raises(ValueError):
        db.get(999, "k")
    with pytest.raises(ValueError):
        db.commit(999)
    with pytest.raises(ValueError):
        db.abort(999)

    tx = db.begin()
    with pytest.raises(TypeError):
        db.put(tx, 123, "bad")  # type: ignore[arg-type]
    db.abort(tx)

    # Operations after abort/commit must fail
    with pytest.raises(ValueError):
        db.get(tx, "k")
    with pytest.raises(ValueError):
        db.put(tx, "k", 1)


def test_03_read_your_own_writes_and_delete():
    db = MVCCBPlusTree(order=4)
    _commit_kv(db, {"a": 1, "b": 2})

    tx = db.begin()
    assert db.get(tx, "a") == 1
    db.put(tx, "a", 10)
    assert db.get(tx, "a") == 10
    db.put(tx, "c", 3)
    assert db.get(tx, "c") == 3
    db.delete(tx, "b")
    assert db.get(tx, "b") is None
    db.put(tx, "b", 20)
    assert db.get(tx, "b") == 20
    db.delete(tx, "c")
    assert db.get(tx, "c") is None
    db.commit(tx)

    tx2 = db.begin()
    assert db.get(tx2, "a") == 10
    assert db.get(tx2, "b") == 20
    assert db.get(tx2, "c") is None
    db.commit(tx2)


def test_04_btree_order4_sequential_insert_250_keys():
    db = MVCCBPlusTree(order=4)
    keys = [f"k{i:04d}" for i in range(250)]
    tx = db.begin()
    for i, k in enumerate(keys):
        db.put(tx, k, i)
    db.commit(tx)

    inv = db.debug_invariants()
    assert inv["sorted_keys"] == keys
    assert inv["height"] >= 3
    assert inv["leaf_count"] >= 80

    tx2 = db.begin()
    for i, k in enumerate(keys):
        assert db.get(tx2, k) == i
    db.commit(tx2)


def test_05_btree_order4_reverse_and_random_inserts():
    db = MVCCBPlusTree(order=4)
    rng = random.Random(2026)
    keys = [f"key_{i:04d}" for i in range(220)]
    shuffled = keys[:]
    rng.shuffle(shuffled)

    # Insert in batches to exercise repeated splits across commits
    for start in range(0, len(shuffled), 20):
        tx = db.begin()
        for k in shuffled[start : start + 20]:
            db.put(tx, k, k.upper())
        db.commit(tx)
        inv = db.debug_invariants()
        assert inv["sorted_keys"] == sorted(shuffled[: start + 20])

    inv = db.debug_invariants()
    assert inv["sorted_keys"] == keys
    assert inv["height"] >= 3


def test_06_btree_order4_heavy_delete_borrow_and_merge():
    db = MVCCBPlusTree(order=4)
    rng = random.Random(42)
    keys = [f"item_{i:04d}" for i in range(240)]
    tx = db.begin()
    for i, k in enumerate(keys):
        db.put(tx, k, i)
    db.commit(tx)

    initial_height = db.debug_invariants()["height"]
    assert initial_height >= 3

    # Delete 210 keys in random order, checking B+Tree invariants every 15 deletes
    to_delete = keys[:]
    rng.shuffle(to_delete)
    delete_list = to_delete[:210]
    remaining = set(keys)

    for start in range(0, len(delete_list), 15):
        batch = delete_list[start : start + 15]
        tx_d = db.begin()
        for k in batch:
            db.delete(tx_d, k)
            remaining.remove(k)
        db.commit(tx_d)

        inv = db.debug_invariants()
        assert inv["sorted_keys"] == sorted(remaining)

    final_inv = db.debug_invariants()
    assert len(final_inv["sorted_keys"]) == 30
    assert final_inv["height"] <= initial_height


def test_07_btree_delete_all_keys_and_reinsert():
    db = MVCCBPlusTree(order=4)
    keys = [f"z{i:03d}" for i in range(80)]
    _commit_kv(db, {k: i for i, k in enumerate(keys)})
    assert db.debug_invariants()["height"] >= 3

    # Delete from front, back, and middle
    order_del = keys[::2] + list(reversed(keys[1::2]))
    for k in order_del:
        tx = db.begin()
        db.delete(tx, k)
        db.commit(tx)

    inv = db.debug_invariants()
    assert inv == {"height": 1, "leaf_count": 1, "sorted_keys": []}

    # Re-insert after full drain
    _commit_kv(db, {"alpha": 1, "beta": 2, "gamma": 3, "delta": 4, "epsilon": 5})
    inv2 = db.debug_invariants()
    assert inv2["sorted_keys"] == ["alpha", "beta", "delta", "epsilon", "gamma"]


def test_08_btree_varied_orders_3_and_5():
    for order in (3, 5):
        db = MVCCBPlusTree(order=order)
        rng = random.Random(order * 100)
        keys = [f"o{order}_{i:03d}" for i in range(150)]
        rng.shuffle(keys)
        _commit_kv(db, {k: k for k in keys})
        assert db.debug_invariants()["sorted_keys"] == sorted(keys)

        # Delete 120 keys
        tx = db.begin()
        for k in keys[:120]:
            db.delete(tx, k)
        db.commit(tx)
        inv = db.debug_invariants()
        assert inv["sorted_keys"] == sorted(keys[120:])


def test_09_range_scan_bounds_and_leaf_chain():
    db = MVCCBPlusTree(order=4)
    _commit_kv(db, {f"k{i:03d}": i for i in range(100)})

    tx = db.begin()
    assert db.range_scan(tx, "k050", "k040") == []
    assert db.range_scan(tx, "k010", "k015") == [(f"k{i:03d}", i) for i in range(10, 16)]
    assert db.range_scan(tx, "k095", "k999") == [(f"k{i:03d}", i) for i in range(95, 100)]
    assert db.range_scan(tx, "k000", "k000") == [("k000", 0)]
    db.commit(tx)


def test_10_range_scan_merges_uncommitted_writes_and_deletes():
    db = MVCCBPlusTree(order=4)
    _commit_kv(db, {"a": 1, "c": 3, "e": 5, "g": 7})

    tx = db.begin()
    db.put(tx, "b", 2)  # new uncommitted key
    db.put(tx, "c", 30)  # uncommitted overwrite
    db.delete(tx, "e")  # uncommitted delete
    db.put(tx, "z", 99)  # outside scan range

    assert db.range_scan(tx, "a", "g") == [("a", 1), ("b", 2), ("c", 30), ("g", 7)]
    db.abort(tx)

    tx2 = db.begin()
    assert db.range_scan(tx2, "a", "g") == [("a", 1), ("c", 3), ("e", 5), ("g", 7)]
    db.commit(tx2)


def test_11_mvcc_repeatable_read():
    db = MVCCBPlusTree(order=4)
    _commit_kv(db, {"x": "v1"})

    tx1 = db.begin()
    assert db.get(tx1, "x") == "v1"

    tx2 = db.begin()
    db.put(tx2, "x", "v2")
    db.commit(tx2)

    # tx1 must still see v1 (repeatable read)
    assert db.get(tx1, "x") == "v1"
    db.commit(tx1)

    tx3 = db.begin()
    assert db.get(tx3, "x") == "v2"
    db.commit(tx3)


def test_12_mvcc_uncommitted_writes_hidden():
    db = MVCCBPlusTree(order=4)
    _commit_kv(db, {"k": "init"})

    tx1 = db.begin()
    db.put(tx1, "k", "dirty")
    db.put(tx1, "new_k", "secret")

    tx2 = db.begin()
    assert db.get(tx2, "k") == "init"
    assert db.get(tx2, "new_k") is None
    db.commit(tx2)
    db.abort(tx1)


def test_13_mvcc_phantom_prevention_in_range_scan():
    db = MVCCBPlusTree(order=4)
    _commit_kv(db, {"k1": 1, "k5": 5})

    tx_reader = db.begin()
    first_scan = db.range_scan(tx_reader, "k0", "k9")
    assert first_scan == [("k1", 1), ("k5", 5)]

    # Concurrent writer inserts k3 and deletes k5 and commits
    tx_writer = db.begin()
    db.put(tx_writer, "k3", 3)
    db.delete(tx_writer, "k5")
    db.commit(tx_writer)

    # tx_reader must not see phantom k3 or deletion of k5
    second_scan = db.range_scan(tx_reader, "k0", "k9")
    assert second_scan == [("k1", 1), ("k5", 5)]
    db.commit(tx_reader)

    tx_after = db.begin()
    assert db.range_scan(tx_after, "k0", "k9") == [("k1", 1), ("k3", 3)]
    db.commit(tx_after)


def test_14_mvcc_deferred_tombstone_gc_with_active_reader():
    db = MVCCBPlusTree(order=4)
    _commit_kv(db, {"a": 1, "b": 2, "c": 3})

    tx_old = db.begin()
    tx_del = db.begin()
    db.delete(tx_del, "b")
    db.commit(tx_del)

    # Old reader still sees "b", so it must remain visible to tx_old
    assert db.get(tx_old, "b") == 2
    assert db.range_scan(tx_old, "a", "c") == [("a", 1), ("b", 2), ("c", 3)]

    # New reader does not see "b"
    tx_new = db.begin()
    assert db.get(tx_new, "b") is None
    assert db.range_scan(tx_new, "a", "c") == [("a", 1), ("c", 3)]
    db.commit(tx_new)

    # Once tx_old finishes, "b" should be physically GC'd from the B+Tree
    db.commit(tx_old)
    inv = db.debug_invariants()
    assert inv["sorted_keys"] == ["a", "c"]


def test_15_first_committer_wins_put_vs_put():
    db = MVCCBPlusTree(order=4)
    _commit_kv(db, {"balance": 100})

    tx1 = db.begin()
    tx2 = db.begin()
    db.put(tx1, "balance", 150)
    db.put(tx2, "balance", 200)

    ts1 = db.commit(tx1)
    assert ts1 >= 2

    with pytest.raises(ConflictError):
        db.commit(tx2)

    # tx2 should be closed after ConflictError
    with pytest.raises(ValueError):
        db.get(tx2, "balance")

    tx3 = db.begin()
    assert db.get(tx3, "balance") == 150
    db.commit(tx3)


def test_16_first_committer_wins_delete_vs_put_and_put_vs_delete():
    db = MVCCBPlusTree(order=4)
    _commit_kv(db, {"k1": "v1", "k2": "v2"})

    # Case A: tx1 deletes k1 and commits; tx2 tries to put k1 -> ConflictError
    tx1 = db.begin()
    tx2 = db.begin()
    db.delete(tx1, "k1")
    db.put(tx2, "k1", "v1_new")
    db.commit(tx1)
    with pytest.raises(ConflictError):
        db.commit(tx2)

    # Case B: tx3 puts k2 and commits; tx4 tries to delete k2 -> ConflictError
    tx3 = db.begin()
    tx4 = db.begin()
    db.put(tx3, "k2", "v2_new")
    db.delete(tx4, "k2")
    db.commit(tx3)
    with pytest.raises(ConflictError):
        db.commit(tx4)

    tx_check = db.begin()
    assert db.get(tx_check, "k1") is None
    assert db.get(tx_check, "k2") == "v2_new"
    db.commit(tx_check)


def test_17_first_committer_wins_atomic_multi_key_rollback():
    db = MVCCBPlusTree(order=4)
    _commit_kv(db, {"shared": 0})

    tx1 = db.begin()
    tx2 = db.begin()
    db.put(tx1, "shared", 1)
    db.put(tx2, "only_in_tx2", "must_not_persist")
    db.put(tx2, "shared", 2)

    db.commit(tx1)
    with pytest.raises(ConflictError):
        db.commit(tx2)

    tx3 = db.begin()
    assert db.get(tx3, "shared") == 1
    assert db.get(tx3, "only_in_tx2") is None
    db.commit(tx3)


def test_18_disjoint_concurrent_commits_succeed():
    db = MVCCBPlusTree(order=4)
    tx1 = db.begin()
    tx2 = db.begin()

    db.put(tx1, "user:1", {"name": "Alice"})
    db.put(tx2, "user:2", {"name": "Bob"})

    ts1 = db.commit(tx1)
    ts2 = db.commit(tx2)
    assert ts2 > ts1

    tx3 = db.begin()
    assert db.range_scan(tx3, "user:", "user:~") == [
        ("user:1", {"name": "Alice"}),
        ("user:2", {"name": "Bob"}),
    ]
    db.commit(tx3)


def test_19_abort_isolation_and_no_wal_pollution(tmp_path: Path):
    wal = tmp_path / "abort_test.wal"
    db = MVCCBPlusTree(wal_path=wal, order=4)
    _commit_kv(db, {"keep": 1})
    size_after_commit = wal.stat().st_size

    tx = db.begin()
    db.put(tx, "keep", 999)
    db.put(tx, "ghost", 42)
    db.abort(tx)

    assert wal.stat().st_size == size_after_commit

    reopened = MVCCBPlusTree(wal_path=wal, order=4)
    tx2 = reopened.begin()
    assert reopened.get(tx2, "keep") == 1
    assert reopened.get(tx2, "ghost") is None
    reopened.commit(tx2)


def test_20_wal_full_persistence_and_reopen_continuation(tmp_path: Path):
    wal = tmp_path / "engine.wal"
    db = MVCCBPlusTree(wal_path=wal, order=4)
    _commit_kv(db, {f"k{i:02d}": i for i in range(30)})

    tx_del = db.begin()
    for i in range(0, 30, 3):
        db.delete(tx_del, f"k{i:02d}")
    db.put(tx_del, "k01", 101)
    ts_last = db.commit(tx_del)

    # Reopen from WAL
    db2 = MVCCBPlusTree(wal_path=wal, order=4)
    inv = db2.debug_invariants()
    expected_keys = [f"k{i:02d}" for i in range(30) if i % 3 != 0]
    assert inv["sorted_keys"] == expected_keys

    tx_r = db2.begin()
    assert db2.get(tx_r, "k00") is None
    assert db2.get(tx_r, "k01") == 101
    assert db2.get(tx_r, "k02") == 2
    db2.commit(tx_r)

    # New commit after recovery gets strictly larger commit_ts and persists
    ts_next = _commit_kv(db2, {"post_recovery": True})
    assert ts_next > ts_last

    db3 = MVCCBPlusTree(wal_path=wal, order=4)
    tx3 = db3.begin()
    assert db3.get(tx3, "post_recovery") is True
    db3.commit(tx3)


def test_21_wal_truncated_tail_and_crc_bitflip_recovery(tmp_path: Path):
    # Part A: Truncated trailing frame
    wal_trunc = tmp_path / "trunc.wal"
    db = MVCCBPlusTree(wal_path=wal_trunc, order=4)
    _commit_kv(db, {"a": 1, "b": 2})
    _commit_kv(db, {"c": 3})
    good_bytes = wal_trunc.read_bytes()

    _commit_kv(db, {"d": 4, "e": 5})
    full_bytes = wal_trunc.read_bytes()
    assert len(full_bytes) > len(good_bytes) + 8

    # Truncate in the middle of the 3rd frame
    wal_trunc.write_bytes(full_bytes[:-5])
    recovered = MVCCBPlusTree(wal_path=wal_trunc, order=4)
    tx = recovered.begin()
    assert recovered.range_scan(tx, "a", "z") == [("a", 1), ("b", 2), ("c", 3)]
    recovered.commit(tx)
    recovered.debug_invariants()

    # Also test partial header (< 8 trailing bytes)
    wal_hdr = tmp_path / "partial_hdr.wal"
    wal_hdr.write_bytes(good_bytes + b"\x00\x00\x01")
    rec_hdr = MVCCBPlusTree(wal_path=wal_hdr, order=4)
    tx_h = rec_hdr.begin()
    assert rec_hdr.range_scan(tx_h, "a", "z") == [("a", 1), ("b", 2), ("c", 3)]
    rec_hdr.commit(tx_h)

    # Part B: Bit-flipped CRC32 corruption on trailing frame
    wal_crc = tmp_path / "crc_corrupt.wal"
    corrupted = bytearray(full_bytes)
    corrupted[-1] ^= 0x01  # flip 1 bit in last payload byte
    wal_crc.write_bytes(bytes(corrupted))

    rec_crc = MVCCBPlusTree(wal_path=wal_crc, order=4)
    tx_c = rec_crc.begin()
    assert rec_crc.range_scan(tx_c, "a", "z") == [("a", 1), ("b", 2), ("c", 3)]
    rec_crc.commit(tx_c)

    # Also verify frame format uses big-endian >II header
    length, _crc = struct.unpack_from(">II", good_bytes, 0)
    assert 0 < length < len(good_bytes)


def test_22_zero_third_party_imports():
    src_path = Path(inspect.getsourcefile(mvcc_btree) or "")
    assert src_path.exists()
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    stdlib = sys.stdlib_module_names
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
    third_party = imported - stdlib - {"__future__"}
    assert third_party == set(), f"Disallowed third-party imports: {sorted(third_party)}"
