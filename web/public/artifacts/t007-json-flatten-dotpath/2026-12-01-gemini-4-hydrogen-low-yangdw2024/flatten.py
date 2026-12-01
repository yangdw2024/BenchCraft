"""Implementation of flatten_json and unflatten_json."""
from __future__ import annotations

from typing import Any


def _is_index(segment: str) -> bool:
    return segment.isascii() and segment.isdigit()


def flatten_json(data: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    if not data:
        return {}

    result: dict[str, Any] = {}

    def _flatten(node: Any, prefix: str) -> None:
        if isinstance(node, dict):
            if not node:
                result[prefix] = {}
                return
            for key, value in node.items():
                new_key = f"{prefix}{sep}{key}" if prefix else str(key)
                _flatten(value, new_key)
        elif isinstance(node, list):
            if not node:
                result[prefix] = []
                return
            for idx, value in enumerate(node):
                new_key = f"{prefix}{sep}{idx}" if prefix else str(idx)
                _flatten(value, new_key)
        else:
            result[prefix] = node

    _flatten(data, "")
    return result


def unflatten_json(flat: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    if not flat:
        return {}

    root: dict[str, Any] = {}

    for compound_key, value in flat.items():
        parts = compound_key.split(sep)
        curr: Any = root

        for i, part in enumerate(parts[:-1]):
            next_part = parts[i + 1]
            next_is_list = _is_index(next_part)

            if isinstance(curr, list):
                idx = int(part)
                while len(curr) <= idx:
                    curr.append(None)
                if curr[idx] is None:
                    curr[idx] = [] if next_is_list else {}
                curr = curr[idx]
            else:
                if part not in curr or curr[part] is None:
                    curr[part] = [] if next_is_list else {}
                curr = curr[part]

        last_part = parts[-1]
        if isinstance(curr, list):
            idx = int(last_part)
            while len(curr) <= idx:
                curr.append(None)
            curr[idx] = value
        else:
            curr[last_part] = value

    return root
