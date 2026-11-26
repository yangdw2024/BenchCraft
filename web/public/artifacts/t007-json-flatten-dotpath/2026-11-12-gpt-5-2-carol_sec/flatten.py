"""JSON flatten / unflatten (GPT-5.2)."""
from __future__ import annotations

from typing import Any


def flatten_json(data: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    flat: dict[str, Any] = {}

    def _recurse(curr: Any, key_prefix: str) -> None:
        if isinstance(curr, dict):
            if not curr:
                if key_prefix:
                    flat[key_prefix] = {}
                return
            for k, v in curr.items():
                _recurse(v, f"{key_prefix}{sep}{k}" if key_prefix else str(k))
        elif isinstance(curr, list):
            if not curr:
                if key_prefix:
                    flat[key_prefix] = []
                return
            for idx, v in enumerate(curr):
                _recurse(v, f"{key_prefix}{sep}{idx}" if key_prefix else str(idx))
        else:
            flat[key_prefix] = curr

    _recurse(data, "")
    return flat


def unflatten_json(flat: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    root: dict[str, Any] = {}
    for path, val in flat.items():
        tokens = path.split(sep)
        node: Any = root
        for i, tok in enumerate(tokens[:-1]):
            need_list = tokens[i + 1].isdigit()
            if isinstance(node, list):
                idx = int(tok)
                while len(node) <= idx:
                    node.append(None)
                if node[idx] is None:
                    node[idx] = [] if need_list else {}
                node = node[idx]
            else:
                if tok not in node or node[tok] is None:
                    node[tok] = [] if need_list else {}
                node = node[tok]
        last = tokens[-1]
        if isinstance(node, list):
            idx = int(last)
            while len(node) <= idx:
                node.append(None)
            node[idx] = val
        else:
            node[last] = val
    return root
