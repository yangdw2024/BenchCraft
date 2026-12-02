"""Zero-dependency Quill-Delta Rich-Text Operational Transformation (OT) engine."""
from __future__ import annotations

import copy
from typing import Any


def _is_valid_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def compose_attrs(
    a: dict[str, Any] | None,
    b: dict[str, Any] | None,
    keep_null: bool = False,
) -> dict[str, Any] | None:
    """Compose attribute patch a followed by b."""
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
    """Transform attribute patch b against concurrent attribute patch a."""
    if not b:
        return None
    if not a or not priority:
        return copy.deepcopy(b)
    result = {k: copy.deepcopy(v) for k, v in b.items() if k not in a}
    return result if result else None


def invert_attrs(
    attr: dict[str, Any] | None,
    base: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Compute minimal attribute patch restoring base after attr was applied."""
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


def _op_type(op: dict[str, Any]) -> str:
    if "insert" in op:
        return "insert"
    if "retain" in op:
        return "retain"
    if "delete" in op:
        return "delete"
    raise ValueError(f"Invalid operation: {op!r}")


def _op_length(op: dict[str, Any]) -> int:
    if "insert" in op:
        return len(op["insert"])
    if "retain" in op:
        return op["retain"]
    if "delete" in op:
        return op["delete"]
    raise ValueError(f"Invalid operation: {op!r}")


def _validate_and_normalize_op(op: Any) -> dict[str, Any] | None:
    if not isinstance(op, dict):
        raise ValueError(f"Operation must be a dict, got {type(op).__name__}")
    primary_keys = [k for k in ("insert", "retain", "delete") if k in op]
    if len(primary_keys) != 1:
        raise ValueError(f"Operation must have exactly one of insert/retain/delete: {op!r}")
    kind = primary_keys[0]
    allowed_keys = {kind} if kind == "delete" else {kind, "attributes"}
    extra = set(op.keys()) - allowed_keys
    if extra:
        if kind == "delete" and "attributes" in extra and op["attributes"] is None and len(extra) == 1:
            pass
        else:
            raise ValueError(f"Disallowed keys {sorted(extra)} in {kind} operation: {op!r}")

    if kind == "insert":
        text = op["insert"]
        if not isinstance(text, str):
            raise ValueError(f"insert value must be str, got {type(text).__name__}")
        if not text:
            return None
        new_op: dict[str, Any] = {"insert": text}
        attrs = op.get("attributes")
        if attrs is not None:
            if not isinstance(attrs, dict):
                raise ValueError("attributes must be a dict or None")
            cleaned = {k: copy.deepcopy(v) for k, v in attrs.items() if v is not None}
            if cleaned:
                new_op["attributes"] = cleaned
        return new_op

    if kind == "retain":
        n = op["retain"]
        if not _is_valid_int(n) or n < 0:
            raise ValueError(f"retain length must be non-negative int, got {n!r}")
        if n == 0:
            return None
        new_op = {"retain": n}
        attrs = op.get("attributes")
        if attrs is not None:
            if not isinstance(attrs, dict):
                raise ValueError("attributes must be a dict or None")
            cleaned = copy.deepcopy(attrs)
            if cleaned:
                new_op["attributes"] = cleaned
        return new_op

    # delete
    n = op["delete"]
    if not _is_valid_int(n) or n < 0:
        raise ValueError(f"delete length must be non-negative int, got {n!r}")
    if n == 0:
        return None
    return {"delete": n}


class _OpIterator:
    """Streaming cursor over a Delta's operation list."""

    def __init__(self, ops: list[dict[str, Any]]) -> None:
        self._ops = ops
        self._index = 0
        self._offset = 0

    def has_next(self) -> bool:
        return self._index < len(self._ops)

    def peek_type(self) -> str:
        if self._index >= len(self._ops):
            return "retain"
        return _op_type(self._ops[self._index])

    def peek_length(self) -> int | None:
        if self._index >= len(self._ops):
            return None
        return _op_length(self._ops[self._index]) - self._offset

    def next(self, length: int | None = None) -> dict[str, Any]:
        if self._index >= len(self._ops):
            if length is None:
                return {"retain": 0}
            return {"retain": length}

        op = self._ops[self._index]
        rem = _op_length(op) - self._offset
        if length is None or length >= rem:
            take = rem
            start = self._offset
            self._index += 1
            self._offset = 0
        else:
            take = length
            start = self._offset
            self._offset += take

        if "insert" in op:
            out: dict[str, Any] = {"insert": op["insert"][start : start + take]}
        elif "retain" in op:
            out = {"retain": take}
        else:
            out = {"delete": take}

        if "attributes" in op:
            out["attributes"] = copy.deepcopy(op["attributes"])
        return out


def _min_length(a: int | None, b: int | None) -> int:
    if a is None and b is None:
        raise RuntimeError("Both iterators exhausted")
    if a is None:
        assert b is not None
        return b
    if b is None:
        return a
    return a if a < b else b


class Delta:
    """Canonical Quill-Delta representation supporting OT compose/transform/invert."""

    def __init__(self, ops: list[dict[str, Any]] | None = None) -> None:
        self.ops: list[dict[str, Any]] = []
        if ops is not None:
            if not isinstance(ops, list):
                raise ValueError(f"ops must be a list or None, got {type(ops).__name__}")
            for op in ops:
                self._push(op)
            self.chop()

    def _push(self, op: dict[str, Any]) -> "Delta":
        new_op = _validate_and_normalize_op(op)
        if new_op is None:
            return self

        if not self.ops:
            self.ops.append(new_op)
            return self

        last_op = self.ops[-1]

        # Canonical ordering: insert precedes delete
        if "insert" in new_op and "delete" in last_op:
            last_del = self.ops.pop()
            self._push(new_op)
            self.ops.append(last_del)
            return self

        if "delete" in new_op and "delete" in last_op:
            last_op["delete"] += new_op["delete"]
            return self

        if (
            "insert" in new_op
            and "insert" in last_op
            and new_op.get("attributes") == last_op.get("attributes")
        ):
            last_op["insert"] += new_op["insert"]
            return self

        if (
            "retain" in new_op
            and "retain" in last_op
            and new_op.get("attributes") == last_op.get("attributes")
        ):
            last_op["retain"] += new_op["retain"]
            return self

        self.ops.append(new_op)
        return self

    def insert(self, text: str, attrs: dict[str, Any] | None = None) -> "Delta":
        op: dict[str, Any] = {"insert": text}
        if attrs is not None:
            op["attributes"] = attrs
        return self._push(op)

    def retain(self, n: int, attrs: dict[str, Any] | None = None) -> "Delta":
        op: dict[str, Any] = {"retain": n}
        if attrs is not None:
            op["attributes"] = attrs
        return self._push(op)

    def delete(self, n: int) -> "Delta":
        return self._push({"delete": n})

    def chop(self) -> "Delta":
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

    @staticmethod
    def _validate_document(doc: Any) -> None:
        if not isinstance(doc, Delta):
            raise ValueError(f"Expected Delta document, got {type(doc).__name__}")
        for op in doc.ops:
            if "insert" not in op:
                raise ValueError(f"Document Delta must contain only insert ops, found: {op!r}")

    def apply(self, doc: "Delta") -> "Delta":
        self._validate_document(doc)
        if self._consumed_length() > doc.length():
            raise ValueError(
                f"Delta consumes {self._consumed_length()} chars, exceeding document length {doc.length()}"
            )
        return doc.compose(self)

    def compose(self, other: "Delta") -> "Delta":
        if not isinstance(other, Delta):
            raise ValueError(f"Expected Delta, got {type(other).__name__}")
        this_iter = _OpIterator(self.ops)
        other_iter = _OpIterator(other.ops)
        result = Delta()

        while this_iter.has_next() or other_iter.has_next():
            if other_iter.peek_type() == "insert":
                result._push(other_iter.next())
            elif this_iter.peek_type() == "delete":
                result._push(this_iter.next())
            else:
                length = _min_length(this_iter.peek_length(), other_iter.peek_length())
                this_op = this_iter.next(length)
                other_op = other_iter.next(length)
                if "retain" in other_op:
                    new_op: dict[str, Any] = {}
                    is_this_retain = "retain" in this_op
                    if is_this_retain:
                        new_op["retain"] = length
                    else:
                        new_op["insert"] = this_op["insert"]
                    attrs = compose_attrs(
                        this_op.get("attributes"),
                        other_op.get("attributes"),
                        keep_null=is_this_retain,
                    )
                    if attrs:
                        new_op["attributes"] = attrs
                    result._push(new_op)
                elif "retain" in this_op:
                    # other_op is delete, this_op is retain -> emit delete
                    result._push({"delete": length})
                # else: this_op is insert and other_op is delete -> cancel out

        return result.chop()

    def transform(self, other: "Delta", priority: bool = False) -> "Delta":
        if not isinstance(other, Delta):
            raise ValueError(f"Expected Delta, got {type(other).__name__}")
        this_iter = _OpIterator(self.ops)
        other_iter = _OpIterator(other.ops)
        result = Delta()

        while this_iter.has_next() or other_iter.has_next():
            if this_iter.peek_type() == "insert" and (
                priority or other_iter.peek_type() != "insert"
            ):
                result._push({"retain": _op_length(this_iter.next())})
            elif other_iter.peek_type() == "insert":
                result._push(other_iter.next())
            else:
                length = _min_length(this_iter.peek_length(), other_iter.peek_length())
                this_op = this_iter.next(length)
                other_op = other_iter.next(length)
                if "delete" in this_op:
                    # self deleted this range; other's retain or delete here vanishes
                    continue
                if "delete" in other_op:
                    result._push(other_op)
                else:
                    attrs = transform_attrs(
                        this_op.get("attributes"),
                        other_op.get("attributes"),
                        priority=priority,
                    )
                    op: dict[str, Any] = {"retain": length}
                    if attrs:
                        op["attributes"] = attrs
                    result._push(op)

        return result.chop()

    def transform_position(self, index: int, priority: bool = False) -> int:
        if not _is_valid_int(index) or index < 0:
            raise ValueError(f"index must be non-negative int, got {index!r}")
        offset = 0
        for op in self.ops:
            if offset > index:
                break
            length = _op_length(op)
            if "delete" in op:
                index -= min(length, index - offset)
            elif "insert" in op:
                if offset < index or (offset == index and priority):
                    index += length
                offset += length
            else:
                # retain
                offset += length
        return index

    def invert(self, base_doc: "Delta") -> "Delta":
        self._validate_document(base_doc)
        if self._consumed_length() > base_doc.length():
            raise ValueError(
                f"Delta consumes {self._consumed_length()} chars, exceeding base_doc length {base_doc.length()}"
            )
        base_iter = _OpIterator(base_doc.ops)
        result = Delta()

        for op in self.ops:
            if "insert" in op:
                result._push({"delete": len(op["insert"])})
            elif "retain" in op:
                rem = op["retain"]
                op_attrs = op.get("attributes")
                while rem > 0:
                    chunk_len = _min_length(rem, base_iter.peek_length())
                    base_op = base_iter.next(chunk_len)
                    if op_attrs:
                        inv_attrs = invert_attrs(op_attrs, base_op.get("attributes"))
                        new_op: dict[str, Any] = {"retain": chunk_len}
                        if inv_attrs:
                            new_op["attributes"] = inv_attrs
                        result._push(new_op)
                    else:
                        result._push({"retain": chunk_len})
                    rem -= chunk_len
            elif "delete" in op:
                rem = op["delete"]
                while rem > 0:
                    chunk_len = _min_length(rem, base_iter.peek_length())
                    base_op = base_iter.next(chunk_len)
                    result._push(base_op)
                    rem -= chunk_len

        return result.chop()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Delta):
            return False
        return self.ops == other.ops

    def __repr__(self) -> str:
        return f"Delta({self.ops!r})"
