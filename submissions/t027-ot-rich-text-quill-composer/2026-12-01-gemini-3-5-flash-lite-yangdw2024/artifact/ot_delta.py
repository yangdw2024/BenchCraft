from __future__ import annotations
import copy
from typing import Any, Iterator, Sequence

def compose_attrs(a: dict[str, Any] | None, b: dict[str, Any] | None, keep_null: bool) -> dict[str, Any] | None:
    if a is None and b is None:
        return None
    res = {}
    if a is not None:
        res.update(a)
    if b is not None:
        for k, v in b.items():
            if v is None and not keep_null:
                res.pop(k, None)
            else:
                res.update({k: v})
    if not keep_null:
        res = {k: v for k, v in res.items() if v is not None}
    if not res:
        return None
    return res

def transform_attrs(a: dict[str, Any] | None, b: dict[str, Any] | None, priority: bool) -> dict[str, Any] | None:
    if b is None:
        return None
    if a is None:
        return copy.deepcopy(b)
    if priority:
        # a wins conflicts, drop any key present in a
        res = {k: v for k, v in b.items() if k not in a}
    else:
        res = copy.deepcopy(b)
    return res if res else None

def invert_attrs(attr: dict[str, Any] | None, base: dict[str, Any] | None) -> dict[str, Any] | None:
    inv = {}
    base = base or {}
    attr = attr or {}
    for k, v in base.items():
        if k in attr and attr[k] != v:
            inv[k] = v
    for k, v in attr.items():
        if k not in base and v is not None:
            inv[k] = None
    return inv if inv else None


class OpIterator:
    def __init__(self, ops: list[dict[str, Any]]):
        self.ops = ops
        self.index = 0
        self.offset = 0

    def peek(self) -> dict[str, Any] | None:
        if self.index < len(self.ops):
            return self.ops[self.index]
        return None

    def next(self, length: int | None = None) -> dict[str, Any]:
        if self.index >= len(self.ops):
            return {"retain": float("inf")} # type: ignore
        op = self.ops[self.index]
        if "insert" in op:
            text = op["insert"]
            if length is None or length >= len(text):
                self.index += 1
                return copy.deepcopy(op)
            else:
                self.index += 1
                # push back remainder
                rem = {"insert": text[length:]}
                if "attributes" in op:
                    rem["attributes"] = copy.deepcopy(op["attributes"])
                self.ops.insert(self.index, rem)
                res = {"insert": text[:length]}
                if "attributes" in op:
                    res["attributes"] = copy.deepcopy(op["attributes"])
                return res
        elif "retain" in op:
            r = op["retain"]
            if length is None or length >= r:
                self.index += 1
                return copy.deepcopy(op)
            else:
                self.ops[self.index]["retain"] = r - length
                res = {"retain": length}
                if "attributes" in op:
                    res["attributes"] = copy.deepcopy(op["attributes"])
                return res
        elif "delete" in op:
            d = op["delete"]
            if length is None or length >= d:
                self.index += 1
                return copy.deepcopy(op)
            else:
                self.ops[self.index]["delete"] = d - length
                return {"delete": length}
        raise ValueError("Invalid op")


class Delta:
    def __init__(self, ops: list[dict[str, Any]] | None = None) -> None:
        self.ops: list[dict[str, Any]] = []
        if ops is not None:
            for op in ops:
                self._validate_and_append(op)
            self._normalize(chop=True)

    def _validate_and_append(self, op: dict[str, Any]) -> None:
        if not isinstance(op, dict):
            raise ValueError("Op must be a dict")
        keys = set(op.keys())
        primary_keys = keys.intersection({"insert", "retain", "delete"})
        if len(primary_keys) != 1:
            raise ValueError("Op must contain exactly one primary key")
        pkey = list(primary_keys)[0]
        other_keys = keys - {pkey, "attributes"}
        if other_keys:
            raise ValueError("Invalid keys in op")
        
        val = op[pkey]
        if pkey == "insert":
            if not isinstance(val, str):
                raise ValueError("Insert value must be a string")
        else:
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ValueError(f"{pkey} value must be a non-negative integer")
        
        attrs = op.get("attributes")
        if attrs is not None:
            if pkey == "delete":
                raise ValueError("Delete cannot have attributes")
            if not isinstance(attrs, dict):
                raise ValueError("Attributes must be a dict")
            attrs = {k: v for k, v in attrs.items() if v is not None}
            if not attrs:
                attrs = None

        new_op = {}
        if attrs is not None:
            new_op["attributes"] = copy.deepcopy(attrs)
        if pkey == "insert" and val == "":
            return
        if pkey == "retain" and val == 0 and attrs is None:
            return
        if pkey == "delete" and val == 0:
            return

        if pkey == "insert":
            new_op["insert"] = val
        elif pkey == "retain":
            new_op["retain"] = val
        else:
            new_op["delete"] = val
        self.ops.append(new_op)

    def _normalize(self, chop: bool = True) -> None:
        new_ops: list[dict[str, Any]] = []
        for op in self.ops:
            # 1. Zero length check
            if "insert" in op and op["insert"] == "":
                continue
            if "retain" in op and op["retain"] == 0 and "attributes" not in op:
                continue
            if "delete" in op and op["delete"] == 0:
                continue

            # attribute normalization for insert
            if "insert" in op and "attributes" in op:
                op["attributes"] = {k: v for k, v in op["attributes"].items() if v is not None}
                if not op["attributes"]:
                    del op["attributes"]

            if not new_ops:
                new_ops.append(op)
                continue

            prev = new_ops[-1]

            # 3. Merge adjacent compatible
            if "insert" in op and "insert" in prev and op.get("attributes") == prev.get("attributes"):
                prev["insert"] += op["insert"]
            elif "delete" in op and "delete" in prev:
                prev["delete"] += op["delete"]
            elif "retain" in op and "retain" in prev and op.get("attributes") == prev.get("attributes"):
                prev["retain"] += op["retain"]
            else:
                # 4. Canonical insert-before-delete ordering
                if "insert" in op and "delete" in prev:
                    # Swap prev (delete) and op (insert)
                    # Actually, if we have [delete, insert], insert goes before delete.
                    # We can pop prev, push op, then push prev, and then merge if possible.
                    new_ops.pop()
                    new_ops.append(op)
                    new_ops.append(prev)
                    # Try to merge with new prevs if applicable
                    self._normalize_tail(new_ops)
                else:
                    new_ops.append(op)

        # 5. Chop trailing bare retain
        if chop and new_ops:
            last = new_ops[-1]
            if "retain" in last and "attributes" not in last:
                new_ops.pop()

        self.ops = new_ops

    def _normalize_tail(self, ops: list[dict[str, Any]]) -> None:
        if len(ops) < 2:
            return
        curr = ops.pop()
        prev = ops.pop()
        # Merge logic
        if "insert" in curr and "insert" in prev and curr.get("attributes") == prev.get("attributes"):
            prev["insert"] += curr["insert"]
            ops.append(prev)
        elif "delete" in curr and "delete" in prev:
            prev["delete"] += curr["delete"]
            ops.append(prev)
        elif "retain" in curr and "retain" in prev and curr.get("attributes") == prev.get("attributes"):
            prev["retain"] += curr["retain"]
            ops.append(prev)
        elif "insert" in curr and "delete" in prev:
            ops.append(curr)
            ops.append(prev) # wait, let's keep order
        else:
            ops.append(prev)
            ops.append(curr)

    def insert(self, text: str, attrs: dict[str, Any] | None = None) -> Delta:
        if not isinstance(text, str):
            raise ValueError("Insert text must be string")
        if text == "":
            return self
        op: dict[str, Any] = {"insert": text}
        if attrs is not None:
            if not isinstance(attrs, dict):
                raise ValueError("Attributes must be dict")
            clean_attrs = {k: v for k, v in attrs.items() if v is not None}
            if clean_attrs:
                op["attributes"] = clean_attrs
        self.ops.append(op)
        self._normalize(chop=False)
        return self

    def retain(self, n: int, attrs: dict[str, Any] | None = None) -> Delta:
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise ValueError("Retain must be non-negative integer")
        if n == 0 and attrs is None:
            return self
        op: dict[str, Any] = {"retain": n}
        if attrs is not None:
            if not isinstance(attrs, dict):
                raise ValueError("Attributes must be dict")
            op["attributes"] = copy.deepcopy(attrs)
        self.ops.append(op)
        self._normalize(chop=False)
        return self

    def delete(self, n: int) -> Delta:
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise ValueError("Delete must be non-negative integer")
        if n == 0:
            return self
        self.ops.append({"delete": n})
        self._normalize(chop=False)
        return self

    def chop(self) -> Delta:
        self._normalize(chop=True)
        return self

    def length(self) -> int:
        l = 0
        for op in self.ops:
            if "insert" in op:
                l += len(op["insert"])
            elif "retain" in op:
                l += op["retain"]
            elif "delete" in op:
                l += op["delete"]
        return l

    def apply(self, doc: Delta) -> Delta:
        for op in doc.ops:
            if "insert" not in op:
                raise ValueError("Document Delta must contain only insert ops")
        
        # Check consumed length
        consumed = sum(op["retain"] + op["delete"] for op in self.ops if "retain" in op or "delete" in op)
        if consumed > doc.length():
            raise ValueError("Delta consumes more than document length")

        this_iter = OpIterator(copy.deepcopy(self.ops))
        doc_iter = OpIterator(copy.deepcopy(doc.ops))
        result = Delta()

        while True:
            op1 = this_iter.peek()
            if op1 is None:
                # copy rest of doc
                while True:
                    d_op = doc_iter.next()
                    if "insert" not in d_op:
                        break
                    result.insert(d_op["insert"], d_op.get("attributes"))
                break

            if "insert" in op1:
                this_iter.next()
                result.insert(op1["insert"], op1.get("attributes"))
            elif "retain" in op1:
                r = op1["retain"]
                this_iter.next(r)
                attrs = op1.get("attributes")
                while r > 0:
                    d_op = doc_iter.next(r)
                    if not d_op or "insert" not in d_op:
                        raise ValueError("Retain out of bounds")
                    r -= len(d_op["insert"])
                    new_attrs = compose_attrs(d_op.get("attributes"), attrs, keep_null=False)
                    result.insert(d_op["insert"], new_attrs)
            elif "delete" in op1:
                d = op1["delete"]
                this_iter.next(d)
                while d > 0:
                    d_op = doc_iter.next(d)
                    if not d_op or "insert" not in d_op:
                        raise ValueError("Delete out of bounds")
                    d -= len(d_op["insert"])

        return result.chop()

    def compose(self, other: Delta) -> Delta:
        this_iter = OpIterator(copy.deepcopy(self.ops))
        other_iter = OpIterator(copy.deepcopy(other.ops))
        result = Delta()

        while True:
            op1 = this_iter.peek()
            op2 = other_iter.peek()

            if op1 is None and op2 is None:
                break

            if op2 is not None and "insert" in op2:
                other_iter.next()
                result.insert(op2["insert"], op2.get("attributes"))
                continue

            if op1 is None:
                raise ValueError("Compose length mismatch")

            if "delete" in op1:
                d = op1["delete"]
                this_iter.next(d)
                result.delete(d)
                continue

            # Now op2 must be retain or delete
            if op2 is None:
                raise ValueError("Compose length mismatch")

            if "insert" in op1:
                text = op1["insert"]
                l1 = len(text)
                if "retain" in op2:
                    r2 = op2["retain"]
                    min_len = min(l1, r2)
                    this_iter.next(min_len)
                    other_iter.next(min_len)
                    attrs = compose_attrs(op1.get("attributes"), op2.get("attributes"), keep_null=False)
                    result.insert(text[:min_len], attrs)
                elif "delete" in op2:
                    d2 = op2["delete"]
                    min_len = min(l1, d2)
                    this_iter.next(min_len)
                    other_iter.next(min_len)
            elif "retain" in op1:
                r1 = op1["retain"]
                if "retain" in op2:
                    r2 = op2["retain"]
                    min_len = min(r1, r2)
                    this_iter.next(min_len)
                    other_iter.next(min_len)
                    attrs = compose_attrs(op1.get("attributes"), op2.get("attributes"), keep_null=True)
                    result.retain(min_len, attrs)
                elif "delete" in op2:
                    d2 = op2["delete"]
                    min_len = min(r1, d2)
                    this_iter.next(min_len)
                    other_iter.next(min_len)
                    result.delete(min_len)

        return result.chop()

    def transform(self, other: Delta, priority: bool = False) -> Delta:
        this_iter = OpIterator(copy.deepcopy(self.ops))
        other_iter = OpIterator(copy.deepcopy(other.ops))
        result = Delta()

        while True:
            op1 = this_iter.peek()
            op2 = other_iter.peek()

            if op1 is None and op2 is None:
                break

            if op1 is not None and "insert" in op1 and (op2 is None or not ("insert" in op2 and not priority)):
                # If priority is True, this inserts first. Or if op2 is not insert.
                if op2 is not None and "insert" in op2 and priority:
                    # both insert, priority gives this first -> other retains this insert
                    text2 = op2["insert"]
                    other_iter.next()
                    result.retain(len(text2))
                    continue
                
                # this inserts
                text1 = op1["insert"]
                this_iter.next()
                result.retain(len(text1))
                continue

            if op2 is not None and "insert" in op2:
                text2 = op2["insert"]
                other_iter.next()
                result.insert(text2, op2.get("attributes"))
                continue

            if op1 is None or op2 is None:
                raise ValueError("Transform length mismatch")

            # Get lengths
            if "retain" in op1:
                l1 = op1["retain"]
            else:
                l1 = op1["delete"]

            if "retain" in op2:
                l2 = op2["retain"]
            else:
                l2 = op2["delete"]

            min_len = min(l1, l2)
            sub1 = this_iter.next(min_len)
            sub2 = other_iter.next(min_len)

            if "delete" in sub1:
                # this deletes, other passes through (retain or delete over deleted text -> drop)
                pass
            elif "delete" in sub2:
                # other deletes, this retains -> we must delete in transformed other
                result.delete(min_len)
            else:
                # both retain
                attrs = transform_attrs(sub1.get("attributes"), sub2.get("attributes"), priority)
                result.retain(min_len, attrs)

        return result.chop()

    def transform_position(self, index: int, priority: bool = False) -> int:
        if index < 0:
            raise ValueError("Index cannot be negative")
        
        this_iter = OpIterator(copy.deepcopy(self.ops))
        offset = 0

        while offset <= index:
            op = this_iter.peek()
            if op is None:
                break
            
            if "insert" in op:
                l = len(op["insert"])
                if offset < index or (offset == index and priority):
                    index += l
                this_iter.next()
            elif "retain" in op:
                r = op["retain"]
                this_iter.next(r)
                offset += r
            elif "delete" in op:
                d = op["delete"]
                this_iter.next(d)
                if offset + d <= index:
                    index -= d
                else:
                    index = offset
        return index

    def invert(self, base_doc: Delta) -> Delta:
        for op in base_doc.ops:
            if "insert" not in op:
                raise ValueError("Base doc must contain only insert ops")

        consumed = sum(op["retain"] + op["delete"] for op in self.ops if "retain" in op or "delete" in op)
        if consumed > base_doc.length():
            raise ValueError("Delta consumes more than base doc length")

        this_iter = OpIterator(copy.deepcopy(self.ops))
        doc_iter = OpIterator(copy.deepcopy(base_doc.ops))
        result = Delta()

        while True:
            op1 = this_iter.peek()
            if op1 is None:
                break

            if "insert" in op1:
                l = len(op1["insert"])
                this_iter.next()
                result.delete(l)
            elif "retain" in op1:
                r = op1["retain"]
                this_iter.next(r)
                attrs = op1.get("attributes")
                while r > 0:
                    d_op = doc_iter.next(r)
                    if not d_op or "insert" not in d_op:
                        raise ValueError("Retain out of bounds")
                    r -= len(d_op["insert"])
                    inv_attrs = invert_attrs(attrs, d_op.get("attributes"))
                    result.retain(len(d_op["insert"]), inv_attrs)
            elif "delete" in op1:
                d = op1["delete"]
                this_iter.next(d)
                while d > 0:
                    d_op = doc_iter.next(d)
                    if not d_op or "insert" not in d_op:
                        raise ValueError("Delete out of bounds")
                    d -= len(d_op["insert"])
                    result.insert(d_op["insert"], d_op.get("attributes"))

        return result.chop()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Delta):
            return False
        return self.ops == other.ops

    def __repr__(self) -> str:
        return f"Delta({self.ops})"
