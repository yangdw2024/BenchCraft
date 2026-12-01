"""RGA (Replicated Growable Array) Text CRDT implementation."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

NodeId = tuple[int, str]
HEAD_ID: NodeId = (0, "")


@dataclass
class _Node:
    id: NodeId
    char: str
    deleted: bool = False


class RGAText:
    def __init__(self, site_id: str) -> None:
        self.site_id = site_id
        self.clock: int = 0
        self._nodes: list[_Node] = [_Node(id=HEAD_ID, char="", deleted=False)]
        self._node_map: dict[NodeId, _Node] = {HEAD_ID: self._nodes[0]}
        self._pending: list[dict[str, Any]] = []
        self._ops: list[dict[str, Any]] = []

    def _visible_nodes(self) -> list[_Node]:
        return [n for n in self._nodes[1:] if not n.deleted]

    def local_insert(self, index: int, char: str) -> dict[str, Any]:
        if not isinstance(char, str) or len(char) != 1:
            raise ValueError("char must be a single-character string")

        visible = self._visible_nodes()
        if index < 0 or index > len(visible):
            raise IndexError("insert index out of range")

        self.clock += 1
        new_id: NodeId = (self.clock, self.site_id)
        after_id: NodeId = HEAD_ID if index == 0 else visible[index - 1].id

        op: dict[str, Any] = {
            "type": "insert",
            "id": [new_id[0], new_id[1]],
            "after": [after_id[0], after_id[1]],
            "char": char,
        }
        self._apply_insert(new_id, after_id, char, op)
        return op

    def local_delete(self, index: int) -> dict[str, Any]:
        visible = self._visible_nodes()
        if index < 0 or index >= len(visible):
            raise IndexError("delete index out of range")

        target_node = visible[index]
        op: dict[str, Any] = {
            "type": "delete",
            "target": [target_node.id[0], target_node.id[1]],
        }
        self._apply_delete(target_node.id, op)
        return op

    def apply_op(self, op: dict[str, Any]) -> bool:
        op_type = op.get("type")
        if op_type == "insert":
            raw_id = op["id"]
            node_id: NodeId = (int(raw_id[0]), str(raw_id[1]))
            self.clock = max(self.clock, node_id[0])

            if node_id in self._node_map:
                return False

            raw_after = op["after"]
            after_id: NodeId = (int(raw_after[0]), str(raw_after[1]))
            if after_id not in self._node_map:
                self._pending.append(op)
                return False

            self._apply_insert(node_id, after_id, str(op["char"]), op)
            self._flush_pending()
            return True

        if op_type == "delete":
            raw_target = op["target"]
            target_id: NodeId = (int(raw_target[0]), str(raw_target[1]))
            node = self._node_map.get(target_id)
            if node is None:
                self._pending.append(op)
                return False
            if node.deleted:
                return False

            self._apply_delete(target_id, op)
            return True

        raise ValueError(f"Unknown operation type: {op_type!r}")

    def _apply_insert(
        self, node_id: NodeId, after_id: NodeId, char: str, op: dict[str, Any]
    ) -> None:
        after_node = self._node_map[after_id]
        after_idx = self._nodes.index(after_node)

        insert_idx = after_idx + 1
        while insert_idx < len(self._nodes) and self._nodes[insert_idx].id > node_id:
            insert_idx += 1

        new_node = _Node(id=node_id, char=char, deleted=False)
        self._nodes.insert(insert_idx, new_node)
        self._node_map[node_id] = new_node
        self._ops.append(dict(op))

    def _apply_delete(self, target_id: NodeId, op: dict[str, Any]) -> None:
        node = self._node_map[target_id]
        if not node.deleted:
            node.deleted = True
            self._ops.append(dict(op))

    def _flush_pending(self) -> None:
        while self._pending:
            progressed = False
            remaining: list[dict[str, Any]] = []
            for op in self._pending:
                op_type = op.get("type")
                if op_type == "insert":
                    raw_id = op["id"]
                    node_id: NodeId = (int(raw_id[0]), str(raw_id[1]))
                    if node_id in self._node_map:
                        continue
                    raw_after = op["after"]
                    after_id: NodeId = (int(raw_after[0]), str(raw_after[1]))
                    if after_id in self._node_map:
                        self._apply_insert(node_id, after_id, str(op["char"]), op)
                        progressed = True
                    else:
                        remaining.append(op)
                elif op_type == "delete":
                    raw_target = op["target"]
                    target_id: NodeId = (int(raw_target[0]), str(raw_target[1]))
                    node = self._node_map.get(target_id)
                    if node is not None:
                        if not node.deleted:
                            self._apply_delete(target_id, op)
                            progressed = True
                    else:
                        remaining.append(op)
            self._pending = remaining
            if not progressed:
                break

    def text(self) -> str:
        return "".join(n.char for n in self._nodes[1:] if not n.deleted)

    def export_ops(self) -> list[dict[str, Any]]:
        return [dict(op) for op in self._ops]
