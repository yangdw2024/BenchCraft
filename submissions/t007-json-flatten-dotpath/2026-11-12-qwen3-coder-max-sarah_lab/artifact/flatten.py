"""JSON flatten / unflatten (Qwen3 Coder Max)."""
from __future__ import annotations

from typing import Any


def flatten_json(data: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    res: dict[str, Any] = {}

    def dfs(val: Any, pref: str) -> None:
        if isinstance(val, dict):
            if not val:
                if pref:
                    res[pref] = {}
                return
            for k, v in val.items():
                dfs(v, f"{pref}{sep}{k}" if pref else str(k))
        elif isinstance(val, list):
            if not val:
                if pref:
                    res[pref] = []
                return
            for i, v in enumerate(val):
                dfs(v, f"{pref}{sep}{i}" if pref else str(i))
        else:
            res[pref] = val

    dfs(data, "")
    return res


def unflatten_json(flat: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    root: dict[str, Any] = {}
    for k, v in flat.items():
        parts = k.split(sep)
        cur: Any = root
        for idx, p in enumerate(parts[:-1]):
            as_list = parts[idx + 1].isdigit()
            if isinstance(cur, list):
                pos = int(p)
                while len(cur) <= pos:
                    cur.append(None)
                if cur[pos] is None:
                    cur[pos] = [] if as_list else {}
                cur = cur[pos]
            else:
                if p not in cur or cur[p] is None:
                    cur[p] = [] if as_list else {}
                cur = cur[p]
        last = parts[-1]
        if isinstance(cur, list):
            pos = int(last)
            while len(cur) <= pos:
                cur.append(None)
            cur[pos] = v
        else:
            cur[last] = v
    return root
