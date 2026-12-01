#!/usr/bin/env python3
"""Reference Python CLI specification for BenchCraft T-011 (minidiff)."""
from __future__ import annotations

import sys
from pathlib import Path


def _norm(line: str, ignore_space: bool) -> str:
    return " ".join(line.split()) if ignore_space else line


def _lcs_ops(a: list[str], b: list[str], ignore_space: bool) -> list[tuple[str, str]]:
    na = [_norm(x, ignore_space) for x in a]
    nb = [_norm(x, ignore_space) for x in b]
    n, m = len(na), len(nb)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if na[i] == nb[j]:
                dp[i][j] = dp[i + 1][j + 1] + 1
            else:
                dp[i][j] = dp[i + 1][j] if dp[i + 1][j] >= dp[i][j + 1] else dp[i][j + 1]
    ops: list[tuple[str, str]] = []
    i = j = 0
    while i < n and j < m:
        if na[i] == nb[j]:
            ops.append((" ", a[i]))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            ops.append(("-", a[i]))
            i += 1
        else:
            ops.append(("+", b[j]))
            j += 1
    while i < n:
        ops.append(("-", a[i]))
        i += 1
    while j < m:
        ops.append(("+", b[j]))
        j += 1
    return ops


def main(argv: list[str]) -> int:
    unified = 3
    ignore_space = False
    stat_only = False
    files: list[str] = []
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg in ("-u", "--unified"):
            if idx + 1 >= len(argv):
                print("Missing value for --unified", file=sys.stderr)
                return 2
            try:
                unified = int(argv[idx + 1])
                if unified < 0:
                    raise ValueError
            except ValueError:
                print(f"Invalid --unified value: {argv[idx + 1]}", file=sys.stderr)
                return 2
            idx += 2
        elif arg in ("-w", "--ignore-space"):
            ignore_space = True
            idx += 1
        elif arg == "--stat":
            stat_only = True
            idx += 1
        elif arg.startswith("-"):
            print(f"Unknown option: {arg}", file=sys.stderr)
            return 2
        else:
            files.append(arg)
            idx += 1

    if len(files) != 2:
        print("Usage: minidiff [OPTIONS] <file_a> <file_b>", file=sys.stderr)
        return 2

    try:
        a = Path(files[0]).read_bytes().decode("utf-8", errors="replace").splitlines()
        b = Path(files[1]).read_bytes().decode("utf-8", errors="replace").splitlines()
    except OSError as exc:
        print(f"I/O error: {exc}", file=sys.stderr)
        return 2

    ops = _lcs_ops(a, b, ignore_space)
    added = sum(1 for k, _ in ops if k == "+")
    removed = sum(1 for k, _ in ops if k == "-")
    unchanged = sum(1 for k, _ in ops if k == " ")
    has_diff = (added > 0) or (removed > 0)

    if stat_only:
        print(f"+{added} -{removed} ={unchanged}")
        return 1 if has_diff else 0

    if not has_diff:
        return 0

    # Group changed indices with context
    change_indices = [k for k, (t, _) in enumerate(ops) if t != " "]
    ranges: list[tuple[int, int]] = []
    for ci in change_indices:
        lo = max(0, ci - unified)
        hi = min(len(ops) - 1, ci + unified)
        if ranges and lo <= ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], hi))
        else:
            ranges.append((lo, hi))

    print(f"--- {files[0]}")
    print(f"+++ {files[1]}")
    for lo, hi in ranges:
        old_before = sum(1 for k in range(lo) if ops[k][0] in (" ", "-"))
        new_before = sum(1 for k in range(lo) if ops[k][0] in (" ", "+"))
        old_cnt = sum(1 for k in range(lo, hi + 1) if ops[k][0] in (" ", "-"))
        new_cnt = sum(1 for k in range(lo, hi + 1) if ops[k][0] in (" ", "+"))
        old_start = old_before + (1 if old_cnt > 0 else 0)
        new_start = new_before + (1 if new_cnt > 0 else 0)
        print(f"@@ -{old_start},{old_cnt} +{new_start},{new_cnt} @@")
        for k in range(lo, hi + 1):
            print(f"{ops[k][0]}{ops[k][1]}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
