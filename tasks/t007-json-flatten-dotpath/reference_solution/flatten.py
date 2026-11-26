"""Official Reference Solution for BenchCraft T-007 (passes 15/15 tests)."""
from __future__ import annotations

from typing import Any


def flatten_json(data: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    out: dict[str, Any] = {}

    def _walk(node: Any, prefix: str) -> None:
        if isinstance(node, dict):
            if not node:
                if prefix:
                    out[prefix] = {}
                return
            for k, v in node.items():
                next_key = f"{prefix}{sep}{k}" if prefix else str(k)
                _walk(v, next_key)
        elif isinstance(node, list):
            if not node:
                if prefix:
                    out[prefix] = []
                return
            for idx, item in enumerate(node):
                next_key = f"{prefix}{sep}{idx}" if prefix else str(idx)
                _walk(item, next_key)
        else:
            out[prefix] = node

    _walk(data, "")
    return out


def _is_index(part: str) -> bool:
    return part.isdigit()


def unflatten_json(flat: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    root: dict[str, Any] = {}
    for full_key, value in flat.items():
        parts = full_key.split(sep)
        cur: Any = root
        for i, part in enumerate(parts[:-1]):
            nxt = parts[i + 1]
            want_list = _is_index(nxt)
            if isinstance(cur, list):
                idx = int(part)
                while len(cur) <= idx:
                    cur.append(None)
                if cur[idx] is None:
                    cur[idx] = [] if want_list else {}
                cur = cur[idx]
            else:
                if part not in cur or cur[part] is None:
                    cur[part] = [] if want_list else {}
                cur = cur[part]

        last = parts[-1]
        if isinstance(cur, list):
            idx = int(last)
            while len(cur) <= idx:
                cur.append(None)
            cur[idx] = value
        else:
            cur[last] = value
    return root
