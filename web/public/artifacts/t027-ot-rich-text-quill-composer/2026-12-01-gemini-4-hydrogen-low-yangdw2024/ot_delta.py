from __future__ import annotations

import sys
from typing import Any


def compose_attrs(
    a: dict[str, Any] | None,
    b: dict[str, Any] | None,
    keep_null: bool = False,
) -> dict[str, Any] | None:
    res: dict[str, Any] = dict(a) if a else {}
    if b:
        res.update(b)
    if not keep_null:
        res = {k: v for k, v in res.items() if v is not None}
    return res if res else None


def transform_attrs(
    a: dict[str, Any] | None,
    b: dict[str, Any] | None,
    priority: bool = False,
) -> dict[str, Any] | None:
    if not b:
        return None
    if not priority or not a:
        return dict(b)
    res = {k: v for k, v in b.items() if k not in a}
    return res if res else None


def invert_attrs(
    attr: dict[str, Any] | None,
    base: dict[str, Any] | None,
) -> dict[str, Any] | None:
    attr = attr or {}
    base = base or {}
    inv: dict[str, Any] = {}
    for k, v in base.items():
        if k in attr and attr[k] != v:
            inv[k] = v
    for k, v in attr.items():
        if k not in base and v is not None:
            inv[k] = None
    return inv if inv else None


def _op_length(op: dict[str, Any]) -> int:
    if "insert" in op:
        return len(op["insert"])
    if "retain" in op:
        return op["retain"]
    return op["delete"]


def _validate_and_copy_op(op: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(op, dict):
        raise ValueError("Operation must be a dict")

    primary_keys = [k for k in ("insert", "retain", "delete") if k in op]
    if len(primary_keys) != 1:
        raise ValueError("Operation must contain exactly one of 'insert', 'retain', or 'delete'")

    kind = primary_keys[0]
    allowed_keys = {kind, "attributes"}
    if not set(op.keys()).issubset(allowed_keys):
        raise ValueError(f"Operation contains invalid keys: {set(op.keys()) - allowed_keys}")

    attrs = op.get("attributes")
    if attrs is not None:
        if kind == "delete":
            raise ValueError("'attributes' is disallowed on 'delete' operations")
        if not isinstance(attrs, dict):
            raise ValueError("'attributes' must be a dict")

    if kind == "insert":
        val = op["insert"]
        if not isinstance(val, str):
            raise ValueError("'insert' value must be a str")
        out: dict[str, Any] = {"insert": val}
        if attrs is not None:
            cleaned = {k: v for k, v in attrs.items() if v is not None}
            if cleaned:
                out["attributes"] = cleaned
        return out

    if kind == "retain":
        val = op["retain"]
        if not isinstance(val, int) or isinstance(val, bool) or val < 0:
            raise ValueError("'retain' value must be a non-negative int")
        out = {"retain": val}
        if attrs is not None and attrs:
            out["attributes"] = dict(attrs)
        return out

    val = op["delete"]
    if not isinstance(val, int) or isinstance(val, bool) or val < 0:
        raise ValueError("'delete' value must be a non-negative int")
    return {"delete": val}


class _OpIterator:
    def __init__(self, ops: list[dict[str, Any]]) -> None:
        self.ops = ops
        self.index = 0
        self.offset = 0

    def has_next(self) -> bool:
        return self.index < len(self.ops)

    def peek_type(self) -> str:
        if self.index >= len(self.ops):
            return "retain"
        op = self.ops[self.index]
        if "insert" in op:
            return "insert"
        if "delete" in op:
            return "delete"
        return "retain"

    def peek_length(self) -> int:
        if self.index >= len(self.ops):
            return sys.maxsize
        return _op_length(self.ops[self.index]) - self.offset

    def next(self, length: int | None = None) -> dict[str, Any]:
        if self.index >= len(self.ops):
            return {"retain": sys.maxsize if length is None else length}

        op = self.ops[self.index]
        op_len = _op_length(op)
        remaining = op_len - self.offset

        if length is None or length >= remaining:
            take = remaining
            old_offset = self.offset
            self.index += 1
            self.offset = 0
        else:
            take = length
            old_offset = self.offset
            self.offset += take

        if "insert" in op:
            res: dict[str, Any] = {"insert": op["insert"][old_offset : old_offset + take]}
            if "attributes" in op:
                res["attributes"] = dict(op["attributes"])
            return res
        if "retain" in op:
            res = {"retain": take}
            if "attributes" in op:
                res["attributes"] = dict(op["attributes"])
            return res
        return {"delete": take}


class Delta:
    ops: list[dict[str, Any]]

    def __init__(self, ops: list[dict[str, Any]] | None = None) -> None:
        self.ops = []
        if ops is not None:
            for op in ops:
                self._push(_validate_and_copy_op(op))
            self.chop()

    def _push(self, op: dict[str, Any]) -> None:
        if _op_length(op) == 0:
            return

        if "insert" in op and self.ops and "delete" in self.ops[-1]:
            last_delete = self.ops.pop()
            self._push(op)
            self._push(last_delete)
            return

        if self.ops:
            last = self.ops[-1]
            if "insert" in op and "insert" in last and op.get("attributes") == last.get("attributes"):
                last["insert"] += op["insert"]
                return
            if "delete" in op and "delete" in last:
                last["delete"] += op["delete"]
                return
            if "retain" in op and "retain" in last and op.get("attributes") == last.get("attributes"):
                last["retain"] += op["retain"]
                return

        self.ops.append(op)

    def insert(self, text: str, attrs: dict[str, Any] | None = None) -> Delta:
        raw: dict[str, Any] = {"insert": text}
        if attrs is not None:
            raw["attributes"] = attrs
        self._push(_validate_and_copy_op(raw))
        return self

    def retain(self, n: int, attrs: dict[str, Any] | None = None) -> Delta:
        raw: dict[str, Any] = {"retain": n}
        if attrs is not None:
            raw["attributes"] = attrs
        self._push(_validate_and_copy_op(raw))
        return self

    def delete(self, n: int) -> Delta:
        self._push(_validate_and_copy_op({"delete": n}))
        return self

    def chop(self) -> Delta:
        if self.ops and "retain" in self.ops[-1] and "attributes" not in self.ops[-1]:
            self.ops.pop()
        return self

    def length(self) -> int:
        return sum(_op_length(op) for op in self.ops)

    def _consumed_length(self) -> int:
        return sum(op["retain"] if "retain" in op else op["delete"] for op in self.ops if "insert" not in op)

    def apply(self, doc: Delta) -> Delta:
        if not isinstance(doc, Delta):
            raise ValueError("doc must be a Delta")
        for op in doc.ops:
            if "insert" not in op:
                raise ValueError("doc must contain only 'insert' operations")
        if self._consumed_length() > doc.length():
            raise ValueError("Delta consumed length exceeds document length")
        return doc.compose(self)

    def compose(self, other: Delta) -> Delta:
        iter_a = _OpIterator(self.ops)
        iter_b = _OpIterator(other.ops)
        res = Delta()

        while iter_a.has_next() or iter_b.has_next():
            if iter_b.peek_type() == "insert":
                res._push(iter_b.next())
            elif iter_a.peek_type() == "delete":
                res._push(iter_a.next())
            else:
                length = min(iter_a.peek_length(), iter_b.peek_length())
                op_a = iter_a.next(length)
                op_b = iter_b.next(length)

                if "retain" in op_b:
                    if "retain" in op_a:
                        attrs = compose_attrs(op_a.get("attributes"), op_b.get("attributes"), keep_null=True)
                        res.retain(length, attrs)
                    else:
                        attrs = compose_attrs(op_a.get("attributes"), op_b.get("attributes"), keep_null=False)
                        res.insert(op_a["insert"], attrs)
                else:
                    if "retain" in op_a:
                        res.delete(length)

        return res.chop()

    def transform(self, other: Delta, priority: bool = False) -> Delta:
        iter_a = _OpIterator(self.ops)
        iter_b = _OpIterator(other.ops)
        res = Delta()

        while iter_a.has_next() or iter_b.has_next():
            if iter_a.peek_type() == "insert" and (priority or iter_b.peek_type() != "insert"):
                res.retain(len(iter_a.next()["insert"]))
            elif iter_b.peek_type() == "insert":
                res._push(iter_b.next())
            else:
                length = min(iter_a.peek_length(), iter_b.peek_length())
                op_a = iter_a.next(length)
                op_b = iter_b.next(length)

                if "delete" in op_a:
                    continue
                if "delete" in op_b:
                    res.delete(length)
                else:
                    attrs = transform_attrs(op_a.get("attributes"), op_b.get("attributes"), priority)
                    res.retain(length, attrs)

        return res.chop()

    def transform_position(self, index: int, priority: bool = False) -> int:
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            raise ValueError("index must be a non-negative int")

        iter_a = _OpIterator(self.ops)
        offset = 0
        while iter_a.has_next() and offset <= index:
            kind = iter_a.peek_type()
            if kind == "delete":
                length = iter_a.peek_length()
                iter_a.next()
                index -= min(length, index - offset)
            elif kind == "insert":
                if offset < index or priority:
                    length = len(iter_a.next()["insert"])
                    index += length
                    offset += length
                else:
                    break
            else:
                length = iter_a.peek_length()
                iter_a.next()
                offset += length

        return index

    def invert(self, base_doc: Delta) -> Delta:
        if not isinstance(base_doc, Delta):
            raise ValueError("base_doc must be a Delta")
        for op in base_doc.ops:
            if "insert" not in op:
                raise ValueError("base_doc must contain only 'insert' operations")
        if self._consumed_length() > base_doc.length():
            raise ValueError("Delta consumed length exceeds base_doc length")

        res = Delta()
        base_iter = _OpIterator(base_doc.ops)

        for op in self.ops:
            if "insert" in op:
                res.delete(len(op["insert"]))
            elif "retain" in op:
                length = op["retain"]
                while length > 0:
                    base_op = base_iter.next(length)
                    chunk_len = len(base_op["insert"])
                    attrs = invert_attrs(op.get("attributes"), base_op.get("attributes"))
                    res.retain(chunk_len, attrs)
                    length -= chunk_len
            else:
                length = op["delete"]
                while length > 0:
                    base_op = base_iter.next(length)
                    chunk_len = len(base_op["insert"])
                    res.insert(base_op["insert"], base_op.get("attributes"))
                    length -= chunk_len

        return res.chop()

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Delta) and self.ops == other.ops
