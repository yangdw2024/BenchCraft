"""Zero-dependency MVCC B+Tree storage engine with CRC32 binary WAL recovery."""
from __future__ import annotations

import bisect
import json
import math
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_TOMBSTONE = object()
_HEADER_STRUCT = struct.Struct(">II")


class ConflictError(Exception):
    """Raised when commit violates First-Committer-Wins snapshot isolation."""


@dataclass
class _BPlusNode:
    is_leaf: bool
    keys: list[str] = field(default_factory=list)
    values: list[list[tuple[int, Any]]] = field(default_factory=list)  # leaf only
    children: list[_BPlusNode] = field(default_factory=list)  # internal only
    next: _BPlusNode | None = None  # leaf chain pointer


@dataclass
class _Transaction:
    tx_id: int
    snapshot_ts: int
    write_set: dict[str, Any] = field(default_factory=dict)


class _BPlusTree:
    """Order-m B+Tree storing per-key MVCC version lists."""

    def __init__(self, order: int = 4) -> None:
        if not isinstance(order, int) or isinstance(order, bool) or order < 3:
            raise ValueError(f"order must be an integer >= 3, got {order!r}")
        self.order = order
        self.max_keys = order - 1
        self.min_leaf_keys = math.ceil(order / 2) - 1
        self.min_internal_children = math.ceil(order / 2)
        self.min_internal_keys = self.min_internal_children - 1
        self.root: _BPlusNode = _BPlusNode(is_leaf=True)

    def _find_leaf(self, key: str) -> _BPlusNode:
        node = self.root
        while not node.is_leaf:
            idx = bisect.bisect_right(node.keys, key)
            node = node.children[idx]
        return node

    def get_versions(self, key: str) -> list[tuple[int, Any]] | None:
        leaf = self._find_leaf(key)
        idx = bisect.bisect_left(leaf.keys, key)
        if idx < len(leaf.keys) and leaf.keys[idx] == key:
            return leaf.values[idx]
        return None

    def upsert_version(self, key: str, commit_ts: int, value: Any) -> None:
        """Append (commit_ts, value) to key's version list, inserting key if absent."""
        path: list[tuple[_BPlusNode, int]] = []
        node = self.root
        while not node.is_leaf:
            idx = bisect.bisect_right(node.keys, key)
            path.append((node, idx))
            node = node.children[idx]

        idx = bisect.bisect_left(node.keys, key)
        if idx < len(node.keys) and node.keys[idx] == key:
            node.values[idx].append((commit_ts, value))
            return

        node.keys.insert(idx, key)
        node.values.insert(idx, [(commit_ts, value)])

        if len(node.keys) <= self.max_keys:
            return

        # Split leaf node
        mid = len(node.keys) // 2
        right = _BPlusNode(
            is_leaf=True,
            keys=node.keys[mid:],
            values=node.values[mid:],
            next=node.next,
        )
        node.keys = node.keys[:mid]
        node.values = node.values[:mid]
        node.next = right

        promote_key = right.keys[0]
        self._insert_into_parent(path, node, promote_key, right)

    def _insert_into_parent(
        self,
        path: list[tuple[_BPlusNode, int]],
        left: _BPlusNode,
        promote_key: str,
        right: _BPlusNode,
    ) -> None:
        while path:
            parent, child_idx = path.pop()
            parent.keys.insert(child_idx, promote_key)
            parent.children.insert(child_idx + 1, right)

            if len(parent.keys) <= self.max_keys:
                return

            # Split internal node
            mid = len(parent.keys) // 2
            up_key = parent.keys[mid]
            new_right = _BPlusNode(
                is_leaf=False,
                keys=parent.keys[mid + 1 :],
                children=parent.children[mid + 1 :],
            )
            parent.keys = parent.keys[:mid]
            parent.children = parent.children[: mid + 1]

            left = parent
            promote_key = up_key
            right = new_right

        # Create new root
        self.root = _BPlusNode(
            is_leaf=False,
            keys=[promote_key],
            children=[left, right],
        )

    def delete_key(self, key: str) -> bool:
        """Physically remove key from B+Tree with borrow/merge underflow rebalancing."""
        path: list[tuple[_BPlusNode, int]] = []
        node = self.root
        while not node.is_leaf:
            idx = bisect.bisect_right(node.keys, key)
            path.append((node, idx))
            node = node.children[idx]

        idx = bisect.bisect_left(node.keys, key)
        if idx >= len(node.keys) or node.keys[idx] != key:
            return False

        node.keys.pop(idx)
        node.values.pop(idx)

        if node is self.root:
            return True

        if len(node.keys) < self.min_leaf_keys:
            self._rebalance_leaf(node, path)
        return True

    def _rebalance_leaf(self, leaf: _BPlusNode, path: list[tuple[_BPlusNode, int]]) -> None:
        parent, child_idx = path.pop()

        # Try borrowing from left sibling
        if child_idx > 0:
            left = parent.children[child_idx - 1]
            if len(left.keys) > self.min_leaf_keys:
                leaf.keys.insert(0, left.keys.pop())
                leaf.values.insert(0, left.values.pop())
                parent.keys[child_idx - 1] = leaf.keys[0]
                return

        # Try borrowing from right sibling
        if child_idx + 1 < len(parent.children):
            right = parent.children[child_idx + 1]
            if len(right.keys) > self.min_leaf_keys:
                leaf.keys.append(right.keys.pop(0))
                leaf.values.append(right.values.pop(0))
                parent.keys[child_idx] = right.keys[0]
                return

        # Merge with sibling
        if child_idx > 0:
            left = parent.children[child_idx - 1]
            left.keys.extend(leaf.keys)
            left.values.extend(leaf.values)
            left.next = leaf.next
            parent.keys.pop(child_idx - 1)
            parent.children.pop(child_idx)
        else:
            right = parent.children[child_idx + 1]
            leaf.keys.extend(right.keys)
            leaf.values.extend(right.values)
            leaf.next = right.next
            parent.keys.pop(child_idx)
            parent.children.pop(child_idx + 1)

        self._rebalance_internal(parent, path)

    def _rebalance_internal(
        self, node: _BPlusNode, path: list[tuple[_BPlusNode, int]]
    ) -> None:
        if node is self.root:
            if not node.is_leaf and len(node.keys) == 0:
                self.root = node.children[0]
            return

        if len(node.keys) >= self.min_internal_keys:
            return

        parent, child_idx = path.pop()

        # Borrow from left sibling
        if child_idx > 0:
            left = parent.children[child_idx - 1]
            if len(left.keys) > self.min_internal_keys:
                node.keys.insert(0, parent.keys[child_idx - 1])
                parent.keys[child_idx - 1] = left.keys.pop()
                node.children.insert(0, left.children.pop())
                return

        # Borrow from right sibling
        if child_idx + 1 < len(parent.children):
            right = parent.children[child_idx + 1]
            if len(right.keys) > self.min_internal_keys:
                node.keys.append(parent.keys[child_idx])
                parent.keys[child_idx] = right.keys.pop(0)
                node.children.append(right.children.pop(0))
                return

        # Merge internal node with sibling
        if child_idx > 0:
            left = parent.children[child_idx - 1]
            left.keys.append(parent.keys.pop(child_idx - 1))
            left.keys.extend(node.keys)
            left.children.extend(node.children)
            parent.children.pop(child_idx)
        else:
            right = parent.children[child_idx + 1]
            node.keys.append(parent.keys.pop(child_idx))
            node.keys.extend(right.keys)
            node.children.extend(right.children)
            parent.children.pop(child_idx + 1)

        self._rebalance_internal(parent, path)

    def scan_range(self, lo: str, hi: str) -> list[tuple[str, list[tuple[int, Any]]]]:
        if lo > hi:
            return []
        leaf = self._find_leaf(lo)
        out: list[tuple[str, list[tuple[int, Any]]]] = []
        while leaf is not None:
            for k, vlist in zip(leaf.keys, leaf.values):
                if k < lo:
                    continue
                if k > hi:
                    return out
                out.append((k, vlist))
            leaf = leaf.next
        return out

    def check_invariants(self) -> dict[str, Any]:
        leaves_by_dfs: list[_BPlusNode] = []
        leaf_depths: set[int] = set()

        def dfs(
            node: _BPlusNode,
            depth: int,
            lower_bound: str | None,
            upper_bound: str | None,
        ) -> None:
            assert len(node.keys) <= self.max_keys, (
                f"Node overflow: {len(node.keys)} > {self.max_keys}"
            )
            for i in range(len(node.keys) - 1):
                assert node.keys[i] < node.keys[i + 1], (
                    f"Keys not strictly sorted: {node.keys}"
                )
            for k in node.keys:
                if lower_bound is not None:
                    assert k >= lower_bound, f"Key {k!r} < lower_bound {lower_bound!r}"
                if upper_bound is not None:
                    assert k < upper_bound, f"Key {k!r} >= upper_bound {upper_bound!r}"

            if node.is_leaf:
                assert len(node.keys) == len(node.values), "Leaf keys/values mismatch"
                if node is not self.root:
                    assert len(node.keys) >= self.min_leaf_keys, (
                        f"Leaf underflow: {len(node.keys)} < {self.min_leaf_keys}"
                    )
                leaf_depths.add(depth)
                leaves_by_dfs.append(node)
                return

            # Internal node checks
            assert len(node.children) == len(node.keys) + 1, (
                f"Internal children count mismatch: {len(node.children)} vs {len(node.keys) + 1}"
            )
            if node is self.root:
                assert len(node.children) >= 2, "Root internal node must have >= 2 children"
            else:
                assert len(node.children) >= self.min_internal_children, (
                    f"Internal underflow: {len(node.children)} < {self.min_internal_children}"
                )

            for i, child in enumerate(node.children):
                child_lo = lower_bound if i == 0 else node.keys[i - 1]
                child_hi = upper_bound if i == len(node.keys) else node.keys[i]
                dfs(child, depth + 1, child_lo, child_hi)

        dfs(self.root, 1, None, None)

        assert len(leaf_depths) == 1, f"Unbalanced leaf depths: {leaf_depths}"
        height = next(iter(leaf_depths))

        # Verify leaf linked chain matches DFS left-to-right leaves exactly
        chain_leaves: list[_BPlusNode] = []
        curr: _BPlusNode | None = leaves_by_dfs[0]
        seen_ids: set[int] = set()
        while curr is not None:
            assert id(curr) not in seen_ids, "Cycle detected in leaf next chain"
            seen_ids.add(id(curr))
            chain_leaves.append(curr)
            curr = curr.next

        assert len(chain_leaves) == len(leaves_by_dfs), (
            f"Leaf chain length {len(chain_leaves)} != DFS leaf count {len(leaves_by_dfs)}"
        )
        for a, b in zip(chain_leaves, leaves_by_dfs):
            assert a is b, "Leaf chain order diverges from tree order"

        sorted_keys: list[str] = []
        for lf in chain_leaves:
            sorted_keys.extend(lf.keys)
        for i in range(len(sorted_keys) - 1):
            assert sorted_keys[i] < sorted_keys[i + 1], (
                f"Global leaf chain keys not strictly sorted at index {i}"
            )

        return {
            "height": height,
            "leaf_count": len(chain_leaves),
            "sorted_keys": sorted_keys,
        }


class MVCCBPlusTree:
    """Snapshot-Isolation MVCC KV store backed by a B+Tree and CRC32 binary WAL."""

    def __init__(self, wal_path: str | Path | None = None, order: int = 4) -> None:
        self._tree = _BPlusTree(order=order)
        self._wal_path: Path | None = Path(wal_path) if wal_path is not None else None
        self._current_ts: int = 0
        self._next_tx_id: int = 1
        self._active_txs: dict[int, _Transaction] = {}
        self._latest_commit_ts: dict[str, int] = {}
        self._pending_tombstones: dict[str, int] = {}

        if self._wal_path is not None:
            self._wal_path.parent.mkdir(parents=True, exist_ok=True)
            if self._wal_path.exists():
                self._replay_wal()

    def _require_tx(self, tx_id: int) -> _Transaction:
        tx = self._active_txs.get(tx_id)
        if tx is None:
            raise ValueError(f"Unknown or inactive transaction id: {tx_id!r}")
        return tx

    @staticmethod
    def _require_str_key(key: Any) -> str:
        if not isinstance(key, str):
            raise TypeError(f"key must be str, got {type(key).__name__}")
        return key

    @staticmethod
    def _visible_value(versions: list[tuple[int, Any]] | None, snapshot_ts: int) -> Any:
        if not versions:
            return _TOMBSTONE
        # Versions are appended in strictly increasing commit_ts order
        for ts, val in reversed(versions):
            if ts <= snapshot_ts:
                return val
        return _TOMBSTONE

    def begin(self) -> int:
        tx_id = self._next_tx_id
        self._next_tx_id += 1
        self._active_txs[tx_id] = _Transaction(
            tx_id=tx_id,
            snapshot_ts=self._current_ts,
        )
        return tx_id

    def get(self, tx_id: int, key: str) -> Any | None:
        tx = self._require_tx(tx_id)
        self._require_str_key(key)
        if key in tx.write_set:
            val = tx.write_set[key]
            return None if val is _TOMBSTONE else val
        versions = self._tree.get_versions(key)
        val = self._visible_value(versions, tx.snapshot_ts)
        return None if val is _TOMBSTONE else val

    def put(self, tx_id: int, key: str, value: Any) -> None:
        tx = self._require_tx(tx_id)
        self._require_str_key(key)
        tx.write_set[key] = value

    def delete(self, tx_id: int, key: str) -> None:
        tx = self._require_tx(tx_id)
        self._require_str_key(key)
        tx.write_set[key] = _TOMBSTONE

    def range_scan(self, tx_id: int, lo: str, hi: str) -> list[tuple[str, Any]]:
        tx = self._require_tx(tx_id)
        self._require_str_key(lo)
        self._require_str_key(hi)
        if lo > hi:
            return []

        merged: dict[str, Any] = {}
        for k, vlist in self._tree.scan_range(lo, hi):
            val = self._visible_value(vlist, tx.snapshot_ts)
            if val is not _TOMBSTONE:
                merged[k] = val

        for k, val in tx.write_set.items():
            if lo <= k <= hi:
                if val is _TOMBSTONE:
                    merged.pop(k, None)
                else:
                    merged[k] = val

        return sorted(merged.items(), key=lambda item: item[0])

    def commit(self, tx_id: int) -> int:
        tx = self._require_tx(tx_id)

        # First-Committer-Wins check across entire write_set
        for key in tx.write_set:
            last_ts = self._latest_commit_ts.get(key, 0)
            if last_ts > tx.snapshot_ts:
                del self._active_txs[tx_id]
                self._gc_tombstones()
                raise ConflictError(
                    f"Write-write conflict on key {key!r}: "
                    f"committed at ts={last_ts} > snapshot_ts={tx.snapshot_ts}"
                )

        if not tx.write_set:
            del self._active_txs[tx_id]
            self._gc_tombstones()
            return self._current_ts

        commit_ts = self._current_ts + 1
        ops_serialized: list[list[Any]] = []
        for key in sorted(tx.write_set.keys()):
            val = tx.write_set[key]
            if val is _TOMBSTONE:
                ops_serialized.append(["delete", key, None])
            else:
                ops_serialized.append(["put", key, val])

        if self._wal_path is not None:
            self._append_wal_frame(commit_ts, ops_serialized)

        self._current_ts = commit_ts
        for key, val in tx.write_set.items():
            self._latest_commit_ts[key] = commit_ts
            if val is _TOMBSTONE:
                self._tree.upsert_version(key, commit_ts, _TOMBSTONE)
                self._pending_tombstones[key] = commit_ts
            else:
                self._tree.upsert_version(key, commit_ts, val)
                self._pending_tombstones.pop(key, None)

        del self._active_txs[tx_id]
        self._gc_tombstones()
        return commit_ts

    def abort(self, tx_id: int) -> None:
        self._require_tx(tx_id)
        del self._active_txs[tx_id]
        self._gc_tombstones()

    def _gc_tombstones(self) -> None:
        if not self._pending_tombstones:
            return
        if self._active_txs:
            min_snap = min(t.snapshot_ts for t in self._active_txs.values())
        else:
            min_snap = self._current_ts + 1

        reclaimable = [
            key
            for key, tomb_ts in self._pending_tombstones.items()
            if tomb_ts <= min_snap
        ]
        for key in reclaimable:
            self._tree.delete_key(key)
            del self._pending_tombstones[key]

    def _append_wal_frame(self, commit_ts: int, ops: list[list[Any]]) -> None:
        assert self._wal_path is not None
        payload = json.dumps(
            {"commit_ts": commit_ts, "ops": ops},
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        crc = zlib.crc32(payload) & 0xFFFFFFFF
        frame = _HEADER_STRUCT.pack(len(payload), crc) + payload
        with self._wal_path.open("ab") as f:
            f.write(frame)
            f.flush()

    def _replay_wal(self) -> None:
        assert self._wal_path is not None
        data = self._wal_path.read_bytes()
        offset = 0
        total = len(data)

        while offset < total:
            if offset + _HEADER_STRUCT.size > total:
                break
            length, expected_crc = _HEADER_STRUCT.unpack_from(data, offset)
            offset += _HEADER_STRUCT.size
            if length == 0 or offset + length > total:
                break
            payload = data[offset : offset + length]
            offset += length

            actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
            if actual_crc != expected_crc:
                break

            try:
                record = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                break

            if (
                not isinstance(record, dict)
                or not isinstance(record.get("commit_ts"), int)
                or not isinstance(record.get("ops"), list)
            ):
                break

            commit_ts: int = record["commit_ts"]
            ops: list[Any] = record["ops"]
            if commit_ts > self._current_ts:
                self._current_ts = commit_ts

            for op in ops:
                if not isinstance(op, list) or len(op) != 3:
                    return
                op_type, key, val = op
                if not isinstance(key, str):
                    return
                self._latest_commit_ts[key] = commit_ts
                if op_type == "put":
                    self._tree.upsert_version(key, commit_ts, val)
                    self._pending_tombstones.pop(key, None)
                elif op_type == "delete":
                    self._tree.delete_key(key)
                    self._pending_tombstones.pop(key, None)
                else:
                    return

    def debug_invariants(self) -> dict[str, Any]:
        return self._tree.check_invariants()
