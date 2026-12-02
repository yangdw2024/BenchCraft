from __future__ import annotations

import hashlib
import json
from typing import Any

def _hash_node(node_dict: dict[str, Any]) -> str:
    encoded = json.dumps(node_dict, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()

def _bytes_to_nibbles(b: bytes) -> str:
    return b.hex()

def _common_prefix_len(s1: str, s2: str) -> int:
    length = min(len(s1), len(s2))
    for i in range(length):
        if s1[i] != s2[i]:
            return i
    return length

class Node:
    def to_dict(self) -> dict[str, Any]:
        raise NotImplementedError

    def hash(self) -> str:
        raise NotImplementedError


class EmptyNode(Node):
    def to_dict(self) -> dict[str, Any]:
        return {"type": "empty"}

    def hash(self) -> str:
        return _hash_node(self.to_dict())


class LeafNode(Node):
    def __init__(self, path: str, value: bytes) -> None:
        self.path = path
        self.value = value

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "type": "leaf",
            "value": self.value.hex(),
        }

    def hash(self) -> str:
        return _hash_node(self.to_dict())


class ExtensionNode(Node):
    def __init__(self, path: str, child: Node) -> None:
        self.path = path
        self.child = child

    def to_dict(self) -> dict[str, Any]:
        return {
            "child": self.child.hash(),
            "path": self.path,
            "type": "extension",
        }

    def hash(self) -> str:
        return _hash_node(self.to_dict())


class BranchNode(Node):
    def __init__(self) -> None:
        self.children: list[Node | None] = [None] * 16
        self.value: bytes | None = None

    def to_dict(self) -> dict[str, Any]:
        children_json = [c.hash() if c is not None else None for c in self.children]
        val_json = self.value.hex() if self.value is not None else None
        return {
            "children": children_json,
            "type": "branch",
            "value": val_json,
        }

    def hash(self) -> str:
        return _hash_node(self.to_dict())


def _put(node: Node, nibbles: str, value: bytes) -> Node:
    if isinstance(node, EmptyNode):
        return LeafNode(nibbles, value)

    if isinstance(node, LeafNode):
        if node.path == nibbles:
            return LeafNode(nibbles, value)
        prefix_len = _common_prefix_len(node.path, nibbles)
        branch = BranchNode()
        
        rem_node = node.path[prefix_len:]
        if rem_node == "":
            branch.value = node.value
        else:
            idx = int(rem_node[0], 16)
            branch.children[idx] = LeafNode(rem_node[1:], node.value)

        rem_new = nibbles[prefix_len:]
        if rem_new == "":
            branch.value = value
        else:
            idx = int(rem_new[0], 16)
            branch.children[idx] = LeafNode(rem_new[1:], value)

        if prefix_len == 0:
            return branch
        else:
            return ExtensionNode(node.path[:prefix_len], branch)

    if isinstance(node, ExtensionNode):
        prefix_len = _common_prefix_len(node.path, nibbles)
        if prefix_len == len(node.path):
            new_child = _put(node.child, nibbles[prefix_len:], value)
            return ExtensionNode(node.path, new_child)
        else:
            branch = BranchNode()
            rem_ext = node.path[prefix_len:]
            idx_ext = int(rem_ext[0], 16)
            sub_ext_path = rem_ext[1:]
            if sub_ext_path == "" and isinstance(node.child, BranchNode):
                branch.children[idx_ext] = node.child
            elif sub_ext_path == "" and isinstance(node.child, LeafNode):
                branch.children[idx_ext] = node.child
            else:
                if isinstance(node.child, BranchNode):
                    branch.children[idx_ext] = ExtensionNode(sub_ext_path, node.child)
                else:
                    branch.children[idx_ext] = node.child

            rem_new = nibbles[prefix_len:]
            if rem_new == "":
                branch.value = value
            else:
                idx_new = int(rem_new[0], 16)
                branch.children[idx_new] = LeafNode(rem_new[1:], value)

            if prefix_len == 0:
                return branch
            else:
                return ExtensionNode(node.path[:prefix_len], branch)

    if isinstance(node, BranchNode):
        if nibbles == "":
            node.value = value
            return node
        else:
            idx = int(nibbles[0], 16)
            sub = node.children[idx]
            if sub is None:
                node.children[idx] = LeafNode(nibbles[1:], value)
            else:
                node.children[idx] = _put(sub, nibbles[1:], value)
            return node

    return node


def _get(node: Node, nibbles: str) -> bytes | None:
    if isinstance(node, EmptyNode):
        return None
    if isinstance(node, LeafNode):
        if node.path == nibbles:
            return node.value
        return None
    if isinstance(node, ExtensionNode):
        if nibbles.startswith(node.path):
            return _get(node.child, nibbles[len(node.path):])
        return None
    if isinstance(node, BranchNode):
        if nibbles == "":
            return node.value
        idx = int(nibbles[0], 16)
        sub = node.children[idx]
        if sub is None:
            return None
        return _get(sub, nibbles[1:])
    return None


def _collapse_branch(branch: BranchNode) -> Node:
    c_count = sum(1 for c in branch.children if c is not None)
    has_val = branch.value is not None

    if c_count == 0 and not has_val:
        return EmptyNode()
    if c_count == 0 and has_val:
        return LeafNode("", branch.value)
    if c_count == 1 and not has_val:
        idx = next(i for i, c in enumerate(branch.children) if c is not None)
        child = branch.children[idx]
        h = f"{idx:x}"
        if isinstance(child, LeafNode):
            return LeafNode(h + child.path, child.value)
        elif isinstance(child, ExtensionNode):
            return ExtensionNode(h + child.path, child.child)
        elif isinstance(child, BranchNode):
            return ExtensionNode(h, child)
    return branch


def _delete(node: Node, nibbles: str) -> tuple[Node, bool]:
    if isinstance(node, EmptyNode):
        return node, False

    if isinstance(node, LeafNode):
        if node.path == nibbles:
            return EmptyNode(), True
        return node, False

    if isinstance(node, ExtensionNode):
        if nibbles.startswith(node.path):
            sub_res, deleted = _delete(node.child, nibbles[len(node.path):])
            if not deleted:
                return node, False
            if isinstance(sub_res, EmptyNode):
                return EmptyNode(), True
            if isinstance(sub_res, LeafNode):
                return LeafNode(node.path + sub_res.path, sub_res.value), True
            if isinstance(sub_res, ExtensionNode):
                return ExtensionNode(node.path + sub_res.path, sub_res.child), True
            if isinstance(sub_res, BranchNode):
                return ExtensionNode(node.path, sub_res), True
        return node, False

    if isinstance(node, BranchNode):
        if nibbles == "":
            if node.value is None:
                return node, False
            node.value = None
            return _collapse_branch(node), True
        else:
            idx = int(nibbles[0], 16)
            sub = node.children[idx]
            if sub is None:
                return node, False
            new_sub, deleted = _delete(sub, nibbles[1:])
            if not deleted:
                return node, False
            if isinstance(new_sub, EmptyNode):
                node.children[idx] = None
            else:
                node.children[idx] = new_sub
            return _collapse_branch(node), True

    return node, False


def _prove(node: Node, nibbles: str, acc: list[bytes]) -> None:
    acc.append(json.dumps(node.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8"))
    if isinstance(node, EmptyNode):
        return
    if isinstance(node, LeafNode):
        return
    if isinstance(node, ExtensionNode):
        if nibbles.startswith(node.path):
            _prove(node.child, nibbles[len(node.path):], acc)
        return
    if isinstance(node, BranchNode):
        if nibbles == "":
            return
        idx = int(nibbles[0], 16)
        sub = node.children[idx]
        if sub is not None:
            _prove(sub, nibbles[1:], acc)
        return


class MerklePatriciaTrie:
    def __init__(self) -> None:
        self.root: Node = EmptyNode()

    def put(self, key: bytes, value: bytes) -> None:
        if not isinstance(key, bytes) or not isinstance(value, bytes):
            raise TypeError("Key and value must be bytes")
        nibbles = _bytes_to_nibbles(key)
        self.root = _put(self.root, nibbles, value)

    def get(self, key: bytes) -> bytes | None:
        if not isinstance(key, bytes):
            raise TypeError("Key must be bytes")
        nibbles = _bytes_to_nibbles(key)
        return _get(self.root, nibbles)

    def delete(self, key: bytes) -> bool:
        if not isinstance(key, bytes):
            raise TypeError("Key must be bytes")
        nibbles = _bytes_to_nibbles(key)
        new_root, deleted = _delete(self.root, nibbles)
        if deleted:
            self.root = new_root
        return deleted

    def root_hash(self) -> str:
        return self.root.hash()

    def prove(self, key: bytes) -> list[bytes]:
        if not isinstance(key, bytes):
            raise TypeError("Key must be bytes")
        nibbles = _bytes_to_nibbles(key)
        acc: list[bytes] = []
        _prove(self.root, nibbles, acc)
        return acc


def verify_proof(root_hash: str, key: bytes, proof: list[bytes]) -> tuple[bool, bytes | None]:
    if not isinstance(key, bytes):
        raise TypeError("Key must be bytes")
    if not isinstance(root_hash, str) or len(root_hash) != 64:
        return False, None
    if not proof:
        return False, None

    nibbles = _bytes_to_nibbles(key)
    parsed_nodes = []
    for p_bytes in proof:
        try:
            p_str = p_bytes.decode("utf-8")
            d = json.loads(p_str)
            # Re-serialize to verify canonical encoding
            re_enc = json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
            if re_enc != p_bytes:
                return False, None
            parsed_nodes.append((d, hashlib.sha256(p_bytes).hexdigest()))
        except Exception:
            return False, None

    if parsed_nodes[0][1] != root_hash:
        return False, None

    curr_hash = root_hash
    idx_proof = 0
    curr_nibbles = nibbles

    while idx_proof < len(parsed_nodes):
        node_dict, node_h = parsed_nodes[idx_proof]
        if node_h != curr_hash:
            return False, None

        ntype = node_dict.get("type")
        if ntype == "empty":
            if idx_proof != len(parsed_nodes) - 1:
                return False, None
            return True, None

        elif ntype == "leaf":
            if idx_proof != len(parsed_nodes) - 1:
                return False, None
            path = node_dict.get("path")
            val_hex = node_dict.get("value")
            if not isinstance(path, str) or not isinstance(val_hex, str):
                return False, None
            if path == curr_nibbles:
                try:
                    return True, bytes.fromhex(val_hex)
                except Exception:
                    return False, None
            else:
                return True, None

        elif ntype == "extension":
            path = node_dict.get("path")
            child_hash = node_dict.get("child")
            if not isinstance(path, str) or not isinstance(child_hash, str) or len(path) == 0:
                return False, None
            if not curr_nibbles.startswith(path):
                return True, None
            curr_nibbles = curr_nibbles[len(path):]
            curr_hash = child_hash
            idx_proof += 1
            if idx_proof >= len(parsed_nodes):
                return False, None
            # Extension child must be a Branch node per spec
            next_node_dict, _ = parsed_nodes[idx_proof]
            if next_node_dict.get("type") != "branch":
                return False, None

        elif ntype == "branch":
            children = node_dict.get("children")
            val_hex = node_dict.get("value")
            if not isinstance(children, list) or len(children) != 16:
                return False, None
            if curr_nibbles == "":
                if idx_proof != len(parsed_nodes) - 1:
                    return False, None
                if val_hex is None:
                    return True, None
                try:
                    return True, bytes.fromhex(val_hex)
                except Exception:
                    return False, None
            else:
                nibble_idx = int(curr_nibbles[0], 16)
                curr_nibbles = curr_nibbles[1:]
                child_h = children[nibble_idx]
                if child_h is None:
                    if idx_proof != len(parsed_nodes) - 1:
                        return False, None
                    return True, None
                curr_hash = child_h
                idx_proof += 1
                if idx_proof >= len(parsed_nodes):
                    return False, None
        else:
            return False, None

    return False, None
