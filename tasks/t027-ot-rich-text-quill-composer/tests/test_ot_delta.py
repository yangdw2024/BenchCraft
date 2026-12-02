"""Rigorous 22-test suite for Quill-Delta Rich-Text OT Engine (T-027)."""
from __future__ import annotations

import ast
import inspect
import random
import sys
from pathlib import Path
from typing import Any

import pytest

import ot_delta
from ot_delta import Delta


def _assert_canonical(delta: Delta, *, allow_trailing_retain: bool = False) -> None:
    ops = delta.ops
    for i, op in enumerate(ops):
        keys = set(op.keys())
        primary = keys & {"insert", "retain", "delete"}
        assert len(primary) == 1, f"Invalid op keys: {op!r}"
        kind = next(iter(primary))
        if kind == "insert":
            assert isinstance(op["insert"], str) and len(op["insert"]) > 0
            if "attributes" in op:
                assert isinstance(op["attributes"], dict) and len(op["attributes"]) > 0
                assert all(v is not None for v in op["attributes"].values()), (
                    f"Insert op must strip None attribute values: {op!r}"
                )
        elif kind == "retain":
            assert isinstance(op["retain"], int) and op["retain"] > 0
            if "attributes" in op:
                assert isinstance(op["attributes"], dict) and len(op["attributes"]) > 0
        else:
            assert isinstance(op["delete"], int) and op["delete"] > 0
            assert "attributes" not in op

        if i > 0:
            prev = ops[i - 1]
            # No adjacent mergeable ops
            assert not ("delete" in prev and "delete" in op), f"Unmerged deletes: {ops!r}"
            assert not ("delete" in prev and "insert" in op), (
                f"Non-canonical delete-before-insert: {ops!r}"
            )
            if "insert" in prev and "insert" in op:
                assert prev.get("attributes") != op.get("attributes"), (
                    f"Unmerged inserts: {ops!r}"
                )
            if "retain" in prev and "retain" in op:
                assert prev.get("attributes") != op.get("attributes"), (
                    f"Unmerged retains: {ops!r}"
                )

    if ops and not allow_trailing_retain:
        last = ops[-1]
        assert not ("retain" in last and "attributes" not in last), (
            f"Trailing bare retain must be stripped: {ops!r}"
        )


def _marker_offset(transformed: Delta) -> int:
    offset = 0
    for op in transformed.ops:
        if "insert" in op and op["insert"] == "\u2603":
            return offset
        if "retain" in op:
            offset += op["retain"]
        elif "insert" in op:
            offset += len(op["insert"])
    raise AssertionError(f"Marker not found in {transformed!r}")


def _random_attrs(rng: random.Random, *, allow_none: bool) -> dict[str, Any] | None:
    if rng.random() < 0.45:
        return None
    attrs: dict[str, Any] = {}
    if rng.random() < 0.5:
        attrs["bold"] = rng.choice([True, False, None] if allow_none else [True, False])
    if rng.random() < 0.4:
        attrs["italic"] = rng.choice([True, None] if allow_none else [True])
    if rng.random() < 0.4:
        attrs["color"] = rng.choice(["red", "blue", "green", None] if allow_none else ["red", "blue", "green"])
    if rng.random() < 0.25:
        attrs["size"] = rng.choice([12, 16, None] if allow_none else [12, 16])
    return attrs or None


def _random_doc(rng: random.Random, max_len: int = 18) -> Delta:
    total = rng.randint(0, max_len)
    alphabet = "abcdefxy"
    d = Delta()
    rem = total
    while rem > 0:
        chunk = rng.randint(1, min(4, rem))
        text = "".join(rng.choice(alphabet) for _ in range(chunk))
        d.insert(text, _random_attrs(rng, allow_none=False))
        rem -= chunk
    return d.chop()


def _random_delta(rng: random.Random, doc_len: int) -> Delta:
    d = Delta()
    rem = doc_len
    alphabet = "MNOPQRST"
    steps = rng.randint(0, 7)
    for _ in range(steps):
        choices = ["insert"]
        if rem > 0:
            choices.extend(["retain", "retain", "delete"])
        kind = rng.choice(choices)
        if kind == "insert":
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 3)))
            d.insert(text, _random_attrs(rng, allow_none=False))
        elif kind == "retain":
            n = rng.randint(1, rem)
            d.retain(n, _random_attrs(rng, allow_none=True))
            rem -= n
        else:
            n = rng.randint(1, rem)
            d.delete(n)
            rem -= n
    return d.chop()


def test_01_ast_zero_third_party_imports():
    src = Path(inspect.getfile(ot_delta)).read_text(encoding="utf-8")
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


def test_02_normalization_strip_zero_and_merge_adjacent():
    d = Delta(
        [
            {"insert": ""},
            {"insert": "he"},
            {"insert": "llo"},
            {"insert": " ", "attributes": {"bold": True}},
            {"insert": "world", "attributes": {"bold": True}},
            {"insert": "!", "attributes": {"italic": True}},
            {"retain": 0},
            {"retain": 2, "attributes": {"color": "red"}},
            {"retain": 3, "attributes": {"color": "red"}},
            {"retain": 1, "attributes": {"color": "blue"}},
            {"delete": 0},
            {"delete": 2},
            {"delete": 4},
        ]
    )
    assert d.ops == [
        {"insert": "hello"},
        {"insert": " world", "attributes": {"bold": True}},
        {"insert": "!", "attributes": {"italic": True}},
        {"retain": 5, "attributes": {"color": "red"}},
        {"retain": 1, "attributes": {"color": "blue"}},
        {"delete": 6},
    ]
    _assert_canonical(d)


def test_03_normalization_trailing_retain_and_empty_attrs():
    # Trailing bare retain stripped in constructor; empty attrs omitted
    d1 = Delta(
        [
            {"insert": "abc", "attributes": {}},
            {"insert": "def", "attributes": {"bold": None}},
            {"retain": 4, "attributes": {}},
        ]
    )
    assert d1.ops == [{"insert": "abcdef"}]
    _assert_canonical(d1)

    # Trailing retain WITH attributes (including None removal) is kept
    d2 = Delta([{"retain": 2}, {"retain": 3, "attributes": {"bold": None}}])
    assert d2.ops == [{"retain": 2}, {"retain": 3, "attributes": {"bold": None}}]
    _assert_canonical(d2)

    # Canonical insert-before-delete ordering merges across delete boundary
    d3 = Delta([{"insert": "a"}, {"delete": 2}, {"insert": "bc"}, {"delete": 3}])
    assert d3.ops == [{"insert": "abc"}, {"delete": 5}]
    _assert_canonical(d3)


def test_04_fluent_builder_and_length_equality():
    d = Delta().retain(5).insert("hi", {"bold": True}).delete(2)
    assert d.ops == [
        {"retain": 5},
        {"insert": "hi", "attributes": {"bold": True}},
        {"delete": 2},
    ]
    assert d.length() == 9
    assert d == Delta([{"retain": 5}, {"insert": "hi", "attributes": {"bold": True}}, {"delete": 2}])
    assert d != Delta().retain(5).insert("hi")

    # Builder retains trailing bare retain until chop()
    d2 = Delta().insert("x").retain(4)
    assert d2.ops == [{"insert": "x"}, {"retain": 4}]
    assert d2.chop().ops == [{"insert": "x"}]

    # Defensive copy against external mutation
    src_attrs = {"bold": True}
    src_ops = [{"insert": "abc", "attributes": src_attrs}]
    d3 = Delta(src_ops)
    src_attrs["bold"] = False
    src_ops.append({"delete": 1})
    assert d3.ops == [{"insert": "abc", "attributes": {"bold": True}}]

    # Validation errors
    with pytest.raises(ValueError):
        Delta([{"retain": -1}])
    with pytest.raises(ValueError):
        Delta([{"delete": -2}])
    with pytest.raises(ValueError):
        Delta([{"delete": 1, "attributes": {"bold": True}}])
    with pytest.raises(ValueError):
        Delta([{"insert": "a", "delete": 1}])
    with pytest.raises(ValueError):
        Delta([{"retain": True}])


def test_05_apply_basic_and_rich_attributes():
    doc = Delta().insert("Hello ").insert("World", {"bold": True, "color": "red"})
    edit = (
        Delta()
        .retain(6, {"italic": True})
        .retain(5, {"bold": None, "underline": True})
        .insert("!", {"color": "blue"})
    )
    out = edit.apply(doc)
    assert out.ops == [
        {"insert": "Hello ", "attributes": {"italic": True}},
        {"insert": "World", "attributes": {"color": "red", "underline": True}},
        {"insert": "!", "attributes": {"color": "blue"}},
    ]
    _assert_canonical(out)

    # Deletion and partial formatting split
    edit2 = Delta().retain(2).delete(4).retain(2, {"color": None})
    out2 = edit2.apply(out)
    assert out2.ops == [
        {"insert": "He", "attributes": {"italic": True}},
        {"insert": "Wo", "attributes": {"underline": True}},
        {"insert": "rld", "attributes": {"color": "red", "underline": True}},
        {"insert": "!", "attributes": {"color": "blue"}},
    ]
    _assert_canonical(out2)


def test_06_apply_validation_errors():
    doc = Delta().insert("abcd")
    with pytest.raises(ValueError):
        Delta().retain(5).apply(doc)
    with pytest.raises(ValueError):
        Delta().retain(2).delete(3).apply(doc)
    # Non-document Delta rejected
    not_a_doc = Delta([{"retain": 2}, {"insert": "x"}])
    with pytest.raises(ValueError):
        Delta().insert("y").apply(not_a_doc)
    not_a_doc_del = Delta([{"delete": 1}])
    with pytest.raises(ValueError):
        Delta().apply(not_a_doc_del)


def test_07_compose_inserts_retains_deletes():
    # Partial delete cancels part of previous insert
    a = Delta().insert("abcdef")
    b = Delta().retain(1).delete(3).insert("XY")
    c = a.compose(b)
    assert c.ops == [{"insert": "aXYef"}]
    _assert_canonical(c)

    # Full cancellation
    assert Delta().insert("abc").compose(Delta().delete(3)).ops == []

    # Delete followed by insert at same offset
    d1 = Delta().retain(2).delete(3)
    d2 = Delta().retain(2).insert("ZZ")
    comp = d1.compose(d2)
    assert comp.ops == [{"retain": 2}, {"insert": "ZZ"}, {"delete": 3}]
    _assert_canonical(comp)


def test_08_compose_attribute_null_semantics():
    # retain + retain keeps None so attribute removal propagates
    r1 = Delta().retain(4, {"bold": True, "color": "red"})
    r2 = Delta().retain(4, {"bold": None, "italic": True})
    comp_r = r1.compose(r2)
    assert comp_r.ops == [
        {"retain": 4, "attributes": {"bold": None, "color": "red", "italic": True}}
    ]
    _assert_canonical(comp_r)

    # Applying comp_r to an inserted bold run removes bold
    base = Delta().insert("abcd", {"bold": True})
    assert base.compose(comp_r).ops == [
        {"insert": "abcd", "attributes": {"color": "red", "italic": True}}
    ]

    # insert + retain strips None (keep_null=False)
    i1 = Delta().insert("abcd", {"bold": True})
    i2 = Delta().retain(4, {"bold": None})
    assert i1.compose(i2).ops == [{"insert": "abcd"}]

    # retain null followed by retain non-null restores value
    r3 = Delta().retain(3, {"bold": None}).compose(Delta().retain(3, {"bold": True}))
    assert r3.ops == [{"retain": 3, "attributes": {"bold": True}}]


def test_09_compose_associativity_complex():
    cases = [
        (
            Delta().retain(1).insert("AB", {"bold": True}).delete(2),
            Delta().retain(2, {"bold": None, "color": "red"}).delete(1).insert("Z"),
            Delta().delete(1).retain(2, {"color": None}).insert("!", {"italic": True}),
        ),
        (
            Delta().delete(3).insert("xy"),
            Delta().retain(1).delete(1).insert("p", {"bold": True}),
            Delta().retain(2, {"bold": None}),
        ),
        (
            Delta().retain(4, {"bold": True}),
            Delta().retain(2, {"bold": None}).retain(2, {"italic": True}),
            Delta().retain(1, {"bold": True}).delete(2),
        ),
    ]
    for a, b, c in cases:
        lhs = a.compose(b).compose(c)
        rhs = a.compose(b.compose(c))
        assert lhs == rhs, f"Associativity failed: {lhs!r} != {rhs!r}"
        _assert_canonical(lhs)


def test_10_transform_insert_insert_both_priorities():
    a = Delta().retain(2).insert("AAA")
    b = Delta().retain(2).insert("BB")

    # a wins tie
    b_prime = a.transform(b, priority=True)
    a_prime = b.transform(a, priority=False)
    assert b_prime.ops == [{"retain": 5}, {"insert": "BB"}]
    assert a_prime.ops == [{"retain": 2}, {"insert": "AAA"}]
    assert a.compose(b_prime) == b.compose(a_prime)
    assert a.compose(b_prime).ops == [{"retain": 2}, {"insert": "AAABB"}]

    # b wins tie
    b_prime2 = a.transform(b, priority=False)
    a_prime2 = b.transform(a, priority=True)
    assert a.compose(b_prime2) == b.compose(a_prime2)
    assert a.compose(b_prime2).ops == [{"retain": 2}, {"insert": "BBAAA"}]


def test_11_transform_insert_delete_and_delete_insert():
    doc = Delta().insert("0123456789")
    # Insert inside deleted range, at start, and at end
    for ins_pos in (2, 4, 6):
        a = Delta().retain(2).delete(4)  # deletes "2345"
        b = Delta().retain(ins_pos).insert("XY")
        for p in (True, False):
            b_prime = a.transform(b, priority=p)
            a_prime = b.transform(a, priority=not p)
            assert a.compose(b_prime) == b.compose(a_prime)
            assert doc.compose(a).compose(b_prime) == doc.compose(b).compose(a_prime)


def test_12_transform_delete_delete_overlap():
    doc = Delta().insert("0123456789")
    pairs = [
        (Delta().retain(2).delete(4), Delta().retain(4).delete(4)),  # partial overlap
        (Delta().retain(1).delete(6), Delta().retain(2).delete(3)),  # full containment
        (Delta().retain(2).delete(3), Delta().retain(2).delete(3)),  # identical
        (Delta().retain(1).delete(2), Delta().retain(5).delete(2)),  # disjoint
    ]
    for a, b in pairs:
        b_prime = a.transform(b, priority=True)
        a_prime = b.transform(a, priority=False)
        assert a.compose(b_prime) == b.compose(a_prime)
        assert doc.compose(a).compose(b_prime) == doc.compose(b).compose(a_prime)


def test_13_transform_retain_attr_conflicts():
    doc = Delta().insert("abcdef", {"bold": True, "color": "black"})
    a = Delta().retain(4, {"bold": None, "color": "red", "italic": True})
    b = Delta().retain(2, {"bold": True, "color": "blue", "underline": True}).retain(
        4, {"color": None}
    )

    # a has priority
    b_prime = a.transform(b, priority=True)
    a_prime = b.transform(a, priority=False)
    assert a.compose(b_prime) == b.compose(a_prime)
    res_a = doc.compose(a).compose(b_prime)
    res_b = doc.compose(b).compose(a_prime)
    assert res_a == res_b
    # On chars 0..1: a's bold=None and color="red" win; b's underline=True preserved
    assert res_a.ops[0] == {
        "insert": "ab",
        "attributes": {"color": "red", "italic": True, "underline": True},
    }

    # b has priority
    b_prime2 = a.transform(b, priority=False)
    a_prime2 = b.transform(a, priority=True)
    assert a.compose(b_prime2) == b.compose(a_prime2)
    res2 = doc.compose(a).compose(b_prime2)
    assert res2 == doc.compose(b).compose(a_prime2)
    assert res2.ops[0] == {
        "insert": "ab",
        "attributes": {"bold": True, "color": "blue", "italic": True, "underline": True},
    }


def test_14_transform_delete_vs_retain_attr():
    doc = Delta().insert("01234567")
    a = Delta().retain(2).delete(4)  # deletes "2345"
    b = Delta().retain(1).retain(6, {"bold": True})  # bolds "123456"

    b_prime = a.transform(b, priority=True)
    a_prime = b.transform(a, priority=False)
    assert b_prime.ops == [{"retain": 1}, {"retain": 2, "attributes": {"bold": True}}]
    assert a.compose(b_prime) == b.compose(a_prime)
    final = doc.compose(a).compose(b_prime)
    assert final == doc.compose(b).compose(a_prime)
    assert final.ops == [
        {"insert": "0"},
        {"insert": "16", "attributes": {"bold": True}},
        {"insert": "7"},
    ]


def test_15_transform_position_inserts_and_priority():
    d = Delta().insert("ABC")
    assert d.transform_position(0, priority=False) == 0
    assert d.transform_position(0, priority=True) == 3
    assert d.transform_position(2, priority=False) == 5
    assert d.transform_position(2, priority=True) == 5

    # Multiple styled inserts at offset 0
    d2 = Delta().insert("AB").insert("CD", {"bold": True})
    assert d2.transform_position(0, priority=False) == 0
    assert d2.transform_position(0, priority=True) == 4
    assert d2.transform_position(1, priority=False) == 5


def test_16_transform_position_deletes_and_mixed():
    d = Delta().retain(2).delete(4)
    assert d.transform_position(0) == 0
    assert d.transform_position(2) == 2
    assert d.transform_position(4) == 2
    assert d.transform_position(6) == 2
    assert d.transform_position(9) == 5

    # Mixed insert + delete + retain checked against marker theorem
    mixed = Delta().retain(1).delete(3).insert("XY").retain(2).delete(2).insert("Z")
    for idx in range(10):
        for prio in (False, True):
            expected = _marker_offset(
                mixed.transform(Delta().retain(idx).insert("\u2603"), priority=prio)
            )
            assert mixed.transform_position(idx, priority=prio) == expected

    with pytest.raises(ValueError):
        mixed.transform_position(-1)


def test_17_invert_insert_delete_retain_simple():
    base = Delta().insert("Hello World")
    d = Delta().retain(5).insert(" Brave").delete(6).insert("!")
    after = base.compose(d)
    assert after.ops == [{"insert": "Hello Brave!"}]
    inv = d.invert(base)
    _assert_canonical(inv)
    assert after.compose(inv) == base


def test_18_invert_rich_attributes_across_runs():
    base = (
        Delta()
        .insert("aa", {"bold": True, "color": "red"})
        .insert("bb", {"color": "green"})
        .insert("cc")
    )
    # Apply formatting spanning all three runs:
    # - bold: True -> no-op on "aa", added on "bb"/"cc"
    # - color: "blue" -> changed from "red" on "aa", from "green" on "bb", added on "cc"
    # - italic: None -> no-op everywhere (not present in base)
    # Also delete "b" from second run and insert styled "ZZ"
    edit = (
        Delta()
        .retain(3, {"bold": True, "color": "blue", "italic": None})
        .delete(1)
        .insert("ZZ", {"underline": True})
        .retain(2, {"bold": True, "color": None})
    )
    after = base.compose(edit)
    inv = edit.invert(base)
    _assert_canonical(inv)
    assert after.compose(inv) == base
    # Check minimality on "aa": bold was already True, so inverse should NOT touch bold on first 2 chars
    assert inv.ops[0] == {"retain": 2, "attributes": {"color": "red"}}


def test_19_invert_validation_errors():
    base = Delta().insert("abc")
    with pytest.raises(ValueError):
        Delta().retain(4).invert(base)
    with pytest.raises(ValueError):
        Delta().delete(4).invert(base)
    with pytest.raises(ValueError):
        Delta().insert("x").invert(Delta([{"retain": 2}, {"insert": "a"}]))


def test_20_unicode_and_emoji_offsets():
    doc = Delta().insert("你好🚀世界", {"lang": "zh"})
    assert doc.length() == 5
    a = Delta().retain(2).insert("✨", {"bold": True}).delete(1)  # replaces 🚀 with ✨
    b = Delta().retain(3).insert("!", {"lang": "en"})  # after 🚀

    b_prime = a.transform(b, priority=True)
    a_prime = b.transform(a, priority=False)
    final_a = doc.compose(a).compose(b_prime)
    final_b = doc.compose(b).compose(a_prime)
    assert final_a == final_b
    assert "".join(op["insert"] for op in final_a.ops) == "你好✨!世界"

    # Invert restores exact Unicode document
    inv = a.invert(doc)
    assert doc.compose(a).compose(inv) == doc
    assert a.transform_position(3, priority=True) == 3


def test_21_three_way_concurrent_convergence():
    doc = (
        Delta()
        .insert("alpha ", {"bold": True})
        .insert("beta ", {"color": "red"})
        .insert("gamma")
    )
    a = Delta().retain(3).insert("11", {"italic": True}).delete(4).retain(3, {"bold": None})
    b = Delta().retain(5, {"color": "blue"}).delete(5).insert("222")
    c = Delta().insert("00").retain(6, {"underline": True}).retain(4, {"color": None}).delete(2)

    # Order 1: a -> b' -> c'' (priority order: a > b > c)
    b1 = a.transform(b, priority=True)
    c1 = a.transform(c, priority=True)
    c12 = b1.transform(c1, priority=True)
    doc_abc = doc.compose(a).compose(b1).compose(c12)

    # Order 2: b -> a' -> c'' (same tie-break priority: a > b > c)
    a2 = b.transform(a, priority=False)
    c2 = b.transform(c, priority=True)
    c21 = a2.transform(c2, priority=True)
    doc_bac = doc.compose(b).compose(a2).compose(c21)

    # Order 3: c -> a' -> b'' (same tie-break priority: a > b > c)
    a3 = c.transform(a, priority=False)
    b3 = c.transform(b, priority=False)
    b31 = a3.transform(b3, priority=True)
    doc_cab = doc.compose(c).compose(a3).compose(b31)

    assert doc_abc == doc_bac == doc_cab
    _assert_canonical(doc_abc)


def test_22_randomized_property_fuzzer_300_cases():
    rng = random.Random(20261201)
    for case_idx in range(300):
        doc = _random_doc(rng, max_len=16)
        n = doc.length()
        a = _random_delta(rng, n)
        b = _random_delta(rng, n)

        # 1. apply() == doc.compose() and canonical output
        doc_a = a.apply(doc)
        assert doc_a == doc.compose(a), f"case {case_idx}: apply mismatch"
        _assert_canonical(doc_a)

        # 2. invert() round-trip
        inv_a = a.invert(doc)
        _assert_canonical(inv_a)
        assert doc_a.compose(inv_a) == doc, f"case {case_idx}: invert round-trip failed"

        # 3. compose() associativity on sequential deltas a -> b_seq -> c_seq
        b_seq = _random_delta(rng, doc_a.length())
        doc_ab = doc_a.compose(b_seq)
        c_seq = _random_delta(rng, doc_ab.length())
        lhs = a.compose(b_seq).compose(c_seq)
        rhs = a.compose(b_seq.compose(c_seq))
        assert lhs == rhs, f"case {case_idx}: compose associativity failed"
        _assert_canonical(lhs)
        assert doc.compose(lhs) == doc_ab.compose(c_seq)

        # 4. TP1 convergence for BOTH priority polarities
        for prio in (True, False):
            b_prime = a.transform(b, priority=prio)
            a_prime = b.transform(a, priority=not prio)
            _assert_canonical(b_prime)
            _assert_canonical(a_prime)
            comp1 = a.compose(b_prime)
            comp2 = b.compose(a_prime)
            assert comp1 == comp2, f"case {case_idx} prio={prio}: delta TP1 failed"
            assert doc.compose(a).compose(b_prime) == doc.compose(b).compose(a_prime), (
                f"case {case_idx} prio={prio}: doc TP1 failed"
            )

        # 5. transform_position matches marker-insert transform
        idx = rng.randint(0, n)
        for prio in (False, True):
            marker = Delta().retain(idx).insert("\u2603")
            expected_pos = _marker_offset(a.transform(marker, priority=prio))
            got_pos = a.transform_position(idx, priority=prio)
            assert got_pos == expected_pos, (
                f"case {case_idx} idx={idx} prio={prio}: transform_position {got_pos} != {expected_pos}"
            )
