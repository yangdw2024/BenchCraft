import ast
import hashlib
import inspect
import json
import random
import sys
from pathlib import Path

import pytest

import mpt_trie
from mpt_trie import MerklePatriciaTrie, verify_proof


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fresh_trie(items: dict[bytes, bytes]) -> MerklePatriciaTrie:
    t = MerklePatriciaTrie()
    for k, v in items.items():
        t.put(k, v)
    return t


def test_01_empty_trie_basics():
    t = MerklePatriciaTrie()
    expected_empty = _sha256(b'{"type":"empty"}')
    assert t.root_hash() == expected_empty
    assert len(t.root_hash()) == 64
    assert t.get(b"") is None
    assert t.get(b"alpha") is None
    assert t.delete(b"") is False
    assert t.delete(b"alpha") is False
    assert t.root_hash() == expected_empty


def test_02_single_key_put_get_overwrite_delete():
    t = MerklePatriciaTrie()
    t.put(b"\xab", b"hi")
    assert t.get(b"\xab") == b"hi"
    assert t.get(b"\xac") is None

    expected_leaf = _sha256(b'{"path":"ab","type":"leaf","value":"6869"}')
    assert t.root_hash() == expected_leaf

    # Overwrite value
    t.put(b"\xab", b"world")
    assert t.get(b"\xab") == b"world"
    assert t.root_hash() == _sha256(
        b'{"path":"ab","type":"leaf","value":"776f726c64"}'
    )

    # Delete returns True once, then False, and restores exact empty hash
    assert t.delete(b"\xab") is True
    assert t.get(b"\xab") is None
    assert t.delete(b"\xab") is False
    assert t.root_hash() == _sha256(b'{"type":"empty"}')


def test_03_empty_key_and_empty_value():
    t = MerklePatriciaTrie()
    t.put(b"", b"")
    assert t.get(b"") == b""
    assert t.root_hash() == _sha256(b'{"path":"","type":"leaf","value":""}')

    t.put(b"\x00", b"zero")
    t.put(b"\x01", b"")
    assert t.get(b"") == b""
    assert t.get(b"\x00") == b"zero"
    assert t.get(b"\x01") == b""

    # Deleting empty key collapses appropriately if only one child remains
    assert t.delete(b"\x01") is True
    assert t.get(b"\x01") is None
    assert t.root_hash() == _fresh_trie({b"": b"", b"\x00": b"zero"}).root_hash()

    assert t.delete(b"\x00") is True
    assert t.root_hash() == _sha256(b'{"path":"","type":"leaf","value":""}')

    assert t.delete(b"") is True
    assert t.root_hash() == _sha256(b'{"type":"empty"}')


def test_04_nibble_prefix_sharing_extension_and_branch():
    t = MerklePatriciaTrie()
    t.put(b"\xab\x12", b"v1")
    t.put(b"\xab\x1f", b"v2")
    t.put(b"\xab\x20", b"v3")

    assert t.get(b"\xab\x12") == b"v1"
    assert t.get(b"\xab\x1f") == b"v2"
    assert t.get(b"\xab\x20") == b"v3"

    # Inspect canonical node chain via proof
    proof = t.prove(b"\xab\x12")
    nodes = [json.loads(p.decode("utf-8")) for p in proof]
    assert nodes[0]["type"] == "extension"
    assert nodes[0]["path"] == "ab"
    assert nodes[1]["type"] == "branch"
    # Slot 1 leads to Branch splitting on 2 vs f
    assert nodes[2]["type"] == "branch"
    assert nodes[3]["type"] == "leaf"
    assert nodes[3]["path"] == ""
    assert bytes.fromhex(nodes[3]["value"]) == b"v1"


def test_05_prefix_is_another_key():
    t = MerklePatriciaTrie()
    t.put(b"\x12", b"short")
    t.put(b"\x12\x34", b"mid")
    t.put(b"\x12\x34\x56", b"long")

    assert t.get(b"\x12") == b"short"
    assert t.get(b"\x12\x34") == b"mid"
    assert t.get(b"\x12\x34\x56") == b"long"

    # Update prefix key
    t.put(b"\x12", b"short2")
    assert t.get(b"\x12") == b"short2"
    assert t.get(b"\x12\x34") == b"mid"
    assert t.get(b"\x12\x34\x56") == b"long"

    # Delete middle prefix key
    assert t.delete(b"\x12\x34") is True
    assert t.get(b"\x12\x34") is None
    assert t.root_hash() == _fresh_trie({b"\x12": b"short2", b"\x12\x34\x56": b"long"}).root_hash()

    # Delete shortest prefix key -> extension/leaf merge
    assert t.delete(b"\x12") is True
    assert t.root_hash() == _fresh_trie({b"\x12\x34\x56": b"long"}).root_hash()


def test_06_insertion_order_independence():
    dataset = [
        (b"", b"root"),
        (b"\x00", b"a"),
        (b"\x00\x01", b"b"),
        (b"\x00\x02", b"c"),
        (b"\x00\x02\x30", b"d"),
        (b"\x00\x02\x3f", b"e"),
        (b"\x0f", b"f"),
        (b"\x10\x20\x30", b"g"),
        (b"\x10\x20\x31", b"h"),
        (b"\x10\x2f\x99", b"i"),
        (b"\xab\xcd", b"j"),
        (b"\xab\xce", b"k"),
        (b"\xab\xcd\xef", b"l"),
        (b"\xff" * 8, b"m"),
        (b"\xff" * 7 + b"\xfe", b"n"),
    ]

    rng = random.Random(1337)
    hashes = set()
    for _ in range(6):
        perm = list(dataset)
        rng.shuffle(perm)
        t = MerklePatriciaTrie()
        for k, v in perm:
            t.put(k, v)
        hashes.add(t.root_hash())
        for k, v in dataset:
            assert t.get(k) == v

    assert len(hashes) == 1


def test_07_delete_collapse_branch_to_leaf():
    t = MerklePatriciaTrie()
    t.put(b"\xab", b"hi")
    h_before = t.root_hash()

    t.put(b"\xac", b"yo")
    assert t.root_hash() != h_before

    assert t.delete(b"\xac") is True
    assert t.root_hash() == h_before
    proof = t.prove(b"\xab")
    assert len(proof) == 1
    assert json.loads(proof[0].decode("utf-8")) == {
        "type": "leaf",
        "path": "ab",
        "value": b"hi".hex(),
    }


def test_08_delete_collapse_branch_to_extension_and_merge():
    # Extension("aa") -> Branch(1: Extension("bb") -> Branch(0: Leaf, 1: Leaf), 2: Leaf)
    t = MerklePatriciaTrie()
    t.put(b"\xaa\x1b\xb0", b"x0")
    t.put(b"\xaa\x1b\xb1", b"x1")
    t.put(b"\xaa\x20", b"sib")

    # Deleting sibling at slot 2 forces:
    # outer Branch -> collapses to Extension("1bb", inner_branch)
    # outer Extension("aa") -> merges with Extension("1bb") into Extension("aa1bb", inner_branch)!
    assert t.delete(b"\xaa\x20") is True

    fresh = _fresh_trie({b"\xaa\x1b\xb0": b"x0", b"\xaa\x1b\xb1": b"x1"})
    assert t.root_hash() == fresh.root_hash()

    proof = t.prove(b"\xaa\x1b\xb0")
    nodes = [json.loads(p.decode("utf-8")) for p in proof]
    assert nodes[0]["type"] == "extension"
    assert nodes[0]["path"] == "aa1bb"
    assert nodes[1]["type"] == "branch"
    assert nodes[2]["type"] == "leaf"
    # Ensure no consecutive extensions anywhere in proof
    for a, b in zip(nodes, nodes[1:]):
        assert not (a["type"] == "extension" and b["type"] == "extension")


def test_09_delete_collapse_branch_with_value_only():
    t = MerklePatriciaTrie()
    t.put(b"\x5a\x70", b"prefix_val")
    t.put(b"\x5a\x70\x99", b"child_val")

    # Delete child -> Branch has c=0, v=1 -> collapses to Leaf("") -> merges with Extension("5a70")!
    assert t.delete(b"\x5a\x70\x99") is True
    assert t.root_hash() == _fresh_trie({b"\x5a\x70": b"prefix_val"}).root_hash()

    proof = t.prove(b"\x5a\x70")
    assert len(proof) == 1
    assert json.loads(proof[0].decode("utf-8")) == {
        "type": "leaf",
        "path": "5a70",
        "value": b"prefix_val".hex(),
    }


def test_10_delete_collapse_50_keys_canonicality():
    rng = random.Random(2026)
    prefixes = [b"", b"\x00", b"\x00\x01", b"\xab", b"\xab\xcd", b"\xab\xce", b"\xff"]
    kv: dict[bytes, bytes] = {}
    while len(kv) < 50:
        pref = rng.choice(prefixes)
        suffix = bytes(rng.randint(0, 255) for _ in range(rng.randint(0, 4)))
        k = pref + suffix
        if k not in kv:
            kv[k] = f"val-{len(kv)}".encode("utf-8")

    t = MerklePatriciaTrie()
    keys = list(kv.keys())
    rng.shuffle(keys)
    for k in keys:
        t.put(k, kv[k])

    to_delete = list(keys)
    rng.shuffle(to_delete)
    to_delete = to_delete[:30]
    for k in to_delete:
        assert t.delete(k) is True
        del kv[k]

    fresh = _fresh_trie(kv)
    assert t.root_hash() == fresh.root_hash()
    for k, v in kv.items():
        assert t.get(k) == v
    for k in to_delete:
        assert t.get(k) is None


def test_11_inclusion_proofs_all_node_shapes():
    items = {
        b"": b"at_root_branch",
        b"\x12": b"at_nested_branch",
        b"\x12\x34": b"leaf_one",
        b"\x12\x35": b"",
        b"\x99\xaa\xbb\xcc": b"deep_leaf",
    }
    t = _fresh_trie(items)
    root = t.root_hash()

    for k, expected in items.items():
        proof = t.prove(k)
        ok, val = verify_proof(root, k, proof)
        assert ok is True
        assert val == expected


def test_12_non_inclusion_proof_empty_trie():
    t = MerklePatriciaTrie()
    root = t.root_hash()
    for k in (b"", b"\x00", b"missing"):
        proof = t.prove(k)
        assert proof == [b'{"type":"empty"}']
        ok, val = verify_proof(root, k, proof)
        assert ok is True
        assert val is None


def test_13_non_inclusion_proof_branch_empty_slot_and_null_value():
    t = _fresh_trie({b"\x10": b"a", b"\x20": b"b"})
    root = t.root_hash()

    # Empty branch slot (nibble 3)
    p_slot = t.prove(b"\x30")
    assert json.loads(p_slot[-1].decode("utf-8"))["type"] == "branch"
    assert verify_proof(root, b"\x30", p_slot) == (True, None)

    # Key terminates at Branch whose value is None (empty key b"")
    p_val = t.prove(b"")
    assert json.loads(p_val[-1].decode("utf-8"))["type"] == "branch"
    assert verify_proof(root, b"", p_val) == (True, None)


def test_14_non_inclusion_proof_leaf_mismatch():
    t = _fresh_trie({b"\x12\x34": b"only"})
    root = t.root_hash()

    for missing in (b"", b"\x12", b"\x12\x35", b"\x12\x34\x56", b"\xff"):
        proof = t.prove(missing)
        assert len(proof) == 1
        assert json.loads(proof[0].decode("utf-8"))["type"] == "leaf"
        assert verify_proof(root, missing, proof) == (True, None)


def test_15_non_inclusion_proof_extension_prefix_mismatch():
    t = _fresh_trie({b"\xab\xcd\x01": b"v1", b"\xab\xcd\x02": b"v2"})
    root = t.root_hash()

    # Diverges inside extension path "abcd0"
    for missing in (b"", b"\xab", b"\xab\xce", b"\xab\xcd\x10"):
        proof = t.prove(missing)
        assert len(proof) == 1
        assert json.loads(proof[0].decode("utf-8"))["type"] == "extension"
        assert verify_proof(root, missing, proof) == (True, None)


def test_16_tampered_proof_rejected():
    t = _fresh_trie({
        b"\xaa\x10\x01": b"v1",
        b"\xaa\x10\x02": b"v2",
        b"\xaa\x20": b"v3",
    })
    root = t.root_hash()
    proof = t.prove(b"\xaa\x10\x01")
    assert len(proof) >= 3
    assert verify_proof(root, b"\xaa\x10\x01", proof) == (True, b"v1")

    # Flip one byte in each node of the proof
    for idx in range(len(proof)):
        tampered = list(proof)
        raw = bytearray(tampered[idx])
        raw[-2] ^= 0x01
        tampered[idx] = bytes(raw)
        assert verify_proof(root, b"\xaa\x10\x01", tampered) == (False, None)


def test_17_wrong_root_truncated_and_extra_nodes_rejected():
    t = _fresh_trie({
        b"\xaa\x10\x01": b"v1",
        b"\xaa\x10\x02": b"v2",
        b"\xaa\x20": b"v3",
    })
    root = t.root_hash()
    proof = t.prove(b"\xaa\x10\x01")

    # Wrong root hash
    wrong_root = ("0" if root[0] != "0" else "1") + root[1:]
    assert verify_proof(wrong_root, b"\xaa\x10\x01", proof) == (False, None)

    # Malformed root hash
    assert verify_proof("not-a-hash", b"\xaa\x10\x01", proof) == (False, None)

    # Empty proof
    assert verify_proof(root, b"\xaa\x10\x01", []) == (False, None)

    # Truncated proof (missing child after Extension or Branch)
    assert verify_proof(root, b"\xaa\x10\x01", proof[:-1]) == (False, None)
    assert verify_proof(root, b"\xaa\x10\x01", proof[:1]) == (False, None)

    # Extra trailing node appended
    assert verify_proof(root, b"\xaa\x10\x01", proof + [b'{"type":"empty"}']) == (False, None)

    # Forged non-canonical Extension -> Leaf proof (even with matching forged root)
    forged_leaf = b'{"path":"01","type":"leaf","value":"aa"}'
    forged_ext = (
        f'{{"child":"{_sha256(forged_leaf)}","path":"ab","type":"extension"}}'.encode("utf-8")
    )
    assert verify_proof(_sha256(forged_ext), b"\xab\x01", [forged_ext, forged_leaf]) == (False, None)

    # Forged single-child Branch (violates c + v >= 2)
    children = [None] * 16
    children[0] = _sha256(forged_leaf)
    forged_branch = json.dumps(
        {"type": "branch", "children": children, "value": None},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    assert verify_proof(_sha256(forged_branch), b"\x00\x01", [forged_branch, forged_leaf]) == (False, None)


def test_18_proof_immutability_and_isolation():
    t = _fresh_trie({b"key1": b"old_val", b"key2": b"v2"})
    old_root = t.root_hash()
    old_proof = t.prove(b"key1")
    old_proof_copy = list(old_proof)

    # Mutate trie
    t.put(b"key1", b"new_val")
    t.put(b"key3", b"v3")
    new_root = t.root_hash()
    assert new_root != old_root

    # Old proof still verifies against old_root, fails against new_root
    assert verify_proof(old_root, b"key1", old_proof) == (True, b"old_val")
    assert verify_proof(new_root, b"key1", old_proof) == (False, None)

    # Mutating returned proof list externally has no side effects on trie
    old_proof.clear()
    assert verify_proof(old_root, b"key1", old_proof_copy) == (True, b"old_val")
    assert t.get(b"key1") == b"new_val"


def test_19_type_validation_and_binary_keys():
    t = MerklePatriciaTrie()
    with pytest.raises(TypeError):
        t.put("str_key", b"val")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        t.put(b"key", "str_val")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        t.get("str_key")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        t.delete("str_key")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        t.prove("str_key")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        verify_proof(t.root_hash(), "str_key", t.prove(b""))  # type: ignore[arg-type]

    # Long arbitrary binary keys & values
    k1 = bytes(range(128))
    k2 = bytes(range(127)) + b"\xff"
    v1 = bytes(range(256)) * 4
    v2 = b"\x00" * 512
    t.put(k1, v1)
    t.put(k2, v2)
    assert t.get(k1) == v1
    assert t.get(k2) == v2
    assert verify_proof(t.root_hash(), k1, t.prove(k1)) == (True, v1)
    assert verify_proof(t.root_hash(), k2, t.prove(k2)) == (True, v2)


def test_20_randomized_differential_fuzzer_300_ops():
    rng = random.Random(42)
    # Build a 45-key universe with heavy shared prefixes to stress all node transitions
    prefixes = [b"", b"\x00", b"\x01", b"\x01\x23", b"\x01\x24", b"\xab\xcd", b"\xff"]
    universe: list[bytes] = []
    seen: set[bytes] = set()
    while len(universe) < 45:
        k = rng.choice(prefixes) + bytes(rng.randint(0, 15) for _ in range(rng.randint(0, 3)))
        if k not in seen:
            seen.add(k)
            universe.append(k)

    trie = MerklePatriciaTrie()
    ref: dict[bytes, bytes] = {}

    for step in range(300):
        op = rng.random()
        if op < 0.55 or not ref:
            k = rng.choice(universe)
            v = b"" if rng.random() < 0.1 else f"v{step}-{rng.randint(0, 999)}".encode("utf-8")
            trie.put(k, v)
            ref[k] = v
        else:
            if rng.random() < 0.75:
                k = rng.choice(list(ref.keys()))
                expected_deleted = True
                del ref[k]
            else:
                absent = [u for u in universe if u not in ref]
                k = rng.choice(absent) if absent else b"\xde\xad\xbe\xef"
                expected_deleted = False
            assert trie.delete(k) is expected_deleted

        root = trie.root_hash()
        # Sampled get + inclusion/non-inclusion proof checks every step
        sample_keys = rng.sample(universe, 6)
        for sk in sample_keys:
            expected_val = ref.get(sk)
            assert trie.get(sk) == expected_val
            proof = trie.prove(sk)
            ok, proven_val = verify_proof(root, sk, proof)
            assert ok is True, f"Proof failed at step {step} for key {sk.hex()!r}"
            assert proven_val == expected_val

        # Full canonical root_hash check against fresh trie every 15 ops
        if step % 15 == 0 or step == 299:
            fresh = _fresh_trie(ref)
            assert root == fresh.root_hash(), f"Canonical root mismatch at step {step}"


def test_21_incremental_scaling_500_keys():
    rng = random.Random(9001)
    kv: dict[bytes, bytes] = {}
    t = MerklePatriciaTrie()

    for i in range(500):
        k = hashlib.sha256(f"k-{i}".encode("utf-8")).digest()[:6]
        v = f"payload-{i}".encode("utf-8")
        t.put(k, v)
        kv[k] = v
        h = t.root_hash()
        assert len(h) == 64

    keys = list(kv.keys())
    rng.shuffle(keys)
    for k in keys[:250]:
        assert t.delete(k) is True
        del kv[k]
        _ = t.root_hash()

    fresh = _fresh_trie(kv)
    assert t.root_hash() == fresh.root_hash()

    # Verify proofs on 20 present and 20 deleted keys
    root = t.root_hash()
    for k in keys[250:270]:
        assert verify_proof(root, k, t.prove(k)) == (True, kv[k])
    for k in keys[:20]:
        assert verify_proof(root, k, t.prove(k)) == (True, None)


def test_22_zero_third_party_imports():
    src_path = Path(inspect.getsourcefile(mpt_trie) or "")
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
