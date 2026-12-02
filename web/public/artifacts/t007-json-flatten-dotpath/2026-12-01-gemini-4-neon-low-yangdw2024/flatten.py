"""BenchCraft T-007: Nested JSON dotted-path flattening and lossless unflattening."""
from __future__ import annotations

from typing import Any

_MISSING = object()


def _is_index(segment: str) -> bool:
    """Return True if segment represents a canonical non-negative integer index."""
    return segment.isascii() and segment.isdigit() and (len(segment) == 1 or segment[0] != "0")


def _copy_leaf(value: Any) -> Any:
    """Return a shallow copy for empty container leaves, otherwise the scalar itself."""
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, list):
        return list(value)
    return value


def flatten_json(data: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    """Flatten arbitrarily nested dicts and lists into a single-level dictionary."""
    if not data:
        return {}

    result: dict[str, Any] = {}

    def _walk(node: Any, prefix: str) -> None:
        if isinstance(node, dict):
            if not node:
                result[prefix] = {}
                return
            for key, value in node.items():
                next_prefix = f"{prefix}{sep}{key}" if prefix else str(key)
                _walk(value, next_prefix)
        elif isinstance(node, list):
            if not node:
                result[prefix] = []
                return
            for index, value in enumerate(node):
                next_prefix = f"{prefix}{sep}{index}" if prefix else str(index)
                _walk(value, next_prefix)
        else:
            result[prefix] = node

    _walk(data, "")
    return result


def unflatten_json(flat: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    """Restore a flattened dictionary back into its nested dict/list structure."""
    if not flat:
        return {}

    root: dict[str, Any] = {}

    for path, value in flat.items():
        parts = path.split(sep)
        curr: Any = root

        for i, part in enumerate(parts):
            is_last = i == len(parts) - 1
            next_is_list = not is_last and _is_index(parts[i + 1])

            if isinstance(curr, list):
                idx = int(part)
                if len(curr) <= idx:
                    curr.extend(_MISSING for _ in range(idx - len(curr) + 1))
                if is_last:
                    curr[idx] = _copy_leaf(value)
                else:
                    if curr[idx] is _MISSING:
                        curr[idx] = [] if next_is_list else {}
                    curr = curr[idx]
            else:
                if is_last:
                    curr[part] = _copy_leaf(value)
                else:
                    if part not in curr:
                        curr[part] = [] if next_is_list else {}
                    curr = curr[part]

    return root
