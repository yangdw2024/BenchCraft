# Production Incident Report: MVCC Serializable Snapshot Isolation Engine (`ssi_db.py`)

## Background

`ssi_db.py` implements an in-memory, zero-dependency **MVCC Key-Value Database with Serializable Snapshot Isolation (SSI)** based on Cahill/Fekete `rw-antidependency` tracking, SIREAD locks, First-Committer-Wins (FCW), nested savepoints, range scans, and version garbage collection.

Following a stress audit of concurrent financial ledger and scheduling workloads, engineers observed severe isolation and data-integrity anomalies that violate `SERIALIZABLE` guarantees:

1. **Three-transaction write-skew and read-only batch anomalies slip through**: While simple symmetric 2-transaction write-skew occasionally aborts, 3-transaction cycles and the classic read-only batch anomaly (`T1 -rw-> T2 -rw-> T3` where `T3` commits before `T1` begins and `T2` commits concurrently with `T1`) commit without raising `SerializationError`, leaving a committed history with **no equivalent serial execution order**.
2. **Write-skew bypass when the first conflicting transaction commits early**: If `T1` reads key `x`, writes key `y`, and commits *before* a concurrent `T2` writes `x`, `T2` commits cleanly despite forming a write-skew cycle with `T1`.
3. **Phantom write-skew bypasses `scan(tx, lo, hi)` isolation**: When `T1` scans an empty or partially populated key range `[lo, hi]` and writes outside it, while concurrent `T2` inserts a brand-new key inside `[lo, hi]` (and vice versa), both transactions commit even though each invalidated the other's range predicate.
4. **Silent lost updates on concurrent delete vs. update**: When `T1` deletes a key and commits concurrently with `T2` updating (or deleting) the same key, First-Committer-Wins fails to reject the concurrent conflicting write.
5. **Savepoint rollbacks leak post-savepoint writes**: After calling `savepoint(tx, "sp1")`, inserting new keys or deleting keys, and invoking `rollback_to(tx, "sp1")`, keys written *after* the savepoint remain present in the transaction's write buffer and get committed.
6. **Range scans ignore the transaction's own uncommitted writes and deletes**: Within a transaction, `scan(tx, lo, hi)` still returns keys that the same transaction already deleted, displays pre-update values for keys it modified, and omits new keys it inserted within `[lo, hi]`.
7. **Garbage collection corrupts long-running snapshot readers**: Running `gc()` while an older transaction is still active causes that active transaction's subsequent `get()` and `scan()` calls to observe newer committed values or missing keys instead of its pinned snapshot, and can erase versions needed for concurrent conflict detection.

---

## Public API Contract

Preserve the exact exception/class names, method signatures, and zero-third-party-dependency constraint (Python 3.11+ standard library only) in `ssi_db.py`:

```python
class SerializationError(Exception):
    """Raised when a transaction violates serializability or first-committer-wins."""


class SSIDatabase:
    def __init__(self) -> None: ...

    def begin(self) -> int:
        """Start a new transaction pinned to the current committed sequence number and return its tx ID."""

    def get(self, tx: int, key: str) -> str | None:
        """Return value of key visible to tx (including own uncommitted writes), or None if absent/deleted."""

    def put(self, tx: int, key: str, value: str) -> None:
        """Buffer an insert/update for key in tx. Raises SerializationError on FCW conflict."""

    def delete(self, tx: int, key: str) -> None:
        """Buffer a deletion tombstone for key in tx. Raises SerializationError on FCW conflict."""

    def scan(self, tx: int, lo: str, hi: str) -> list[tuple[str, str]]:
        """Return sorted list of live (key, value) pairs with lo <= key <= hi visible to tx (including own writes)."""

    def savepoint(self, tx: int, name: str) -> None:
        """Create a named savepoint capturing tx's current buffered write state."""

    def rollback_to(self, tx: int, name: str) -> None:
        """Revert tx's write buffer to the named savepoint and discard any inner savepoints created after it."""

    def commit(self, tx: int) -> None:
        """Validate FCW and SSI dangerous structures, then atomically publish tx's writes (or abort & raise SerializationError)."""

    def abort(self, tx: int) -> None:
        """Abort an active transaction and discard its buffered writes and conflict participation."""

    def gc(self) -> int:
        """Prune obsolete MVCC versions no longer needed by any active snapshot and return the count of pruned versions."""
```

### Behavioral Requirements
- **Active transaction validation**: Calling any transaction method on an unknown, already committed, or already aborted `tx` must raise `ValueError`.
- **Savepoint semantics**: Calling `rollback_to(tx, name)` with an unknown or already discarded savepoint name must raise `ValueError`. Rolling back to `name` preserves `name` itself so repeated rollbacks to `name` succeed, while discarding inner savepoints created after `name`.
- **Abort on `SerializationError`**: Whenever `put()`, `delete()`, or `commit()` raises `SerializationError`, the offending transaction must be cleanly aborted so its uncommitted writes are discarded and it no longer blocks or falsely conflicts with other transactions.
- **No over-aborting**: Disjoint concurrent transactions, non-cyclic read/write pairs (a single `rw-antidependency` edge without a dangerous structure), and sequential post-commit writes must commit cleanly without spurious `SerializationError`.
- **Zero third-party imports**: Use Python 3.11+ standard library only.

---

## Deliverable

Fix all defects in `ssi_db.py` so that every targeted regression test and the 150-schedule randomized serializability checker pass completely (`pytest tests/`).
