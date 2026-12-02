from __future__ import annotations

import json
import math
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConflictError(Exception):
    """Raised when commit violates First-Committer-Wins snapshot isolation."""


@dataclass
class _LeafNode:
    keys: list[str] = field(default_factory=list)
    values: list[list[tuple[int, bool, Any]]] = field(default_factory=list)
    next: _LeafNode | None = None

    @property
    def is_leaf(self) -> bool:
        return True


@dataclass
class _InternalNode:
    keys: list[str] = field(default_factory=list)
    children: list[_LeafNode | _InternalNode] = field(default_factory=list)

    @property
    def is_leaf(self) -> bool:
        return False


@dataclass
class _Transaction:
    tx_id: int
    snapshot_ts: int
    write_set: dict[str, tuple[bool, Any]] = field(default_factory=dict)


class _BPlusTree:
    def __init__(self, order: int) -> None:
        if not isinstance(order, int) or isinstance(order, bool) or order < 3:
            raise ValueError(f"B+Tree order must be an integer >= 3, got {order!r}")
        self.order = order
        self.max_keys = order - 1
        self.min_keys = math.ceil(order / 2) - 1
        self.root: _LeafNode | _InternalNode = _LeafNode()

    def _find_leaf(self, key: str) -> _LeafNode:
        node = self.root
        while isinstance(node, _InternalNode):
            idx = 0
            while idx < len(node.keys) and key >= node.keys[idx]:
                idx += 1
            node = node.children[idx]
        return node

    def get_versions(self, key: str) -> list[tuple[int, bool, Any]] | None:
        leaf = self._find_leaf(key)
        lo, hi = 0, len(leaf.keys)
        while lo < hi:
            mid = (lo + hi) // 2
            if leaf.keys[mid] < key:
                lo = mid + 1
            else:
                hi = mid
        if lo < len(leaf.keys) and leaf.keys[lo] == key:
            return leaf.values[lo]
        return None

    def upsert_version(self, key: str, version: tuple[int, bool, Any]) -> None:
        path: list[tuple[_InternalNode, int]] = []
        node = self.root
        while isinstance(node, _InternalNode):
            idx = 0
            while idx < len(node.keys) and key >= node.keys[idx]:
                idx += 1
            path.append((node, idx))
            node = node.children[idx]

        # Binary search in leaf
        lo, hi = 0, len(node.keys)
        while lo < hi:
            mid = (lo + hi) // 2
            if node.keys[mid] < key:
                lo = mid + 1
            else:
                hi = mid

        if lo < len(node.keys) and node.keys[lo] == key:
            node.values[lo].append(version)
            return

        node.keys.insert(lo, key)
        node.values.insert(lo, [version])

        if len(node.keys) > self.max_keys:
            self._split_leaf(node, path)

    def _split_leaf(
        self, leaf: _LeafNode, path: list[tuple[_InternalNode, int]]
    ) -> None:
        mid = len(leaf.keys) // 2
        right = _LeafNode(
            keys=leaf.keys[mid:],
            values=leaf.values[mid:],
            next=leaf.next,
        )
        leaf.keys = leaf.keys[:mid]
        leaf.values = leaf.values[:mid]
        leaf.next = right

        promote_key = right.keys[0]
        self._insert_into_parent(leaf, promote_key, right, path)

    def _insert_into_parent(
        self,
        left: _LeafNode | _InternalNode,
        key: str,
        right: _LeafNode | _InternalNode,
        path: list[tuple[_InternalNode, int]],
    ) -> None:
        if not path:
            self.root = _InternalNode(keys=[key], children=[left, right])
            return

        parent, child_idx = path.pop()
        parent.keys.insert(child_idx, key)
        parent.children.insert(child_idx + 1, right)

        if len(parent.keys) > self.max_keys:
            self._split_internal(parent, path)

    def _split_internal(
        self, node: _InternalNode, path: list[tuple[_InternalNode, int]]
    ) -> None:
        mid = len(node.keys) // 2
        promote_key = node.keys[mid]
        right = _InternalNode(
            keys=node.keys[mid + 1 :],
            children=node.children[mid + 1 :],
        )
        node.keys = node.keys[:mid]
        node.children = node.children[: mid + 1]

        self._insert_into_parent(node, promote_key, right, path)

    def delete_key(self, key: str) -> bool:
        path: list[tuple[_InternalNode, int]] = []
        node = self.root
        while isinstance(node, _InternalNode):
            idx = 0
            while idx < len(node.keys) and key >= node.keys[idx]:
                idx += 1
            path.append((node, idx))
            node = node.children[idx]

        lo, hi = 0, len(node.keys)
        while lo < hi:
            mid = (lo + hi) // 2
            if node.keys[mid] < key:
                lo = mid + 1
            else:
                hi = mid

        if lo >= len(node.keys) or node.keys[lo] != key:
            return False

        node.keys.pop(lo)
        node.values.pop(lo)

        if not path:
            return True

        if len(node.keys) < self.min_keys:
            self._rebalance_leaf(node, path)
        return True

    def _rebalance_leaf(
        self, leaf: _LeafNode, path: list[tuple[_InternalNode, int]]
    ) -> None:
        parent, idx = path.pop()

        # Try borrow from left sibling
        if idx > 0:
            left_sib = parent.children[idx - 1]
            assert isinstance(left_sib, _LeafNode)
            if len(left_sib.keys) > self.min_keys:
                leaf.keys.insert(0, left_sib.keys.pop())
                leaf.values.insert(0, left_sib.values.pop())
                parent.keys[idx - 1] = leaf.keys[0]
                return

        # Try borrow from right sibling
        if idx + 1 < len(parent.children):
            right_sib = parent.children[idx + 1]
            assert isinstance(right_sib, _LeafNode)
            if len(right_sib.keys) > self.min_keys:
                leaf.keys.append(right_sib.keys.pop(0))
                leaf.values.append(right_sib.values.pop(0))
                parent.keys[idx] = right_sib.keys[0]
                return

        # Merge with a sibling
        if idx > 0:
            left_sib = parent.children[idx - 1]
            assert isinstance(left_sib, _LeafNode)
            left_sib.keys.extend(leaf.keys)
            left_sib.values.extend(leaf.values)
            left_sib.next = leaf.next
            parent.keys.pop(idx - 1)
            parent.children.pop(idx)
        else:
            right_sib = parent.children[idx + 1]
            assert isinstance(right_sib, _LeafNode)
            leaf.keys.extend(right_sib.keys)
            leaf.values.extend(right_sib.values)
            leaf.next = right_sib.next
            parent.keys.pop(idx)
            parent.children.pop(idx + 1)

        self._rebalance_internal(parent, path)

    def _rebalance_internal(
        self, node: _InternalNode, path: list[tuple[_InternalNode, int]]
    ) -> None:
        if not path:
            if len(node.keys) == 0:
                self.root = node.children[0]
            return

        if len(node.keys) >= self.min_keys:
            return

        parent, idx = path.pop()

        # Try borrow from left sibling
        if idx > 0:
            left_sib = parent.children[idx - 1]
            assert isinstance(left_sib, _InternalNode)
            if len(left_sib.keys) > self.min_keys:
                node.keys.insert(0, parent.keys[idx - 1])
                parent.keys[idx - 1] = left_sib.keys.pop()
                node.children.insert(0, left_sib.children.pop())
                return

        # Try borrow from right sibling
        if idx + 1 < len(parent.children):
            right_sib = parent.children[idx + 1]
            assert isinstance(right_sib, _InternalNode)
            if len(right_sib.keys) > self.min_keys:
                node.keys.append(parent.keys[idx])
                parent.keys[idx] = right_sib.keys.pop(0)
                node.children.append(right_sib.children.pop(0))
                return

        # Merge with a sibling
        if idx > 0:
            left_sib = parent.children[idx - 1]
            assert isinstance(left_sib, _InternalNode)
            left_sib.keys.append(parent.keys.pop(idx - 1))
            left_sib.keys.extend(node.keys)
            left_sib.children.extend(node.children)
            parent.children.pop(idx)
        else:
            right_sib = parent.children[idx + 1]
            assert isinstance(right_sib, _InternalNode)
            node.keys.append(parent.keys.pop(idx))
            node.keys.extend(right_sib.keys)
            node.children.extend(right_sib.children)
            parent.children.pop(idx + 1)

        self._rebalance_internal(parent, path)

    def range_iter(self, lo: str, hi: str) -> list[tuple[str, list[tuple[int, bool, Any]]]]:
        result: list[tuple[str, list[tuple[int, bool, Any]]]] = []
        leaf: _LeafNode | None = self._find_leaf(lo)
        while leaf is not None:
            for k, versions in zip(leaf.keys, leaf.values):
                if k < lo:
                    continue
                if k > hi:
                    return result
                result.append((k, versions))
            leaf = leaf.next
        return result

    def debug_invariants(self) -> dict[str, Any]:
        dfs_leaves: list[_LeafNode] = []
        leaf_depths: set[int] = set()

        def _validate(
            node: _LeafNode | _InternalNode,
            depth: int,
            is_root: bool,
            lo_bound: str | None,
            hi_bound: str | None,
        ) -> None:
            # Check strict key ordering inside node
            for i in range(1, len(node.keys)):
                assert node.keys[i - 1] < node.keys[i], (
                    f"Keys not strictly sorted in node: {node.keys}"
                )

            # Check key bounds
            for k in node.keys:
                if lo_bound is not None:
                    assert k >= lo_bound, f"Key {k!r} < lo_bound {lo_bound!r}"
                if hi_bound is not None:
                    assert k < hi_bound, f"Key {k!r} >= hi_bound {hi_bound!r}"

            # Check key count limits
            assert len(node.keys) <= self.max_keys, (
                f"Node exceeds max_keys ({self.max_keys}): {len(node.keys)}"
            )

            if isinstance(node, _LeafNode):
                assert len(node.keys) == len(node.values), (
                    "Leaf keys and values length mismatch"
                )
                if not is_root:
                    assert len(node.keys) >= self.min_keys, (
                        f"Non-root leaf underflow: {len(node.keys)} < {self.min_keys}"
                    )
                leaf_depths.add(depth)
                dfs_leaves.append(node)
            else:
                if is_root:
                    assert len(node.keys) >= 1, "Root internal node must have >= 1 key"
                else:
                    assert len(node.keys) >= self.min_keys, (
                        f"Non-root internal underflow: {len(node.keys)} < {self.min_keys}"
                    )
                assert len(node.children) == len(node.keys) + 1, (
                    "Internal node children count != keys count + 1"
                )
                for i, child in enumerate(node.children):
                    child_lo = lo_bound if i == 0 else node.keys[i - 1]
                    child_hi = hi_bound if i == len(node.keys) else node.keys[i]
                    _validate(child, depth + 1, False, child_lo, child_hi)

        _validate(self.root, 1, True, None, None)

        assert len(leaf_depths) == 1, f"Inconsistent leaf depths: {leaf_depths}"
        height = next(iter(leaf_depths))

        # Walk leaf linked list from leftmost leaf
        leftmost = self.root
        while isinstance(leftmost, _InternalNode):
            leftmost = leftmost.children[0]

        linked_leaves: list[_LeafNode] = []
        visited: set[int] = set()
        curr: _LeafNode | None = leftmost
        while curr is not None:
            obj_id = id(curr)
            assert obj_id not in visited, "Cycle detected in leaf linked list"
            visited.add(obj_id)
            linked_leaves.append(curr)
            curr = curr.next

        assert len(linked_leaves) == len(dfs_leaves), (
            f"Leaf chain length {len(linked_leaves)} != DFS leaf count {len(dfs_leaves)}"
        )
        for a, b in zip(linked_leaves, dfs_leaves):
            assert a is b, "Leaf linked list order does not match tree DFS order"

        sorted_keys: list[str] = []
        for leaf in linked_leaves:
            sorted_keys.extend(leaf.keys)

        for i in range(1, len(sorted_keys)):
            assert sorted_keys[i - 1] < sorted_keys[i], (
                "Leaf linked list keys are not strictly ascending"
            )

        return {
            "height": height,
            "leaf_count": len(linked_leaves),
            "sorted_keys": sorted_keys,
        }


class MVCCBPlusTree:
    _HEADER_STRUCT = struct.Struct(">II")

    def __init__(self, wal_path: str | Path | None = None, order: int = 4) -> None:
        self._tree = _BPlusTree(order=order)
        self._wal_path: Path | None = Path(wal_path) if wal_path is not None else None
        self._current_ts: int = 0
        self._next_tx_id: int = 1
        self._active_txs: dict[int, _Transaction] = {}
        self._latest_commit_ts: dict[str, int] = {}
        self._tombstone_keys: set[str] = set()

        if self._wal_path is not None:
            self._wal_path.parent.mkdir(parents=True, exist_ok=True)
            if self._wal_path.exists():
                self._recover_from_wal()

    def _recover_from_wal(self) -> None:
        assert self._wal_path is not None
        valid_offset = 0
        file_size = self._wal_path.stat().st_size

        with self._wal_path.open("rb") as f:
            while True:
                header = f.read(self._HEADER_STRUCT.size)
                if len(header) < self._HEADER_STRUCT.size:
                    break
                payload_len, expected_crc = self._HEADER_STRUCT.unpack(header)
                payload = f.read(payload_len)
                if len(payload) < payload_len:
                    break
                actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
                if actual_crc != expected_crc:
                    break
                try:
                    record = json.loads(payload.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    break

                if (
                    not isinstance(record, dict)
                    or not isinstance(record.get("commit_ts"), int)
                    or not isinstance(record.get("ops"), list)
                ):
                    break

                commit_ts: int = record["commit_ts"]
                ops: list[Any] = record["ops"]
                valid_ops: list[tuple[str, bool, Any]] = []
                malformed = False
                for op in ops:
                    if not isinstance(op, list) or len(op) < 2:
                        malformed = True
                        break
                    kind, key = op[0], op[1]
                    if not isinstance(key, str):
                        malformed = True
                        break
                    if kind == "put" and len(op) == 3:
                        valid_ops.append((key, False, op[2]))
                    elif kind == "delete" and len(op) == 2:
                        valid_ops.append((key, True, None))
                    else:
                        malformed = True
                        break

                if malformed:
                    break

                for key, is_del, val in valid_ops:
                    self._tree.upsert_version(key, (commit_ts, is_del, val))
                    self._latest_commit_ts[key] = commit_ts
                    if is_del:
                        self._tombstone_keys.add(key)
                    else:
                        self._tombstone_keys.discard(key)

                if commit_ts > self._current_ts:
                    self._current_ts = commit_ts
                valid_offset = f.tell()

        if valid_offset < file_size:
            with self._wal_path.open("r+b") as f:
                f.truncate(valid_offset)

        self._gc_tombstones()

    def _append_wal(
        self, commit_ts: int, write_set: dict[str, tuple[bool, Any]]
    ) -> None:
        assert self._wal_path is not None
        ops: list[list[Any]] = []
        for key, (is_del, val) in write_set.items():
            if is_del:
                ops.append(["delete", key])
            else:
                ops.append(["put", key, val])

        payload = json.dumps(
            {"commit_ts": commit_ts, "ops": ops},
            separators=(",", ":"),
        ).encode("utf-8")
        crc = zlib.crc32(payload) & 0xFFFFFFFF
        frame = self._HEADER_STRUCT.pack(len(payload), crc) + payload

        with self._wal_path.open("ab") as f:
            f.write(frame)
            f.flush()

    def _get_tx(self, tx_id: int) -> _Transaction:
        tx = self._active_txs.get(tx_id)
        if tx is None:
            raise ValueError(f"Invalid or inactive transaction id: {tx_id!r}")
        return tx

    @staticmethod
    def _validate_key(key: Any) -> None:
        if not isinstance(key, str):
            raise TypeError(f"Key must be str, got {type(key).__name__}")

    @staticmethod
    def _visible_version(
        versions: list[tuple[int, bool, Any]] | None, snapshot_ts: int
    ) -> tuple[bool, Any] | None:
        if not versions:
            return None
        for ver_ts, is_del, val in reversed(versions):
            if ver_ts <= snapshot_ts:
                return (is_del, val)
        return None

    def _gc_tombstones(self) -> None:
        if not self._tombstone_keys:
            return
        min_active_ts = (
            min(tx.snapshot_ts for tx in self._active_txs.values())
            if self._active_txs
            else None
        )
        reclaimable = [
            key
            for key in self._tombstone_keys
            if min_active_ts is None or min_active_ts >= self._latest_commit_ts[key]
        ]
        for key in reclaimable:
            self._tree.delete_key(key)
            self._tombstone_keys.discard(key)

    def begin(self) -> int:
        tx_id = self._next_tx_id
        self._next_tx_id += 1
        self._active_txs[tx_id] = _Transaction(
            tx_id=tx_id, snapshot_ts=self._current_ts
        )
        return tx_id

    def get(self, tx_id: int, key: str) -> Any | None:
        tx = self._get_tx(tx_id)
        self._validate_key(key)

        if key in tx.write_set:
            is_del, val = tx.write_set[key]
            return None if is_del else val

        versions = self._tree.get_versions(key)
        visible = self._visible_version(versions, tx.snapshot_ts)
        if visible is None or visible[0]:
            return None
        return visible[1]

    def put(self, tx_id: int, key: str, value: Any) -> None:
        tx = self._get_tx(tx_id)
        self._validate_key(key)
        tx.write_set[key] = (False, value)

    def delete(self, tx_id: int, key: str) -> None:
        tx = self._get_tx(tx_id)
        self._validate_key(key)
        tx.write_set[key] = (True, None)

    def range_scan(self, tx_id: int, lo: str, hi: str) -> list[tuple[str, Any]]:
        tx = self._get_tx(tx_id)
        self._validate_key(lo)
        self._validate_key(hi)

        if lo > hi:
            return []

        merged: dict[str, Any] = {}
        for key, versions in self._tree.range_iter(lo, hi):
            if key in tx.write_set:
                continue
            visible = self._visible_version(versions, tx.snapshot_ts)
            if visible is not None and not visible[0]:
                merged[key] = visible[1]

        for key, (is_del, val) in tx.write_set.items():
            if lo <= key <= hi and not is_del:
                merged[key] = val

        return sorted(merged.items(), key=lambda item: item[0])

    def commit(self, tx_id: int) -> int:
        tx = self._get_tx(tx_id)

        # First-Committer-Wins conflict check
        for key in tx.write_set:
            if self._latest_commit_ts.get(key, 0) > tx.snapshot_ts:
                del self._active_txs[tx_id]
                self._gc_tombstones()
                raise ConflictError(f"Write-write conflict on key {key!r}")

        if not tx.write_set:
            del self._active_txs[tx_id]
            self._gc_tombstones()
            return self._current_ts

        commit_ts = self._current_ts + 1
        if self._wal_path is not None:
            self._append_wal(commit_ts, tx.write_set)

        self._current_ts = commit_ts
        for key, (is_del, val) in tx.write_set.items():
            self._tree.upsert_version(key, (commit_ts, is_del, val))
            self._latest_commit_ts[key] = commit_ts
            if is_del:
                self._tombstone_keys.add(key)
            else:
                self._tombstone_keys.discard(key)

        del self._active_txs[tx_id]
        self._gc_tombstones()
        return commit_ts

    def abort(self, tx_id: int) -> None:
        self._get_tx(tx_id)
        del self._active_txs[tx_id]
        self._gc_tombstones()

    def debug_invariants(self) -> dict[str, Any]:
        return self._tree.debug_invariants()
