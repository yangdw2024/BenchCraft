"""Complete implementation for BenchCraft T-007."""
from __future__ import annotations

from typing import Any


def flatten_json(data: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    """将任意深度嵌套的 dict 和 list 展平为单层键值对。"""
    if not data:
        return {}

    result: dict[str, Any] = {}

    def _recursive(current: Any, prefix: str) -> None:
        if isinstance(current, dict):
            if not current:
                result[prefix] = {}
            else:
                for k, v in current.items():
                    new_key = f"{prefix}{sep}{k}" if prefix else str(k)
                    _recursive(v, new_key)
        elif isinstance(current, list):
            if not current:
                result[prefix] = []
            else:
                for i, v in enumerate(current):
                    new_key = f"{prefix}{sep}{i}" if prefix else str(i)
                    _recursive(v, new_key)
        else:
            result[prefix] = current

    _recursive(data, "")
    return result


def unflatten_json(flat: dict[str, Any], sep: str = ".") -> dict[str, Any]:
    """将展平后的字典精确还原回嵌套结构。"""
    if not flat:
        return {}

    root: Any = None

    for flat_key, value in flat.items():
        parts = flat_key.split(sep) if flat_key else [""]
        
        # Determine root type
        if root is None:
            root = [] if parts[0].isdigit() else {}

        current = root
        for i, part in enumerate(parts):
            is_last = (i == len(parts) - 1)
            is_int = part.isdigit()
            idx = int(part) if is_int else None

            if is_last:
                if isinstance(current, list):
                    # Ensure list is large enough
                    while len(current) <= idx:
                        current.append(None)
                    current[idx] = value
                else:
                    current[part] = value
            else:
                next_part = parts[i + 1]
                next_is_int = next_part.isdigit()
                
                if isinstance(current, list):
                    while len(current) <= idx:
                        current.append(None)
                    if current[idx] is None:
                        current[idx] = [] if next_is_int else {}
                    current = current[idx]
                else:
                    if part not in current or current[part] is None:
                        current[part] = [] if next_is_int else {}
                    current = current[part]

    return root
