"""Complete implementation of BenchCraft T-009 (RGA Text CRDT)."""
from __future__ import annotations

from typing import Any


class Node:
    __slots__ = ("clock", "site_id", "char", "tombstone", "next")

    def __init__(self, clock: int, site_id: str, char: str, tombstone: bool = False):
        self.clock = clock
        self.site_id = site_id
        self.char = char
        self.tombstone = tombstone
        self.next: Node | None = None

    @property
    def id_tuple(self) -> tuple[int, str]:
        return (self.clock, self.site_id)


class RGAText:
    def __init__(self, site_id: str) -> None:
        self.site_id = site_id
        self.clock = 0
        # Virtual head node: HEAD = (0, "")
        self.head = Node(0, "", "")
        
        # Maps (clock, site_id) -> Node for fast lookup
        self.nodes: dict[tuple[int, str], Node] = {self.head.id_tuple: self.head}
        
        # Track all applied/known operations for export_ops
        self.ops: list[dict[str, Any]] = []
        
        # Buffers for causal dependency: key is parent/target ID tuple, value is list of ops
        self.insert_buffer: dict[tuple[int, str], list[dict[str, Any]]] = {}
        self.delete_buffer: dict[tuple[int, str], list[dict[str, Any]]] = {}
        
        # Set of applied operation identifiers to ensure idempotency
        self.applied_inserts: set[tuple[int, str]] = set()
        self.applied_deletes: set[tuple[int, str]] = set()

    def _get_visible_node_at(self, index: int) -> Node:
        curr = self.head.next
        visible_count = 0
        while curr is not None:
            if not curr.tombstone:
                if visible_count == index:
                    return curr
                visible_count += 1
            curr = curr.next
        raise IndexError("Index out of range")

    def local_insert(self, index: int, char: str) -> dict[str, Any]:
        if not isinstance(char, str) or len(char) != 1:
            raise ValueError("char must be a single character")
        
        visible_len = sum(1 for _, n in self._iter_all() if not n.tombstone)
        if index < 0 or index > visible_len:
            raise IndexError("Index out of range")

        if index == 0:
            after_node = self.head
        else:
            after_node = self._get_visible_node_at(index - 1)

        self.clock += 1
        op = {
            "type": "insert",
            "id": [self.clock, self.site_id],
            "after": [after_node.clock, after_node.site_id],
            "char": char,
        }
        
        success = self.apply_op(op)
        assert success, "Local insert should always succeed immediately"
        return op

    def local_delete(self, index: int) -> dict[str, Any]:
        visible_len = sum(1 for _, n in self._iter_all() if not n.tombstone)
        if index < 0 or index >= visible_len:
            raise IndexError("Index out of range")

        target_node = self._get_visible_node_at(index)
        op = {
            "type": "delete",
            "target": [target_node.clock, target_node.site_id],
        }
        
        success = self.apply_op(op)
        assert success, "Local delete should always succeed immediately"
        return op

    def apply_op(self, op: dict[str, Any]) -> bool:
        op_type = op["type"]
        if op_type == "insert":
            clock, site_id = op["id"]
            nid = (clock, site_id)
            if nid in self.applied_inserts:
                return False
            
            p_clock, p_site_id = op["after"]
            pid = (p_clock, p_site_id)
            
            if pid not in self.nodes:
                self.insert_buffer.setdefault(pid, []).append(op)
                return False
            
            # Update clock
            self.clock = max(self.clock, clock)
            
            # Insert into linked list according to RGA rules
            new_node = Node(clock, site_id, op["char"])
            self.nodes[nid] = new_node
            self.applied_inserts.nid = nid if hasattr(self.applied_inserts, "nid") else None # type: ignore
            self.applied_inserts.add(nid)
            self.ops.append(op)
            
            # Find position: start after 'pid' node, traverse right while current node.id > new_node.id
            after_node = self.nodes[pid]
            curr = after_node.next
            prev = after_node
            
            new_id_tuple = new_node.id_tuple
            while curr is not None and curr.id_tuple > new_id_tuple:
                prev = curr
                curr = curr.next
                
            new_node.next = curr
            prev.next = new_node
            
            # Process any buffered inserts waiting for this new node
            self._flush_buffers(nid)
            return True

        elif op_type == "delete":
            t_clock, t_site_id = op["target"]
            tid = (t_clock, t_site_id)
            
            if tid in self.applied_deletes:
                return False
                
            if tid not in self.nodes:
                self.delete_buffer.setdefault(tid, []).append(op)
                return False
                
            target_node = self.nodes[tid]
            target_node.tombstone = True
            self.applied_deletes.add(tid)
            self.ops.append(op)
            
            return True
            
        return False

    def _flush_buffers(self, node_id: tuple[int, str]) -> None:
        # Flush pending inserts
        if node_id in self.insert_buffer:
            pending_inserts = self.insert_buffer.pop(node_id)
            for op in pending_inserts:
                self.apply_op(op)
                
        # Flush pending deletes
        if node_id in self.delete_buffer:
            pending_deletes = self.delete_buffer.pop(node_id)
            for op in pending_deletes:
                self.apply_op(op)

    def _iter_all(self):
        curr = self.head.next
        while curr is not None:
            yield curr.id_tuple, curr
            curr = curr.next

    def text(self) -> str:
        chars = []
        curr = self.head.next
        while curr is not None:
            if not curr.tombstone:
                chars.append(curr.char)
            curr = curr.next
        return "".join(chars)

    def export_ops(self) -> list[dict[str, Any]]:
        return list(self.ops)
