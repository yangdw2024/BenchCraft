"""Implementation for BenchCraft T-007: Nested JSON Dot-Path Flatten & Lossless Unflatten."""
from __future__ import annotations

import copy
from typing import Any


def _is_list_index(segment: str) -> bool:
    """Check if a path segment represents a canonical non-negative decimal list index."""
    if not segment:
        return False
    if segment == "0":
        return True
    return segment[0] in "123456789" and all(ch in "0123456789" for ch in segment)


def flatten_json(data: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    """Flatten arbitrarily nested dicts and lists into a single-level dictionary."""
    if not sep:
        raise ValueError("Separator 'sep' must be a non-empty string.")
    if not data:
        return {}

    result: dict[str, Any] = {}

    def _walk(current: Any, prefix: str) -> None:
        if isinstance(current, dict):
            if not current:
                result[prefix] = {}
                return
            for key, val in current.items():
                key_str = str(key)
                next_prefix = f"{prefix}{sep}{key_str}" if prefix else key_str
                _walk(val, next_prefix)
        elif isinstance(current, list):
            if not current:
                result[prefix] = []
                return
            for idx, val in enumerate(current):
                idx_str = str(idx)
                next_prefix = f"{prefix}{sep}{idx_str}" if prefix else idx_str
                _walk(val, next_prefix)
        else:
            result[prefix] = current

    _walk(data, "")
    return result


def unflatten_json(flat: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    """Losslessly reconstruct nested dicts and lists from a flattened dictionary."""
    if not sep:
        raise ValueError("Separator 'sep' must be a non-empty string.")
    if not flat:
        return {}

    _MISSING = object()

    class _TrieNode:
        __slots__ = ("children", "leaf_value")

        def __init__(self) -> None:
            self.children: dict[str, _TrieNode] = {}
            self.leaf_value: Any = _MISSING

    root = _TrieNode()

    for flat_key, val in flat.items():
        parts = flat_key.split(sep)
        curr = root
        for part in parts:
            nxt = curr.children.get(part)
            if nxt is None:
                nxt = _TrieNode()
                curr.children[part] = nxt
            curr = nxt
        curr.leaf_value = copy.deepcopy(val)

    def _build(node: _TrieNode, is_root: bool = False) -> Any:
        if not node.children:
            return {} if node.leaf_value is _MISSING else node.leaf_value

        keys = list(node.children.keys())

        if not is_root and all(_is_list_index(k) for k in keys):
            indices = sorted(int(k) for k in keys)
            # Build a list when indices form a valid dense 0..N-1 sequence (or standard sparse non-negative indices)
            if indices == list(range(len(indices))):
                return [_build(node.children[str(i)]) for i in indices]
            # Even if out-of-order in dict iteration, if sparse non-negative integers exist,
            # fill sequentially up to max index if needed, or fallback to dict if not starting from 0.
            max_idx = indices[-1]
            arr: list[Any] = [None] * (max_idx + 1)
            for k, child in node.children.items():
                arr[int(k)] = _build(child)
            return arr

        return {k: _build(child) for k, child in node.children.items()}

    reconstructed = _build(root, is_root=True)
    return reconstructed
