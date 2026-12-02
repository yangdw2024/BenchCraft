from __future__ import annotations

import copy
from typing import Any

_PRIMARY_KEYS = frozenset(("insert", "retain", "delete"))
_INF = float("inf")


def _is_valid_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _clone_attrs(attrs: dict[str, Any] | None, *, strip_none: bool) -> dict[str, Any] | None:
    if attrs is None:
        return None
    if not isinstance(attrs, dict):
        raise ValueError(f"'attributes' must be a dict or None, got {type(attrs).__name__}")
    result: dict[str, Any] = {}
    for k, v in attrs.items():
        if strip_none and v is None:
            continue
        result[k] = copy.deepcopy(v)
    return result if result else None


def compose_attrs(
    a: dict[str, Any] | None,
    b: dict[str, Any] | None,
    keep_null: bool = False,
) -> dict[str, Any] | None:
    """Compose attribute patch `a` followed by attribute patch `b`."""
    if a is not None and not isinstance(a, dict):
        raise ValueError(f"Expected dict or None for 'a', got {type(a).__name__}")
    if b is not None and not isinstance(b, dict):
        raise ValueError(f"Expected dict or None for 'b', got {type(b).__name__}")

    merged: dict[str, Any] = {}
    if a:
        for k, v in a.items():
            merged[k] = copy.deepcopy(v)
    if b:
        for k, v in b.items():
            merged[k] = copy.deepcopy(v)

    if not keep_null:
        merged = {k: v for k, v in merged.items() if v is not None}

    return merged if merged else None


def transform_attrs(
    a: dict[str, Any] | None,
    b: dict[str, Any] | None,
    priority: bool = False,
) -> dict[str, Any] | None:
    """Transform attribute patch `b` against concurrent attribute patch `a`."""
    if a is not None and not isinstance(a, dict):
        raise ValueError(f"Expected dict or None for 'a', got {type(a).__name__}")
    if b is not None and not isinstance(b, dict):
        raise ValueError(f"Expected dict or None for 'b', got {type(b).__name__}")

    if not b:
        return None
    if not a or not priority:
        res = {k: copy.deepcopy(v) for k, v in b.items()}
        return res if res else None

    res = {k: copy.deepcopy(v) for k, v in b.items() if k not in a}
    return res if res else None


def invert_attrs(
    attr: dict[str, Any] | None,
    base: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Compute minimal attribute patch restoring `base` after `attr` was applied."""
    if attr is not None and not isinstance(attr, dict):
        raise ValueError(f"Expected dict or None for 'attr', got {type(attr).__name__}")
    if base is not None and not isinstance(base, dict):
        raise ValueError(f"Expected dict or None for 'base', got {type(base).__name__}")

    attr_dict = attr or {}
    base_dict = base or {}
    inv: dict[str, Any] = {}

    for k, v in base_dict.items():
        if k in attr_dict and attr_dict[k] != v:
            inv[k] = copy.deepcopy(v)

    for k, v in attr_dict.items():
        if k not in base_dict and v is not None:
            inv[k] = None

    return inv if inv else None


def _op_length(op: dict[str, Any]) -> int:
    if "insert" in op:
        return len(op["insert"])
    if "retain" in op:
        return op["retain"]
    if "delete" in op:
        return op["delete"]
    raise ValueError(f"Invalid op: {op!r}")


class _OpIterator:
    """Cursor over a list of normalized Delta operations, yielding sliced ops on demand."""

    __slots__ = ("ops", "index", "offset")

    def __init__(self, ops: list[dict[str, Any]]) -> None:
        self.ops = ops
        self.index = 0
        self.offset = 0

    def has_next(self) -> bool:
        return self.peek_length() < _INF

    def peek_length(self) -> int | float:
        if self.index >= len(self.ops):
            return _INF
        return _op_length(self.ops[self.index]) - self.offset

    def peek_type(self) -> str:
        if self.index >= len(self.ops):
            return "retain"
        op = self.ops[self.index]
        if "insert" in op:
            return "insert"
        if "delete" in op:
            return "delete"
        return "retain"

    def next(self, length: int | float | None = None) -> dict[str, Any]:
        if length is None:
            length = _INF
        if self.index >= len(self.ops):
            return {"retain": length}

        next_op = self.ops[self.index]
        offset = self.offset
        op_len = _op_length(next_op)

        if length >= op_len - offset:
            actual_len = op_len - offset
            self.index += 1
            self.offset = 0
        else:
            actual_len = int(length)
            self.offset += actual_len

        if "delete" in next_op:
            return {"delete": actual_len}

        ret_op: dict[str, Any] = {}
        if "attributes" in next_op:
            ret_op["attributes"] = next_op["attributes"]

        if "retain" in next_op:
            ret_op["retain"] = actual_len
        elif "insert" in next_op:
            ret_op["insert"] = next_op["insert"][offset : offset + actual_len]

        return ret_op


class Delta:
    """Quill-Delta Rich-Text Operational Transformation representation and engine."""

    ops: list[dict[str, Any]]

    def __init__(self, ops: list[dict[str, Any]] | Delta | None = None) -> None:
        self.ops = []
        if ops is None:
            return
        if isinstance(ops, Delta):
            raw_ops = ops.ops
        elif isinstance(ops, list):
            raw_ops = ops
        else:
            raise ValueError(f"Delta ops must be a list of dicts or None, got {type(ops).__name__}")

        for op in raw_ops:
            self._push_validated(op)
        self.chop()

    def _push_validated(self, op: Any) -> None:
        if not isinstance(op, dict):
            raise ValueError(f"Each op must be a dict, got {type(op).__name__}")

        keys = set(op.keys())
        primary = keys & _PRIMARY_KEYS
        if len(primary) != 1:
            raise ValueError(
                f"Op must contain exactly one primary key from {_PRIMARY_KEYS}, got {keys!r}"
            )
        extra = keys - _PRIMARY_KEYS - {"attributes"}
        if extra:
            raise ValueError(f"Op contains unexpected keys: {extra!r}")

        kind = next(iter(primary))
        raw_attrs = op.get("attributes", None)

        if kind == "insert":
            text = op["insert"]
            if not isinstance(text, str):
                raise ValueError(f"'insert' value must be a str, got {type(text).__name__}")
            # Validate attributes even if text is empty
            attrs = _clone_attrs(raw_attrs, strip_none=True)
            if text:
                self._push_normalized_insert(text, attrs)
        elif kind == "retain":
            n = op["retain"]
            if not _is_valid_int(n) or n < 0:
                raise ValueError(f"'retain' value must be a non-negative int, got {n!r}")
            attrs = _clone_attrs(raw_attrs, strip_none=False)
            if n > 0:
                self._push_normalized_retain(n, attrs)
        elif kind == "delete":
            n = op["delete"]
            if not _is_valid_int(n) or n < 0:
                raise ValueError(f"'delete' value must be a non-negative int, got {n!r}")
            if raw_attrs is not None:
                raise ValueError("'delete' op cannot have 'attributes'")
            if n > 0:
                self._push_normalized_delete(n)

    def _push_normalized_insert(self, text: str, attrs: dict[str, Any] | None) -> None:
        if not text:
            return
        index = len(self.ops)
        # Canonical insert-before-delete: if trailing op is delete, step before it.
        # Since self.ops is kept normalized, at most one trailing delete op exists.
        if index > 0 and "delete" in self.ops[index - 1]:
            index -= 1

        # Try merging with the op immediately preceding `index`
        if index > 0 and "insert" in self.ops[index - 1]:
            prev = self.ops[index - 1]
            prev_attrs = prev.get("attributes")
            if prev_attrs == attrs:
                prev["insert"] = prev["insert"] + text
                return

        new_op: dict[str, Any] = {"insert": text}
        if attrs:
            new_op["attributes"] = attrs
        self.ops.insert(index, new_op)

    def _push_normalized_retain(self, n: int, attrs: dict[str, Any] | None) -> None:
        if n == 0:
            return
        if self.ops and "retain" in self.ops[-1]:
            prev = self.ops[-1]
            prev_attrs = prev.get("attributes")
            if prev_attrs == attrs:
                prev["retain"] += n
                return

        new_op: dict[str, Any] = {"retain": n}
        if attrs:
            new_op["attributes"] = attrs
        self.ops.append(new_op)

    def _push_normalized_delete(self, n: int) -> None:
        if n == 0:
            return
        if self.ops and "delete" in self.ops[-1]:
            self.ops[-1]["delete"] += n
            return
        self.ops.append({"delete": n})

    def insert(self, text: str, attrs: dict[str, Any] | None = None) -> Delta:
        if not isinstance(text, str):
            raise ValueError(f"'insert' text must be a str, got {type(text).__name__}")
        clean_attrs = _clone_attrs(attrs, strip_none=True)
        if text:
            self._push_normalized_insert(text, clean_attrs)
        return self

    def retain(self, n: int, attrs: dict[str, Any] | None = None) -> Delta:
        if not _is_valid_int(n) or n < 0:
            raise ValueError(f"'retain' length must be a non-negative int, got {n!r}")
        clean_attrs = _clone_attrs(attrs, strip_none=False)
        if n > 0:
            self._push_normalized_retain(n, clean_attrs)
        return self

    def delete(self, n: int) -> Delta:
        if not _is_valid_int(n) or n < 0:
            raise ValueError(f"'delete' length must be a non-negative int, got {n!r}")
        if n > 0:
            self._push_normalized_delete(n)
        return self

    def chop(self) -> Delta:
        if self.ops:
            last = self.ops[-1]
            if "retain" in last and "attributes" not in last:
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
    def _validate_document(doc: Delta, param_name: str = "doc") -> None:
        if not isinstance(doc, Delta):
            raise ValueError(f"'{param_name}' must be a Delta instance, got {type(doc).__name__}")
        for op in doc.ops:
            if "insert" not in op:
                raise ValueError(
                    f"Document Delta '{param_name}' must contain only 'insert' operations, found {op!r}"
                )

    def apply(self, doc: Delta) -> Delta:
        self._validate_document(doc, "doc")
        if self._consumed_length() > doc.length():
            raise ValueError(
                f"Delta consumed length ({self._consumed_length()}) exceeds document length ({doc.length()})"
            )
        return doc.compose(self)

    def compose(self, other: Delta) -> Delta:
        if not isinstance(other, Delta):
            raise ValueError(f"'other' must be a Delta instance, got {type(other).__name__}")

        this_iter = _OpIterator(self.ops)
        other_iter = _OpIterator(other.ops)
        delta = Delta()

        # Leading insert in `other` takes precedence before anything in `self`
        while other_iter.peek_type() == "insert":
            op = other_iter.next()
            delta.insert(op["insert"], op.get("attributes"))

        while this_iter.has_next() or other_iter.has_next():
            if other_iter.peek_type() == "insert":
                op = other_iter.next()
                delta.insert(op["insert"], op.get("attributes"))
            elif this_iter.peek_type() == "delete":
                op = this_iter.next()
                delta.delete(op["delete"])
            else:
                length = min(this_iter.peek_length(), other_iter.peek_length())
                this_op = this_iter.next(length)
                other_op = other_iter.next(length)

                if "retain" in other_op:
                    other_len = other_op["retain"]
                    if "retain" in this_op:
                        # Both this_op and other_op cannot be infinite here because the loop
                        # condition guarantees at least one iterator still has remaining ops.
                        attrs = compose_attrs(
                            this_op.get("attributes"),
                            other_op.get("attributes"),
                            keep_null=True,
                        )
                        delta.retain(int(other_len), attrs)
                    elif "insert" in this_op:
                        attrs = compose_attrs(
                            this_op.get("attributes"),
                            other_op.get("attributes"),
                            keep_null=False,
                        )
                        delta.insert(this_op["insert"], attrs)
                elif "delete" in other_op:
                    # If this_op was a retain, deleting retained characters becomes a delete.
                    # If this_op was an insert, deleting newly inserted characters cancels both out.
                    if "retain" in this_op:
                        delta.delete(other_op["delete"])

        return delta.chop()

    def transform(self, other: Delta, priority: bool = False) -> Delta:
        if not isinstance(other, Delta):
            raise ValueError(f"'other' must be a Delta instance, got {type(other).__name__}")
        priority = bool(priority)

        this_iter = _OpIterator(self.ops)
        other_iter = _OpIterator(other.ops)
        delta = Delta()

        while this_iter.has_next() or other_iter.has_next():
            if this_iter.peek_type() == "insert" and (
                priority or other_iter.peek_type() != "insert"
            ):
                op = this_iter.next()
                delta.retain(len(op["insert"]))
            elif other_iter.peek_type() == "insert":
                op = other_iter.next()
                delta.insert(op["insert"], op.get("attributes"))
            else:
                length = min(this_iter.peek_length(), other_iter.peek_length())
                this_op = this_iter.next(length)
                other_op = other_iter.next(length)

                if "delete" in this_op:
                    # Our delete already removed these characters (whether `other` retained or deleted them)
                    continue
                elif "delete" in other_op:
                    delta.delete(other_op["delete"])
                else:
                    # Both are retains
                    attrs = transform_attrs(
                        this_op.get("attributes"),
                        other_op.get("attributes"),
                        priority=priority,
                    )
                    delta.retain(int(length), attrs)

        return delta.chop()

    def transform_position(self, index: int, priority: bool = False) -> int:
        if not _is_valid_int(index) or index < 0:
            raise ValueError(f"'index' must be a non-negative int, got {index!r}")
        priority = bool(priority)

        this_iter = _OpIterator(self.ops)
        offset = 0

        while this_iter.has_next() and offset <= index:
            op_type = this_iter.peek_type()
            length = int(this_iter.peek_length())

            if op_type == "insert":
                this_iter.next()
                if offset < index or priority:
                    index += length
                offset += length
            elif op_type == "delete":
                this_iter.next()
                index -= min(length, index - offset)
            else:
                # retain
                this_iter.next()
                offset += length

        return index

    def invert(self, base_doc: Delta) -> Delta:
        self._validate_document(base_doc, "base_doc")
        if self._consumed_length() > base_doc.length():
            raise ValueError(
                f"Delta consumed length ({self._consumed_length()}) exceeds base_doc length ({base_doc.length()})"
            )

        inverted = Delta()
        base_iter = _OpIterator(base_doc.ops)

        for op in self.ops:
            if "insert" in op:
                inverted.delete(len(op["insert"]))
            elif "retain" in op and "attributes" not in op:
                n = op["retain"]
                inverted.retain(n)
                base_iter.next(n)
            elif "delete" in op or ("retain" in op and "attributes" in op):
                length = op.get("delete") if "delete" in op else op["retain"]
                remaining = length
                while remaining > 0:
                    chunk_len = min(int(base_iter.peek_length()), remaining)
                    base_op = base_iter.next(chunk_len)
                    if "delete" in op:
                        inverted.insert(base_op["insert"], base_op.get("attributes"))
                    else:
                        inv_attrs = invert_attrs(
                            op.get("attributes"),
                            base_op.get("attributes"),
                        )
                        inverted.retain(chunk_len, inv_attrs)
                    remaining -= chunk_len

        return inverted.chop()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Delta):
            return False
        return self.ops == other.ops

    def __repr__(self) -> str:
        return f"Delta({self.ops!r})"
