# Task: WebAssembly Text (WAT-MVP) Subset Interpreter Port to Zero-Dependency Rust (`miniwasm`)

## Objective

Port the reference Python WebAssembly Text (WAT-MVP) subset interpreter (`miniwasm.py`) to **zero-dependency Rust** (`Cargo.toml` + `src/main.rs`) with 100% behavioral parity on `stdout` and exact exit codes.

Your Rust binary will be compiled directly with:
```bash
rustc -O --edition 2021 src/main.rs -o miniwasm
```
and tested differentially against `miniwasm.py` across 22 test cases.

> **IMPORTANT Rust Toolchain Compatibility**: The evaluation sandbox may run **`rustc 1.63.0` (`--edition 2021`)**. Do **not** use Rust 1.65+ syntax or std APIs such as `let ... else`, `Option::is_some_and`, `usize::div_ceil`, or `OnceLock`. Stick to clean Rust 2021 idioms (`match`, `if let`, standard collections) that compile with **zero warnings** on `rustc 1.63+`.

---

## CLI Contract

```text
miniwasm [--entry main] [--args 10,20] [--fuel N]
```

- Reads a UTF-8 WAT S-expression module `(module ...)` from `stdin`.
- `--entry NAME`: Entry function name (default `"main"`; leading `$` is optional, so `main` and `$main` refer to the same function `$main`).
- `--args CSV`: Optional comma-separated 32-bit integer arguments (decimal or `0x` hex, signed or unsigned 32-bit). Empty or omitted means 0 arguments.
- `--fuel N`: Maximum instruction steps allowed (default `1000000`, integer `>= 1`).
- **Output on success (`rc = 0`)**:
  - Every `call $host.print` (built-in host function with signature `(param i32)` -> void) emits its signed decimal `i32` argument followed by `\n`.
  - When the entry function finishes cleanly, if it declares `(result i32)`, emit the signed decimal `i32` return value followed by `\n`; if it has void return (no `(result i32)`), emit an empty line `"\n"`.

### Exit Codes

| Code | Meaning |
|------|---------|
| `0`  | Execution completed cleanly |
| `2`  | CLI argument error, WAT syntax/parse error, or static validation error (unknown symbol, immutable global write, unmatched `end`/`else`, invalid `br` depth, missing entry function, entry arity mismatch, memory > 16 pages) |
| `5`  | Call-stack overflow (depth > 64) or value-stack overflow (> 4096) |
| `6`  | Fuel limit exhausted |
| `7`  | `call_indirect` table index out of bounds or callee signature mismatch trap |
| `8`  | Arithmetic trap (`i32.div_s`/`div_u`/`rem_s`/`rem_u` by zero, or `i32.div_s` overflow `INT32_MIN / -1`) |
| `9`  | Linear memory out-of-bounds trap, `unreachable` trap, or runtime stack underflow |

Every non-zero exit MUST print a non-empty diagnostic message to `stderr`.

---

## WAT-MVP Language & VM Semantics (Must Match `miniwasm.py` Exactly)

1. **Lexing & Module Structure**:
   - Supports `;; ...` line comments and nestable `(; ... ;)` block comments.
   - Top-level `(module ...)` supports:
     - `(memory N)`: `0 <= N <= 16` pages (`65536` bytes per page, zero-initialized; default 0 if omitted).
     - `(global $name (mut i32) (i32.const V))` and immutable `(global $name i32 (i32.const V))`.
     - `(table $f0 $f1 ...)`: function table indexed `0, 1, ...` for `call_indirect`.
     - `(func $name (param $a i32)* (result i32)? (local $x i32)* instr...)`: supports both named `(param $a i32)` / `(local $x i32)` and unnamed `(param i32 ...)` / `(local i32 ...)`.
     - Built-in `$host.print` has signature `(param i32)` -> void and cannot be shadowed.
2. **Exact 32-Bit Two's-Complement Arithmetic**:
   - `i32.const N` (accepts decimal/hex in `-2147483648..=4294967295`, wrapped to `i32`).
   - `i32.add`, `i32.sub`, `i32.mul`: wrapping 32-bit arithmetic.
   - `i32.div_s`, `i32.rem_s`: truncated toward zero; `div_s` traps (`rc=8`) on `/ 0` and `INT32_MIN / -1`; `rem_s` traps (`rc=8`) on `% 0` and returns `0` for `INT32_MIN % -1`.
   - `i32.div_u`, `i32.rem_u`: unsigned 32-bit; trap (`rc=8`) on `0`.
   - `i32.and`, `i32.or`, `i32.xor`, `i32.shl`, `i32.shr_s`, `i32.shr_u`, `i32.rotl` (shift/rotate count masked with `& 31`), `i32.clz`, `i32.popcnt`.
   - `i32.eqz`, `i32.eq`, `i32.ne`, `i32.lt_s`, `i32.lt_u`, `i32.gt_s`, `i32.gt_u`, `i32.le_s`, `i32.le_u`, `i32.ge_s`, `i32.ge_u` (push `1` or `0`).
3. **Locals, Globals, Parametric & Control Flow**:
   - `local.get`, `local.set`, `local.tee`, `global.get`, `global.set` (by `$name` or numeric index; writing immutable global is a static error `rc=2`).
   - `nop`, `drop`, `select` (pops `cond`, `v2`, `v1`; pushes `v1` if `cond != 0` else `v2`), `unreachable`, `return`.
   - `block [(result i32)] ... end`, `loop [(result i32)] ... end`, `if [(result i32)] ... [else ...] end`, `br D`, `br_if D`.
     - Depth `0` targets the innermost enclosing structured block; branching to a `loop` jumps to loop start and unwinds stack to loop entry height; branching to `block`/`if` jumps after `end` preserving its `0` or `1` result value; branching past all structured blocks targets the enclosing function (equivalent to `return`).
   - `call $fn` and `call_indirect (param ...)* (result i32)?` (pops `i32` table index, checks bounds and exact `(param_count, has_result)` signature, traps `rc=7` on violation).
4. **Linear Memory**:
   - `i32.load`, `i32.store`, `i32.load8_u`, `i32.load8_s`, `i32.store8` with optional `offset=K` (`0 <= K <= 0xFFFFFFFF`).
   - Effective address is computed in 64-bit unsigned arithmetic `u64(u32(addr)) + u64(offset)` (preventing 32-bit wraparound bypasses!). Out-of-bounds access traps with `rc=9`. Little-endian byte order.

---

## Requirements & Constraints

- **Zero external crates**: `Cargo.toml` MUST have no entries in `[dependencies]`.
- **Rust 1.63+ compatible**: Compiles cleanly with `rustc -O --edition 2021` with **zero compiler warnings**.
- **No panics** on any invalid input, arithmetic overflow, OOB access, or recursion overflow.
