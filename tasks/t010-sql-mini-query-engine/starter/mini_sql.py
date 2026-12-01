"""Starter skeleton for BenchCraft T-010 (Zero-dep In-Memory SQL Engine)."""
from __future__ import annotations

from typing import Any


def execute_sql(tables: dict[str, list[dict[str, Any]]], query: str) -> list[dict[str, Any]]:
    raise NotImplementedError("Implement execute_sql without sqlite3")
