from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

_HEX_CHARS = frozenset("0123456789abcdef")
_NIBBLE_TO_IDX = {c: i for i, c in enumerate("0123456789abcdef")}
_IDX_TO_NIBBLE = "0123456789abcdef"


def _canonical_json_bytes(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_EMPTY_BYTES: bytes = _canonical_json_bytes({"type": "empty"})
_EMPTY_HASH: str = _sha256_hex(_EMPTY_BYTES)


def _common_prefix_len(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    i = 0
    while i < limit and a[i] == b[i]:
        i += 1
    return i


def _is_lower_hex(s: str) -> bool:
    return all(ch in _HEX_CHARS for ch in s)


def _is_valid_hash_hex(s: Any) -> bool:
    return isinstance(s, str) and len(s) == 64 and _is_lower_hex(s)


def _is_valid_even_lower_hex(s: Any) -> bool:
    return isinstance(s, str) and (len(s) % 2 == 0) and _is_lower_hex(s)


@dataclass(frozen=True, slots=True)
class _Leaf:
    path: str
    value: bytes
    encoded: bytes
    node_hash: str

    @staticmethod
    def create(path: str, value: bytes) -> _Leaf:
        encoded = _canonical_json_bytes(
            {
                "type": "leaf",
                "path": path,
                "value": value.hex(),
            }
        )
        return _Leaf(path=path, value=value, encoded=encoded, node_hash=_sha256_hex(encoded))


@dataclass(frozen=True, slots=True)
class _Branch:
    children: tuple[_Node | None, ...]
    value: bytes | None
    encoded: bytes
    node_hash: str

    @staticmethod
    def create(children: list[_Node | None] | tuple[_Node | None, ...], value: bytes | None) -> _Branch:
        children_tuple = tuple(children)
        encoded = _canonical_json_bytes(
            {
                "type": "branch",
                "children": [child.node_hash if child is not None else None for child in children_tuple],
                "value": value.hex() if value is not None else None,
            }
        )
        return _Branch(
            children=children_tuple,
            value=value,
            encoded=encoded,
            node_hash=_sha256_hex(encoded),
        )


@dataclass(frozen=True, slots=True)
class _Extension:
    path: str
    child: _Branch
    encoded: bytes
    node_hash: str

    @staticmethod
    def create(path: str, child: _Branch) -> _Extension:
        encoded = _canonical_json_bytes(
            {
                "type": "extension",
                "path": path,
                "child": child.node_hash,
            }
        )
        return _Extension(path=path, child=child, encoded=encoded, node_hash=_sha256_hex(encoded))


_Node = _Leaf | _Extension | _Branch


class MerklePatriciaTrie:
    """Canonical Hexary Merkle Patricia Trie with order/history-independent hashes."""

    __slots__ = ("_root",)

    def __init__(self) -> None:
        self._root: _Node | None = None

    def put(self, key: bytes, value: bytes) -> None:
        if type(key) is not bytes and not isinstance(key, bytes):
            raise TypeError("key must be bytes")
        if type(value) is not bytes and not isinstance(value, bytes):
            raise TypeError("value must be bytes")
        # Strictly reject bytearray / memoryview if passed under bytes protocol checks
        if not isinstance(key, bytes) or isinstance(key, bytearray):
            raise TypeError("key must be bytes")
        if not isinstance(value, bytes) or isinstance(value, bytearray):
            raise TypeError("value must be bytes")

        nibbles = key.hex()
        self._root = self._insert(self._root, nibbles, value)

    def get(self, key: bytes) -> bytes | None:
        if not isinstance(key, bytes) or isinstance(key, bytearray):
            raise TypeError("key must be bytes")

        nibbles = key.hex()
        node = self._root
        pos = 0
        n = len(nibbles)

        while node is not None:
            if isinstance(node, _Leaf):
                if nibbles[pos:] == node.path:
                    return node.value
                return None
            if isinstance(node, _Extension):
                ext_len = len(node.path)
                if nibbles[pos : pos + ext_len] != node.path:
                    return None
                pos += ext_len
                node = node.child
            else:
                if pos == n:
                    return node.value
                idx = _NIBBLE_TO_IDX[nibbles[pos]]
                pos += 1
                node = node.children[idx]

        return None

    def delete(self, key: bytes) -> bool:
        if not isinstance(key, bytes) or isinstance(key, bytearray):
            raise TypeError("key must be bytes")

        nibbles = key.hex()
        new_root, deleted = self._delete(self._root, nibbles)
        if deleted:
            self._root = new_root
        return deleted

    def root_hash(self) -> str:
        if self._root is None:
            return _EMPTY_HASH
        return self._root.node_hash

    def prove(self, key: bytes) -> list[bytes]:
        if not isinstance(key, bytes) or isinstance(key, bytearray):
            raise TypeError("key must be bytes")

        if self._root is None:
            return [_EMPTY_BYTES]

        nibbles = key.hex()
        proof: list[bytes] = []
        node: _Node | None = self._root
        pos = 0
        n = len(nibbles)

        while node is not None:
            proof.append(node.encoded)
            if isinstance(node, _Leaf):
                break
            if isinstance(node, _Extension):
                ext_len = len(node.path)
                if nibbles[pos : pos + ext_len] != node.path:
                    break
                pos += ext_len
                node = node.child
            else:
                if pos == n:
                    break
                idx = _NIBBLE_TO_IDX[nibbles[pos]]
                pos += 1
                child = node.children[idx]
                if child is None:
                    break
                node = child

        return proof

    @staticmethod
    def _insert(node: _Node | None, path: str, value: bytes) -> _Node:
        if node is None:
            return _Leaf.create(path, value)

        if isinstance(node, _Leaf):
            if node.path == path:
                if node.value == value:
                    return node
                return _Leaf.create(path, value)

            cp = _common_prefix_len(node.path, path)
            rem_existing = node.path[cp:]
            rem_new = path[cp:]

            children: list[_Node | None] = [None] * 16
            branch_val: bytes | None = None

            if rem_existing == "":
                branch_val = node.value
            else:
                idx_existing = _NIBBLE_TO_IDX[rem_existing[0]]
                children[idx_existing] = _Leaf.create(rem_existing[1:], node.value)

            if rem_new == "":
                branch_val = value
            else:
                idx_new = _NIBBLE_TO_IDX[rem_new[0]]
                children[idx_new] = _Leaf.create(rem_new[1:], value)

            branch = _Branch.create(children, branch_val)
            if cp > 0:
                return _Extension.create(path[:cp], branch)
            return branch

        if isinstance(node, _Extension):
            cp = _common_prefix_len(node.path, path)
            if cp == len(node.path):
                updated_child = MerklePatriciaTrie._insert(node.child, path[cp:], value)
                assert isinstance(updated_child, _Branch)
                if updated_child is node.child:
                    return node
                return _Extension.create(node.path, updated_child)

            ext_rem = node.path[cp:]
            new_rem = path[cp:]

            children = [None] * 16
            branch_val = None

            idx_ext = _NIBBLE_TO_IDX[ext_rem[0]]
            if len(ext_rem) == 1:
                children[idx_ext] = node.child
            else:
                children[idx_ext] = _Extension.create(ext_rem[1:], node.child)

            if new_rem == "":
                branch_val = value
            else:
                idx_new = _NIBBLE_TO_IDX[new_rem[0]]
                children[idx_new] = _Leaf.create(new_rem[1:], value)

            branch = _Branch.create(children, branch_val)
            if cp > 0:
                return _Extension.create(node.path[:cp], branch)
            return branch

        # node is _Branch
        if path == "":
            if node.value == value:
                return node
            return _Branch.create(node.children, value)

        idx = _NIBBLE_TO_IDX[path[0]]
        old_child = node.children[idx]
        new_child = MerklePatriciaTrie._insert(old_child, path[1:], value)
        if new_child is old_child:
            return node
        new_children = list(node.children)
        new_children[idx] = new_child
        return _Branch.create(new_children, node.value)

    @staticmethod
    def _delete(node: _Node | None, path: str) -> tuple[_Node | None, bool]:
        if node is None:
            return None, False

        if isinstance(node, _Leaf):
            if node.path == path:
                return None, True
            return node, False

        if isinstance(node, _Extension):
            ext_len = len(node.path)
            if path[:ext_len] != node.path:
                return node, False
            new_child, deleted = MerklePatriciaTrie._delete(node.child, path[ext_len:])
            if not deleted:
                return node, False
            assert new_child is not None
            return MerklePatriciaTrie._normalize_extension(node.path, new_child), True

        # node is _Branch
        if path == "":
            if node.value is None:
                return node, False
            return MerklePatriciaTrie._normalize_branch(node.children, None), True

        idx = _NIBBLE_TO_IDX[path[0]]
        old_child = node.children[idx]
        if old_child is None:
            return node, False

        new_child, deleted = MerklePatriciaTrie._delete(old_child, path[1:])
        if not deleted:
            return node, False

        new_children = list(node.children)
        new_children[idx] = new_child
        return MerklePatriciaTrie._normalize_branch(new_children, node.value), True

    @staticmethod
    def _normalize_branch(
        children: list[_Node | None] | tuple[_Node | None, ...],
        value: bytes | None,
    ) -> _Node | None:
        non_null_indices = [i for i, ch in enumerate(children) if ch is not None]
        c = len(non_null_indices)
        v = 1 if value is not None else 0

        if c + v >= 2:
            return _Branch.create(children, value)

        if c == 0 and v == 0:
            return None

        if c == 0 and v == 1:
            assert value is not None
            return _Leaf.create("", value)

        # c == 1 and v == 0
        idx = non_null_indices[0]
        nibble = _IDX_TO_NIBBLE[idx]
        sole_child = children[idx]
        assert sole_child is not None

        if isinstance(sole_child, _Leaf):
            return _Leaf.create(nibble + sole_child.path, sole_child.value)
        if isinstance(sole_child, _Extension):
            return _Extension.create(nibble + sole_child.path, sole_child.child)
        return _Extension.create(nibble, sole_child)

    @staticmethod
    def _normalize_extension(prefix: str, child: _Node) -> _Node:
        if isinstance(child, _Leaf):
            return _Leaf.create(prefix + child.path, child.value)
        if isinstance(child, _Extension):
            return _Extension.create(prefix + child.path, child.child)
        return _Extension.create(prefix, child)


def _parse_and_validate_proof_node(raw: Any, is_root: bool) -> dict[str, Any] | None:
    if not isinstance(raw, bytes) or isinstance(raw, bytearray):
        return None

    try:
        text = raw.decode("utf-8")
        obj = json.loads(text)
    except Exception:
        return None

    if type(obj) is not dict:
        return None

    node_type = obj.get("type")
    if node_type == "empty":
        if not is_root:
            return None
        if set(obj.keys()) != {"type"}:
            return None
    elif node_type == "leaf":
        if set(obj.keys()) != {"type", "path", "value"}:
            return None
        path = obj["path"]
        val = obj["value"]
        if not isinstance(path, str) or not _is_lower_hex(path):
            return None
        if not _is_valid_even_lower_hex(val):
            return None
    elif node_type == "extension":
        if set(obj.keys()) != {"type", "path", "child"}:
            return None
        path = obj["path"]
        child = obj["child"]
        if not isinstance(path, str) or len(path) < 1 or not _is_lower_hex(path):
            return None
        if not _is_valid_hash_hex(child):
            return None
    elif node_type == "branch":
        if set(obj.keys()) != {"type", "children", "value"}:
            return None
        children = obj["children"]
        val = obj["value"]
        if type(children) is not list or len(children) != 16:
            return None
        non_null_count = 0
        for slot in children:
            if slot is None:
                continue
            if not _is_valid_hash_hex(slot):
                return None
            non_null_count += 1
        has_val = 0
        if val is not None:
            if not _is_valid_even_lower_hex(val):
                return None
            has_val = 1
        if non_null_count + has_val < 2:
            return None
    else:
        return None

    # Enforce exact canonical serialization match (sorted keys, exact separators, ASCII-escaped)
    if _canonical_json_bytes(obj) != raw:
        return None

    return obj


def verify_proof(
    root_hash: str,
    key: bytes,
    proof: list[bytes],
) -> tuple[bool, bytes | None]:
    if not isinstance(key, bytes) or isinstance(key, bytearray):
        raise TypeError("key must be bytes")

    if not _is_valid_hash_hex(root_hash):
        return False, None

    if not isinstance(proof, list) or len(proof) == 0:
        return False, None

    nibbles = key.hex()
    pos = 0
    total_nibbles = len(nibbles)
    expected_hash = root_hash
    must_be_branch = False

    for idx, raw_node in enumerate(proof):
        obj = _parse_and_validate_proof_node(raw_node, is_root=(idx == 0))
        if obj is None:
            return False, None

        actual_hash = _sha256_hex(raw_node)
        if actual_hash != expected_hash:
            return False, None

        node_type = obj["type"]
        if must_be_branch and node_type != "branch":
            return False, None
        must_be_branch = False

        is_last = idx == len(proof) - 1

        if node_type == "empty":
            if not is_last:
                return False, None
            return True, None

        if node_type == "leaf":
            if not is_last:
                return False, None
            rem = nibbles[pos:]
            if rem == obj["path"]:
                return True, bytes.fromhex(obj["value"])
            return True, None

        if node_type == "extension":
            ext_path: str = obj["path"]
            ext_len = len(ext_path)
            if nibbles[pos : pos + ext_len] != ext_path:
                if not is_last:
                    return False, None
                return True, None
            # Prefix matches: must continue to a Branch child
            if is_last:
                return False, None
            pos += ext_len
            expected_hash = obj["child"]
            must_be_branch = True
            continue

        # node_type == "branch"
        if pos == total_nibbles:
            if not is_last:
                return False, None
            val_hex = obj["value"]
            if val_hex is None:
                return True, None
            return True, bytes.fromhex(val_hex)

        slot_idx = _NIBBLE_TO_IDX[nibbles[pos]]
        pos += 1
        child_hash = obj["children"][slot_idx]
        if child_hash is None:
            if not is_last:
                return False, None
            return True, None

        if is_last:
            return False, None
        expected_hash = child_hash

    return False, None
