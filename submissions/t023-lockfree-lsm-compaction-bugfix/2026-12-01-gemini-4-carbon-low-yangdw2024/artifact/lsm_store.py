"""Zero-dependency Leveled LSM-Tree Storage Engine with MVCC Snapshots & Crash Recovery."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


BLOOM_BITS = 256
BLOOM_HASHES = 3


@dataclass(frozen=True)
class Entry:
    key: str
    seq: int
    tombstone: bool
    value: str | None

    def to_list(self) -> list[Any]:
        return [self.key, self.seq, self.tombstone, self.value]

    @classmethod
    def from_list(cls, raw: list[Any]) -> Entry:
        return cls(
            key=str(raw[0]),
            seq=int(raw[1]),
            tombstone=bool(raw[2]),
            value=None if raw[3] is None else str(raw[3]),
        )


@dataclass(frozen=True)
class TableMeta:
    table_id: int
    level: int
    filename: str
    min_key: str
    max_key: str
    entry_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "table_id": self.table_id,
            "level": self.level,
            "filename": self.filename,
            "min_key": self.min_key,
            "max_key": self.max_key,
            "entry_count": self.entry_count,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TableMeta:
        return cls(
            table_id=int(raw["table_id"]),
            level=int(raw["level"]),
            filename=str(raw["filename"]),
            min_key=str(raw["min_key"]),
            max_key=str(raw["max_key"]),
            entry_count=int(raw["entry_count"]),
        )


def _bloom_positions(key_bytes: bytes, num_bits: int = BLOOM_BITS, k: int = BLOOM_HASHES) -> list[int]:
    positions: list[int] = []
    for seed in range(k):
        digest = hashlib.sha256(seed.to_bytes(2, "big") + key_bytes).digest()
        bit_idx = int.from_bytes(digest[:4], "big") % num_bits
        positions.append(bit_idx)
    return positions


def _build_bloom(keys: list[str], num_bits: int = BLOOM_BITS, k: int = BLOOM_HASHES) -> str:
    buf = bytearray((num_bits + 7) // 8)
    for key in keys:
        for pos in _bloom_positions(key.encode("utf-8"), num_bits, k):
            buf[pos >> 3] |= 1 << (pos & 7)
    return buf.hex()


def _bloom_might_contain(bloom_hex: str, key: str, num_bits: int = BLOOM_BITS, k: int = BLOOM_HASHES) -> bool:
    buf = bytes.fromhex(bloom_hex)
    probe_bytes = key.encode("utf-8")
    for pos in _bloom_positions(probe_bytes, num_bits, k):
        if not (buf[pos >> 3] & (1 << (pos & 7))):
            return False
    return True


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


class LSMStore:
    """Disk-backed 3-level (L0, L1, L2) LSM-Tree with MVCC snapshots and Bloom filters."""

    def __init__(
        self,
        data_dir: str | Path,
        memtable_limit: int = 8,
        l0_compaction_trigger: int = 3,
        l1_max_tables: int = 3,
    ) -> None:
        if memtable_limit < 1:
            raise ValueError("memtable_limit must be >= 1")
        if l0_compaction_trigger < 1:
            raise ValueError("l0_compaction_trigger must be >= 1")
        if l1_max_tables < 1:
            raise ValueError("l1_max_tables must be >= 1")

        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.data_dir / "MANIFEST.json"

        self.memtable_limit = memtable_limit
        self.l0_compaction_trigger = l0_compaction_trigger
        self.l1_max_tables = l1_max_tables

        self._memtable: list[Entry] = []
        self._levels: dict[int, list[TableMeta]] = {0: [], 1: [], 2: []}
        self._next_seq: int = 1
        self._next_table_id: int = 1
        self._next_snap_id: int = 1
        self._snapshots: dict[int, int] = {}
        self._sst_cache: dict[str, dict[str, Any]] = {}

        self._load_manifest()

    @property
    def latest_seq(self) -> int:
        return self._next_seq - 1

    def _load_manifest(self) -> None:
        if not self.manifest_path.exists():
            return
        raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        self._next_table_id = int(raw.get("next_table_id", 1))
        self._next_seq = int(raw.get("next_seq", 1))
        levels_raw = raw.get("levels", {})
        max_seen_seq = 0
        max_seen_table_id = 0
        for lvl in (0, 1, 2):
            metas = [TableMeta.from_dict(item) for item in levels_raw.get(str(lvl), [])]
            if lvl == 0:
                metas.sort(key=lambda m: m.table_id)
            else:
                metas.sort(key=lambda m: m.min_key)
            self._levels[lvl] = metas
            for meta in metas:
                if meta.table_id > max_seen_table_id:
                    max_seen_table_id = meta.table_id
                if "next_seq" not in raw:
                    sst = self._load_sstable(meta)
                    for entry_raw in sst.get("entries", []):
                        seq = int(entry_raw[1])
                        if seq > max_seen_seq:
                            max_seen_seq = seq

        if self._next_table_id <= max_seen_table_id:
            self._next_table_id = max_seen_table_id + 1
        if self._next_seq <= max_seen_seq:
            self._next_seq = max_seen_seq + 1

    def _persist_manifest(self) -> None:
        payload = {
            "version": 1,
            "next_seq": self._next_seq,
            "next_table_id": self._next_table_id,
            "levels": {
                str(lvl): [m.to_dict() for m in self._levels[lvl]]
                for lvl in (0, 1, 2)
            },
        }
        _write_json(self.manifest_path, payload)

    def _write_sstable(self, level: int, entries: list[Entry]) -> TableMeta:
        ordered = sorted(entries, key=lambda e: (e.key, -e.seq))
        table_id = self._next_table_id
        self._next_table_id += 1
        filename = f"sst_{table_id:06d}.sst"
        path = self.data_dir / filename
        unique_keys = list(dict.fromkeys(e.key for e in ordered))
        bloom_hex = _build_bloom(unique_keys)
        payload = {
            "table_id": table_id,
            "level": level,
            "min_key": ordered[0].key,
            "max_key": ordered[-1].key,
            "bloom_bits": BLOOM_BITS,
            "bloom_k": BLOOM_HASHES,
            "bloom_hex": bloom_hex,
            "entries": [e.to_list() for e in ordered],
        }
        _write_json(path, payload)
        self._sst_cache[filename] = payload
        return TableMeta(
            table_id=table_id,
            level=level,
            filename=filename,
            min_key=ordered[0].key,
            max_key=ordered[-1].key,
            entry_count=len(ordered),
        )

    def _load_sstable(self, meta: TableMeta) -> dict[str, Any]:
        cached = self._sst_cache.get(meta.filename)
        if cached is not None:
            return cached
        path = self.data_dir / meta.filename
        data = json.loads(path.read_text(encoding="utf-8"))
        self._sst_cache[meta.filename] = data
        return data

    def _remove_sstable_files(self, metas: list[TableMeta]) -> None:
        for meta in metas:
            self._sst_cache.pop(meta.filename, None)
            path = self.data_dir / meta.filename
            if path.exists():
                path.unlink()

    def _resolve_seq_limit(self, snapshot: int | None) -> int:
        if snapshot is None:
            return self.latest_seq
        if snapshot not in self._snapshots:
            raise KeyError(f"Unknown or released snapshot id: {snapshot}")
        return self._snapshots[snapshot]

    def create_snapshot(self) -> int:
        snap_id = self._next_snap_id
        self._next_snap_id += 1
        self._snapshots[snap_id] = self.latest_seq
        return snap_id

    def release_snapshot(self, snap_id: int) -> None:
        if snap_id not in self._snapshots:
            raise KeyError(f"Unknown or released snapshot id: {snap_id}")
        del self._snapshots[snap_id]

    def put(self, key: str, val: str) -> int:
        seq = self._next_seq
        self._next_seq += 1
        self._memtable.append(Entry(key=key, seq=seq, tombstone=False, value=val))
        if len(self._memtable) >= self.memtable_limit:
            self.flush()
        return seq

    def delete(self, key: str) -> int:
        seq = self._next_seq
        self._next_seq += 1
        self._memtable.append(Entry(key=key, seq=seq, tombstone=True, value=None))
        if len(self._memtable) >= self.memtable_limit:
            self.flush()
        return seq

    def flush(self) -> None:
        if not self._memtable:
            self._persist_manifest()
            return
        meta = self._write_sstable(level=0, entries=self._memtable)
        self._memtable.clear()
        self._levels[0].append(meta)
        self._persist_manifest()
        if len(self._levels[0]) >= self.l0_compaction_trigger:
            self.compact()

    def _lookup_in_sstable(self, meta: TableMeta, key: str, seq_limit: int) -> Entry | None:
        if key < meta.min_key or key > meta.max_key:
            return None
        sst = self._load_sstable(meta)
        if not _bloom_might_contain(sst["bloom_hex"], key, sst["bloom_bits"], sst["bloom_k"]):
            return None
        for raw in sst["entries"]:
            if raw[0] == key and int(raw[1]) <= seq_limit:
                return Entry.from_list(raw)
        return None

    def get(self, key: str, snapshot: int | None = None) -> str | None:
        seq_limit = self._resolve_seq_limit(snapshot)

        best_mem: Entry | None = None
        for entry in self._memtable:
            if entry.key == key and entry.seq <= seq_limit:
                if best_mem is None or entry.seq > best_mem.seq:
                    best_mem = entry
        if best_mem is not None:
            return None if best_mem.tombstone else best_mem.value

        for meta in reversed(self._levels[0]):
            found = self._lookup_in_sstable(meta, key, seq_limit)
            if found is not None:
                return None if found.tombstone else found.value

        for lvl in (1, 2):
            for meta in self._levels[lvl]:
                if meta.min_key <= key <= meta.max_key:
                    found = self._lookup_in_sstable(meta, key, seq_limit)
                    if found is not None:
                        return None if found.tombstone else found.value
                    break

        return None

    def scan(
        self,
        lo: str,
        hi: str,
        snapshot: int | None = None,
    ) -> list[tuple[str, str]]:
        seq_limit = self._resolve_seq_limit(snapshot)
        if lo > hi:
            return []

        seen: dict[str, Entry] = {}

        def _collect(entry: Entry) -> None:
            if entry.key < lo or entry.key > hi or entry.seq > seq_limit:
                return
            existing = seen.get(entry.key)
            if existing is None or entry.seq > existing.seq:
                seen[entry.key] = entry

        for entry in self._memtable:
            _collect(entry)

        for lvl in (0, 1, 2):
            for meta in self._levels[lvl]:
                if meta.max_key < lo or meta.min_key > hi:
                    continue
                sst = self._load_sstable(meta)
                for raw in sst["entries"]:
                    _collect(Entry.from_list(raw))

        result: list[tuple[str, str]] = []
        for key in sorted(seen):
            entry = seen[key]
            if not entry.tombstone and entry.value is not None:
                result.append((key, entry.value))
        return result

    def _key_might_exist_in_deeper_levels(self, key: str, dst_level: int) -> bool:
        for lvl in range(dst_level + 1, 3):
            for meta in self._levels[lvl]:
                if meta.min_key <= key <= meta.max_key:
                    return True
        return False

    def _merge_entries_for_compaction(self, entries: list[Entry], dst_level: int) -> list[Entry]:
        grouped: dict[str, list[Entry]] = {}
        for entry in entries:
            grouped.setdefault(entry.key, []).append(entry)

        active_snaps = sorted(set(self._snapshots.values()))

        kept_all: list[Entry] = []
        for key in sorted(grouped):
            versions = sorted(grouped[key], key=lambda e: e.seq, reverse=True)
            can_drop_bottom_tombstone = (
                dst_level == 2 or not self._key_might_exist_in_deeper_levels(key, dst_level)
            )

            if not active_snaps:
                newest = versions[0]
                if not newest.tombstone or not can_drop_bottom_tombstone:
                    kept_all.append(newest)
                continue

            needed_indices: set[int] = {0}
            for snap_seq in active_snaps:
                for idx, ver in enumerate(versions):
                    if ver.seq <= snap_seq:
                        needed_indices.add(idx)
                        break

            ordered_indices = sorted(needed_indices)
            oldest_kept_idx = ordered_indices[-1]
            for idx in ordered_indices:
                ver = versions[idx]
                if (
                    idx == oldest_kept_idx
                    and ver.tombstone
                    and can_drop_bottom_tombstone
                    and all(snap_seq >= ver.seq or ver.seq > snap_seq for snap_seq in active_snaps)
                ):
                    # Check if dropping this oldest tombstone could expose anything in deeper levels.
                    # Since can_drop_bottom_tombstone is True, deeper levels cannot contain `key`,
                    # so absent == tombstone for all snapshots >= ver.seq (and snapshots < ver.seq
                    # wouldn't see `ver` anyway).
                    continue
                kept_all.append(ver)

        return kept_all

    def _split_into_level_tables(self, level: int, entries: list[Entry]) -> list[TableMeta]:
        if not entries:
            return []
        max_per_table = max(self.memtable_limit * 2, 4)
        grouped: list[list[Entry]] = []
        for entry in sorted(entries, key=lambda e: (e.key, -e.seq)):
            if grouped and grouped[-1][0].key == entry.key:
                grouped[-1].append(entry)
            else:
                grouped.append([entry])

        new_metas: list[TableMeta] = []
        chunk: list[Entry] = []
        for key_group in grouped:
            if chunk and len(chunk) + len(key_group) > max_per_table:
                new_metas.append(self._write_sstable(level=level, entries=chunk))
                chunk = []
            chunk.extend(key_group)
        if chunk:
            new_metas.append(self._write_sstable(level=level, entries=chunk))
        return new_metas

    def _compact_level(self, src_level: int, dst_level: int, src_tables: list[TableMeta]) -> None:
        if not src_tables:
            return
        lo_key = min(t.min_key for t in src_tables)
        hi_key = max(t.max_key for t in src_tables)

        dst_overlapping: list[TableMeta] = []
        dst_untouched: list[TableMeta] = []
        for meta in self._levels[dst_level]:
            if meta.min_key <= hi_key and meta.max_key >= lo_key:
                dst_overlapping.append(meta)
            else:
                dst_untouched.append(meta)

        raw_entries: list[Entry] = []
        for meta in src_tables + dst_overlapping:
            sst = self._load_sstable(meta)
            for raw in sst["entries"]:
                raw_entries.append(Entry.from_list(raw))

        merged = self._merge_entries_for_compaction(raw_entries, dst_level=dst_level)
        new_dst_tables = self._split_into_level_tables(dst_level, merged)

        src_ids = {t.table_id for t in src_tables}
        self._levels[src_level] = [t for t in self._levels[src_level] if t.table_id not in src_ids]
        self._levels[dst_level] = sorted(dst_untouched + new_dst_tables, key=lambda m: m.min_key)
        self._persist_manifest()
        self._remove_sstable_files(src_tables + dst_overlapping)

    def compact(self, force_l1_to_l2: bool = False) -> None:
        if self._levels[0]:
            self._compact_level(0, 1, list(self._levels[0]))
        if self._levels[1] and (force_l1_to_l2 or len(self._levels[1]) > self.l1_max_tables):
            if force_l1_to_l2:
                to_move = list(self._levels[1])
            else:
                excess = len(self._levels[1]) - self.l1_max_tables + 1
                to_move = list(self._levels[1][:excess])
            self._compact_level(1, 2, to_move)

    def close(self) -> None:
        self.flush()
