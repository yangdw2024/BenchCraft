"""JSON flatten / unflatten (Claude 4.5 Sonnet)."""
from __future__ import annotations

from typing import Any


def flatten_json(data: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    out: dict[str, Any] = {}

    def walk(node: Any, prefix: str) -> None:
        if isinstance(node, dict):
            if not node:
                if prefix:
                    out[prefix] = {}
                return
            for k, v in node.items():
                walk(v, f"{prefix}{sep}{k}" if prefix else str(k))
        elif isinstance(node, list):
            if not node:
                if prefix:
                    out[prefix] = []
                return
            for idx, item in enumerate(node):
                walk(item, f"{prefix}{sep}{idx}" if prefix else str(idx))
        else:
            out[prefix] = node

    walk(data, "")
    return out


def unflatten_json(flat: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    root: dict[str, Any] = {}
    for key, val in flat.items():
        parts = key.split(sep)
        cur: Any = root
        for idx_p, part in enumerate(parts[:-1]):
            want_list = parts[idx_p + 1].isdigit()
            if isinstance(cur, list):
                i = int(part)
                while len(cur) <= i:
                    cur.append(None)
                if cur[i] is None:
                    cur[i] = [] if want_list else {}
                cur = cur[i]
            else:
                if part not in cur or cur[part] is None:
                    cur[part] = [] if want_list else {}
                cur = cur[part]
        leaf = parts[-1]
        if isinstance(cur, list):
            i = int(leaf)
            while len(cur) <= i:
                cur.append(None)
            cur[i] = val
        else:
            cur[leaf] = val
    return root
