"""JSON flatten / unflatten (DeepSeek V3.2)."""
from __future__ import annotations

from typing import Any


def flatten_json(data: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    result: dict[str, Any] = {}

    def _visit(obj: Any, path: str) -> None:
        if isinstance(obj, dict):
            if not obj and path:
                result[path] = {}
                return
            for k, v in obj.items():
                _visit(v, f"{path}{sep}{k}" if path else str(k))
        elif isinstance(obj, list):
            if not obj and path:
                result[path] = []
                return
            for i, v in enumerate(obj):
                _visit(v, f"{path}{sep}{i}" if path else str(i))
        else:
            result[path] = obj

    _visit(data, "")
    return result


def unflatten_json(flat: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in flat.items():
        segs = k.split(sep)
        cur: Any = out
        for i in range(len(segs) - 1):
            seg = segs[i]
            nxt_is_list = segs[i + 1].isdigit()
            if isinstance(cur, list):
                pos = int(seg)
                while len(cur) <= pos:
                    cur.append(None)
                if cur[pos] is None:
                    cur[pos] = [] if nxt_is_list else {}
                cur = cur[pos]
            else:
                if seg not in cur or cur[seg] is None:
                    cur[seg] = [] if nxt_is_list else {}
                cur = cur[seg]
        end = segs[-1]
        if isinstance(cur, list):
            pos = int(end)
            while len(cur) <= pos:
                cur.append(None)
            cur[pos] = v
        else:
            cur[end] = v
    return out
