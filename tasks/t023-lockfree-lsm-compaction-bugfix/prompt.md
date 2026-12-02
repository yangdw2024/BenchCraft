# Production Incident Report: Leveled LSM-Tree Storage Engine (`lsm_store.py`)

## Background

`lsm_store.py` implements a zero-dependency, disk-backed **Leveled LSM-Tree Storage Engine** (`LSMStore`) with MVCC snapshots, per-SSTable Bloom filters, multi-level compaction (`L0 -> L1 -> L2`), range scans, and `MANIFEST.json` crash recovery.

Following a production rollout under mixed write/delete/compaction/restart workloads, on-call engineers observed multiple severe data-integrity anomalies:

1. **Deleted keys resurrect after compaction**: After deleting an older key that had already been compacted down into `L2`, a subsequent `L0 -> L1` compaction causes the deleted key to reappear on `get()` and `scan()`.
2. **Stale or missing reads under active MVCC snapshots**: Creating a snapshot via `create_snapshot()`, overwriting or deleting keys, and triggering `compact()` causes reads against the pinned snapshot to return newer values or `None` instead of the snapshot's historical state.
3. **Boundary-key corruption across `L1` SSTables**: When an `L0` key range touches the exact `min_key` or `max_key` of an existing `L1` SSTable, `L0 -> L1` compaction skips that `L1` table, violating `L1`'s non-overlapping key-range invariant and producing stale reads.
4. **False negatives on non-ASCII UTF-8 keys**: Keys containing CJK characters, accents, or emoji (`"用户:张三"`, `"café"`, `"🚀key"`) intermittently return `None` from `get()` after being flushed to disk, even though the entry is present in the SSTable.
5. **Stale values and zombie entries in `scan(lo, hi, snapshot)`**: Range scans over keys that exist across multiple levels (or have been overwritten/deleted in newer levels) return outdated values instead of the newest visible version `<= snapshot`.
6. **Stale point lookups across multiple `L0` SSTables**: When the same key is flushed to multiple `L0` SSTables before compaction runs, `get()` returns an older value from an earlier `L0` SSTable.
7. **Post-restart write shadowing**: After closing and reopening `LSMStore` on the same `data_dir`, newly written values or deletes are silently shadowed by older pre-restart values on subsequent reads or scans.

---

## Public API Contract

Preserve the exact class name, constructor signature, method signatures, and zero-third-party-dependency constraint (Python 3.11+ standard library only) in `lsm_store.py`:

```python
class LSMStore:
    def __init__(
        self,
        data_dir: str | Path,
        memtable_limit: int = 8,
        l0_compaction_trigger: int = 3,
        l1_max_tables: int = 3,
    ) -> None: ...

    def put(self, key: str, val: str) -> int:
        """Insert or update key with val. Returns assigned monotonic sequence number."""

    def delete(self, key: str) -> int:
        """Write a tombstone for key. Returns assigned monotonic sequence number."""

    def get(self, key: str, snapshot: int | None = None) -> str | None:
        """Return latest value for key visible at snapshot (or latest if None), or None if absent/deleted."""

    def scan(
        self,
        lo: str,
        hi: str,
        snapshot: int | None = None,
    ) -> list[tuple[str, str]]:
        """Return sorted list of (key, val) for all live keys with lo <= key <= hi visible at snapshot."""

    def create_snapshot(self) -> int:
        """Pin current database sequence number and return an opaque snapshot ID."""

    def release_snapshot(self, snap_id: int) -> None:
        """Release a previously created snapshot ID."""

    def flush(self) -> None:
        """Flush non-empty memtable to an L0 SSTable and atomically persist MANIFEST.json."""

    def compact(self, force_l1_to_l2: bool = False) -> None:
        """Compact L0 -> L1 and (when L1 exceeds l1_max_tables or forced) L1 -> L2."""

    def close(self) -> None:
        """Flush memtable and ensure MANIFEST.json is atomically persisted."""
```

### Additional Requirements
- **Zero third-party imports**: Use Python 3.11+ standard library only.
- **Deterministic & crash-safe persistence**: `MANIFEST.json` must be written atomically (`tmp` file + `os.replace`) and restore full state (`next_seq`, `next_table_id`, and all level metadata) on reopen.
- **Snapshot semantics**: Passing an unknown or released `snap_id` to `get()` or `scan()` must raise `KeyError`. Passing `snapshot=None` reads the latest state.
- **Compaction invariants**: After compaction, `L1` and `L2` SSTables within each level must have strictly non-overlapping `[min_key, max_key]` ranges sorted by `min_key`.

---

## Deliverable

Fix all defects in `lsm_store.py` so that all automated tests (including targeted regression tests and the 200-operation randomized differential fuzzer against a reference oracle) pass completely.
