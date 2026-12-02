# Task: Zero-Dependency Python Bytecode VM + Mark-Sweep GC Port to Rust (`minivm`)

## Objective

Port the reference Python Stack-Based Bytecode Virtual Machine (`minivm.py`) to **zero-dependency Rust 2021** (`Cargo.toml` + `src/main.rs`) with 100% behavioral parity on stdout, `--stats` JSON metrics, and exit codes.

Your Rust binary will be compiled directly with:
```bash
rustc -O --edition 2021 src/main.rs -o minivm
```
and tested differentially against `minivm.py` across 20 test cases.

---

## CLI Contract

```text
minivm [--gas N] [--gc-threshold K] [--stats]
```

- Reads a UTF-8 JSON bytecode program from `stdin`.
- `--gas N`: Maximum instruction steps allowed (default `1000000`, integer `>= 1`).
- `--gc-threshold K`: Trigger Mark-Sweep GC before heap allocation whenever `live_heap >= K` (default `64`, integer `>= 1`).
- `--stats`: When exiting cleanly (`rc = 0`), append a single compact JSON line with sorted keys to `stdout`:
  ```json
  {"gc_runs":<int>,"live_heap":<int>,"max_frames":<int>,"steps":<int>}
  ```

### Exit Codes

| Code | Meaning |
|------|---------|
| `0`  | Program completed cleanly (`HALT` or `RET` from root frame) |
| `3`  | Invalid CLI arguments, malformed JSON, or invalid bytecode program structure |
| `5`  | Call frame overflow (`max_frames = 64`) or value stack overflow (`max_stack = 4096`) |
| `6`  | Gas limit exhausted |
| `7`  | Uncaught exception (`THROW` with no active `TRY_BEGIN` handler) |
| `8`  | Runtime error (type mismatch, arity mismatch, division/modulo by zero, out-of-bounds index, stack underflow, invalid `TRY_END`) |

All non-zero exits MUST write a non-empty diagnostic message to `stderr`.

---

## Language & VM Semantics (Must Match `minivm.py` Exactly)

1. **Values**:
   - `null`, `bool`, `int` (64-bit signed), `str`, `list` (heap-allocated mutable array), `closure` (heap-allocated function index + captured mutable upvalue cells).
   - Truthiness: only `null` and `false` are falsy; all other values (including `0` and `""`) are truthy.
   - `DIV` and `MOD` truncate toward zero (matching Rust `i64` `/` and `%`).
   - `EQ` checks strict type + value equality for primitives (`bool` is never equal to `int`) and heap identity for `list` and `closure`.
2. **Closures & Shared Mutable Upvalues**:
   - `MAKE_CLOSURE func_idx captures` where `captures` is a list of `[is_local_bool, slot_idx]`.
   - When `is_local` is `true`, if the current frame already created a heap `Cell` for `slot_idx`, reuse that **same** `Cell` so sibling closures and the enclosing frame share mutable state.
   - When `is_local` is `false`, copy the `Cell` reference from `frame.upvalues[slot_idx]`.
3. **Tail Call Optimization (`TAIL_CALL`)**:
   - Replaces the current call frame in-place without increasing call-stack depth (50,000 recursive tail calls must run in constant `max_frames <= 4`).
4. **Exception Handling (`TRY_BEGIN`, `TRY_END`, `THROW`)**:
   - `TRY_BEGIN catch_ip` records `(frame_depth, stack_depth, catch_ip)`.
   - `THROW` unwinds `frames` and `stack` across arbitrary call depths to the nearest handler, pushes the thrown value onto the operand stack, and jumps to `catch_ip`.
5. **Mark-Sweep Garbage Collector**:
   - Triggered before allocating any heap object (`List`, `Closure`, `Cell`) whenever `live_heap >= gc_threshold`.
   - Traces all roots: operand stack, every active frame's `locals`, `open_cells`, and `upvalues`, recursively through `List` elements, `Closure` upvalues, and `Cell` values.
   - Sweeps all unreachable heap objects and increments `gc_runs`.

---

## Requirements & Constraints

- **Zero external crates**: `Cargo.toml` MUST have no entries in `[dependencies]`.
- **Zero compiler warnings**: `rustc -O --edition 2021 src/main.rs` must emit no warnings.
- **No panics** on invalid JSON, malformed programs, type errors, or overflow conditions — return the exact exit code above.
