import random
import time
import pytest
from rga_crdt import RGAText


def _sync_all(replicas: list[RGAText], ops: list[dict]) -> None:
    for r in replicas:
        for op in ops:
            r.apply_op(op)


def test_01_empty_initial_text():
    r = RGAText("A")
    assert r.text() == ""
    assert r.export_ops() == []


def test_02_sequential_local_inserts():
    r = RGAText("A")
    for i, ch in enumerate("hello"):
        r.local_insert(i, ch)
    assert r.text() == "hello"


def test_03_insert_middle_and_front():
    r = RGAText("A")
    r.local_insert(0, "a")
    r.local_insert(1, "c")
    r.local_insert(1, "b")
    r.local_insert(0, "0")
    assert r.text() == "0abc"


def test_04_local_delete_and_tombstone_index_skipping():
    r = RGAText("A")
    for i, ch in enumerate("abcd"):
        r.local_insert(i, ch)
    r.local_delete(1)  # delete 'b' -> "acd"
    assert r.text() == "acd"
    r.local_delete(1)  # delete 'c' -> "ad"
    assert r.text() == "ad"
    r.local_insert(1, "X")
    assert r.text() == "aXd"


def test_05_validation_errors():
    r = RGAText("A")
    with pytest.raises(ValueError):
        r.local_insert(0, "ab")
    with pytest.raises(ValueError):
        r.local_insert(0, "")
    with pytest.raises(IndexError):
        r.local_insert(1, "x")
    with pytest.raises(IndexError):
        r.local_insert(-1, "x")
    with pytest.raises(IndexError):
        r.local_delete(0)


def test_06_concurrent_insert_same_position_converges():
    a = RGAText("site-a")
    b = RGAText("site-b")
    op_a = a.local_insert(0, "A")
    op_b = b.local_insert(0, "B")
    a.apply_op(op_b)
    b.apply_op(op_a)
    assert a.text() == b.text()
    assert set(a.text()) == {"A", "B"}
    # (1, "site-b") > (1, "site-a") so 'B' precedes 'A'
    assert a.text() == "BA"


def test_07_concurrent_word_typing_no_interleaving():
    a = RGAText("alice")
    b = RGAText("bob")
    ops_a = [a.local_insert(i, ch) for i, ch in enumerate("HI")]
    ops_b = [b.local_insert(i, ch) for i, ch in enumerate("YO")]
    for op in ops_b:
        a.apply_op(op)
    for op in ops_a:
        b.apply_op(op)
    assert a.text() == b.text()
    assert a.text() in ("YOHI", "HIYO")


def test_08_lamport_clock_advances_on_remote_apply():
    a = RGAText("a")
    b = RGAText("b")
    ops = [a.local_insert(i, ch) for i, ch in enumerate("12345")]
    for op in ops:
        b.apply_op(op)
    op_b = b.local_insert(5, "6")
    assert op_b["id"][0] > 5
    a.apply_op(op_b)
    assert a.text() == "123456"


def test_09_idempotent_duplicate_insert_and_delete():
    a = RGAText("a")
    b = RGAText("b")
    op1 = a.local_insert(0, "x")
    op2 = a.local_delete(0)
    assert b.apply_op(op1) is True
    assert b.apply_op(op1) is False
    assert b.text() == "x"
    assert b.apply_op(op2) is True
    assert b.apply_op(op2) is False
    assert b.text() == ""


def test_10_out_of_order_insert_causal_buffering():
    a = RGAText("a")
    b = RGAText("b")
    op1 = a.local_insert(0, "H")
    op2 = a.local_insert(1, "i")
    op3 = a.local_insert(2, "!")
    # Deliver in reverse order!
    assert b.apply_op(op3) is False
    assert b.apply_op(op2) is False
    assert b.text() == ""
    assert b.apply_op(op1) is True
    assert b.text() == "Hi!"


def test_11_delete_arrives_before_insert_buffered():
    a = RGAText("a")
    b = RGAText("b")
    op_ins = a.local_insert(0, "Z")
    op_del = a.local_delete(0)
    assert b.apply_op(op_del) is False
    assert b.apply_op(op_ins) is True
    assert b.text() == ""


def test_12_insert_after_deleted_node_works():
    a = RGAText("a")
    b = RGAText("b")
    op1 = a.local_insert(0, "x")
    b.apply_op(op1)
    op_del = a.local_delete(0)
    op_ins = b.local_insert(1, "y")
    a.apply_op(op_ins)
    b.apply_op(op_del)
    assert a.text() == "y"
    assert b.text() == "y"


def test_13_three_way_shuffled_delivery_convergence():
    replicas = [RGAText(f"s{i}") for i in range(3)]
    all_ops = []
    for idx, word in enumerate(("foo", "bar", "baz")):
        for ch in word:
            pos = len(replicas[idx].text())
            all_ops.append(replicas[idx].local_insert(pos, ch))
    all_ops.append(replicas[0].local_delete(1))

    rng = random.Random(12345)
    for r in replicas:
        shuffled = list(all_ops)
        rng.shuffle(shuffled)
        for op in shuffled:
            r.apply_op(op)

    texts = {r.text() for r in replicas}
    assert len(texts) == 1
    assert len(next(iter(texts))) == 8


def test_14_export_ops_bootstraps_fresh_replica():
    a = RGAText("a")
    b = RGAText("b")
    for i, ch in enumerate("bench"):
        b.apply_op(a.local_insert(i, ch))
    a.apply_op(b.local_delete(2))
    a.apply_op(b.local_insert(2, "X"))

    c = RGAText("c")
    for op in a.export_ops():
        c.apply_op(op)
    assert c.text() == a.text() == b.text() == "beXch"


def test_15_delete_same_char_concurrently():
    a = RGAText("a")
    b = RGAText("b")
    op = a.local_insert(0, "k")
    b.apply_op(op)
    da = a.local_delete(0)
    db = b.local_delete(0)
    a.apply_op(db)
    b.apply_op(da)
    assert a.text() == ""
    assert b.text() == ""


def test_16_random_fuzz_convergence_5_replicas():
    rng = random.Random(99)
    replicas = [RGAText(f"r{i}") for i in range(5)]
    ops = []
    for step in range(80):
        r = replicas[step % 5]
        cur = r.text()
        if cur and rng.random() < 0.25:
            ops.append(r.local_delete(rng.randrange(len(cur))))
        else:
            pos = rng.randint(0, len(cur))
            ops.append(r.local_insert(pos, chr(ord("a") + (step % 26))))
        if step % 10 == 9:
            for target in replicas:
                batch = list(ops)
                rng.shuffle(batch)
                for op in batch:
                    target.apply_op(op)
    for target in replicas:
        batch = list(ops)
        rng.shuffle(batch)
        for op in batch:
            target.apply_op(op)
    assert len({r.text() for r in replicas}) == 1


def test_17_unicode_characters_supported():
    a = RGAText("a")
    b = RGAText("b")
    ops = [a.local_insert(i, ch) for i, ch in enumerate("你好世界")]
    for op in reversed(ops):
        b.apply_op(op)
    assert b.text() == "你好世界"


def test_18_performance_1000_ops():
    a = RGAText("a")
    b = RGAText("b")
    t0 = time.perf_counter()
    ops = [a.local_insert(i, chr(65 + (i % 26))) for i in range(1000)]
    for op in ops:
        b.apply_op(op)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert len(b.text()) == 1000
    assert elapsed_ms < 1000.0
