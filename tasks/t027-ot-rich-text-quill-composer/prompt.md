# Task: Zero-Dependency Quill-Delta Rich-Text OT Engine (`ot_delta.py`)

## Background

Collaborative rich-text editors (such as Quill and Google Docs) represent documents and edits uniformly as **Deltas** — ordered lists of `insert`, `retain`, and `delete` operations carrying optional formatting attributes. Correctness of collaborative editing depends on strict algebraic invariants: canonical normalization, associative composition (`(a ∘ b) ∘ c == a ∘ (b ∘ c)`), **TP1 convergence** (`a ∘ transform(a, b, True) == b ∘ transform(b, a, False)`), and exact inversion (`base ∘ d ∘ d.invert(base) == base`).

Implement a complete, **zero-third-party-dependency** (Python 3.11+ standard library only) Quill-Delta Operational Transformation (OT) engine in `ot_delta.py`.

---

## Operation Format & Normalization Invariant

Each operation in `Delta.ops` is a Python `dict`:
- **Insert**: `{"insert": str}` or `{"insert": str, "attributes": dict[str, Any]}`
- **Retain**: `{"retain": int}` or `{"retain": int, "attributes": dict[str, Any]}`
- **Delete**: `{"delete": int}`

### Validation Rules
- Every op must contain **exactly one** primary key from `{"insert", "retain", "delete"}` and no keys other than that primary key plus an optional `"attributes"` key.
- `"insert"` must be a `str`. `"retain"` and `"delete"` must be non-negative `int` (and not `bool`); negative values must raise `ValueError`.
- `"attributes"`, if present and not `None`, must be a `dict`. `"attributes"` is disallowed on `"delete"` ops (must raise `ValueError` if present and not `None`).
- Input `ops` and `attributes` dicts must be defensively copied so external mutation cannot corrupt a `Delta`.

### Canonical Normalization Rules
1. **Strip zero-length operations**: `{"insert": ""}`, `{"retain": 0, ...}`, and `{"delete": 0}` are omitted.
2. **Attribute normalization**:
   - On `insert` ops, keys whose value is `None` are stripped (since `None` means "unset").
   - On `retain` ops, keys whose value is `None` are **preserved** (since `{"bold": None}` means "remove `bold`").
   - If the resulting `attributes` dict is empty (`{}`), the `"attributes"` key is **omitted** completely.
3. **Merge adjacent compatible operations**:
   - Adjacent `insert` ops with identical `attributes` (both absent or equal dicts) are merged by concatenating strings.
   - Adjacent `delete` ops are merged by summing their counts.
   - Adjacent `retain` ops with identical `attributes` (both absent or equal dicts) are merged by summing their counts.
4. **Canonical `insert`-before-`delete` ordering**:
   - Whenever a `delete` is immediately followed by an `insert`, the `insert` is placed before the `delete` (and merged with any preceding `insert` of identical `attributes`, while any following `delete` merges with the shifted `delete`).
   - Example: `[{"delete": 2}, {"insert": "hi"}]` normalizes to `[{"insert": "hi"}, {"delete": 2}]`.
5. **Strip trailing bare `retain` (`chop`)**:
   - A trailing `retain` **without** `"attributes"` is stripped from canonical Deltas.
   - A trailing `retain` **with** `"attributes"` (e.g. `{"retain": 3, "attributes": {"bold": True}}`) is **kept**.
   - **Builder vs. finalized Deltas**:
     - `Delta(ops)` normalizes all ops **and** strips any trailing bare `retain`.
     - Fluent builder methods `.insert()`, `.retain()`, `.delete()` apply rules 1–4 in-place and return `self` **without** stripping a trailing bare `retain` (so chained construction like `Delta().retain(5).insert("x")` works). Call `.chop()` to strip a trailing bare `retain` after manual building.
     - `apply()`, `compose()`, `transform()`, and `invert()` **always** return fully normalized and chopped `Delta` instances.

---

## Attribute Composition, Transformation, and Inversion Rules

### `compose_attrs(a, b, keep_null)`
Applies attribute patch `a` followed by attribute patch `b`:
- Start from `a` (if any), then overwrite/add every `(k, v)` from `b` (including `v is None`).
- If `keep_null=False` (used when composing onto an `insert` op), remove all keys whose value is `None`.
- If `keep_null=True` (used when composing `retain` onto `retain`), keep `key: None` entries so removals propagate during subsequent compositions.
- Return `None` (omit `"attributes"`) if the resulting dict is empty.

### `transform_attrs(a, b, priority)`
Transforms attribute patch `b` against concurrent attribute patch `a`:
- If `priority=False`, `b` wins conflicts: return a copy of `b` (or `None` if empty).
- If `priority=True`, `a` wins conflicts: drop every key `k` present in `a` (even if `a[k] is None`) from `b`, returning the remaining dict (or `None` if empty).

### `invert_attrs(attr, base)`
Computes the minimal attribute patch `inv` restoring `base` after `attr` was applied to a document run with attributes `base`:
- For each `(k, v)` in `base`: if `k in attr` and `attr[k] != v`, set `inv[k] = v`.
- For each `(k, v)` in `attr`: if `k not in base` and `v is not None`, set `inv[k] = None`.
- Return `None` if `inv` is empty.

---

## Public API Contract (`ot_delta.py`)

```python
class Delta:
    ops: list[dict[str, Any]]

    def __init__(self, ops: list[dict[str, Any]] | None = None) -> None: ...
    def insert(self, text: str, attrs: dict[str, Any] | None = None) -> "Delta": ...
    def retain(self, n: int, attrs: dict[str, Any] | None = None) -> "Delta": ...
    def delete(self, n: int) -> "Delta": ...
    def chop(self) -> "Delta": ...
    def length(self) -> int: ...
    def apply(self, doc: "Delta") -> "Delta": ...
    def compose(self, other: "Delta") -> "Delta": ...
    def transform(self, other: "Delta", priority: bool = False) -> "Delta": ...
    def transform_position(self, index: int, priority: bool = False) -> int: ...
    def invert(self, base_doc: "Delta") -> "Delta": ...
    def __eq__(self, other: object) -> bool: ...
```

### Method Semantics
- `length() -> int`: Sum of lengths of all ops in `self.ops` (`len(op["insert"])` for insert, `op["retain"]` for retain, `op["delete"]` for delete).
- `apply(doc: Delta) -> Delta`: Applies `self` to document `doc`. `doc` must be a **document Delta** containing only `insert` ops; raise `ValueError` if `doc` contains any `retain` or `delete`, or if `self`'s consumed length (sum of `retain` + `delete`) exceeds `doc.length()`. Returns the resulting normalized document `Delta`.
- `compose(other: Delta) -> Delta`: Returns a single canonical `Delta` equivalent to applying `self` then `other`. Must satisfy associativity: `(a.compose(b)).compose(c) == a.compose(b.compose(c))`.
- `transform(other: Delta, priority: bool = False) -> Delta`: Transforms concurrent delta `other` against `self` so that `other'` can be applied after `self`. When both insert at the same offset (or modify the same attribute key), `priority=True` gives tie-break priority to `self`, and `priority=False` gives tie-break priority to `other`. Must satisfy **TP1 convergence**:
  ```python
  a.compose(a.transform(b, priority=True)) == b.compose(b.transform(a, priority=False))
  ```
- `transform_position(index: int, priority: bool = False) -> int`: Transforms a non-negative character cursor offset `index` against `self` (raises `ValueError` if `index < 0`). Consistent with `transform`: `priority=True` gives `self` tie-break priority when `self` inserts at `offset == index` (shifting `index` right by the insert length), while `priority=False` keeps `index` before an insertion at `offset == index`. Equivalently, for every `index >= 0` and `priority`, `self.transform_position(index, priority)` equals the resulting offset of a marker inserted at `index` in `self.transform(Delta().retain(index).insert("X"), priority)`.
- `invert(base_doc: Delta) -> Delta`: Computes the inverse of `self` relative to document `base_doc`. Raises `ValueError` if `base_doc` contains non-`insert` ops or if `self`'s consumed length exceeds `base_doc.length()`. Must satisfy:
  ```python
  base_doc.compose(delta).compose(delta.invert(base_doc)) == base_doc
  ```
- `__eq__(other)`: Returns `True` iff `isinstance(other, Delta)` and `self.ops == other.ops`.

---

## Deliverable

Implement `ot_delta.py` using Python 3.11+ standard library only so that all automated tests pass (`pytest tests/`).
