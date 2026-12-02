# Task: Port Zero-Dependency `minijq` JSON Filter CLI from Python to Rust

## Background
You are given a zero-dependency Python 3 reference implementation `minijq.py` and a Rust crate skeleton (`Cargo.toml` + `src/main.rs`). Your goal is to port `minijq.py` to **100% behaviorally equivalent, zero-dependency Rust 2021** (`src/main.rs`) that compiles cleanly with `rustc -O --edition 2021 src/main.rs` with zero warnings and zero external crates.

## Functional Specification

### 1. CLI & Output Formatting
- Invocation: `minijq [-r] [-c] <filter>` (reads a single UTF-8 JSON document from `stdin`, writes one line per emitted result to `stdout`).
- Flags `-r` and `-c` may appear in any order (including combined `-rc` / `-cr`).
- **Default & `-c` output**: deterministic compact JSON with sorted object keys (`separators=(",",":")`), UTF-8 characters preserved unescaped, standard JSON escaping for `"`, `\`, `\b`, `\f`, `\n`, `\r`, `\t`, and control characters `< 0x20` as `\u00xx`.
- **`-r` (raw output)**: if a top-level emitted value is a JSON string, write its raw UTF-8 text without quotes (followed by `\n`). Non-strings are still serialized as compact JSON.

### 2. RFC 8259 JSON Parser (Zero External Crates)
- Must accurately parse `null`, `true`, `false`, signed integers and floating-point numbers (including exponents `e`/`E`), strings with all standard escapes including `\uXXXX` and UTF-16 surrogate pairs (`\uD83D\uDE00`), arbitrarily nested arrays, and objects (last key wins on duplicate keys).
- Reject trailing garbage, trailing commas, unescaped control characters in strings, or malformed numbers with exit code `3`.

### 3. Filter Language & Builtins
Must match `minijq.py` exactly:
- **Identity & Pipes**: `.`, `expr1 | expr2` (fan-out streaming).
- **Field & Optional Access**: `.foo`, `.a.b.c`, `.["foo"]`, and optional `.a?` (returns `null` instead of error when applied to non-objects). Field access on `null` returns `null`.
- **Indexing & Slicing**: `.[0]`, `.[-1]` (negative index from end, out-of-bounds returns `null`), `.[1:3]`, `.[:2]`, `.[-2:]` (works on arrays and strings by Unicode codepoint). Optional `?` returns `null` on type mismatch.
- **Iterator**: `.[]` emits all elements of an array in order, or all values of an object in **sorted-key** order. `.[]?` emits nothing on non-iterable values.
- **Constructors**: array `[e1, e2, ...]` (collects all emitted values), object `{k: expr, "k2": expr2}` (sorted keys on output).
- **Comparisons & Logic**: `==`, `!=`, `<`, `<=`, `>`, `>=` (using jq total type ordering: `null < false < true < number < string < array < object`, with `1 == 1.0` true and `true != 1`), `and`, `or`, `not` (prefix `not expr` and pipeline `| not`).
- **Builtins**:
  - `select(cond)`: emits input if `cond` produces a truthy value (anything except `false` and `null`).
  - `map(expr)`: maps over array elements, collecting all outputs into a new array.
  - `length`: `0` for `null`, codepoint count for string, element/key count for array/object, `abs(n)` for number, exit `4` for boolean.
  - `keys`: sorted string keys for object, `[0..len-1]` for array, exit `4` otherwise.
  - `type`: `"null"`, `"boolean"`, `"number"`, `"string"`, `"array"`, `"object"`.
  - `sort_by(expr)`: stable sort of array elements by evaluated key using jq total ordering.
  - `add`: folds array elements (`null` skipped; empty/all-null -> `null`; numbers summed; strings concatenated; arrays concatenated; objects merged with later keys winning; mixed types or non-array -> exit `4`).

### 4. Exit Codes
- `0`: Success.
- `2`: Invalid CLI arguments, unknown flags, or filter syntax error.
- `3`: Invalid input JSON on `stdin`.
- `4`: Runtime type error (e.g., `.a` on integer without `?`, `.[0]` on object without `?`, `.[]` on scalar, `add` on mixed types).

## Deliverables & Constraints
- Modify `src/main.rs` (and keep `Cargo.toml` with **zero** `[dependencies]`).
- Must compile with `rustc -O --edition 2021 src/main.rs` with zero warnings and pass all 20 differential tests in `tests/test_minijq_port.py`.
