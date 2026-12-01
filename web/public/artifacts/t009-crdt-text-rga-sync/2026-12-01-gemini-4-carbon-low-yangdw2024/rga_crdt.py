"""RGA (Replicated Growable Array) Text CRDT implementation."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any

NodeId = tuple[int, str]
HEAD: NodeId = (0, "")


@dataclass(slots=True)
class _RGANode:
    id: NodeId
    after: NodeId | None
    char: str
    deleted: bool = False


class RGAText:
    """Zero-dependency Replicated Growable Array (RGA) collaborative text CRDT."""

    def __init__(self, site_id: str) -> None:
        if not isinstance(site_id, str) or site_id == "":
            raise ValueError("site_id must be a non-empty string")
        self.site_id: str = site_id
        self.clock: int = 0

        head_node = _RGANode(id=HEAD, after=None, char="", deleted=True)
        # Linearized RGA sequence starting with the virtual HEAD node at index 0.
        self._seq: list[_RGANode] = [head_node]
        # Fast lookup of all applied nodes by their NodeId.
        self._nodes: dict[NodeId, _RGANode] = {HEAD: head_node}

        # Causal buffers for out-of-order operations:
        # parent_id -> dict[child_id, raw_insert_op] (deduped by child_id)
        self._pending_inserts: dict[NodeId, dict[NodeId, dict[str, Any]]] = {}
        # target_id -> True (deduped pending tombstones)
        self._pending_deletes: set[NodeId] = set()

    @staticmethod
    def _parse_node_id(raw: Any, field_name: str) -> NodeId:
        if (
            not isinstance(raw, (list, tuple))
            or len(raw) != 2
            or not isinstance(raw[0], int)
            or isinstance(raw[0], bool)
            or not isinstance(raw[1], str)
        ):
            raise ValueError(f"Invalid node id in '{field_name}': {raw!r}")
        return (raw[0], raw[1])

    def _visible_count(self) -> int:
        return sum(1 for node in self._seq[1:] if not node.deleted)

    def _find_parent_for_insert(self, visible_index: int) -> NodeId:
        """Return the NodeId immediately preceding `visible_index`."""
        if visible_index < 0:
            raise IndexError("insert index out of range")
        if visible_index == 0:
            return HEAD

        seen_visible = 0
        for node in self._seq[1:]:
            if not node.deleted:
                seen_visible += 1
                if seen_visible == visible_index:
                    return node.id
        raise IndexError("insert index out of range")

    def _find_node_at_visible_index(self, visible_index: int) -> _RGANode:
        """Return the visible _RGANode at `visible_index`."""
        if visible_index < 0:
            raise IndexError("delete index out of range")

        seen_visible = 0
        for node in self._seq[1:]:
            if not node.deleted:
                if seen_visible == visible_index:
                    return node
                seen_visible += 1
        raise IndexError("delete index out of range")

    def _integrate_insert(self, node_id: NodeId, after_id: NodeId, char: str) -> None:
        """Insert a causally ready node into the linearized RGA array.

        RGA deterministic tie-breaking rule:
        Starting right after `after_id`, scan rightward and skip any node whose
        ID is greater than `node_id`. Stop as soon as the end of the sequence is
        reached or `seq[pos].id < node_id`.

        Because every descendant of a node X has a Lamport timestamp strictly
        greater than X's timestamp (`descendant.clock > X.clock`), if `X.id > node_id`
        then `descendant.id > X.id > node_id` holds automatically. Thus scanning
        until `seq[pos].id < node_id` skips both higher-ID siblings AND their
        entire subtrees, preserving tree hierarchy without interleaving.
        """
        # Locate parent position in the linearized sequence.
        parent_idx = -1
        for idx, existing in enumerate(self._seq):
            if existing.id == after_id:
                parent_idx = idx
                break
        if parent_idx == -1:
            raise RuntimeError(f"Parent node {after_id!r} missing during integration")

        insert_pos = parent_idx + 1
        seq_len = len(self._seq)
        while insert_pos < seq_len and self._seq[insert_pos].id > node_id:
            insert_pos += 1

        new_node = _RGANode(id=node_id, after=after_id, char=char, deleted=False)
        self._seq.insert(insert_pos, new_node)
        self._nodes[node_id] = new_node

    def _flush_ready_dependents(self, newly_added_id: NodeId) -> None:
        """Cascade-apply buffered deletes and child inserts unlocked by `newly_added_id`."""
        queue: deque[NodeId] = deque([newly_added_id])

        while queue:
            current_id = queue.popleft()

            # 1. Apply pending delete targeting current_id, if any.
            if current_id in self._pending_deletes:
                self._pending_deletes.discard(current_id)
                self._nodes[current_id].deleted = True

            # 2. Apply any pending inserts waiting on current_id as `after`.
            waiting_children = self._pending_inserts.pop(current_id, None)
            if waiting_children:
                # Sort deterministically (though RGA integration is order-independent
                # once causal order is satisfied).
                for child_id in sorted(waiting_children.keys()):
                    child_op = waiting_children[child_id]
                    if child_id in self._nodes:
                        continue
                    self.clock = max(self.clock, child_id[0])
                    self._integrate_insert(child_id, current_id, child_op["char"])
                    queue.append(child_id)

    def local_insert(self, index: int, char: str) -> dict[str, Any]:
        if not isinstance(char, str) or len(char) != 1:
            raise ValueError("char must be a string of length 1")
        if not isinstance(index, int) or isinstance(index, bool):
            raise IndexError("index must be an integer")

        parent_id = self._find_parent_for_insert(index)
        self.clock += 1
        node_id: NodeId = (self.clock, self.site_id)

        self._integrate_insert(node_id, parent_id, char)
        # Flush in case an out-of-order operation referencing node_id arrived earlier
        self._flush_ready_dependents(node_id)

        return {
            "type": "insert",
            "id": [node_id[0], node_id[1]],
            "after": [parent_id[0], parent_id[1]],
            "char": char,
        }

    def local_delete(self, index: int) -> dict[str, Any]:
        if not isinstance(index, int) or isinstance(index, bool):
            raise IndexError("index must be an integer")

        target_node = self._find_node_at_visible_index(index)
        target_node.deleted = True

        return {
            "type": "delete",
            "target": [target_node.id[0], target_node.id[1]],
        }

    def apply_op(self, op: dict[str, Any]) -> bool:
        if not isinstance(op, dict) or "type" not in op:
            raise ValueError(f"Malformed operation: {op!r}")

        op_type = op["type"]

        if op_type == "insert":
            node_id = self._parse_node_id(op.get("id"), "id")
            after_id = self._parse_node_id(op.get("after"), "after")
            char = op.get("char")
            if not isinstance(char, str) or len(char) != 1:
                raise ValueError("insert op 'char' must be a 1-character string")
            if node_id == HEAD or node_id[0] <= 0 or node_id[1] == "":
                raise ValueError(f"Invalid insert node id: {node_id!r}")

            # Always advance Lamport clock upon observing a remote insert clock.
            self.clock = max(self.clock, node_id[0])

            # Idempotency: already integrated.
            if node_id in self._nodes:
                return False

            # Check causal readiness: parent `after_id` must already be integrated.
            if after_id not in self._nodes:
                bucket = self._pending_inserts.setdefault(after_id, {})
                if node_id not in bucket:
                    bucket[node_id] = {
                        "type": "insert",
                        "id": [node_id[0], node_id[1]],
                        "after": [after_id[0], after_id[1]],
                        "char": char,
                    }
                return False

            # Integrate immediately and cascade-flush any waiting dependents.
            self._integrate_insert(node_id, after_id, char)
            self._flush_ready_dependents(node_id)
            return True

        if op_type == "delete":
            target_id = self._parse_node_id(op.get("target"), "target")
            if target_id == HEAD:
                return False

            target_node = self._nodes.get(target_id)
            if target_node is None:
                # Target has not arrived yet -> buffer delete and return False.
                self._pending_deletes.add(target_id)
                return False

            # Idempotency: already deleted.
            if target_node.deleted:
                return False

            target_node.deleted = True
            return True

        raise ValueError(f"Unknown operation type: {op_type!r}")

    def text(self) -> str:
        return "".join(node.char for node in self._seq[1:] if not node.deleted)

    def export_ops(self) -> list[dict[str, Any]]:
        """Export all causally-ready operations in causal order for bootstrapping."""
        # Collect all integrated non-HEAD nodes.
        integrated_nodes = self._seq[1:]

        # Sorting integrated nodes by `id` = (clock, site_id) ascending guarantees
        # strict causal order because every child's Lamport clock is strictly greater
        # than its parent's Lamport clock (`after.clock < node.clock`), except if
        # malformed external ops violated Lamport monotonicity; topological BFS from
        # HEAD handles both standard and edge cases cleanly.
        children_map: dict[NodeId, list[_RGANode]] = {}
        for node in integrated_nodes:
            assert node.after is not None
            children_map.setdefault(node.after, []).append(node)

        ops: list[dict[str, Any]] = []
        delete_ops: list[dict[str, Any]] = []

        queue: deque[NodeId] = deque([HEAD])
        while queue:
            parent_id = queue.popleft()
            children = children_map.get(parent_id)
            if not children:
                continue
            # Sort children by ascending ID so replay is clean and deterministic.
            for child in sorted(children, key=lambda n: n.id):
                assert child.after is not None
                ops.append(
                    {
                        "type": "insert",
                        "id": [child.id[0], child.id[1]],
                        "after": [child.after[0], child.after[1]],
                        "char": child.char,
                    }
                )
                if child.deleted:
                    delete_ops.append(
                        {
                            "type": "delete",
                            "target": [child.id[0], child.id[1]],
                        }
                    )
                queue.append(child.id)

        ops.extend(delete_ops)
        return ops
