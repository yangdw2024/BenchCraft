from __future__ import annotations

import copy
import math
from typing import Any

_PRIMARY_KEYS = frozenset({"insert", "retain", "delete"})


def _op_length(op: dict[str, Any]) -> int:
    if "insert" in op:
        return len(op["insert"])
    if "retain" in op:
        return op["retain"]
    return op["delete"]


def compose_attrs(
    a: dict[str, Any] | None,
    b: dict[str, Any] | None,
    keep_null: bool = False,
) -> dict[str, Any] | None:
    result: dict[str, Any] = copy.deepcopy(a) if a else {}
    if b:
        for k, v in b.items():
            result[k] = copy.deepcopy(v)
    if not keep_null:
        result = {k: v for k, v in result.items() if v is not None}
    return result if result else None


def transform_attrs(
    a: dict[str, Any] | None,
    b: dict[str, Any] | None,
    priority: bool = False,
) -> dict[str, Any] | None:
    if not b:
        return None
    if not priority or not a:
        return copy.deepcopy(b)
    result = {k: copy.deepcopy(v) for k, v in b.items() if k not in a}
    return result if result else None


def invert_attrs(
    attr: dict[str, Any] | None,
    base: dict[str, Any] | None,
) -> dict[str, Any] | None:
    attr_map = attr or {}
    base_map = base or {}
    inv: dict[str, Any] = {}
    for k, v in base_map.items():
        if k in attr_map and attr_map[k] != v:
            inv[k] = copy.deepcopy(v)
    for k, v in attr_map.items():
        if k not in base_map and v is not None:
            inv[k] = None
    return inv if inv else None


class _OpIterator:
    __slots__ = ("ops", "index", "offset")

    def __init__(self, ops: list[dict[str, Any]]) -> None:
        self.ops = ops
        self.index = 0
        self.offset = 0

    def has_next(self) -> bool:
        return self.index < len(self.ops)

    def peek_type(self) -> str:
        if self.index < len(self.ops):
            op = self.ops[self.index]
            if "insert" in op:
                return "insert"
            if "delete" in op:
                return "delete"
            return "retain"
        return "retain"

    def peek_length(self) -> int | float:
        if self.index < len(self.ops):
            return _op_length(self.ops[self.index]) - self.offset
        return math.inf

    def next(self, length: int | float | None = None) -> dict[str, Any]:
        if self.index >= len(self.ops):
            if length is None or math.isinf(length):
                return {"retain": 0}
            return {"retain": int(length)}

        next_op = self.ops[self.index]
        offset = self.offset
        op_len = _op_length(next_op)
        remaining = op_len - offset

        if length is None or length >= remaining:
            take = remaining
            self.index += 1
            self.offset = 0
        else:
            take = int(length)
            self.offset += take

        if "delete" in next_op:
            return {"delete": take}

        result: dict[str, Any] = {}
        if "attributes" in next_op:
            result["attributes"] = copy.deepcopy(next_op["attributes"])
        if "retain" in next_op:
            result["retain"] = take
        else:
            result["insert"] = next_op["insert"][offset : offset + take]
        return result


class Delta:
    ops: list[dict[str, Any]]

    def __init__(self, ops: list[dict[str, Any]] | None = None) -> None:
        self.ops = []
        if ops is not None:
            if not isinstance(ops, list):
                raise ValueError("ops must be a list of operation dicts")
            for op in ops:
                self._push(self._validate_op(op))
            self.chop()

    @staticmethod
    def _validate_op(op: Any) -> dict[str, Any]:
        if not isinstance(op, dict):
            raise ValueError("Operation must be a dict")

        primary_keys = [k for k in op if k in _PRIMARY_KEYS]
        if len(primary_keys) != 1:
            raise ValueError(
                "Operation must contain exactly one of 'insert', 'retain', or 'delete'"
            )
        primary = primary_keys[0]

        for k in op:
            if k != primary and k != "attributes":
                raise ValueError(f"Unknown operation key: {k!r}")

        val = op[primary]
        attrs = op.get("attributes")

        if attrs is not None and not isinstance(attrs, dict):
            raise ValueError("'attributes' must be a dict or None")

        if primary == "insert":
            if not isinstance(val, str):
                raise ValueError("'insert' value must be a str")
            out: dict[str, Any] = {"insert": val}
            if attrs is not None:
                cleaned = {
                    k: copy.deepcopy(v) for k, v in attrs.items() if v is not None
                }
                if cleaned:
                    out["attributes"] = cleaned
            return out

        if not isinstance(val, int) or isinstance(val, bool) or val < 0:
            raise ValueError(f"'{primary}' value must be a non-negative int")

        if primary == "delete":
            if attrs is not None:
                raise ValueError("'attributes' is not allowed on 'delete' operations")
            return {"delete": val}

        # primary == "retain"
        out = {"retain": val}
        if attrs:
            out["attributes"] = copy.deepcopy(attrs)
        return out

    def _push(self, new_op: dict[str, Any]) -> Delta:
        if _op_length(new_op) == 0:
            return self

        if not self.ops:
            self.ops.append(new_op)
            return self

        last_op = self.ops[-1]

        if "delete" in new_op and "delete" in last_op:
            last_op["delete"] += new_op["delete"]
            return self

        if "insert" in new_op and "delete" in last_op:
            deleted = self.ops.pop()
            self._push(new_op)
            self.ops.append(deleted)
            return self

        if "insert" in new_op and "insert" in last_op:
            if new_op.get("attributes") == last_op.get("attributes"):
                last_op["insert"] += new_op["insert"]
                return self

        if "retain" in new_op and "retain" in last_op:
            if new_op.get("attributes") == last_op.get("attributes"):
                last_op["retain"] += new_op["retain"]
                return self

        self.ops.append(new_op)
        return self

    def insert(self, text: str, attrs: dict[str, Any] | None = None) -> Delta:
        op: dict[str, Any] = {"insert": text}
        if attrs is not None:
            op["attributes"] = attrs
        return self._push(self._validate_op(op))

    def retain(self, n: int, attrs: dict[str, Any] | None = None) -> Delta:
        op: dict[str, Any] = {"retain": n}
        if attrs is not None:
            op["attributes"] = attrs
        return self._push(self._validate_op(op))

    def delete(self, n: int) -> Delta:
        return self._push(self._validate_op({"delete": n}))

    def chop(self) -> Delta:
        while self.ops and "retain" in self.ops[-1] and "attributes" not in self.ops[-1]:
            self.ops.pop()
        return self

    def length(self) -> int:
        return sum(_op_length(op) for op in self.ops)

    def _consumed_length(self) -> int:
        total = 0
        for op in self.ops:
            if "retain" in op:
                total += op["retain"]
            elif "delete" in op:
                total += op["delete"]
        return total

    def _validate_base_doc(self, doc: Delta) -> None:
        if not isinstance(doc, Delta):
            raise ValueError("Document must be a Delta")
        for op in doc.ops:
            if "insert" not in op:
                raise ValueError("Document Delta must contain only 'insert' operations")
        if self._consumed_length() > doc.length():
            raise ValueError("Delta consumed length exceeds document length")

    def apply(self, doc: Delta) -> Delta:
        self._validate_base_doc(doc)
        return doc.compose(self)

    def compose(self, other: Delta) -> Delta:
        if not isinstance(other, Delta):
            raise ValueError("other must be a Delta")
        this_iter = _OpIterator(self.ops)
        other_iter = _OpIterator(other.ops)
        delta = Delta()

        while this_iter.has_next() or other_iter.has_next():
            if other_iter.peek_type() == "insert":
                delta._push(other_iter.next())
            elif this_iter.peek_type() == "delete":
                delta._push(this_iter.next())
            else:
                length = min(this_iter.peek_length(), other_iter.peek_length())
                this_op = this_iter.next(length)
                other_op = other_iter.next(length)
                if "retain" in other_op:
                    new_op: dict[str, Any] = {}
                    if "retain" in this_op:
                        new_op["retain"] = int(length)
                    else:
                        new_op["insert"] = this_op["insert"]
                    attrs = compose_attrs(
                        this_op.get("attributes"),
                        other_op.get("attributes"),
                        keep_null="retain" in this_op,
                    )
                    if attrs is not None:
                        new_op["attributes"] = attrs
                    delta._push(new_op)
                elif "retain" in this_op:
                    delta._push({"delete": int(length)})

        return delta.chop()

    def transform(self, other: Delta, priority: bool = False) -> Delta:
        if not isinstance(other, Delta):
            raise ValueError("other must be a Delta")
        this_iter = _OpIterator(self.ops)
        other_iter = _OpIterator(other.ops)
        delta = Delta()

        while this_iter.has_next() or other_iter.has_next():
            if this_iter.peek_type() == "insert" and (
                priority or other_iter.peek_type() != "insert"
            ):
                delta.retain(_op_length(this_iter.next()))
            elif other_iter.peek_type() == "insert":
                delta._push(other_iter.next())
            else:
                length = min(this_iter.peek_length(), other_iter.peek_length())
                this_op = this_iter.next(length)
                other_op = other_iter.next(length)
                if "delete" in this_op:
                    continue
                if "delete" in other_op:
                    delta.delete(int(length))
                else:
                    attrs = transform_attrs(
                        this_op.get("attributes"),
                        other_op.get("attributes"),
                        priority,
                    )
                    delta.retain(int(length), attrs)

        return delta.chop()

    def transform_position(self, index: int, priority: bool = False) -> int:
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            raise ValueError("index must be a non-negative int")
        this_iter = _OpIterator(self.ops)
        offset = 0
        while this_iter.has_next() and offset <= index:
            length = int(this_iter.peek_length())
            next_type = this_iter.peek_type()
            this_iter.next()
            if next_type == "delete":
                index -= min(length, index - offset)
                continue
            if next_type == "insert" and (offset < index or priority):
                index += length
            offset += length
        return index

    def invert(self, base_doc: Delta) -> Delta:
        self._validate_base_doc(base_doc)
        inverted = Delta()
        base_iter = _OpIterator(base_doc.ops)

        for op in self.ops:
            if "insert" in op:
                inverted.delete(len(op["insert"]))
            elif "retain" in op and "attributes" not in op:
                length = op["retain"]
                inverted.retain(length)
                remaining = length
                while remaining > 0:
                    base_op = base_iter.next(remaining)
                    remaining -= len(base_op["insert"])
            elif "delete" in op:
                remaining = op["delete"]
                while remaining > 0:
                    base_op = base_iter.next(remaining)
                    inverted._push(base_op)
                    remaining -= len(base_op["insert"])
            else:
                remaining = op["retain"]
                attrs = op["attributes"]
                while remaining > 0:
                    base_op = base_iter.next(remaining)
                    seg_len = len(base_op["insert"])
                    inv_attrs = invert_attrs(attrs, base_op.get("attributes"))
                    inverted.retain(seg_len, inv_attrs)
                    remaining -= seg_len

        return inverted.chop()

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Delta) and self.ops == other.ops

    def __repr__(self) -> str:
        return f"Delta({self.ops!r})"
