"""In-memory MVCC Key-Value Database with Serializable Snapshot Isolation (SSI)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class SerializationError(Exception):
    """Raised when a transaction violates serializability or first-committer-wins."""


class _TombstoneType:
    """Sentinel representing a deleted key version in MVCC storage."""

    def __repr__(self) -> str:
        return "<DELETED>"


_DELETED = _TombstoneType()


@dataclass(frozen=True)
class _Version:
    """Single immutable MVCC value version committed by a transaction."""

    commit_ts: int
    value: str | _TombstoneType
    tx_id: int

    @property
    def is_deleted(self) -> bool:
        return self.value is _DELETED


@dataclass
class _TxState:
    """Runtime metadata and buffered state for a transaction."""

    tx_id: int
    snap_ts: int
    status: str = "active"  # "active" | "committed" | "aborted"
    commit_ts: int | None = None
    write_set: dict[str, str | _TombstoneType] = field(default_factory=dict)
    savepoints: list[tuple[str, dict[str, str | _TombstoneType]]] = field(
        default_factory=list
    )
    point_locks: set[str] = field(default_factory=set)
    range_locks: list[tuple[str, str]] = field(default_factory=list)
    in_conflicts: set[int] = field(default_factory=set)
    out_conflicts: set[int] = field(default_factory=set)


class SSIDatabase:
    """MVCC key-value store with Cahill/Fekete Serializable Snapshot Isolation."""

    def __init__(self) -> None:
        self._commit_seq: int = 0
        self._next_tx_id: int = 1
        self._versions: dict[str, list[_Version]] = {}
        self._txs: dict[int, _TxState] = {}
        self._active_txs: set[int] = set()
        self._siread_index: dict[str, set[int]] = {}
        self._siread_ranges: list[tuple[int, str, str]] = []  # (tx_id, lo, hi)
        self._stats: dict[str, int] = {
            "begins": 0,
            "commits": 0,
            "aborts": 0,
            "serialization_errors": 0,
            "gc_pruned": 0,
        }

    # ------------------------------------------------------------------
    # Transaction lifecycle
    # ------------------------------------------------------------------

    def begin(self) -> int:
        """Start a new transaction pinned to the current committed sequence number."""
        tx_id = self._next_tx_id
        self._next_tx_id += 1
        state = _TxState(tx_id=tx_id, snap_ts=self._commit_seq)
        self._txs[tx_id] = state
        self._active_txs.add(tx_id)
        self._stats["begins"] += 1
        return tx_id

    def abort(self, tx: int) -> None:
        """Abort an active transaction and discard its uncommitted writes."""
        state = self._require_active(tx)
        self._abort_state(state)

    def commit(self, tx: int) -> None:
        """Validate concurrency invariants and publish buffered writes atomically."""
        state = self._require_active(tx)

        # First-Committer-Wins validation for buffered writes
        for key, val in state.write_set.items():
            if self._has_concurrent_committed_write(key, state.snap_ts):
                self._stats["serialization_errors"] += 1
                self._abort_state(state)
                raise SerializationError(
                    f"Transaction {tx} failed first-committer-wins on key {key!r}"
                )

        # Discover rw-antidependency edges against readers holding SIREAD locks (point and range)
        for key, val in state.write_set.items():
            readers = self._siread_index.get(key, set())
            for reader_id in list(readers):
                if reader_id == state.tx_id:
                    continue
                reader = self._txs.get(reader_id)
                if reader is None or reader.status == "aborted":
                    continue
                if self._are_concurrent(reader, state):
                    self._record_rw_edge(reader, state)

            # Check range locks for phantom prevention
            for r_id, lo, hi in list(self._siread_ranges):
                if r_id == state.tx_id:
                    continue
                if lo <= key <= hi:
                    reader = self._txs.get(r_id)
                    if reader is not None and reader.status != "aborted":
                        if self._are_concurrent(reader, state):
                            self._record_rw_edge(reader, state)

        # Also check if this transaction read/scanned anything that concurrent transactions wrote
        for key in list(state.point_locks):
            chain = self._versions.get(key, [])
            for ver in chain:
                if ver.commit_ts > state.snap_ts:
                    writer = self._txs.get(ver.tx_id)
                    if writer is not None and writer.status != "aborted":
                        if self._are_concurrent(state, writer):
                            self._record_rw_edge(writer, state)

        # Check for serialization conflict cycle using full graph traversal
        if self._has_conflict_cycle(state):
            self._stats["serialization_errors"] += 1
            self._abort_state(state)
            raise SerializationError(
                f"Transaction {tx} aborted due to SSI rw-antidependency cycle"
            )

        # Publish new MVCC versions
        self._commit_seq += 1
        state.commit_ts = self._commit_seq
        state.status = "committed"

        for key, val in state.write_set.items():
            chain = self._versions.setdefault(key, [])
            chain.append(_Version(commit_ts=state.commit_ts, value=val, tx_id=state.tx_id))

        self._active_txs.discard(state.tx_id)
        self._release_siread_locks(state)
        self._stats["commits"] += 1

    # ------------------------------------------------------------------
    # Data operations
    # ------------------------------------------------------------------

    def get(self, tx: int, key: str) -> str | None:
        """Return latest value for key visible to tx, or None if absent/deleted."""
        state = self._require_active(tx)
        if not isinstance(key, str):
            raise TypeError(f"Key must be str, got {type(key).__name__}")

        if key in state.write_set:
            buffered = state.write_set[key]
            return None if buffered is _DELETED else buffered

        self._acquire_point_siread(state, key)
        self._check_newer_committed_versions(state, key)

        ver = self._visible_version(key, state.snap_ts)
        if ver is None or ver.is_deleted:
            return None
        return ver.value

    def put(self, tx: int, key: str, value: str) -> None:
        """Buffer an insert or update for key within tx."""
        state = self._require_active(tx)
        if not isinstance(key, str) or not isinstance(value, str):
            raise TypeError("Key and value must be str")

        if self._has_concurrent_committed_write(key, state.snap_ts):
            self._stats["serialization_errors"] += 1
            self._abort_state(state)
            raise SerializationError(
                f"Transaction {tx} encountered write-write conflict on key {key!r}"
            )

        state.write_set[key] = value

    def delete(self, tx: int, key: str) -> None:
        """Buffer a deletion tombstone for key within tx."""
        state = self._require_active(tx)
        if not isinstance(key, str):
            raise TypeError(f"Key must be str, got {type(key).__name__}")

        if self._has_concurrent_committed_write(key, state.snap_ts):
            self._stats["serialization_errors"] += 1
            self._abort_state(state)
            raise SerializationError(
                f"Transaction {tx} encountered delete-write conflict on key {key!r}"
            )

        state.write_set[key] = _DELETED

    def scan(self, tx: int, lo: str, hi: str) -> list[tuple[str, str]]:
        """Return sorted list of live (key, value) pairs with lo <= key <= hi."""
        state = self._require_active(tx)
        if not isinstance(lo, str) or not isinstance(hi, str):
            raise TypeError("Scan bounds lo and hi must be str")
        if lo > hi:
            return []

        # Register range SIREAD lock for phantom detection
        state.range_locks.append((lo, hi))
        self._siread_ranges.append((state.tx_id, lo, hi))

        # Gather all keys from committed versions and own write set
        all_keys = set(self._versions.keys()) | set(state.write_set.keys())
        results: list[tuple[str, str]] = []

        for key in sorted(all_keys):
            if key < lo or key > hi:
                continue
            
            # Check uncommitted write first
            if key in state.write_set:
                buffered = state.write_set[key]
                if buffered is not _DELETED:
                    results.append((key, buffered))
                continue

            self._check_newer_committed_versions(state, key)
            ver = self._visible_version(key, state.snap_ts)
            if ver is not None and not ver.is_deleted:
                self._acquire_point_siread(state, key)
                results.append((key, ver.value))

        return results

    # ------------------------------------------------------------------
    # Savepoints
    # ------------------------------------------------------------------

    def savepoint(self, tx: int, name: str) -> None:
        """Create a named savepoint capturing tx's buffered write state."""
        state = self._require_active(tx)
        if not isinstance(name, str) or not name:
            raise ValueError("Savepoint name must be a non-empty string")
        snapshot_copy = dict(state.write_set)
        state.savepoints.append((name, snapshot_copy))

    def rollback_to(self, tx: int, name: str) -> None:
        """Restore tx's write buffer to the most recent matching savepoint."""
        state = self._require_active(tx)
        match_idx: int | None = None
        for idx in range(len(state.savepoints) - 1, -1, -1):
            if state.savepoints[idx][0] == name:
                match_idx = idx
                break
        if match_idx is None:
            raise ValueError(f"Unknown savepoint {name!r} for transaction {tx}")

        _, saved_writes = state.savepoints[match_idx]
        state.write_set = dict(saved_writes)
        state.savepoints = state.savepoints[: match_idx + 1]

    # ------------------------------------------------------------------
    # Version Garbage Collection
    # ------------------------------------------------------------------

    def gc(self) -> int:
        """Prune obsolete historical versions from MVCC version chains."""
        if not self._active_txs:
            min_snap = self._commit_seq
        else:
            min_snap = min(self._txs[tx_id].snap_ts for tx_id in self._active_txs)

        pruned = 0
        empty_keys: list[str] = []

        for key, chain in self._versions.items():
            if not chain:
                empty_keys.append(key)
                continue
            
            # Keep versions needed by min_snap. We need the latest version <= min_snap,
            # and we can keep one version just below or at min_snap, plus newer ones.
            # Actually, any version with commit_ts <= min_snap except the latest one <= min_snap can be pruned.
            retained: list[_Version] = []
            below_min = [v for v in chain if v.commit_ts <= min_snap]
            above_min = [v for v in chain if v.commit_ts > min_snap]

            if below_min:
                # Keep only the newest of the versions <= min_snap
                retained.append(below_min[-1])
                pruned += len(below_min) - 1

            retained.extend(above_min)
            self._versions[key] = retained

            if not retained:
                empty_keys.append(key)

        for key in empty_keys:
            self._versions.pop(key, None)

        self._stats["gc_pruned"] += pruned
        return pruned

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _require_active(self, tx: int) -> _TxState:
        state = self._txs.get(tx)
        if state is None or state.status != "active":
            raise ValueError(f"Transaction {tx} is not active")
        return state

    def _abort_state(self, state: _TxState) -> None:
        state.status = "aborted"
        state.write_set.clear()
        state.savepoints.clear()
        self._active_txs.discard(state.tx_id)
        self._release_siread_locks(state)
        self._detach_conflicts(state)
        self._stats["aborts"] += 1

    def _acquire_point_siread(self, state: _TxState, key: str) -> None:
        state.point_locks.add(key)
        self._siread_index.setdefault(key, set()).add(state.tx_id)

    def _release_siread_locks(self, state: _TxState) -> None:
        for key in state.point_locks:
            holders = self._siread_index.get(key)
            if holders is not None:
                holders.discard(state.tx_id)
                if not holders:
                    self._siread_index.pop(key, None)
        state.point_locks.clear()

        # Remove range locks
        self._siread_ranges = [r for r in self._siread_ranges if r[0] != state.tx_id]
        state.range_locks.clear()

    def _detach_conflicts(self, state: _TxState) -> None:
        for peer_id in list(state.in_conflicts):
            peer = self._txs.get(peer_id)
            if peer is not None:
                peer.out_conflicts.discard(state.tx_id)
        for peer_id in list(state.out_conflicts):
            peer = self._txs.get(peer_id)
            if peer is not None:
                peer.in_conflicts.discard(state.tx_id)
        state.in_conflicts.clear()
        state.out_conflicts.clear()

    def _visible_version(self, key: str, snap_ts: int) -> _Version | None:
        chain = self._versions.get(key)
        if not chain:
            return None
        for ver in reversed(chain):
            if ver.commit_ts <= snap_ts:
                return ver
        return None

    def _has_concurrent_committed_write(self, key: str, snap_ts: int) -> bool:
        chain = self._versions.get(key)
        if not chain:
            return False
        latest = chain[-1]
        return latest.commit_ts > snap_ts

    def _check_newer_committed_versions(self, reader: _TxState, key: str) -> None:
        chain = self._versions.get(key)
        if not chain:
            return
        for ver in chain:
            if ver.commit_ts > reader.snap_ts:
                writer = self._txs.get(ver.tx_id)
                if writer is not None and writer.status != "aborted":
                    if self._are_concurrent(reader, writer):
                        self._record_rw_edge(reader, writer)

    @staticmethod
    def _are_concurrent(u: _TxState, v: _TxState) -> bool:
        if u.tx_id == v.tx_id:
            return False
        if u.status == "aborted" or v.status == "aborted":
            return False
        u_after_v = u.status == "active" or (
            u.commit_ts is not None and u.commit_ts > v.snap_ts
        )
        v_after_u = v.status == "active" or (
            v.commit_ts is not None and v.commit_ts > u.snap_ts
        )
        return u_after_v and v_after_u

    @staticmethod
    def _record_rw_edge(reader: _TxState, writer: _TxState) -> None:
        if reader.tx_id == writer.tx_id:
            return
        reader.out_conflicts.add(writer.tx_id)
        writer.in_conflicts.add(reader.tx_id)

    def _has_conflict_cycle(self, state: _TxState) -> bool:
        # Check if there is a cycle involving state using DFS over out_conflicts
        # A cycle exists if we can reach state from state via out_conflicts edges,
        # where at least one edge is a valid rw-antidependency.
        visited = set()
        stack = list(state.out_conflicts)
        while stack:
            curr_id = stack.pop()
            if curr_id == state.tx_id:
                return True
            if curr_id in visited:
                continue
            visited.add(curr_id)
            curr_state = self._txs.get(curr_id)
            if curr_state and curr_state.status != "aborted":
                stack.extend(curr_state.out_conflicts)
        return False

    def diagnostics(self) -> dict[str, Any]:
        """Return lightweight runtime counters for observability."""
        return {
            "commit_seq": self._commit_seq,
            "active_txs": len(self._active_txs),
            "tracked_keys": len(self._versions),
            "total_versions": sum(len(c) for c in self._versions.values()),
            **self._stats,
        }
