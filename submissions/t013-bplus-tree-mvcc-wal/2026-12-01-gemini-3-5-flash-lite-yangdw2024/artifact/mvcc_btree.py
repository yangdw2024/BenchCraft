from __future__ import annotations

import json
import math
import struct
import zlib
from pathlib import Path
from typing import Any


class ConflictError(Exception):
    """Raised when commit violates First-Committer-Wins snapshot isolation."""


class _BPlusTreeNode:
    def __init__(self, is_leaf: bool = False):
        self.is_leaf = is_leaf
        self.keys: list[str] = []
        self.values: list[Any] = []  # if is_leaf, list of values (or version lists); if internal, list of _BPlusTreeNode
        self.next: _BPlusTreeNode | None = None


class MVCCBPlusTree:
    def __init__(self, wal_path: str | Path | None = None, order: int = 4) -> None:
        if order < 3:
            raise ValueError("Order must be at least 3.")
        self.order = order
        self.wal_path = Path(wal_path) if wal_path else None
        
        self.root = _BPlusTreeNode(is_leaf=True)
        self.current_ts = 0
        self.tx_counter = 0
        
        # Active transactions: tx_id -> {"snapshot_ts": int, "writes": dict[str, Any], "state": str}
        # writes: key -> value (None means deletion/tombstone)
        self.active_txs: dict[int, dict[str, Any]] = {}
        
        # Key history in B+Tree: for each key, we store list of (commit_ts, value)
        # Value = None means tombstone.
        # We also keep track of the latest commit_ts that touched a key for conflict detection.
        self.key_latest_commit_ts: dict[str, int] = {}

        if self.wal_path and self.wal_path.exists():
            self._recover_wal()

    def _recover_wal(self) -> None:
        with open(self.wal_path, "rb") as f:
            data = f.read()
        
        offset = 0
        max_ts = 0
        while offset < len(data):
            if offset + 8 > len(data):
                break  # Truncated header
            length, expected_crc = struct.unpack(">II", data[offset:offset+8])
            offset += 8
            if offset + length > len(data):
                break  # Truncated payload
            payload = data[offset:offset+length]
            offset += length
            
            actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
            if actual_crc != expected_crc:
                break  # CRC mismatch, stop replay gracefully
            
            try:
                record = json.loads(payload.decode("utf-8"))
            except Exception:
                break  # Corrupted JSON, stop replay gracefully
            
            commit_ts = record["commit_ts"]
            writes = record["writes"]  # dict[str, Any]
            
            max_ts = max(max_ts, commit_ts)
            for k, v in writes.items():
                self._btree_put(k, v, commit_ts)
                self.key_latest_commit_ts[k] = commit_ts

        self.current_ts = max_ts

    def begin(self) -> int:
        self.tx_counter += 1
        tx_id = self.tx_counter
        self.active_txs[tx_id] = {
            "snapshot_ts": self.current_ts,
            "writes": {},
            "state": "ACTIVE"
        }
        return tx_id

    def _get_active_tx(self, tx_id: int) -> dict[str, Any]:
        tx = self.active_txs.get(tx_id)
        if not tx or tx["state"] != "ACTIVE":
            raise ValueError(f"Invalid or inactive tx_id: {tx_id}")
        return tx

    def get(self, tx_id: int, key: str) -> Any | None:
        if not isinstance(key, str):
            raise TypeError("Key must be a string.")
        tx = self._get_active_tx(tx_id)
        
        # Read own writes
        if key in tx["writes"]:
            val = tx["writes"][key]
            return None if val is _TOMBSTONE else val

        # Snapshot read from B+Tree
        return self._btree_get(key, tx["snapshot_ts"])

    def put(self, tx_id: int, key: str, value: Any) -> None:
        if not isinstance(key, str):
            raise TypeError("Key must be a string.")
        tx = self._get_active_tx(tx_id)
        tx["writes"][key] = value

    def delete(self, tx_id: int, key: str) -> None:
        if not isinstance(key, str):
            raise TypeError("Key must be a string.")
        tx = self._get_active_tx(tx_id)
        tx["writes"][key] = _TOMBSTONE

    def range_scan(self, tx_id: int, lo: str, hi: str) -> list[tuple[str, Any]]:
        if not isinstance(lo, str) or not isinstance(hi, str):
            raise TypeError("Keys must be strings.")
        if lo > hi:
            return []
        tx = self._get_active_tx(tx_id)
        snapshot_ts = tx["snapshot_ts"]
        local_writes = tx["writes"]

        # Collect from B+Tree leaf chain
        results: dict[str, Any] = {}
        curr: _BPlusTreeNode | None = self.root
        while curr and not curr.is_leaf:
            curr = curr.values[0]

        while curr:
            for k, versions in zip(curr.keys, curr.values):
                if k > hi:
                    break
                if k >= lo:
                    val = self._resolve_version(versions, snapshot_ts)
                    if val is not None:
                        results[k] = val
            if curr.keys and curr.keys[-1] > hi:
                break
            curr = curr.next

        # Merge local writes
        for k, v in local_writes.items():
            if lo <= k <= hi:
                if v is _TOMBSTONE:
                    results.pop(k, None)
                else:
                    results[k] = v

        return sorted(results.items())

    def commit(self, tx_id: int) -> int:
        tx = self._get_active_tx(tx_id)
        writes = tx["writes"]
        snapshot_ts = tx["snapshot_ts"]

        if not writes:
            tx["state"] = "COMMITTED"
            del self.active_txs[tx_id]
            self._gc_tombstones()
            return self.current_ts

        # First-Committer-Wins conflict check
        for k in writes:
            latest_commit = self.key_latest_commit_ts.get(k, 0)
            if latest_commit > snapshot_ts:
                tx["state"] = "ABORTED"
                del self.active_txs[tx_id]
                self._gc_tombstones()
                raise ConflictError(f"Conflict detected on key '{k}'")

        # Assign new commit timestamp
        self.current_ts += 1
        commit_ts = self.current_ts

        # Write WAL if configured
        if self.wal_path:
            # Serialize values, converting _TOMBSTONE to sentinel/None for json
            wal_writes = {k: (None if v is _TOMBSTONE else v) for k, v in writes.items()}
            payload = json.dumps({"commit_ts": commit_ts, "writes": wal_writes}, ensure_ascii=False).encode("utf-8")
            crc = zlib.crc32(payload) & 0xFFFFFFFF
            header = struct.pack(">II", len(payload), crc)
            with open(self.wal_path, "ab") as f:
                f.write(header + payload)
                f.flush()

        # Apply to B+Tree
        for k, v in writes.items():
            self._btree_put(k, v, commit_ts)
            self.key_latest_commit_ts[k] = commit_ts

        tx["state"] = "COMMITTED"
        del self.active_txs[tx_id]
        self._gc_tombstones()
        return commit_ts

    def abort(self, tx_id: int) -> None:
        tx = self._get_active_tx(tx_id)
        tx["state"] = "ABORTED"
        del self.active_txs[tx_id]
        self._gc_tombstones()

    def debug_invariants(self) -> dict[str, Any]:
        # Validate structural invariants
        height = self._validate_node(self.root, 1, None, None)
        
        # Collect leaf keys and check ordering/chain
        leaf_count = 0
        sorted_keys = []
        curr = self.root
        while curr and not curr.is_leaf:
            curr = curr.values[0]
        
        prev_key = None
        while curr:
            leaf_count += 1
            for k in curr.keys:
                if sorted_keys and k <= sorted_keys[-1]:
                    raise AssertionError("Leaf keys not strictly increasing.")
                sorted_keys.append(k)
            curr = curr.next

        return {
            "height": height,
            "leaf_count": leaf_count,
            "sorted_keys": sorted_keys
        }

    # --- B+ Tree Implementation ---

    def _btree_get(self, key: str, snapshot_ts: int) -> Any | None:
        node = self.root
        while not node.is_leaf:
            idx = 0
            while idx < len(node.keys) and key >= node.keys[idx]:
                idx += 1
            node = node.values[idx]
        
        try:
            idx = node.keys.index(key)
            versions = node.values[idx]
            return self._resolve_version(versions, snapshot_ts)
        except ValueError:
            return None

    def _resolve_version(self, versions: list[tuple[int, Any]], snapshot_ts: int) -> Any | None:
        # versions is sorted by commit_ts ascending
        res = None
        for ts, val in versions:
            if ts <= snapshot_ts:
                res = val
            else:
                break
        return None if res is _TOMBSTONE else res

    def _btree_put(self, key: str, value: Any, commit_ts: int) -> None:
        # Insert or update in B+Tree
        root = self.root
        if len(root.keys) >= self.order - 1:
            new_root = _BPlusTreeNode(is_leaf=False)
            new_root.values.append(root)
            self._split_child(new_root, 0)
            self.root = new_root
        
        self._insert_non_full(self.root, key, value, commit_ts)

    def _insert_non_full(self, node: _BPlusTreeNode, key: str, value: Any, commit_ts: int) -> None:
        if node.is_leaf:
            try:
                idx = node.keys.index(key)
                # Key exists, append version
                node.values[idx].append((commit_ts, value))
            except ValueError:
                # Insert new key
                idx = 0
                while idx < len(node.keys) and node.keys[idx] < key:
                    idx += 1
                node.keys.insert(idx, key)
                node.values.insert(idx, [(commit_ts, value)])
        else:
            idx = len(node.keys) - 1
            while idx >= 0 and key < node.keys[idx]:
                idx -= 1
            idx += 1
            
            if len(node.values[idx].keys) >= self.order - 1:
                self._split_child(node, idx)
                if key > node.keys[idx]:
                    idx += 1
            self._insert_non_full(node.values[idx], key, value, commit_ts)

    def _split_child(self, parent: _BPlusTreeNode, i: int) -> None:
        order = self.order
        child = parent.values[i]
        
        if child.is_leaf:
            # Leaf split: split keys/values evenly
            mid = len(child.keys) // 2
            z = _BPlusTreeNode(is_leaf=True)
            
            z.keys = child.keys[mid:]
            z.values = child.values[mid:]
            child.keys = child.keys[:mid]
            child.values = child.values[:mid]
            
            z.next = child.next
            child.next = z
            
            parent.keys.insert(i, z.keys[0])
            parent.values.insert(i + 1, z)
        else:
            # Internal split
            mid = len(child.keys) // 2
            push_key = child.keys[mid]
            
            z = _BPlusTreeNode(is_leaf=False)
            z.keys = child.keys[mid + 1:]
            z.values = child.values[mid + 1:]
            
            child.keys = child.keys[:mid]
            child.values = child.values[:mid + 1]
            
            parent.keys.insert(i, push_key)
            parent.values.insert(i + 1, z)

    def _btree_delete_physical(self, key: str) -> None:
        self._delete_node(self.root, key)
        if not self.root.is_leaf and len(self.root.keys) == 0:
            self.root = self.root.values[0]

    def _delete_node(self, node: _BPlusTreeNode, key: str) -> None:
        min_keys = math.ceil(self.order / 2) - 1
        min_children = math.ceil(self.order / 2)

        if node.is_leaf:
            try:
                idx = node.keys.index(key)
                node.keys.pop(idx)
                node.values.pop(idx)
            except ValueError:
                pass
            return

        # Internal node
        idx = 0
        while idx < len(node.keys) and key >= node.keys[idx]:
            idx += 1

        child = node.values[idx]
        if len(child.keys) <= min_keys:
            # Need to borrow or merge
            left_sibling = node.values[idx - 1] if idx > 0 else None
            right_sibling = node.values[idx + 1] if idx < len(node.keys) else None

            if left_sibling and len(left_sibling.keys) > min_keys:
                # Borrow from left
                if child.is_leaf:
                    borrow_key = left_sibling.keys.pop()
                    borrow_val = left_sibling.values.pop()
                    child.keys.insert(0, borrow_key)
                    child.values.insert(0, borrow_val)
                    node.keys[idx - 1] = child.keys[0]
                else:
                    # Internal borrow
                    parent_key = node.keys[idx - 1]
                    left_child_key = left_sibling.keys.pop()
                    left_child_val = left_sibling.values.pop()
                    
                    child.keys.insert(0, parent_key)
                    child.values.insert(0, left_child_val)
                    node.keys[idx - 1] = left_child_key
            elif right_sibling and len(right_sibling.keys) > min_keys:
                # Borrow from right
                if child.is_leaf:
                    borrow_key = right_sibling.keys.pop(0)
                    borrow_val = right_sibling.values.pop(0)
                    child.keys.append(borrow_key)
                    child.values.append(borrow_val)
                    node.keys[idx] = right_sibling.keys[0]
                else:
                    parent_key = node.keys[idx]
                    right_child_key = right_sibling.keys.pop(0)
                    right_child_val = right_sibling.values.pop(0)
                    
                    child.keys.append(parent_key)
                    child.values.append(right_child_val)
                    node.keys[idx] = right_child_key
            else:
                # Merge
                if left_sibling:
                    target = left_sibling
                    merged_idx = idx - 1
                else:
                    target = child
                    merged_idx = idx
                    child = right_sibling

                if target.is_leaf:
                    target.keys.extend(child.keys)
                    target.values.extend(child.values)
                    target.next = child.next
                else:
                    target.keys.append(node.keys[merged_idx])
                    target.keys.extend(child.keys)
                    target.values.extend(child.values)

                node.keys.pop(merged_idx)
                node.values.pop(merged_idx + 1)

            # Re-evaluate child after borrow/merge
            if idx > len(node.keys):
                idx = len(node.keys)
            child = node.values[idx]

        self._delete_node(child, key)

    def _gc_tombstones(self) -> None:
        # Determine min active snapshot_ts
        if self.active_txs:
            min_active_ts = min(tx["snapshot_ts"] for tx in self.active_txs.values())
        else:
            min_active_ts = self.current_ts

        # Find keys whose latest version is a tombstone and tombstone_ts < min_active_ts
        # Traverse B+Tree to check keys
        curr = self.root
        while curr and not curr.is_leaf:
            curr = curr.values[0]

        keys_to_delete = []
        while curr:
            for k, versions in zip(curr.keys, curr.values):
                latest_ts, latest_val = versions[-1]
                if latest_val is _TOMBSTONE and latest_ts < min_active_ts:
                    keys_to_delete.append(k)
            curr = curr.next

        for k in keys_to_delete:
            self._btree_delete_physical(k)

    def _validate_node(self, node: _BPlusTreeNode, depth: int, min_key: str | None, max_key: str | None) -> int:
        min_keys = math.ceil(self.order / 2) - 1
        min_children = math.ceil(self.order / 2)

        # Check key ordering
        for i in range(len(node.keys) - 1):
            if node.keys[i] >= node.keys[i+1]:
                raise AssertionError("Keys not strictly increasing in node.")
            if min_key is not None and node.keys[i] < min_key:
                raise AssertionError("Key violates lower bound.")
            if max_key is not None and node.keys[i] >= max_key:
                raise AssertionError("Key violates upper bound.")
        if node.keys:
            if min_key is not None and node.keys[0] < min_key:
                raise AssertionError("Key violates lower bound.")
            if max_key is not None and node.keys[-1] >= max_key:
                raise AssertionError("Key violates upper bound.")

        # Check capacity (except root)
        if node is not self.root:
            if len(node.keys) > self.order - 1:
                raise AssertionError("Node exceeds maximum keys.")
            if node.is_leaf and len(node.keys) < min_keys:
                raise AssertionError("Leaf node below minimum keys.")
            if not node.is_leaf and len(node.values) < min_children:
                raise AssertionError("Internal node below minimum children.")

        if node.is_leaf:
            return depth

        # Internal node validation
        heights = []
        for i in range(len(node.values)):
            child = node.values[i]
            child_min = min_key if i == 0 else node.keys[i-1]
            child_max = max_key if i == len(node.keys) else node.keys[i]
            h = self._validate_node(child, depth + 1, child_min, child_max)
            heights.append(h)

        if len(set(heights)) != 1:
            raise AssertionError("Subtree heights are inconsistent.")
        return heights[0]


class _TombstoneType:
    def __repr__(self) -> str:
        return "<TOMBSTONE>"


_TOMBSTONE = _TOMBSTONEType()
