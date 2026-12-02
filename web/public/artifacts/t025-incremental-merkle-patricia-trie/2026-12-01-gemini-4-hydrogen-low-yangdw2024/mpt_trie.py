from __future__ import annotations

import hashlib
import json

_HEX_CHARS = frozenset("0123456789abcdef")


def _is_valid_hex(s: object) -> bool:
    return isinstance(s, str) and all(c in _HEX_CHARS for c in s)


def _is_valid_hash(s: object) -> bool:
    return isinstance(s, str) and len(s) == 64 and all(c in _HEX_CHARS for c in s)


def _canonical_json(obj: dict) -> bytes:
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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

    def to_dict(self) -> dict:
        raise NotImplementedError

    def encode(self) -> bytes:
        if self._encoded is None:
            self._encoded = _canonical_json(self.to_dict())
        return self._encoded

    def hash(self) -> str:
        if self._hash is None:
            self._hash = _sha256_hex(self.encode())
        return self._hash


class _EmptyNode(_Node):
    __slots__ = ()

    def to_dict(self) -> dict:
        return {"type": "empty"}


class _LeafNode(_Node):
    __slots__ = ("path", "value")

    def __init__(self, path: str, value: bytes) -> None:
        super().__init__()
        self.path = path
        self.value = value

    def to_dict(self) -> dict:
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

    def to_dict(self) -> dict:
        return {
            "child": self.child.hash(),
            "path": self.path,
            "type": "extension",
        }


class _BranchNode(_Node):
    __slots__ = ("children", "value")

    def __init__(self) -> None:
        super().__init__()
        self.children: list[_Node | None] = [None] * 16
        self.value: bytes | None = None

    def to_dict(self) -> dict:
        return {
            "children": [
                ch.hash() if ch is not None else None for ch in self.children
            ],
            "type": "branch",
            "value": self.value.hex() if self.value is not None else None,
        }


class MerklePatriciaTrie:
    def __init__(self) -> None:
        self._root: _Node = _EmptyNode()

    def put(self, key: bytes, value: bytes) -> None:
        if not isinstance(key, bytes):
            raise TypeError("key must be bytes")
        if not isinstance(value, bytes):
            raise TypeError("value must be bytes")
        nibbles = key.hex()
        self._root = self._put(self._root, nibbles, value)

    def _put(self, node: _Node, nibbles: str, value: bytes) -> _Node:
        if isinstance(node, _EmptyNode):
            return _LeafNode(nibbles, value)

        if isinstance(node, _LeafNode):
            if node.path == nibbles:
                node.value = value
                node.invalidate()
                return node

            lcp = _common_prefix_len(node.path, nibbles)
            branch = _BranchNode()

            rem_existing = node.path[lcp:]
            if rem_existing == "":
                branch.value = node.value
            else:
                idx = int(rem_existing[0], 16)
                branch.children[idx] = _LeafNode(rem_existing[1:], node.value)

            rem_new = nibbles[lcp:]
            if rem_new == "":
                branch.value = value
            else:
                idx = int(rem_new[0], 16)
                branch.children[idx] = _LeafNode(rem_new[1:], value)

            if lcp > 0:
                return _ExtensionNode(node.path[:lcp], branch)
            return branch

        if isinstance(node, _ExtensionNode):
            lcp = _common_prefix_len(node.path, nibbles)
            if lcp == len(node.path):
                new_child = self._put(node.child, nibbles[lcp:], value)
                assert isinstance(new_child, _BranchNode)
                node.child = new_child
                node.invalidate()
                return node

            branch = _BranchNode()
            rem_ext = node.path[lcp + 1 :]
            ext_idx = int(node.path[lcp], 16)
            if rem_ext == "":
                branch.children[ext_idx] = node.child
            else:
                branch.children[ext_idx] = _ExtensionNode(rem_ext, node.child)

            rem_new = nibbles[lcp:]
            if rem_new == "":
                branch.value = value
            else:
                new_idx = int(rem_new[0], 16)
                branch.children[new_idx] = _LeafNode(rem_new[1:], value)

            if lcp > 0:
                return _ExtensionNode(node.path[:lcp], branch)
            return branch

        if isinstance(node, _BranchNode):
            if nibbles == "":
                node.value = value
            else:
                idx = int(nibbles[0], 16)
                child = node.children[idx]
                if child is None:
                    node.children[idx] = _LeafNode(nibbles[1:], value)
                else:
                    node.children[idx] = self._put(child, nibbles[1:], value)
            node.invalidate()
            return node

        raise AssertionError("unreachable node type")

    def get(self, key: bytes) -> bytes | None:
        if not isinstance(key, bytes):
            raise TypeError("key must be bytes")
        nibbles = key.hex()
        node = self._root
        while True:
            if isinstance(node, _EmptyNode):
                return None
            if isinstance(node, _LeafNode):
                return node.value if node.path == nibbles else None
            if isinstance(node, _ExtensionNode):
                if not nibbles.startswith(node.path):
                    return None
                nibbles = nibbles[len(node.path) :]
                node = node.child
                continue
            if isinstance(node, _BranchNode):
                if nibbles == "":
                    return node.value
                child = node.children[int(nibbles[0], 16)]
                if child is None:
                    return None
                nibbles = nibbles[1:]
                node = child
                continue
            raise AssertionError("unreachable node type")

    def delete(self, key: bytes) -> bool:
        if not isinstance(key, bytes):
            raise TypeError("key must be bytes")
        nibbles = key.hex()
        new_root, deleted = self._delete(self._root, nibbles)
        if not deleted:
            return False
        self._root = _EmptyNode() if new_root is None else new_root
        return True

    def _delete(self, node: _Node, nibbles: str) -> tuple[_Node | None, bool]:
        if isinstance(node, _EmptyNode):
            return node, False

        if isinstance(node, _LeafNode):
            if node.path == nibbles:
                return None, True
            return node, False

        if isinstance(node, _ExtensionNode):
            if not nibbles.startswith(node.path):
                return node, False
            new_child, deleted = self._delete(node.child, nibbles[len(node.path) :])
            if not deleted:
                return node, False
            assert new_child is not None
            if isinstance(new_child, _LeafNode):
                return _LeafNode(node.path + new_child.path, new_child.value), True
            if isinstance(new_child, _ExtensionNode):
                return _ExtensionNode(node.path + new_child.path, new_child.child), True
            if isinstance(new_child, _BranchNode):
                node.child = new_child
                node.invalidate()
                return node, True
            raise AssertionError("unreachable node type")

        if isinstance(node, _BranchNode):
            if nibbles == "":
                if node.value is None:
                    return node, False
                node.value = None
            else:
                idx = int(nibbles[0], 16)
                child = node.children[idx]
                if child is None:
                    return node, False
                new_child, deleted = self._delete(child, nibbles[1:])
                if not deleted:
                    return node, False
                node.children[idx] = new_child

            non_empty = [i for i, ch in enumerate(node.children) if ch is not None]
            c = len(non_empty)
            v = 1 if node.value is not None else 0

            if c == 0 and v == 0:
                return None, True
            if c == 0 and v == 1:
                assert node.value is not None
                return _LeafNode("", node.value), True
            if c == 1 and v == 0:
                idx = non_empty[0]
                h = f"{idx:x}"
                only_child = node.children[idx]
                assert only_child is not None
                if isinstance(only_child, _LeafNode):
                    return _LeafNode(h + only_child.path, only_child.value), True
                if isinstance(only_child, _ExtensionNode):
                    return _ExtensionNode(h + only_child.path, only_child.child), True
                if isinstance(only_child, _BranchNode):
                    return _ExtensionNode(h, only_child), True
                raise AssertionError("unreachable node type")

            node.invalidate()
            return node, True

        raise AssertionError("unreachable node type")

    def root_hash(self) -> str:
        return self._root.hash()

    def prove(self, key: bytes) -> list[bytes]:
        if not isinstance(key, bytes):
            raise TypeError("key must be bytes")
        nibbles = key.hex()
        proof: list[bytes] = []
        node: _Node = self._root
        while True:
            proof.append(node.encode())
            if isinstance(node, _EmptyNode):
                break
            if isinstance(node, _LeafNode):
                break
            if isinstance(node, _ExtensionNode):
                if not nibbles.startswith(node.path):
                    break
                nibbles = nibbles[len(node.path) :]
                node = node.child
                continue
            if isinstance(node, _BranchNode):
                if nibbles == "":
                    break
                child = node.children[int(nibbles[0], 16)]
                if child is None:
                    break
                nibbles = nibbles[1:]
                node = child
                continue
            raise AssertionError("unreachable node type")
        return proof


def verify_proof(
    root_hash: str,
    key: bytes,
    proof: list[bytes],
) -> tuple[bool, bytes | None]:
    if not isinstance(key, bytes):
        raise TypeError("key must be bytes")
    if not _is_valid_hash(root_hash):
        return False, None
    if not isinstance(proof, list) or len(proof) == 0:
        return False, None
    if not all(isinstance(item, bytes) for item in proof):
        return False, None

    expected_hash = root_hash
    nibbles = key.hex()
    prev_was_extension = False
    last_idx = len(proof) - 1

    for i, raw in enumerate(proof):
        if _sha256_hex(raw) != expected_hash:
            return False, None

        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False, None

        if not isinstance(obj, dict):
            return False, None

        if _canonical_json(obj) != raw:
            return False, None

        node_type = obj.get("type")

        if node_type == "empty":
            if set(obj.keys()) != {"type"}:
                return False, None
            if i != 0 or i != last_idx:
                return False, None
            return True, None

        if node_type == "leaf":
            if prev_was_extension:
                return False, None
            if set(obj.keys()) != {"type", "path", "value"}:
                return False, None
            path = obj["path"]
            val_hex = obj["value"]
            if not _is_valid_hex(path):
                return False, None
            if not _is_valid_hex(val_hex) or len(val_hex) % 2 != 0:
                return False, None
            if i != last_idx:
                return False, None
            if path == nibbles:
                return True, bytes.fromhex(val_hex)
            return True, None

        if node_type == "extension":
            if prev_was_extension:
                return False, None
            if set(obj.keys()) != {"type", "path", "child"}:
                return False, None
            path = obj["path"]
            child_hash = obj["child"]
            if not _is_valid_hex(path) or len(path) < 1:
                return False, None
            if not _is_valid_hash(child_hash):
                return False, None
            if nibbles.startswith(path):
                if i == last_idx:
                    return False, None
                nibbles = nibbles[len(path) :]
                expected_hash = child_hash
                prev_was_extension = True
                continue
            if i != last_idx:
                return False, None
            return True, None

        if node_type == "branch":
            if set(obj.keys()) != {"type", "children", "value"}:
                return False, None
            children = obj["children"]
            val_hex = obj["value"]
            if not isinstance(children, list) or len(children) != 16:
                return False, None
            c_count = 0
            for ch in children:
                if ch is None:
                    continue
                if not _is_valid_hash(ch):
                    return False, None
                c_count += 1
            if val_hex is None:
                v_count = 0
            else:
                if not _is_valid_hex(val_hex) or len(val_hex) % 2 != 0:
                    return False, None
                v_count = 1
            if c_count + v_count < 2:
                return False, None

            prev_was_extension = False
            if nibbles == "":
                if i != last_idx:
                    return False, None
                if val_hex is None:
                    return True, None
                return True, bytes.fromhex(val_hex)

            child_hash = children[int(nibbles[0], 16)]
            if child_hash is None:
                if i != last_idx:
                    return False, None
                return True, None

            if i == last_idx:
                return False, None
            nibbles = nibbles[1:]
            expected_hash = child_hash
            continue

        return False, None

    return False, None
