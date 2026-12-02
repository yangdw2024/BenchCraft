from __future__ import annotations

import json
import math
import struct
import zlib
from bisect import bisect_left, bisect_right
from pathlib import Path
from typing import Any


class ConflictError(Exception):
    """Raised when commit violates First-Committer-Wins snapshot isolation."""


_TOMBSTONE = object()
_HEADER_STRUCT = struct.Struct(">II")


class _LeafNode:
    __slots__ = ("keys", "values", "next")

    def __init__(self) -> None:
        self.keys: list[str] = []
        self.values: list[list[tuple[int, Any]]] = []
        self.next: _LeafNode | None = None


class _InternalNode:
    __slots__ = ("keys", "children")

    def __init__(self) -> None:
        self.keys: list[str] = []
        self.children: list[_LeafNode | _InternalNode] = []


class _Transaction:
    __slots__ = ("tx_id", "snapshot_ts", "write_set")

    def __init__(self, tx_id: int, snapshot_ts: int) -> None:
        self.tx_id = tx_id
        self.snapshot_ts = snapshot_ts
        self.write_set: dict[str, Any] = {}


class MVCCBPlusTree:
    def __init__(self, wal_path: str | Path | None = None, order: int = 4) -> None:
        if order < 3:
            raise ValueError(f"B+Tree order must be >= 3, got {order}")
        self._order = order
        self._max_keys = order - 1
        self._min_keys = math.ceil(order / 2) - 1
        self._min_children = math.ceil(order / 2)

        self._root: _LeafNode | _InternalNode = _LeafNode()
        self._next_tx_id = 1
        self._current_ts = 0
        self._active_txs: dict[int, _Transaction] = {}
        self._latest_commit_ts: dict[str, int] = {}
        self._tombstone_keys: set[str] = set()

        self._wal_path: Path | None = Path(wal_path) if wal_path is not None else None
        self._wal_file = None
        if self._wal_path is not None:
            self._wal_path.parent.mkdir(parents=True, exist_ok=True)
            if self._wal_path.exists():
                self._recover_from_wal()
            self._wal_file = open(self._wal_path, "ab")

    def __del__(self) -> None:
        if getattr(self, "_wal_file", None) is not None:
            try:
                self._wal_file.close()
            except Exception:
                pass
            self._wal_file = None

    # ------------------------------------------------------------------
    # WAL recovery & persistence
    # ------------------------------------------------------------------

    def _recover_from_wal(self) -> None:
        assert self._wal_path is not None
        valid_offset = 0
        with open(self._wal_path, "rb") as f:
            while True:
                header = f.read(_HEADER_STRUCT.size)
                if len(header) < _HEADER_STRUCT.size:
                    break
                length, expected_crc = _HEADER_STRUCT.unpack(header)
                payload = f.read(length)
                if len(payload) < length:
                    break
                actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
                if actual_crc != expected_crc:
                    break
                try:
                    record = json.loads(payload.decode("utf-8"))
                    commit_ts = int(record["commit_ts"])
                    ops = record["ops"]
                    if not isinstance(ops, list):
                        break
                except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                    break

                for op in ops:
                    key, is_delete, val = op
                    stored = _TOMBSTONE if is_delete else val
                    self._btree_upsert_version(key, commit_ts, stored)
                    self._latest_commit_ts[key] = commit_ts
                    if is_delete:
                        self._tombstone_keys.add(key)
                    else:
                        self._tombstone_keys.discard(key)

                if commit_ts > self._current_ts:
                    self._current_ts = commit_ts
                valid_offset = f.tell()

        # Clean up any trailing tombstones since there are no active txs on startup
        self._gc_tombstones()

        # Truncate any corrupted/incomplete tail so future appends remain clean
        file_size = self._wal_path.stat().st_size
        if valid_offset < file_size:
            with open(self._wal_path, "r+b") as f:
                f.truncate(valid_offset)

    def _append_wal(self, commit_ts: int, write_set: dict[str, Any]) -> None:
        if self._wal_file is None:
            return
        ops = [
            [k, v is _TOMBSTONE, None if v is _TOMBSTONE else v]
            for k, v in write_set.items()
        ]
        payload = json.dumps(
            {"commit_ts": commit_ts, "ops": ops},
            separators=(",", ":"),
        ).encode("utf-8")
        crc = zlib.crc32(payload) & 0xFFFFFFFF
        frame = _HEADER_STRUCT.pack(len(payload), crc) + payload
        self._wal_file.write(frame)
        self._wal_file.flush()

    # ------------------------------------------------------------------
    # Transaction & MVCC API
    # ------------------------------------------------------------------

    def _get_tx(self, tx_id: int) -> _Transaction:
        tx = self._active_txs.get(tx_id)
        if tx is None:
            raise ValueError(f"Invalid or inactive transaction id: {tx_id}")
        return tx

    @staticmethod
    def _validate_key(key: Any) -> None:
        if not isinstance(key, str):
            raise TypeError(f"Key must be str, got {type(key).__name__}")

    def begin(self) -> int:
        tx_id = self._next_tx_id
        self._next_tx_id += 1
        self._active_txs[tx_id] = _Transaction(tx_id, self._current_ts)
        return tx_id

    def get(self, tx_id: int, key: str) -> Any | None:
        tx = self._get_tx(tx_id)
        self._validate_key(key)

        if key in tx.write_set:
            val = tx.write_set[key]
            return None if val is _TOMBSTONE else val

        versions = self._btree_get(key)
        if versions is None:
            return None
        return self._read_version(versions, tx.snapshot_ts)

    def put(self, tx_id: int, key: str, value: Any) -> None:
        tx = self._get_tx(tx_id)
        self._validate_key(key)
        tx.write_set[key] = value

    def delete(self, tx_id: int, key: str) -> None:
        tx = self._get_tx(tx_id)
        self._validate_key(key)
        tx.write_set[key] = _TOMBSTONE

    def range_scan(self, tx_id: int, lo: str, hi: str) -> list[tuple[str, Any]]:
        tx = self._get_tx(tx_id)
        self._validate_key(lo)
        self._validate_key(hi)
        if lo > hi:
            return []

        results: dict[str, Any] = {}
        leaf = self._find_leaf(lo)
        while leaf is not None:
            idx = bisect_left(leaf.keys, lo)
            while idx < len(leaf.keys):
                k = leaf.keys[idx]
                if k > hi:
                    leaf = None
                    break
                if k not in tx.write_set:
                    val = self._read_version(leaf.values[idx], tx.snapshot_ts)
                    if val is not None:
                        results[k] = val
                idx += 1
            if leaf is not None:
                leaf = leaf.next

        for k, v in tx.write_set.items():
            if lo <= k <= hi and v is not _TOMBSTONE:
                results[k] = v

        return sorted(results.items(), key=lambda item: item[0])

    def commit(self, tx_id: int) -> int:
        tx = self._get_tx(tx_id)

        if not tx.write_set:
            del self._active_txs[tx_id]
            self._gc_tombstones()
            return self._current_ts

        # First-Committer-Wins conflict detection
        for k in tx.write_set:
            if self._latest_commit_ts.get(k, 0) > tx.snapshot_ts:
                del self._active_txs[tx_id]
                self._gc_tombstones()
                raise ConflictError(
                    f"Write-write conflict on key {k!r} for tx {tx_id}"
                )

        commit_ts = self._current_ts + 1
        self._append_wal(commit_ts, tx.write_set)
        self._current_ts = commit_ts

        for k, v in tx.write_set.items():
            self._btree_upsert_version(k, commit_ts, v)
            self._latest_commit_ts[k] = commit_ts
            if v is _TOMBSTONE:
                self._tombstone_keys.add(k)
            else:
                self._tombstone_keys.discard(k)

        del self._active_txs[tx_id]
        self._gc_tombstones()
        return commit_ts

    def abort(self, tx_id: int) -> None:
        self._get_tx(tx_id)
        del self._active_txs[tx_id]
        self._gc_tombstones()

    @staticmethod
    def _read_version(versions: list[tuple[int, Any]], snapshot_ts: int) -> Any | None:
        # versions are appended in strictly increasing commit_ts order
        for ts, val in reversed(versions):
            if ts <= snapshot_ts:
                return None if val is _TOMBSTONE else val
        return None

    def _gc_tombstones(self) -> None:
        if not self._tombstone_keys:
            return
        if self._active_txs:
            min_active_ts = min(tx.snapshot_ts for tx in self._active_txs.values())
        else:
            min_active_ts = self._current_ts

        to_remove: list[str] = []
        for k in self._tombstone_keys:
            versions = self._btree_get(k)
            if versions is None:
                to_remove.append(k)
                continue
            latest_ts, latest_val = versions[-1]
            if latest_val is _TOMBSTONE and latest_ts <= min_active_ts:
                self._btree_delete(k)
                to_remove.append(k)

        for k in to_remove:
            self._tombstone_keys.discard(k)

    # ------------------------------------------------------------------
    # B+Tree operations
    # ------------------------------------------------------------------

    def _find_leaf(self, key: str) -> _LeafNode:
        node = self._root
        while isinstance(node, _InternalNode):
            idx = bisect_right(node.keys, key)
            node = node.children[idx]
        return node

    def _btree_get(self, key: str) -> list[tuple[int, Any]] | None:
        leaf = self._find_leaf(key)
        idx = bisect_left(leaf.keys, key)
        if idx < len(leaf.keys) and leaf.keys[idx] == key:
            return leaf.values[idx]
        return None

    def _btree_upsert_version(self, key: str, commit_ts: int, value: Any) -> None:
        path: list[tuple[_InternalNode, int]] = []
        node = self._root
        while isinstance(node, _InternalNode):
            idx = bisect_right(node.keys, key)
            path.append((node, idx))
            node = node.children[idx]

        leaf = node
        idx = bisect_left(leaf.keys, key)
        if idx < len(leaf.keys) and leaf.keys[idx] == key:
            leaf.values[idx].append((commit_ts, value))
            return

        leaf.keys.insert(idx, key)
        leaf.values.insert(idx, [(commit_ts, value)])

        if len(leaf.keys) <= self._max_keys:
            return

        # Split leaf
        mid = len(leaf.keys) // 2
        right_leaf = _LeafNode()
        right_leaf.keys = leaf.keys[mid:]
        right_leaf.values = leaf.values[mid:]
        right_leaf.next = leaf.next

        leaf.keys = leaf.keys[:mid]
        leaf.values = leaf.values[:mid]
        leaf.next = right_leaf

        promoted_key = right_leaf.keys[0]
        right_child: _LeafNode | _InternalNode = right_leaf

        # Propagate split upwards
        while path:
            parent, child_idx = path.pop()
            parent.keys.insert(child_idx, promoted_key)
            parent.children.insert(child_idx + 1, right_child)

            if len(parent.keys) <= self._max_keys:
                return

            mid = len(parent.keys) // 2
            promoted_key = parent.keys[mid]

            right_internal = _InternalNode()
            right_internal.keys = parent.keys[mid + 1 :]
            right_internal.children = parent.children[mid + 1 :]

            parent.keys = parent.keys[:mid]
            parent.children = parent.children[: mid + 1]
            right_child = right_internal

        # Root split
        new_root = _InternalNode()
        new_root.keys = [promoted_key]
        new_root.children = [self._root, right_child]
        self._root = new_root

    def _btree_delete(self, key: str) -> None:
        path: list[tuple[_InternalNode, int]] = []
        node = self._root
        while isinstance(node, _InternalNode):
            idx = bisect_right(node.keys, key)
            path.append((node, idx))
            node = node.children[idx]

        leaf = node
        idx = bisect_left(leaf.keys, key)
        if idx >= len(leaf.keys) or leaf.keys[idx] != key:
            return

        leaf.keys.pop(idx)
        leaf.values.pop(idx)

        if not path:
            # Root is a leaf; no underflow constraints apply
            return

        if len(leaf.keys) >= self._min_keys:
            return

        # Rebalance leaf
        parent, child_idx = path.pop()
        if child_idx > 0:
            left_sib = parent.children[child_idx - 1]
            assert isinstance(left_sib, _LeafNode)
            if len(left_sib.keys) > self._min_keys:
                leaf.keys.insert(0, left_sib.keys.pop())
                leaf.values.insert(0, left_sib.values.pop())
                parent.keys[child_idx - 1] = leaf.keys[0]
                return

        if child_idx + 1 < len(parent.children):
            right_sib = parent.children[child_idx + 1]
            assert isinstance(right_sib, _LeafNode)
            if len(right_sib.keys) > self._min_keys:
                leaf.keys.append(right_sib.keys.pop(0))
                leaf.values.append(right_sib.values.pop(0))
                parent.keys[child_idx] = right_sib.keys[0]
                return

        # Merge leaf
        if child_idx > 0:
            left_sib = parent.children[child_idx - 1]
            assert isinstance(left_sib, _LeafNode)
            left_sib.keys.extend(leaf.keys)
            left_sib.values.extend(leaf.values)
            left_sib.next = leaf.next
            parent.keys.pop(child_idx - 1)
            parent.children.pop(child_idx)
        else:
            right_sib = parent.children[child_idx + 1]
            assert isinstance(right_sib, _LeafNode)
            leaf.keys.extend(right_sib.keys)
            leaf.values.extend(right_sib.values)
            leaf.next = right_sib.next
            parent.keys.pop(child_idx)
            parent.children.pop(child_idx + 1)

        # Rebalance internal nodes upwards
        curr: _InternalNode = parent
        while path:
            if len(curr.keys) >= self._min_keys:
                return

            gparent, curr_idx = path.pop()
            if curr_idx > 0:
                left_sib = gparent.children[curr_idx - 1]
                assert isinstance(left_sib, _InternalNode)
                if len(left_sib.keys) > self._min_keys:
                    curr.keys.insert(0, gparent.keys[curr_idx - 1])
                    curr.children.insert(0, left_sib.children.pop())
                    gparent.keys[curr_idx - 1] = left_sib.keys.pop()
                    return

            if curr_idx + 1 < len(gparent.children):
                right_sib = gparent.children[curr_idx + 1]
                assert isinstance(right_sib, _InternalNode)
                if len(right_sib.keys) > self._min_keys:
                    curr.keys.append(gparent.keys[curr_idx])
                    curr.children.append(right_sib.children.pop(0))
                    gparent.keys[curr_idx] = right_sib.keys.pop(0)
                    return

            if curr_idx > 0:
                left_sib = gparent.children[curr_idx - 1]
                assert isinstance(left_sib, _InternalNode)
                left_sib.keys.append(gparent.keys.pop(curr_idx - 1))
                left_sib.keys.extend(curr.keys)
                left_sib.children.extend(curr.children)
                gparent.children.pop(curr_idx)
            else:
                right_sib = gparent.children[curr_idx + 1]
                assert isinstance(right_sib, _InternalNode)
                curr.keys.append(gparent.keys.pop(curr_idx))
                curr.keys.extend(right_sib.keys)
                curr.children.extend(right_sib.children)
                gparent.children.pop(curr_idx + 1)

            curr = gparent

        # Shrink root if it's an internal node with 0 keys (1 child)
        if isinstance(self._root, _InternalNode) and len(self._root.keys) == 0:
            self._root = self._root.children[0]

    # ------------------------------------------------------------------
    # Invariant verification
    # ------------------------------------------------------------------

    def debug_invariants(self) -> dict[str, Any]:
        leaf_depths: list[int] = []
        leaves_in_tree: list[_LeafNode] = []

        def _check(
            node: _LeafNode | _InternalNode,
            depth: int,
            min_bound: str | None,
            max_bound: str | None,
        ) -> None:
            # Check strictly ascending keys in node
            for i in range(len(node.keys) - 1):
                assert node.keys[i] < node.keys[i + 1], (
                    f"Keys not strictly ascending in node: {node.keys}"
                )

            # Check bounds from parent routing keys
            for k in node.keys:
                if min_bound is not None:
                    assert k >= min_bound, f"Key {k!r} < min_bound {min_bound!r}"
                if max_bound is not None:
                    assert k < max_bound, f"Key {k!r} >= max_bound {max_bound!r}"

            is_root = node is self._root
            if isinstance(node, _LeafNode):
                assert len(node.keys) == len(node.values), "Leaf keys/values length mismatch"
                if is_root:
                    assert len(node.keys) <= self._max_keys, "Root leaf exceeds max_keys"
                else:
                    assert self._min_keys <= len(node.keys) <= self._max_keys, (
                        f"Leaf key count {len(node.keys)} out of [{self._min_keys}, {self._max_keys}]"
                    )
                leaf_depths.append(depth)
                leaves_in_tree.append(node)
            else:
                assert len(node.children) == len(node.keys) + 1, (
                    "Internal node children count != keys + 1"
                )
                if is_root:
                    assert 1 <= len(node.keys) <= self._max_keys, (
                        f"Root internal key count {len(node.keys)} out of [1, {self._max_keys}]"
                    )
                else:
                    assert self._min_keys <= len(node.keys) <= self._max_keys, (
                        f"Internal key count {len(node.keys)} out of [{self._min_keys}, {self._max_keys}]"
                    )
                    assert len(node.children) >= self._min_children, (
                        f"Internal children count {len(node.children)} < {self._min_children}"
                    )

                for i, child in enumerate(node.children):
                    c_min = node.keys[i - 1] if i > 0 else min_bound
                    c_max = node.keys[i] if i < len(node.keys) else max_bound
                    _check(child, depth + 1, c_min, c_max)

        _check(self._root, 1, None, None)

        assert len(set(leaf_depths)) == 1, f"Inconsistent leaf depths: {leaf_depths}"
        height = leaf_depths[0]

        # Verify leaf linked list matches tree traversal
        linked_leaves: list[_LeafNode] = []
        curr: _LeafNode | None = leaves_in_tree[0]
        while curr is not None:
            linked_leaves.append(curr)
            curr = curr.next

        assert linked_leaves == leaves_in_tree, "Leaf linked list does not match tree leaves"

        sorted_keys: list[str] = []
        for leaf in linked_leaves:
            sorted_keys.extend(leaf.keys)

        for i in range(len(sorted_keys) - 1):
            assert sorted_keys[i] < sorted_keys[i + 1], (
                "Global leaf keys are not strictly ascending"
            )

        return {
            "height": height,
            "leaf_count": len(linked_leaves),
            "sorted_keys": sorted_keys,
        }
