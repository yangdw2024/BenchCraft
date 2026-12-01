"""Official Reference Solution for BenchCraft T-009 (passes 18/18 tests)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

HEAD_ID: tuple[int, str] = (0, "")


@dataclass
class _Node:
    node_id: tuple[int, str]
    after_id: tuple[int, str]
    char: str
    deleted: bool = False


class RGAText:
    def __init__(self, site_id: str) -> None:
        if not isinstance(site_id, str) or not site_id:
            raise ValueError("site_id must be a non-empty string")
        self.site_id = site_id
        self.clock = 0
        self._nodes: list[_Node] = [_Node(HEAD_ID, HEAD_ID, "", deleted=True)]
        self._by_id: dict[tuple[int, str], _Node] = {HEAD_ID: self._nodes[0]}
        self._pending_inserts: list[dict[str, Any]] = []
        self._pending_deletes: set[tuple[int, str]] = set()
        self._applied_ops: list[dict[str, Any]] = []

    def _visible_nodes(self) -> list[_Node]:
        return [n for n in self._nodes if not n.deleted]

    def local_insert(self, index: int, char: str) -> dict[str, Any]:
        if not isinstance(char, str) or len(char) != 1:
            raise ValueError("char must be a single character string")
        vis = self._visible_nodes()
        if index < 0 or index > len(vis):
            raise IndexError(f"insert index {index} out of range 0..{len(vis)}")
        after_id = HEAD_ID if index == 0 else vis[index - 1].node_id
        self.clock += 1
        op = {
            "type": "insert",
            "id": [self.clock, self.site_id],
            "after": [after_id[0], after_id[1]],
            "char": char,
        }
        self.apply_op(op)
        return op

    def local_delete(self, index: int) -> dict[str, Any]:
        vis = self._visible_nodes()
        if index < 0 or index >= len(vis):
            raise IndexError(f"delete index {index} out of range")
        target = vis[index].node_id
        op = {"type": "delete", "target": [target[0], target[1]]}
        self.apply_op(op)
        return op

    def _insert_node(self, node_id: tuple[int, str], after_id: tuple[int, str], char: str) -> bool:
        if node_id in self._by_id:
            return False
        if after_id not in self._by_id:
            return False

        self.clock = max(self.clock, node_id[0])
        parent_pos = next(i for i, n in enumerate(self._nodes) if n.node_id == after_id)
        pos = parent_pos + 1
        while pos < len(self._nodes) and self._nodes[pos].node_id > node_id:
            pos += 1

        deleted = node_id in self._pending_deletes
        if deleted:
            self._pending_deletes.discard(node_id)

        node = _Node(node_id=node_id, after_id=after_id, char=char, deleted=deleted)
        self._nodes.insert(pos, node)
        self._by_id[node_id] = node
        self._applied_ops.append({
            "type": "insert",
            "id": [node_id[0], node_id[1]],
            "after": [after_id[0], after_id[1]],
            "char": char,
        })
        if deleted:
            self._applied_ops.append({"type": "delete", "target": [node_id[0], node_id[1]]})
        return True

    def _flush_pending(self) -> None:
        progressed = True
        while progressed and self._pending_inserts:
            progressed = False
            remaining: list[dict[str, Any]] = []
            for op in self._pending_inserts:
                nid = (int(op["id"][0]), str(op["id"][1]))
                aid = (int(op["after"][0]), str(op["after"][1]))
                if nid in self._by_id:
                    continue
                if aid in self._by_id:
                    self._insert_node(nid, aid, str(op["char"]))
                    progressed = True
                else:
                    remaining.append(op)
            self._pending_inserts = remaining

    def apply_op(self, op: dict[str, Any]) -> bool:
        kind = op.get("type")
        if kind == "insert":
            nid = (int(op["id"][0]), str(op["id"][1]))
            aid = (int(op["after"][0]), str(op["after"][1]))
            ch = str(op["char"])
            if nid in self._by_id:
                return False
            if aid not in self._by_id:
                self._pending_inserts.append(dict(op))
                return False
            ok = self._insert_node(nid, aid, ch)
            if ok:
                self._flush_pending()
            return ok
        if kind == "delete":
            tid = (int(op["target"][0]), str(op["target"][1]))
            node = self._by_id.get(tid)
            if node is None:
                self._pending_deletes.add(tid)
                return False
            if node.deleted:
                return False
            node.deleted = True
            self._applied_ops.append({"type": "delete", "target": [tid[0], tid[1]]})
            return True
        raise ValueError(f"Unknown op type: {kind!r}")

    def text(self) -> str:
        return "".join(n.char for n in self._nodes if not n.deleted)

    def export_ops(self) -> list[dict[str, Any]]:
        return [dict(op) for op in self._applied_ops]
