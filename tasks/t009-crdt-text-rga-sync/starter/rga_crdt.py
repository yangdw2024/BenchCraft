"""Starter skeleton for BenchCraft T-009 (RGA Text CRDT)."""
from __future__ import annotations

from typing import Any


class RGAText:
    def __init__(self, site_id: str) -> None:
        self.site_id = site_id
        raise NotImplementedError("Implement RGAText")

    def local_insert(self, index: int, char: str) -> dict[str, Any]:
        raise NotImplementedError("Implement local_insert")

    def local_delete(self, index: int) -> dict[str, Any]:
        raise NotImplementedError("Implement local_delete")

    def apply_op(self, op: dict[str, Any]) -> bool:
        raise NotImplementedError("Implement apply_op")

    def text(self) -> str:
        raise NotImplementedError("Implement text")

    def export_ops(self) -> list[dict[str, Any]]:
        raise NotImplementedError("Implement export_ops")
