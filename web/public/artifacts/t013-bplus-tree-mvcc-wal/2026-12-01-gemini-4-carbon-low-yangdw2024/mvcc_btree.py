from __future__ import annotations

import bisect
import json
import math
import os
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConflictError(Exception):
    """Raised when commit violates First-Committer-Wins snapshot isolation."""


_TOMBSTONE = object()


@dataclass(slots=True)
class Version:
    commit_ts: int
    deleted: bool
    value: Any = None


@dataclass(slots=True)
class _BPlusNode:
    is_leaf: bool
    keys: list[str] = field(default_factory=list)
    # For leaf nodes: values[i] corresponds to keys[i]
    values: list[Any] = field(default_factory=list)
    # For internal nodes: children[i] < keys[i] <= children[i + 1]
    children: list[_BPlusNode] = field(default_factory=list)
    next: _BPlusNode | None = None


class _BPlusTree:
    """Balanced B+Tree supporting insert/update, physical delete with borrow/merge, and leaf range scan."""

    def __init__(self, order: int = 4) -> None:
        if not isinstance(order, int) or isinstance(order, bool) or order < 3:
            raise ValueError("B+Tree order must be an integer >= 3")
        self.order: int = order
        self.max_keys: int = order - 1
        self.min_keys: int = math.ceil(order / 2) - 1
        self.root: _BPlusNode = _BPlusNode(is_leaf=True)

    def find_leaf(self, key: str) -> _BPlusNode:
        node = self.root
        while not node.is_leaf:
            idx = bisect.bisect_right(node.keys, key)
            node = node.children[idx]
        return node

    def search(self, key: str) -> Any | None:
        leaf = self.find_leaf(key)
        idx = bisect.bisect_left(leaf.keys, key)
        if idx < len(leaf.keys) and leaf.keys[idx] == key:
            return leaf.values[idx]
        return None

    def upsert(self, key: str, value: Any) -> None:
        split_result = self._insert_recursive(self.root, key, value)
        if split_result is not None:
            sep_key, right_node = split_result
            new_root = _BPlusNode(
                is_leaf=False,
                keys=[sep_key],
                children=[self.root, right_node],
            )
            self.root = new_root

    def _insert_recursive(
        self, node: _BPlusNode, key: str, value: Any
    ) -> tuple[str, _BPlusNode] | None:
        if node.is_leaf:
            idx = bisect.bisect_left(node.keys, key)
            if idx < len(node.keys) and node.keys[idx] == key:
                node.values[idx] = value
                return None
            node.keys.insert(idx, key)
            node.values.insert(idx, value)
            if len(node.keys) > self.max_keys:
                return self._split_leaf(node)
            return None

        child_idx = bisect.bisect_right(node.keys, key)
        split_result = self._insert_recursive(node.children[child_idx], key, value)
        if split_result is None:
            return None

        sep_key, right_child = split_result
        node.keys.insert(child_idx, sep_key)
        node.children.insert(child_idx + 1, right_child)
        if len(node.keys) > self.max_keys:
            return self._split_internal(node)
        return None

    def _split_leaf(self, leaf: _BPlusNode) -> tuple[str, _BPlusNode]:
        mid = len(leaf.keys) // 2
        right = _BPlusNode(
            is_leaf=True,
            keys=leaf.keys[mid:],
            values=leaf.values[mid:],
            next=leaf.next,
        )
        leaf.keys = leaf.keys[:mid]
        leaf.values = leaf.values[:mid]
        leaf.next = right
        return right.keys[0], right

    def _split_internal(self, node: _BPlusNode) -> tuple[str, _BPlusNode]:
        mid = len(node.keys) // 2
        sep_key = node.keys[mid]
        right = _BPlusNode(
            is_leaf=False,
            keys=node.keys[mid + 1 :],
            children=node.children[mid + 1 :],
        )
        node.keys = node.keys[:mid]
        node.children = node.children[: mid + 1]
        return sep_key, right

    def delete(self, key: str) -> bool:
        deleted = self._delete_recursive(self.root, key)
        if not self.root.is_leaf and len(self.root.children) == 1:
            self.root = self.root.children[0]
        return deleted

    def _delete_recursive(self, node: _BPlusNode, key: str) -> bool:
        if node.is_leaf:
            idx = bisect.bisect_left(node.keys, key)
            if idx >= len(node.keys) or node.keys[idx] != key:
                return False
            node.keys.pop(idx)
            node.values.pop(idx)
            return True

        child_idx = bisect.bisect_right(node.keys, key)
        child = node.children[child_idx]
        deleted = self._delete_recursive(child, key)
        if not deleted:
            return False

        # Keep separator key valid if still sufficient keys or before/after rebalance.
        if child_idx > 0 and child.is_leaf and child.keys:
            # Optional clean separator update when leftmost key of leaf changed.
            if node.keys[child_idx - 1] > child.keys[0]:
                node.keys[child_idx - 1] = child.keys[0]

        if len(child.keys) < self.min_keys:
            self._rebalance_child(node, child_idx)
        return True

    def _rebalance_child(self, parent: _BPlusNode, idx: int) -> None:
        child = parent.children[idx]

        # 1. Try borrowing from left sibling
        if idx > 0 and len(parent.children[idx - 1].keys) > self.min_keys:
            left = parent.children[idx - 1]
            if child.is_leaf:
                borrowed_key = left.keys.pop()
                borrowed_val = left.values.pop()
                child.keys.insert(0, borrowed_key)
                child.values.insert(0, borrowed_val)
                parent.keys[idx - 1] = child.keys[0]
            else:
                borrowed_key = left.keys.pop()
                borrowed_child = left.children.pop()
                child.keys.insert(0, parent.keys[idx - 1])
                child.children.insert(0, borrowed_child)
                parent.keys[idx - 1] = borrowed_key
            return

        # 2. Try borrowing from right sibling
        if idx + 1 < len(parent.children) and len(parent.children[idx + 1].keys) > self.min_keys:
            right = parent.children[idx + 1]
            if child.is_leaf:
                borrowed_key = right.keys.pop(0)
                borrowed_val = right.values.pop(0)
                child.keys.append(borrowed_key)
                child.values.append(borrowed_val)
                parent.keys[idx] = right.keys[0]
            else:
                borrowed_key = right.keys.pop(0)
                borrowed_child = right.children.pop(0)
                child.keys.append(parent.keys[idx])
                child.children.append(borrowed_child)
                parent.keys[idx] = borrowed_key
            return

        # 3. Merge with a sibling
        if idx > 0:
            self._merge_children(parent, idx - 1)
        else:
            self._merge_children(parent, idx)

    def _merge_children(self, parent: _BPlusNode, left_idx: int) -> None:
        left = parent.children[left_idx]
        right = parent.children[left_idx + 1]
        sep_key = parent.keys.pop(left_idx)
        parent.children.pop(left_idx + 1)

        if left.is_leaf:
            left.keys.extend(right.keys)
            left.values.extend(right.values)
            left.next = right.next
        else:
            left.keys.append(sep_key)
            left.keys.extend(right.keys)
            left.children.extend(right.children)

    def range_iter(self, lo: str, hi: str):
        if lo > hi:
            return
        leaf: _BPlusNode | None = self.find_leaf(lo)
        first = True
        while leaf is not None:
            start = bisect.bisect_left(leaf.keys, lo) if first else 0
            first = False
            for i in range(start, len(leaf.keys)):
                k = leaf.keys[i]
                if k > hi:
                    return
                yield k, leaf.values[i]
            leaf = leaf.next

    def debug_invariants(self) -> dict[str, Any]:
        leaf_depths: list[int] = []
        tree_leaves: list[_BPlusNode] = []

        def verify(
            node: _BPlusNode,
            depth: int,
            is_root: bool,
            low_bound: str | None,
            high_bound: str | None,
        ) -> None:
            assert len(node.keys) <= self.max_keys, (
                f"Node overflow: {len(node.keys)} > {self.max_keys}"
            )
            if not is_root:
                assert len(node.keys) >= self.min_keys, (
                    f"Node underflow: {len(node.keys)} < {self.min_keys}"
                )

            # Keys inside node must be strictly ascending and obey bounds
            for i, k in enumerate(node.keys):
                assert isinstance(k, str), "Key in B+Tree must be str"
                if i > 0:
                    assert node.keys[i - 1] < k, "Node keys are not strictly ascending"
                if low_bound is not None:
                    assert k >= low_bound, (
                        f"Key {k!r} violates lower bound {low_bound!r}"
                    )
                if high_bound is not None:
                    assert k < high_bound, (
                        f"Key {k!r} violates upper bound {high_bound!r}"
                    )

            if node.is_leaf:
                assert len(node.children) == 0, "Leaf node must not have children"
                assert len(node.values) == len(node.keys), (
                    "Leaf keys/values length mismatch"
                )
                leaf_depths.append(depth)
                tree_leaves.append(node)
            else:
                assert len(node.values) == 0, "Internal node must not store leaf values"
                if is_root:
                    assert len(node.children) >= 2, (
                        "Internal root must have at least 2 children"
                    )
                else:
                    assert len(node.children) >= self.min_keys + 1, (
                        "Internal node has too few children"
                    )
                assert len(node.children) <= self.order, (
                    "Internal node has too many children"
                )
                assert len(node.children) == len(node.keys) + 1, (
                    "Internal node children count must be len(keys) + 1"
                )
                assert node.next is None, "Internal node must not have next pointer"

                for i, child in enumerate(node.children):
                    child_low = low_bound if i == 0 else node.keys[i - 1]
                    child_high = high_bound if i == len(node.keys) else node.keys[i]
                    verify(child, depth + 1, False, child_low, child_high)

        verify(self.root, 1, True, None, None)

        assert len(leaf_depths) >= 1, "Tree must contain at least one leaf"
        height = leaf_depths[0]
        assert all(d == height for d in leaf_depths), (
            f"Leaf depths are not uniform: {leaf_depths}"
        )

        # Verify leaf linked list matches in-order leaves and keys are globally strictly sorted
        linked_leaves: list[_BPlusNode] = []
        seen_ids: set[int] = set()
        curr: _BPlusNode | None = tree_leaves[0]
        while curr is not None:
            nid = id(curr)
            assert nid not in seen_ids, "Cycle detected in leaf linked list"
            seen_ids.add(nid)
            linked_leaves.append(curr)
            curr = curr.next

        assert len(linked_leaves) == len(tree_leaves), (
            "Leaf linked list length does not match tree leaf count"
        )
        for a, b in zip(linked_leaves, tree_leaves):
            assert a is b, "Leaf linked list order diverges from tree leaf order"

        sorted_keys: list[str] = []
        for leaf in linked_leaves:
            for k in leaf.keys:
                if sorted_keys:
                    assert sorted_keys[-1] < k, (
                        "Global leaf key order is not strictly ascending"
                    )
                sorted_keys.append(k)

        return {
            "height": height,
            "leaf_count": len(linked_leaves),
            "sorted_keys": sorted_keys,
        }


@dataclass(slots=True)
class _Transaction:
    tx_id: int
    snapshot_ts: int
    write_set: dict[str, Any] = field(default_factory=dict)


class MVCCBPlusTree:
    """Zero-dependency MVCC B+Tree KV storage engine with Snapshot Isolation and CRC32 WAL recovery."""

    _HEADER_STRUCT = struct.Struct(">II")

    def __init__(self, wal_path: str | Path | None = None, order: int = 4) -> None:
        self._tree = _BPlusTree(order=order)
        self._wal_path: Path | None = Path(wal_path) if wal_path is not None else None
        self._current_ts: int = 0
        self._next_tx_id: int = 0
        self._active_txs: dict[int, _Transaction] = {}
        # Tracks latest commit_ts per key even after physical tombstone GC
        self._latest_commit_ts: dict[str, int] = {}
        # Keys whose latest version in the B+Tree is a committed tombstone awaiting GC
        self._pending_tombstones: dict[str, int] = {}

        if self._wal_path is not None:
            self._recover_from_wal()

    @staticmethod
    def _validate_key(key: Any) -> None:
        if not isinstance(key, str):
            raise TypeError(f"Key must be str, got {type(key).__name__}")

    def _get_active_tx(self, tx_id: int) -> _Transaction:
        if not isinstance(tx_id, int) or isinstance(tx_id, bool):
            raise ValueError(f"Invalid transaction id: {tx_id!r}")
        tx = self._active_txs.get(tx_id)
        if tx is None:
            raise ValueError(f"Unknown or closed transaction id: {tx_id}")
        return tx

    def begin(self) -> int:
        self._next_tx_id += 1
        tx_id = self._next_tx_id
        self._active_txs[tx_id] = _Transaction(
            tx_id=tx_id,
            snapshot_ts=self._current_ts,
        )
        return tx_id

    def get(self, tx_id: int, key: str) -> Any | None:
        tx = self._get_active_tx(tx_id)
        self._validate_key(key)

        if key in tx.write_set:
            local_val = tx.write_set[key]
            return None if local_val is _TOMBSTONE else local_val

        chain: list[Version] | None = self._tree.search(key)
        if not chain:
            return None

        ver = self._visible_version(chain, tx.snapshot_ts)
        if ver is None or ver.deleted:
            return None
        return ver.value

    def put(self, tx_id: int, key: str, value: Any) -> None:
        tx = self._get_active_tx(tx_id)
        self._validate_key(key)
        tx.write_set[key] = value

    def delete(self, tx_id: int, key: str) -> None:
        tx = self._get_active_tx(tx_id)
        self._validate_key(key)
        tx.write_set[key] = _TOMBSTONE

    def range_scan(self, tx_id: int, lo: str, hi: str) -> list[tuple[str, Any]]:
        tx = self._get_active_tx(tx_id)
        self._validate_key(lo)
        self._validate_key(hi)

        if lo > hi:
            return []

        local_items = sorted(
            (k, v) for k, v in tx.write_set.items() if lo <= k <= hi
        )
        local_idx = 0
        local_len = len(local_items)

        results: list[tuple[str, Any]] = []

        for tree_key, chain in self._tree.range_iter(lo, hi):
            while local_idx < local_len and local_items[local_idx][0] < tree_key:
                lk, lv = local_items[local_idx]
                if lv is not _TOMBSTONE:
                    results.append((lk, lv))
                local_idx += 1

            if local_idx < local_len and local_items[local_idx][0] == tree_key:
                lk, lv = local_items[local_idx]
                if lv is not _TOMBSTONE:
                    results.append((lk, lv))
                local_idx += 1
            else:
                ver = self._visible_version(chain, tx.snapshot_ts)
                if ver is not None and not ver.deleted:
                    results.append((tree_key, ver.value))

        while local_idx < local_len:
            lk, lv = local_items[local_idx]
            if lv is not _TOMBSTONE:
                results.append((lk, lv))
            local_idx += 1

        return results

    def commit(self, tx_id: int) -> int:
        tx = self._get_active_tx(tx_id)

        if not tx.write_set:
            del self._active_txs[tx_id]
            self._gc_versions_and_tombstones()
            return self._current_ts

        # First-Committer-Wins conflict check
        for key in tx.write_set:
            last_ts = self._latest_commit_ts.get(key, 0)
            if last_ts > tx.snapshot_ts:
                del self._active_txs[tx_id]
                self._gc_versions_and_tombstones()
                raise ConflictError(
                    f"Write-write conflict on key {key!r}: "
                    f"committed at ts={last_ts} > snapshot_ts={tx.snapshot_ts}"
                )

        commit_ts = self._current_ts + 1
        ordered_ops: list[dict[str, Any]] = []
        for key in sorted(tx.write_set):
            val = tx.write_set[key]
            if val is _TOMBSTONE:
                ordered_ops.append({"op": "del", "key": key})
            else:
                ordered_ops.append({"op": "put", "key": key, "value": val})

        if self._wal_path is not None:
            self._append_wal_frame(commit_ts, ordered_ops)

        del self._active_txs[tx_id]
        self._apply_committed_ops(commit_ts, ordered_ops)
        self._gc_versions_and_tombstones()
        return commit_ts

    def abort(self, tx_id: int) -> None:
        self._get_active_tx(tx_id)
        del self._active_txs[tx_id]
        self._gc_versions_and_tombstones()

    def debug_invariants(self) -> dict[str, Any]:
        return self._tree.debug_invariants()

    @staticmethod
    def _visible_version(chain: list[Version], snapshot_ts: int) -> Version | None:
        # Versions in chain are stored in strictly ascending commit_ts order
        lo = 0
        hi = len(chain) - 1
        ans: Version | None = None
        while lo <= hi:
            mid = (lo + hi) // 2
            if chain[mid].commit_ts <= snapshot_ts:
                ans = chain[mid]
                lo = mid + 1
            else:
                hi = mid - 1
        return ans

    def _apply_committed_ops(
        self, commit_ts: int, ops: list[dict[str, Any]]
    ) -> None:
        if commit_ts > self._current_ts:
            self._current_ts = commit_ts

        for entry in ops:
            key = entry["key"]
            op = entry["op"]
            is_delete = op == "del"
            val = None if is_delete else entry["value"]

            version = Version(commit_ts=commit_ts, deleted=is_delete, value=val)
            existing_chain: list[Version] | None = self._tree.search(key)
            if existing_chain is None:
                self._tree.upsert(key, [version])
            else:
                existing_chain.append(version)

            self._latest_commit_ts[key] = commit_ts
            if is_delete:
                self._pending_tombstones[key] = commit_ts
            else:
                self._pending_tombstones.pop(key, None)

    def _gc_versions_and_tombstones(self) -> None:
        if not self._pending_tombstones:
            return

        if not self._active_txs:
            min_snapshot = self._current_ts
        else:
            min_snapshot = min(tx.snapshot_ts for tx in self._active_txs.values())

        reclaimable = [
            key
            for key, tomb_ts in self._pending_tombstones.items()
            if tomb_ts <= min_snapshot
        ]
        for key in reclaimable:
            chain: list[Version] | None = self._tree.search(key)
            if chain and chain[-1].deleted and chain[-1].commit_ts <= min_snapshot:
                self._tree.delete(key)
            self._pending_tombstones.pop(key, None)

    def _append_wal_frame(
        self, commit_ts: int, ops: list[dict[str, Any]]
    ) -> None:
        assert self._wal_path is not None
        record = {"commit_ts": commit_ts, "ops": ops}
        payload = json.dumps(
            record, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        crc = zlib.crc32(payload) & 0xFFFFFFFF
        frame = self._HEADER_STRUCT.pack(len(payload), crc) + payload

        self._wal_path.parent.mkdir(parents=True, exist_ok=True)
        with self._wal_path.open("ab") as fh:
            fh.write(frame)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass

    def _recover_from_wal(self) -> None:
        assert self._wal_path is not None
        if not self._wal_path.exists():
            return

        header_size = self._HEADER_STRUCT.size
        valid_offset = 0

        with self._wal_path.open("rb") as fh:
            while True:
                header = fh.read(header_size)
                if not header:
                    break
                if len(header) < header_size:
                    break

                payload_len, expected_crc = self._HEADER_STRUCT.unpack(header)
                payload = fh.read(payload_len)
                if len(payload) < payload_len:
                    break

                actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
                if actual_crc != expected_crc:
                    break

                try:
                    record = json.loads(payload.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    break

                if not self._is_valid_wal_record(record):
                    break

                commit_ts = record["commit_ts"]
                if commit_ts <= self._current_ts:
                    break

                self._apply_committed_ops(commit_ts, record["ops"])
                valid_offset += header_size + payload_len

        # Truncate any trailing corrupted/partial tail so subsequent appends stay clean
        try:
            current_size = self._wal_path.stat().st_size
            if current_size > valid_offset:
                with self._wal_path.open("r+b") as fh:
                    fh.truncate(valid_offset)
                    fh.flush()
        except OSError:
            pass

        # Physically collect any tombstones since no transactions are active after recovery
        self._gc_versions_and_tombstones()

    @staticmethod
    def _is_valid_wal_record(record: Any) -> bool:
        if not isinstance(record, dict):
            return False
        commit_ts = record.get("commit_ts")
        ops = record.get("ops")
        if (
            not isinstance(commit_ts, int)
            or isinstance(commit_ts, bool)
            or commit_ts <= 0
            or not isinstance(ops, list)
        ):
            return False

        for item in ops:
            if not isinstance(item, dict):
                return False
            op = item.get("op")
            key = item.get("key")
            if not isinstance(key, str):
                return False
            if op == "put":
                if "value" not in item:
                    return False
            elif op == "del":
                pass
            else:
                return False
        return True
