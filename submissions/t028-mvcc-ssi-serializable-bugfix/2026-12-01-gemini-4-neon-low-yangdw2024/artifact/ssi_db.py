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
    range_locks: set[tuple[str, str]] = field(default_factory=set)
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
        self._range_siread_holders: set[int] = set()
        self._committed_with_locks: set[int] = set()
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
        """Start a new transaction pinned to the current committed sequence number and return its tx ID."""
        tx_id = self._next_tx_id
        self._next_tx_id += 1
        state = _TxState(tx_id=tx_id, snap_ts=self._commit_seq)
        self._txs[tx_id] = state
        self._active_txs.add(tx_id)
        self._stats["begins"] += 1
        return tx_id

    def abort(self, tx: int) -> None:
        """Abort an active transaction and discard its buffered writes and conflict participation."""
        state = self._require_active(tx)
        self._abort_state(state)

    def commit(self, tx: int) -> None:
        """Validate FCW and SSI dangerous structures, then atomically publish tx's writes (or abort & raise SerializationError)."""
        state = self._require_active(tx)

        # First-Committer-Wins validation for all buffered writes (including deletes)
        for key in state.write_set:
            if self._has_concurrent_committed_write(key, state.snap_ts):
                self._stats["serialization_errors"] += 1
                self._abort_state(state)
                raise SerializationError(
                    f"Transaction {tx} failed first-committer-wins on key {key!r}"
                )

        # Discover rw-antidependency edges against readers holding point or range SIREAD locks
        for key in state.write_set:
            # Point SIREAD locks
            readers = self._siread_index.get(key)
            if readers:
                for reader_id in list(readers):
                    self._maybe_record_rw_edge(reader_id, state)

            # Range (predicate) SIREAD locks
            for reader_id in list(self._range_siread_holders):
                if reader_id == state.tx_id:
                    continue
                reader = self._txs.get(reader_id)
                if reader is None or reader.status == "aborted":
                    continue
                for lo, hi in reader.range_locks:
                    if lo <= key <= hi:
                        self._maybe_record_rw_edge(reader_id, state)
                        break

        # Check for SSI dangerous structure (two adjacent rw-antidependency edges)
        if self._has_dangerous_structure(state):
            self._stats["serialization_errors"] += 1
            self._abort_state(state)
            raise SerializationError(
                f"Transaction {tx} aborted due to SSI dangerous structure"
            )

        # Publish new MVCC versions atomically
        self._commit_seq += 1
        state.commit_ts = self._commit_seq
        state.status = "committed"

        for key, val in state.write_set.items():
            chain = self._versions.setdefault(key, [])
            chain.append(
                _Version(commit_ts=state.commit_ts, value=val, tx_id=state.tx_id)
            )

        self._active_txs.discard(state.tx_id)
        # Retain SIREAD locks after commit until no concurrent active tx can exist
        if state.point_locks or state.range_locks:
            self._committed_with_locks.add(state.tx_id)
        self._stats["commits"] += 1

    # ------------------------------------------------------------------
    # Data operations
    # ------------------------------------------------------------------

    def get(self, tx: int, key: str) -> str | None:
        """Return value of key visible to tx (including own uncommitted writes), or None if absent/deleted."""
        state = self._require_active(tx)
        if not isinstance(key, str):
            raise TypeError(f"Key must be str, got {type(key).__name__}")

        self._acquire_point_siread(state, key)
        self._check_newer_committed_versions(state, key)

        if key in state.write_set:
            buffered = state.write_set[key]
            return None if buffered is _DELETED else buffered

        ver = self._visible_version(key, state.snap_ts)
        if ver is None or ver.is_deleted:
            return None
        return ver.value

    def put(self, tx: int, key: str, value: str) -> None:
        """Buffer an insert/update for key in tx. Raises SerializationError on FCW conflict."""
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
        """Buffer a deletion tombstone for key in tx. Raises SerializationError on FCW conflict."""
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
        """Return sorted list of live (key, value) pairs with lo <= key <= hi visible to tx (including own writes)."""
        state = self._require_active(tx)
        if not isinstance(lo, str) or not isinstance(hi, str):
            raise TypeError("Scan bounds lo and hi must be str")
        if lo > hi:
            return []

        self._acquire_range_siread(state, lo, hi)

        candidate_keys = sorted(
            k for k in (self._versions.keys() | state.write_set.keys()) if lo <= k <= hi
        )

        results: list[tuple[str, str]] = []
        for key in candidate_keys:
            if key in self._versions:
                self._check_newer_committed_versions(state, key)

            if key in state.write_set:
                buffered = state.write_set[key]
                if buffered is not _DELETED:
                    results.append((key, buffered))
            else:
                ver = self._visible_version(key, state.snap_ts)
                if ver is not None and not ver.is_deleted:
                    results.append((key, ver.value))

        return results

    # ------------------------------------------------------------------
    # Savepoints
    # ------------------------------------------------------------------

    def savepoint(self, tx: int, name: str) -> None:
        """Create a named savepoint capturing tx's current buffered write state."""
        state = self._require_active(tx)
        if not isinstance(name, str) or not name:
            raise ValueError("Savepoint name must be a non-empty string")
        snapshot_copy = dict(state.write_set)
        state.savepoints.append((name, snapshot_copy))

    def rollback_to(self, tx: int, name: str) -> None:
        """Revert tx's write buffer to the named savepoint and discard any inner savepoints created after it."""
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
        """Prune obsolete MVCC versions no longer needed by any active snapshot and return the count of pruned versions."""
        if self._active_txs:
            min_snap = min(self._txs[tid].snap_ts for tid in self._active_txs)
        else:
            min_snap = self._commit_seq

        pruned = 0
        empty_keys: list[str] = []

        for key, chain in self._versions.items():
            if not chain:
                empty_keys.append(key)
                continue

            # Keep all versions with commit_ts > min_snap, plus the latest version
            # with commit_ts <= min_snap (if any).
            latest_le_idx: int | None = None
            for idx, ver in enumerate(chain):
                if ver.commit_ts <= min_snap:
                    latest_le_idx = idx
                else:
                    break

            if latest_le_idx is not None and latest_le_idx > 0:
                pruned += latest_le_idx
                self._versions[key] = chain[latest_le_idx:]

        for key in empty_keys:
            self._versions.pop(key, None)

        # Release SIREAD locks of committed transactions that can no longer be
        # concurrent with any active transaction.
        for tid in list(self._committed_with_locks):
            state = self._txs.get(tid)
            if state is None:
                self._committed_with_locks.discard(tid)
                continue
            if state.commit_ts is not None and state.commit_ts <= min_snap:
                self._release_siread_locks(state)
                self._committed_with_locks.discard(tid)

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
        self._committed_with_locks.discard(state.tx_id)
        self._release_siread_locks(state)
        self._detach_conflicts(state)
        self._stats["aborts"] += 1

    def _acquire_point_siread(self, state: _TxState, key: str) -> None:
        state.point_locks.add(key)
        self._siread_index.setdefault(key, set()).add(state.tx_id)

    def _acquire_range_siread(self, state: _TxState, lo: str, hi: str) -> None:
        state.range_locks.add((lo, hi))
        self._range_siread_holders.add(state.tx_id)

    def _release_siread_locks(self, state: _TxState) -> None:
        for key in state.point_locks:
            holders = self._siread_index.get(key)
            if holders is not None:
                holders.discard(state.tx_id)
                if not holders:
                    self._siread_index.pop(key, None)
        state.point_locks.clear()
        state.range_locks.clear()
        self._range_siread_holders.discard(state.tx_id)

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

    def _maybe_record_rw_edge(self, reader_id: int, writer: _TxState) -> None:
        if reader_id == writer.tx_id:
            return
        reader = self._txs.get(reader_id)
        if reader is None or reader.status == "aborted":
            return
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

    def _has_dangerous_structure(self, state: _TxState) -> bool:
        """Detect if committing `state` completes a Cahill/Fekete dangerous structure X -rw-> Y -rw-> Z."""
        # Case 1: state is the pivot Y (X(committed) -rw-> state -rw-> Z(committed))
        has_committed_in = any(
            (t := self._txs.get(tid)) is not None and t.status == "committed"
            for tid in state.in_conflicts
        )
        has_committed_out = any(
            (t := self._txs.get(tid)) is not None and t.status == "committed"
            for tid in state.out_conflicts
        )
        if has_committed_in and has_committed_out:
            return True

        # Case 2: state is X (state -rw-> Y(committed) -rw-> Z(committed))
        for y_id in state.out_conflicts:
            y = self._txs.get(y_id)
            if y is None or y.status != "committed":
                continue
            for z_id in y.out_conflicts:
                z = self._txs.get(z_id)
                if z is not None and z.status == "committed":
                    return True

        # Case 3: state is Z (X(committed) -rw-> Y(committed) -rw-> state)
        for y_id in state.in_conflicts:
            y = self._txs.get(y_id)
            if y is None or y.status != "committed":
                continue
            for x_id in y.in_conflicts:
                x = self._txs.get(x_id)
                if x is not None and x.status == "committed":
                    return True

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
