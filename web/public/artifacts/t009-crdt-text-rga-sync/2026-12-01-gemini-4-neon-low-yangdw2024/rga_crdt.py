"""Zero-dependency distributed collaborative text CRDT (RGA)."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any

NodeId = tuple[int, str]
HEAD_ID: NodeId = (0, "")


@dataclass(slots=True)
class _Node:
    node_id: NodeId
    char: str
    deleted: bool = False


class RGAText:
    """Replicated Growable Array (RGA) CRDT for collaborative text editing."""

    def __init__(self, site_id: str) -> None:
        self.site_id: str = site_id
        self.clock: int = 0

        head = _Node(node_id=HEAD_ID, char="", deleted=True)
        self._list: list[_Node] = [head]
        self._nodes: dict[NodeId, _Node] = {HEAD_ID: head}

        # Causal buffering for out-of-order operations
        # _pending_inserts[after_id][op_id] = char
        self._pending_inserts: dict[NodeId, dict[NodeId, str]] = {}
        self._pending_deletes: set[NodeId] = set()

        # Causally ordered log of applied operations
        self._applied_ops: list[dict[str, Any]] = []

    def _find_after_id_for_insert(self, index: int) -> NodeId:
        if index < 0:
            raise IndexError(f"Insert index out of range: {index}")
        if index == 0:
            return HEAD_ID

        visible_count = 0
        for node in self._list[1:]:
            if not node.deleted:
                visible_count += 1
                if visible_count == index:
                    return node.node_id

        raise IndexError(f"Insert index out of range: {index}")

    def _find_target_id_for_delete(self, index: int) -> NodeId:
        if index < 0:
            raise IndexError(f"Delete index out of range: {index}")

        visible_count = 0
        for node in self._list[1:]:
            if not node.deleted:
                if visible_count == index:
                    return node.node_id
                visible_count += 1

        raise IndexError(f"Delete index out of range: {index}")

    def _insert_node(self, op_id: NodeId, after_id: NodeId, char: str) -> None:
        self.clock = max(self.clock, op_id[0])

        after_node = self._nodes[after_id]
        pos = self._list.index(after_node) + 1
        while pos < len(self._list) and self._list[pos].node_id > op_id:
            pos += 1

        new_node = _Node(node_id=op_id, char=char, deleted=False)
        self._list.insert(pos, new_node)
        self._nodes[op_id] = new_node
        self._applied_ops.append(
            {
                "type": "insert",
                "id": [op_id[0], op_id[1]],
                "after": [after_id[0], after_id[1]],
                "char": char,
            }
        )

    def _flush_pending(self, initial_id: NodeId) -> None:
        queue: deque[NodeId] = deque([initial_id])
        while queue:
            current_id = queue.popleft()

            if current_id in self._pending_deletes:
                self._pending_deletes.remove(current_id)
                node = self._nodes[current_id]
                if not node.deleted:
                    node.deleted = True
                    self._applied_ops.append(
                        {
                            "type": "delete",
                            "target": [current_id[0], current_id[1]],
                        }
                    )

            waiting_inserts = self._pending_inserts.pop(current_id, None)
            if waiting_inserts:
                for child_id, child_char in waiting_inserts.items():
                    if child_id not in self._nodes:
                        self._insert_node(child_id, current_id, child_char)
                        queue.append(child_id)

    def local_insert(self, index: int, char: str) -> dict[str, Any]:
        if not isinstance(char, str) or len(char) != 1:
            raise ValueError("char must be a single-character string")

        after_id = self._find_after_id_for_insert(index)
        self.clock += 1
        op: dict[str, Any] = {
            "type": "insert",
            "id": [self.clock, self.site_id],
            "after": [after_id[0], after_id[1]],
            "char": char,
        }
        self.apply_op(op)
        return op

    def local_delete(self, index: int) -> dict[str, Any]:
        target_id = self._find_target_id_for_delete(index)
        op: dict[str, Any] = {
            "type": "delete",
            "target": [target_id[0], target_id[1]],
        }
        self.apply_op(op)
        return op

    def apply_op(self, op: dict[str, Any]) -> bool:
        op_type = op.get("type")

        if op_type == "insert":
            raw_id = op["id"]
            raw_after = op["after"]
            char = op["char"]
            if not isinstance(char, str) or len(char) != 1:
                raise ValueError("char must be a single-character string")

            op_id: NodeId = (int(raw_id[0]), str(raw_id[1]))
            after_id: NodeId = (int(raw_after[0]), str(raw_after[1]))

            if op_id in self._nodes:
                return False

            if after_id not in self._nodes:
                bucket = self._pending_inserts.setdefault(after_id, {})
                bucket.setdefault(op_id, char)
                return False

            self._insert_node(op_id, after_id, char)
            self._flush_pending(op_id)
            return True

        if op_type == "delete":
            raw_target = op["target"]
            target_id: NodeId = (int(raw_target[0]), str(raw_target[1]))

            if target_id == HEAD_ID:
                return False

            node = self._nodes.get(target_id)
            if node is None:
                self._pending_deletes.add(target_id)
                return False

            if node.deleted:
                return False

            node.deleted = True
            self._applied_ops.append(
                {
                    "type": "delete",
                    "target": [target_id[0], target_id[1]],
                }
            )
            return True

        raise ValueError(f"Unsupported operation type: {op_type!r}")

    def text(self) -> str:
        return "".join(node.char for node in self._list[1:] if not node.deleted)

    def export_ops(self) -> list[dict[str, Any]]:
        exported: list[dict[str, Any]] = []
        for op in self._applied_ops:
            if op["type"] == "insert":
                exported.append(
                    {
                        "type": "insert",
                        "id": list(op["id"]),
                        "after": list(op["after"]),
                        "char": op["char"],
                    }
                )
            else:
                exported.append(
                    {
                        "type": "delete",
                        "target": list(op["target"]),
                    }
                )
        return exported
