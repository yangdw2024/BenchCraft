from __future__ import annotations

import hashlib
import json
from typing import Any

_HEX_CHARS = frozenset("0123456789abcdef")


def _canonical_encode(obj: dict[str, Any]) -> bytes:
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_lower_hex(s: Any) -> bool:
    return type(s) is str and all(c in _HEX_CHARS for c in s)


def _is_even_lower_hex(s: Any) -> bool:
    return type(s) is str and (len(s) % 2 == 0) and all(c in _HEX_CHARS for c in s)


def _is_hash(s: Any) -> bool:
    return type(s) is str and len(s) == 64 and all(c in _HEX_CHARS for c in s)


def _common_prefix_len(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    i = 0
    while i < limit and a[i] == b[i]:
        i += 1
    return i


_EMPTY_ENCODED = _canonical_encode({"type": "empty"})
_EMPTY_HASH = _sha256_hex(_EMPTY_ENCODED)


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

    def encoded(self) -> bytes:
        if self._encoded is None:
            self._encoded = _canonical_encode(self._to_dict())
            self._hash = _sha256_hex(self._encoded)
        return self._encoded

    def node_hash(self) -> str:
        if self._hash is None:
            self.encoded()
        assert self._hash is not None
        return self._hash


class _EmptyNode(_Node):
    __slots__ = ()

    def __init__(self) -> None:
        super().__init__()
        self._encoded = _EMPTY_ENCODED
        self._hash = _EMPTY_HASH

    def _to_dict(self) -> dict[str, Any]:
        return {"type": "empty"}


class _LeafNode(_Node):
    __slots__ = ("path", "value")

    def __init__(self, path: str, value: bytes) -> None:
        super().__init__()
        self.path = path
        self.value = value

    def _to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "type": "leaf",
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
            "child": self.child.node_hash(),
            "path": self.path,
            "type": "extension",
        }


class _BranchNode(_Node):
    __slots__ = ("children", "value")

    def __init__(self) -> None:
        super().__init__()
        self.children: list[_Node | None] = [None] * 16
        self.value: bytes | None = None

    def _to_dict(self) -> dict[str, Any]:
        return {
            "children": [
                child.node_hash() if child is not None else None
                for child in self.children
            ],
            "type": "branch",
            "value": self.value.hex() if self.value is not None else None,
        }


class MerklePatriciaTrie:
    """Canonical Hexary Merkle Patricia Trie with incremental SHA-256 hashing."""

    def __init__(self) -> None:
        self._root: _Node = _EmptyNode()

    def put(self, key: bytes, value: bytes) -> None:
        if not isinstance(key, bytes):
            raise TypeError("key must be bytes")
        if not isinstance(value, bytes):
            raise TypeError("value must be bytes")
        self._root = self._put(self._root, key.hex(), value)

    def _put(self, node: _Node, path: str, value: bytes) -> _Node:
        if isinstance(node, _EmptyNode):
            return _LeafNode(path, value)

        if isinstance(node, _LeafNode):
            if node.path == path:
                if node.value != value:
                    node.value = value
                    node.invalidate()
                return node

            cp = _common_prefix_len(node.path, path)
            branch = _BranchNode()

            rem_old = node.path[cp:]
            if rem_old == "":
                branch.value = node.value
            else:
                branch.children[int(rem_old[0], 16)] = _LeafNode(
                    rem_old[1:], node.value
                )

            rem_new = path[cp:]
            if rem_new == "":
                branch.value = value
            else:
                branch.children[int(rem_new[0], 16)] = _LeafNode(rem_new[1:], value)

            if cp > 0:
                return _ExtensionNode(path[:cp], branch)
            return branch

        if isinstance(node, _ExtensionNode):
            cp = _common_prefix_len(node.path, path)
            if cp == len(node.path):
                new_child = self._put(node.child, path[cp:], value)
                assert isinstance(new_child, _BranchNode)
                node.child = new_child
                node.invalidate()
                return node

            branch = _BranchNode()

            rem_ext = node.path[cp:]
            ext_idx = int(rem_ext[0], 16)
            if len(rem_ext) == 1:
                branch.children[ext_idx] = node.child
            else:
                branch.children[ext_idx] = _ExtensionNode(rem_ext[1:], node.child)

            rem_new = path[cp:]
            if rem_new == "":
                branch.value = value
            else:
                branch.children[int(rem_new[0], 16)] = _LeafNode(rem_new[1:], value)

            if cp > 0:
                return _ExtensionNode(path[:cp], branch)
            return branch

        if isinstance(node, _BranchNode):
            if path == "":
                if node.value != value:
                    node.value = value
                    node.invalidate()
                return node

            idx = int(path[0], 16)
            child = node.children[idx]
            if child is None:
                node.children[idx] = _LeafNode(path[1:], value)
            else:
                node.children[idx] = self._put(child, path[1:], value)
            node.invalidate()
            return node

        raise AssertionError(f"Unexpected node type: {type(node)!r}")

    def get(self, key: bytes) -> bytes | None:
        if not isinstance(key, bytes):
            raise TypeError("key must be bytes")

        path = key.hex()
        node = self._root
        while True:
            if isinstance(node, _EmptyNode):
                return None
            if isinstance(node, _LeafNode):
                return node.value if node.path == path else None
            if isinstance(node, _ExtensionNode):
                if not path.startswith(node.path):
                    return None
                path = path[len(node.path) :]
                node = node.child
            elif isinstance(node, _BranchNode):
                if path == "":
                    return node.value
                child = node.children[int(path[0], 16)]
                if child is None:
                    return None
                path = path[1:]
                node = child
            else:
                raise AssertionError(f"Unexpected node type: {type(node)!r}")

    def delete(self, key: bytes) -> bool:
        if not isinstance(key, bytes):
            raise TypeError("key must be bytes")

        new_root, deleted = self._delete(self._root, key.hex())
        if deleted:
            self._root = _EmptyNode() if new_root is None else new_root
        return deleted

    def _delete(self, node: _Node, path: str) -> tuple[_Node | None, bool]:
        if isinstance(node, _EmptyNode):
            return node, False

        if isinstance(node, _LeafNode):
            if node.path == path:
                return None, True
            return node, False

        if isinstance(node, _ExtensionNode):
            if not path.startswith(node.path):
                return node, False

            new_child, deleted = self._delete(node.child, path[len(node.path) :])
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

            non_empty = [i for i, ch in enumerate(node.children) if ch is not None]
            c = len(non_empty)
            has_val = node.value is not None

            if c == 0 and not has_val:
                return None, True
            if c == 0 and has_val:
                assert node.value is not None
                return _LeafNode("", node.value), True
            if c == 1 and not has_val:
                only_idx = non_empty[0]
                h = f"{only_idx:x}"
                only_child = node.children[only_idx]
                if isinstance(only_child, _LeafNode):
                    return _LeafNode(h + only_child.path, only_child.value), True
                if isinstance(only_child, _ExtensionNode):
                    return _ExtensionNode(h + only_child.path, only_child.child), True
                if isinstance(only_child, _BranchNode):
                    return _ExtensionNode(h, only_child), True
                raise AssertionError(f"Unexpected child type: {type(only_child)!r}")

            return node, True

        raise AssertionError(f"Unexpected node type: {type(node)!r}")

    def root_hash(self) -> str:
        return self._root.node_hash()

    def prove(self, key: bytes) -> list[bytes]:
        if not isinstance(key, bytes):
            raise TypeError("key must be bytes")

        path = key.hex()
        proof: list[bytes] = []
        node: _Node = self._root

        while True:
            proof.append(node.encoded())
            if isinstance(node, _EmptyNode):
                break
            if isinstance(node, _LeafNode):
                break
            if isinstance(node, _ExtensionNode):
                if path.startswith(node.path):
                    path = path[len(node.path) :]
                    node = node.child
                else:
                    break
            elif isinstance(node, _BranchNode):
                if path == "":
                    break
                child = node.children[int(path[0], 16)]
                if child is None:
                    break
                path = path[1:]
                node = child
            else:
                raise AssertionError(f"Unexpected node type: {type(node)!r}")

        return proof


def verify_proof(
    root_hash: str,
    key: bytes,
    proof: list[bytes],
) -> tuple[bool, bytes | None]:
    if not isinstance(key, bytes):
        raise TypeError("key must be bytes")

    if not _is_hash(root_hash):
        return False, None
    if not isinstance(proof, list) or len(proof) == 0:
        return False, None

    remaining_path = key.hex()
    expected_hash = root_hash
    must_be_branch = False
    last_idx = len(proof) - 1

    for i, raw_node in enumerate(proof):
        if not isinstance(raw_node, bytes):
            return False, None

        try:
            text = raw_node.decode("utf-8")
            obj = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return False, None

        if type(obj) is not dict:
            return False, None

        try:
            canonical = _canonical_encode(obj)
        except (TypeError, ValueError):
            return False, None

        if raw_node != canonical:
            return False, None

        if _sha256_hex(raw_node) != expected_hash:
            return False, None

        node_type = obj.get("type")
        if must_be_branch and node_type != "branch":
            return False, None

        if node_type == "empty":
            if set(obj.keys()) != {"type"}:
                return False, None
            if i != 0 or i != last_idx:
                return False, None
            return True, None

        if node_type == "leaf":
            if set(obj.keys()) != {"type", "path", "value"}:
                return False, None
            path = obj["path"]
            val_hex = obj["value"]
            if not _is_lower_hex(path) or not _is_even_lower_hex(val_hex):
                return False, None
            if i != last_idx:
                return False, None
            if path == remaining_path:
                return True, bytes.fromhex(val_hex)
            return True, None

        if node_type == "extension":
            if set(obj.keys()) != {"type", "path", "child"}:
                return False, None
            path = obj["path"]
            child_hash = obj["child"]
            if not _is_lower_hex(path) or len(path) == 0 or not _is_hash(child_hash):
                return False, None

            if remaining_path.startswith(path):
                if i == last_idx:
                    return False, None
                remaining_path = remaining_path[len(path) :]
                expected_hash = child_hash
                must_be_branch = True
            else:
                if i != last_idx:
                    return False, None
                return True, None

        elif node_type == "branch":
            if set(obj.keys()) != {"type", "children", "value"}:
                return False, None
            children = obj["children"]
            val_hex = obj["value"]
            if type(children) is not list or len(children) != 16:
                return False, None
            if val_hex is not None and not _is_even_lower_hex(val_hex):
                return False, None

            child_count = 0
            for ch in children:
                if ch is not None:
                    if not _is_hash(ch):
                        return False, None
                    child_count += 1

            has_val = 1 if val_hex is not None else 0
            if child_count + has_val < 2:
                return False, None

            if remaining_path == "":
                if i != last_idx:
                    return False, None
                if val_hex is not None:
                    return True, bytes.fromhex(val_hex)
                return True, None

            idx = int(remaining_path[0], 16)
            next_hash = children[idx]
            if next_hash is None:
                if i != last_idx:
                    return False, None
                return True, None

            if i == last_idx:
                return False, None
            remaining_path = remaining_path[1:]
            expected_hash = next_hash
            must_be_branch = False

        else:
            return False, None

    return False, None
