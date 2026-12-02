"""Zero-dependency Canonical Hexary Merkle Patricia Trie with Incremental Hashing & Proofs."""
from __future__ import annotations

import hashlib
import json
from typing import Any

_HEX_LOWER = frozenset("0123456789abcdef")


def _canonical_encode(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_EMPTY_NODE_BYTES: bytes = _canonical_encode({"type": "empty"})
_EMPTY_ROOT_HASH: str = _sha256_hex(_EMPTY_NODE_BYTES)


def _is_hex_nibbles(s: Any) -> bool:
    return isinstance(s, str) and all(ch in _HEX_LOWER for ch in s)


def _is_hex_bytes(s: Any) -> bool:
    return isinstance(s, str) and (len(s) % 2 == 0) and all(ch in _HEX_LOWER for ch in s)


def _is_sha256_hex(s: Any) -> bool:
    return isinstance(s, str) and len(s) == 64 and all(ch in _HEX_LOWER for ch in s)


def _common_prefix_len(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    i = 0
    while i < limit and a[i] == b[i]:
        i += 1
    return i


class _Node:
    __slots__ = ("_encoded", "_hash")

    def __init__(self) -> None:
        self._encoded: bytes | None = None
        self._hash: str | None = None

    def invalidate(self) -> None:
        self._encoded = None
        self._hash = None

    def _to_dict(self) -> dict[str, Any]:
        raise NotImplementedError

    def encode(self) -> bytes:
        if self._encoded is None:
            self._encoded = _canonical_encode(self._to_dict())
        return self._encoded

    def node_hash(self) -> str:
        if self._hash is None:
            self._hash = _sha256_hex(self.encode())
        return self._hash


class _LeafNode(_Node):
    __slots__ = ("path", "value")

    def __init__(self, path: str, value: bytes) -> None:
        super().__init__()
        self.path = path
        self.value = value

    def _to_dict(self) -> dict[str, Any]:
        return {
            "type": "leaf",
            "path": self.path,
            "value": self.value.hex(),
        }


class _ExtensionNode(_Node):
    __slots__ = ("path", "child")

    def __init__(self, path: str, child: _BranchNode) -> None:
        super().__init__()
        self.path = path
        self.child = child

    def _to_dict(self) -> dict[str, Any]:
        return {
            "type": "extension",
            "path": self.path,
            "child": self.child.node_hash(),
        }


class _BranchNode(_Node):
    __slots__ = ("children", "value")

    def __init__(
        self,
        children: list[_Node | None] | None = None,
        value: bytes | None = None,
    ) -> None:
        super().__init__()
        self.children: list[_Node | None] = (
            list(children) if children is not None else [None] * 16
        )
        self.value: bytes | None = value

    def _to_dict(self) -> dict[str, Any]:
        return {
            "type": "branch",
            "children": [
                child.node_hash() if child is not None else None
                for child in self.children
            ],
            "value": self.value.hex() if self.value is not None else None,
        }


class MerklePatriciaTrie:
    """Canonical Hexary Merkle Patricia Trie with SHA-256 incremental hashing."""

    def __init__(self) -> None:
        self._root: _Node | None = None

    @staticmethod
    def _check_bytes(val: Any, name: str) -> bytes:
        if not isinstance(val, bytes):
            raise TypeError(f"{name} must be bytes, got {type(val).__name__}")
        return val

    def put(self, key: bytes, value: bytes) -> None:
        self._check_bytes(key, "key")
        self._check_bytes(value, "value")
        self._root = self._put(self._root, key.hex(), value)

    def _put(self, node: _Node | None, path: str, value: bytes) -> _Node:
        if node is None:
            return _LeafNode(path, value)

        if isinstance(node, _LeafNode):
            if node.path == path:
                if node.value == value:
                    return node
                return _LeafNode(path, value)

            common = _common_prefix_len(node.path, path)
            branch = _BranchNode()

            rem_old = node.path[common:]
            if rem_old == "":
                branch.value = node.value
            else:
                branch.children[int(rem_old[0], 16)] = _LeafNode(rem_old[1:], node.value)

            rem_new = path[common:]
            if rem_new == "":
                branch.value = value
            else:
                branch.children[int(rem_new[0], 16)] = _LeafNode(rem_new[1:], value)

            if common > 0:
                return _ExtensionNode(node.path[:common], branch)
            return branch

        if isinstance(node, _ExtensionNode):
            common = _common_prefix_len(node.path, path)
            if common == len(node.path):
                new_child = self._put(node.child, path[common:], value)
                assert isinstance(new_child, _BranchNode)
                node.child = new_child
                node.invalidate()
                return node

            branch = _BranchNode()
            ext_rem = node.path[common:]
            idx_old = int(ext_rem[0], 16)
            if len(ext_rem) == 1:
                branch.children[idx_old] = node.child
            else:
                branch.children[idx_old] = _ExtensionNode(ext_rem[1:], node.child)

            new_rem = path[common:]
            if new_rem == "":
                branch.value = value
            else:
                branch.children[int(new_rem[0], 16)] = _LeafNode(new_rem[1:], value)

            if common > 0:
                return _ExtensionNode(node.path[:common], branch)
            return branch

        if isinstance(node, _BranchNode):
            if path == "":
                if node.value == value:
                    return node
                node.value = value
                node.invalidate()
                return node

            idx = int(path[0], 16)
            node.children[idx] = self._put(node.children[idx], path[1:], value)
            node.invalidate()
            return node

        raise TypeError(f"Unknown node type: {type(node).__name__}")

    def get(self, key: bytes) -> bytes | None:
        self._check_bytes(key, "key")
        node = self._root
        path = key.hex()

        while node is not None:
            if isinstance(node, _LeafNode):
                return node.value if node.path == path else None
            if isinstance(node, _ExtensionNode):
                if not path.startswith(node.path):
                    return None
                path = path[len(node.path):]
                node = node.child
            elif isinstance(node, _BranchNode):
                if path == "":
                    return node.value
                node = node.children[int(path[0], 16)]
                path = path[1:]
            else:
                raise TypeError(f"Unknown node type: {type(node).__name__}")
        return None

    def delete(self, key: bytes) -> bool:
        self._check_bytes(key, "key")
        new_root, deleted = self._delete(self._root, key.hex())
        if deleted:
            self._root = new_root
        return deleted

    def _delete(self, node: _Node | None, path: str) -> tuple[_Node | None, bool]:
        if node is None:
            return None, False

        if isinstance(node, _LeafNode):
            if node.path == path:
                return None, True
            return node, False

        if isinstance(node, _ExtensionNode):
            if not path.startswith(node.path):
                return node, False
            new_child, deleted = self._delete(node.child, path[len(node.path):])
            if not deleted:
                return node, False
            if new_child is None:
                return None, True
            if isinstance(new_child, _LeafNode):
                return _LeafNode(node.path + new_child.path, new_child.value), True
            if isinstance(new_child, _ExtensionNode):
                return _ExtensionNode(node.path + new_child.path, new_child.child), True
            assert isinstance(new_child, _BranchNode)
            node.child = new_child
            node.invalidate()
            return node, True

        if isinstance(node, _BranchNode):
            if path == "":
                if node.value is None:
                    return node, False
                node.value = None
                node.invalidate()
            else:
                idx = int(path[0], 16)
                child = node.children[idx]
                if child is None:
                    return node, False
                new_child, deleted = self._delete(child, path[1:])
                if not deleted:
                    return node, False
                node.children[idx] = new_child
                node.invalidate()

            non_empty = [
                (i, ch) for i, ch in enumerate(node.children) if ch is not None
            ]
            c = len(non_empty)
            v = 1 if node.value is not None else 0

            if c + v >= 2:
                return node, True
            if c == 0 and v == 0:
                return None, True
            if c == 0 and v == 1:
                assert node.value is not None
                return _LeafNode("", node.value), True

            # c == 1 and v == 0: collapse branch into its sole remaining child
            sole_idx, sole_child = non_empty[0]
            h = f"{sole_idx:x}"
            if isinstance(sole_child, _LeafNode):
                return _LeafNode(h + sole_child.path, sole_child.value), True
            if isinstance(sole_child, _ExtensionNode):
                return _ExtensionNode(h + sole_child.path, sole_child.child), True
            assert isinstance(sole_child, _BranchNode)
            return _ExtensionNode(h, sole_child), True

        raise TypeError(f"Unknown node type: {type(node).__name__}")

    def root_hash(self) -> str:
        if self._root is None:
            return _EMPTY_ROOT_HASH
        return self._root.node_hash()

    def prove(self, key: bytes) -> list[bytes]:
        self._check_bytes(key, "key")
        if self._root is None:
            return [_EMPTY_NODE_BYTES]

        proof: list[bytes] = []
        node: _Node | None = self._root
        path = key.hex()

        while node is not None:
            proof.append(node.encode())
            if isinstance(node, _LeafNode):
                break
            if isinstance(node, _ExtensionNode):
                if not path.startswith(node.path):
                    break
                path = path[len(node.path):]
                node = node.child
            elif isinstance(node, _BranchNode):
                if path == "":
                    break
                nxt = node.children[int(path[0], 16)]
                if nxt is None:
                    break
                path = path[1:]
                node = nxt
            else:
                raise TypeError(f"Unknown node type: {type(node).__name__}")

        return proof


def verify_proof(
    root_hash: str,
    key: bytes,
    proof: list[bytes],
) -> tuple[bool, bytes | None]:
    """Verify an inclusion or non-inclusion Merkle proof against root_hash."""
    if not isinstance(key, bytes):
        raise TypeError(f"key must be bytes, got {type(key).__name__}")
    if not _is_sha256_hex(root_hash):
        return False, None
    if not isinstance(proof, list) or not proof:
        return False, None
    if not all(isinstance(item, bytes) for item in proof):
        return False, None

    expected_hash = root_hash
    remaining = key.hex()
    expect_branch = False

    for i, raw in enumerate(proof):
        if _sha256_hex(raw) != expected_hash:
            return False, None

        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False, None

        if not isinstance(obj, dict):
            return False, None
        if _canonical_encode(obj) != raw:
            return False, None

        ntype = obj.get("type")
        if expect_branch and ntype != "branch":
            return False, None

        is_last = i == len(proof) - 1

        if ntype == "empty":
            if i != 0 or set(obj.keys()) != {"type"} or not is_last:
                return False, None
            return True, None

        if ntype == "leaf":
            if set(obj.keys()) != {"type", "path", "value"}:
                return False, None
            path = obj["path"]
            val_hex = obj["value"]
            if not _is_hex_nibbles(path) or not _is_hex_bytes(val_hex):
                return False, None
            if not is_last:
                return False, None
            if remaining == path:
                return True, bytes.fromhex(val_hex)
            return True, None

        if ntype == "extension":
            if set(obj.keys()) != {"type", "path", "child"}:
                return False, None
            path = obj["path"]
            child_hash = obj["child"]
            if not _is_hex_nibbles(path) or len(path) < 1 or not _is_sha256_hex(child_hash):
                return False, None
            if not remaining.startswith(path):
                if not is_last:
                    return False, None
                return True, None
            if is_last:
                return False, None
            remaining = remaining[len(path):]
            expected_hash = child_hash
            expect_branch = True
            continue

        if ntype == "branch":
            if set(obj.keys()) != {"type", "children", "value"}:
                return False, None
            children = obj["children"]
            val_hex = obj["value"]
            if not isinstance(children, list) or len(children) != 16:
                return False, None
            if not all(c is None or _is_sha256_hex(c) for c in children):
                return False, None
            if val_hex is not None and not _is_hex_bytes(val_hex):
                return False, None

            non_null = sum(1 for c in children if c is not None)
            has_val = 1 if val_hex is not None else 0
            if non_null + has_val < 2:
                return False, None

            if remaining == "":
                if not is_last:
                    return False, None
                return True, (bytes.fromhex(val_hex) if val_hex is not None else None)

            next_hash = children[int(remaining[0], 16)]
            if next_hash is None:
                if not is_last:
                    return False, None
                return True, None
            if is_last:
                return False, None
            remaining = remaining[1:]
            expected_hash = next_hash
            expect_branch = False
            continue

        return False, None

    return False, None
