#!/usr/bin/env python3
"""Reference Python CLI for BenchCraft T-004."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime


def parse_iso(val: str) -> datetime:
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError("missing timezone")
        return dt
    except ValueError as exc:
        raise ValueError(f"Invalid ISO timestamp: {val}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="logslice", add_help=True)
    parser.add_argument("--file", default="-")
    parser.add_argument("--level", default=None)
    parser.add_argument("--since", default=None)
    parser.add_argument("--until", default=None)
    parser.add_argument("--grep", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--summary", action="store_true")

    try:
        args = parser.parse_args(argv)
        since_dt = parse_iso(args.since) if args.since else None
        until_dt = parse_iso(args.until) if args.until else None
        if args.limit is not None and args.limit <= 0:
            raise ValueError("--limit must be positive")
    except (SystemExit, ValueError) as exc:
        if isinstance(exc, ValueError):
            print(f"error: {exc}", file=sys.stderr)
        return 2

    raw_bytes = sys.stdin.buffer.read() if args.file == "-" else open(args.file, "rb").read()
    text = raw_bytes.decode("utf-8", errors="replace")

    total = 0
    matched = 0
    skipped = 0
    by_level: Counter[str] = Counter()
    out_lines: list[str] = []

    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        total += 1
        try:
            rec = json.loads(s)
            if not isinstance(rec, dict):
                raise ValueError("not object")
        except Exception:
            skipped += 1
            continue

        lvl = str(rec.get("level", "")).upper()
        if args.level and lvl != args.level.upper():
            continue
        if args.grep and args.grep not in str(rec.get("msg", "")):
            continue
        if since_dt or until_dt:
            ts_raw = rec.get("ts")
            if not isinstance(ts_raw, str):
                continue
            try:
                ts_dt = parse_iso(ts_raw)
            except ValueError:
                skipped += 1
                continue
            if since_dt and ts_dt < since_dt:
                continue
            if until_dt and ts_dt > until_dt:
                continue

        matched += 1
        by_level[lvl or "UNKNOWN"] += 1
        if args.limit is None or len(out_lines) < args.limit:
            out_lines.append(json.dumps(rec, separators=(",", ":")))

    if args.summary:
        print(json.dumps({
            "total": total,
            "matched": matched,
            "skipped_malformed": skipped,
            "by_level": dict(sorted(by_level.items())),
        }))
    else:
        for line in out_lines:
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
