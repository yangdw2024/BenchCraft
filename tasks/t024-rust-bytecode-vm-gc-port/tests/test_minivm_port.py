"""Rigorous 20-test differential suite for MiniVM Python-to-Rust port (T-024)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

WORK_ROOT = Path.cwd()
PY_CLI = WORK_ROOT / "minivm.py"
RS_SRC = WORK_ROOT / "src" / "main.rs"
CARGO_TOML = WORK_ROOT / "Cargo.toml"

_BUILD_DIR = Path(tempfile.mkdtemp(prefix="minivm_build_"))
RS_BIN = _BUILD_DIR / ("minivm.exe" if os.name == "nt" else "minivm")

_COMPILE_RESULT: subprocess.CompletedProcess[str] | None = None


def _ensure_compiled() -> subprocess.CompletedProcess[str]:
    global _COMPILE_RESULT
    if _COMPILE_RESULT is None:
        _COMPILE_RESULT = subprocess.run(
            ["rustc", "-O", "--edition", "2021", str(RS_SRC), "-o", str(RS_BIN)],
            capture_output=True,
            text=True,
            timeout=30,
        )
    return _COMPILE_RESULT


def _run_pair(
    program: dict[str, Any] | str,
    args: list[str] | None = None,
) -> tuple[subprocess.CompletedProcess[bytes], subprocess.CompletedProcess[bytes]]:
    comp = _ensure_compiled()
    assert comp.returncode == 0, f"Rust compile failed:\n{comp.stderr}"
    cli_args = args or []
    payload = program if isinstance(program, str) else json.dumps(program)
    raw = payload.encode("utf-8")
    py_res = subprocess.run([sys.executable, str(PY_CLI), *cli_args], input=raw, capture_output=True, timeout=20)
    rs_res = subprocess.run([str(RS_BIN), *cli_args], input=raw, capture_output=True, timeout=20)
    return py_res, rs_res


def _assert_parity(
    program: dict[str, Any] | str,
    args: list[str] | None = None,
    expect_rc: int = 0,
) -> str:
    py_res, rs_res = _run_pair(program, args)
    assert py_res.returncode == expect_rc, f"Python rc={py_res.returncode}, stderr={py_res.stderr.decode('utf-8', 'replace')}"
    assert rs_res.returncode == expect_rc, f"Rust rc={rs_res.returncode}, stderr={rs_res.stderr.decode('utf-8', 'replace')}"
    if expect_rc == 0:
        py_out = py_res.stdout.decode("utf-8").replace("\r\n", "\n")
        rs_out = rs_res.stdout.decode("utf-8").replace("\r\n", "\n")
        assert rs_out == py_out, f"Output mismatch:\nPY:\n{py_out!r}\nRS:\n{rs_out!r}"
        return rs_out
    assert rs_res.stderr.strip(), f"Expected non-empty stderr on error rc={expect_rc}"
    return ""


def test_01_rust_compiles_zero_warnings():
    comp = _ensure_compiled()
    assert comp.returncode == 0, comp.stderr
    assert RS_BIN.exists()
    assert "warning:" not in comp.stderr.lower(), f"Compiler warnings found:\n{comp.stderr}"


def test_02_zero_external_crates_in_cargo_toml():
    assert CARGO_TOML.exists(), "Missing Cargo.toml"
    parsed = tomllib.loads(CARGO_TOML.read_text(encoding="utf-8"))
    assert not parsed.get("dependencies"), "External crates are forbidden in Cargo.toml"


def test_03_arithmetic_trunc_div_mod_and_strings():
    prog = {
        "functions": [{
            "arity": 0,
            "num_locals": 0,
            "code": [
                ["PUSH_INT", 17], ["PUSH_INT", 5], ["ADD"], ["PRINT"],
                ["PUSH_INT", 17], ["PUSH_INT", 5], ["SUB"], ["PRINT"],
                ["PUSH_INT", -7], ["PUSH_INT", 2], ["DIV"], ["PRINT"],
                ["PUSH_INT", -7], ["PUSH_INT", 2], ["MOD"], ["PRINT"],
                ["PUSH_INT", 7], ["PUSH_INT", -2], ["DIV"], ["PRINT"],
                ["PUSH_INT", 7], ["PUSH_INT", -2], ["MOD"], ["PRINT"],
                ["PUSH_STR", "Hello, "], ["PUSH_STR", "世界🚀"], ["ADD"], ["PRINT"],
                ["HALT"],
            ],
        }]
    }
    out = _assert_parity(prog)
    assert out == "22\n12\n-3\n-1\n-3\n1\nHello, 世界🚀\n"


def test_04_comparisons_equality_truthiness_and_dup_pop():
    prog = {
        "functions": [{
            "arity": 0,
            "num_locals": 0,
            "code": [
                ["PUSH_BOOL", True], ["PUSH_INT", 1], ["EQ"], ["PRINT"],
                ["PUSH_INT", 5], ["DUP"], ["EQ"], ["PRINT"],
                ["PUSH_STR", "abc"], ["PUSH_STR", "abd"], ["LT"], ["PRINT"],
                ["PUSH_NULL"], ["NOT"], ["PRINT"],
                ["PUSH_BOOL", False], ["NOT"], ["PRINT"],
                ["PUSH_INT", 0], ["NOT"], ["PRINT"],
                ["PUSH_STR", ""], ["NOT"], ["PRINT"],
                ["PUSH_INT", 99], ["POP"],
                ["HALT"],
            ],
        }]
    }
    out = _assert_parity(prog)
    assert out == "false\ntrue\ntrue\ntrue\ntrue\nfalse\nfalse\n"


def test_05_lists_creation_mutation_len_and_nested_print():
    prog = {
        "functions": [{
            "arity": 0,
            "num_locals": 1,
            "code": [
                ["PUSH_INT", 10],
                ["PUSH_STR", "hi"],
                ["PUSH_BOOL", True],
                ["PUSH_NULL"],
                ["MAKE_LIST", 2],
                ["MAKE_LIST", 3],
                ["STORE_LOCAL", 0],
                ["LOAD_LOCAL", 0], ["PRINT"],
                ["LOAD_LOCAL", 0], ["LIST_LEN"], ["PRINT"],
                ["LOAD_LOCAL", 0], ["PUSH_INT", 1], ["PUSH_STR", "ok\"\\"], ["LIST_SET"],
                ["LOAD_LOCAL", 0], ["PUSH_INT", 1], ["LIST_GET"], ["PRINT"],
                ["LOAD_LOCAL", 0], ["PRINT"],
                ["HALT"],
            ],
        }]
    }
    out = _assert_parity(prog)
    assert out == '[10, "hi", [true, null]]\n3\nok"\\\n[10, "ok\\"\\\\", [true, null]]\n'


def test_06_control_flow_loop_sum_and_factorial():
    # Compute sum 1..100 in a loop
    prog = {
        "functions": [{
            "arity": 0,
            "num_locals": 2,  # 0: i, 1: acc
            "code": [
                ["PUSH_INT", 1], ["STORE_LOCAL", 0],
                ["PUSH_INT", 0], ["STORE_LOCAL", 1],
                # pc=4: loop condition i < 101
                ["LOAD_LOCAL", 0], ["PUSH_INT", 101], ["LT"], ["JMP_IF_FALSE", 17],
                ["LOAD_LOCAL", 1], ["LOAD_LOCAL", 0], ["ADD"], ["STORE_LOCAL", 1],
                ["LOAD_LOCAL", 0], ["PUSH_INT", 1], ["ADD"], ["STORE_LOCAL", 0],
                ["JMP", 4],
                # pc=17: done
                ["LOAD_LOCAL", 1], ["PRINT"], ["HALT"],
            ],
        }]
    }
    out = _assert_parity(prog, ["--stats"])
    lines = out.strip().splitlines()
    assert lines[0] == "5050"
    stats = json.loads(lines[1])
    assert stats["max_frames"] == 1


def test_07_function_calls_and_recursion_fibonacci():
    # fn 1: fib(self_fn, n) -> arity 2
    prog = {
        "functions": [
            {
                "arity": 0,
                "num_locals": 1,
                "code": [
                    ["MAKE_CLOSURE", 1, []], ["STORE_LOCAL", 0],
                    ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 0], ["PUSH_INT", 12], ["CALL", 2],
                    ["PRINT"], ["HALT"],
                ],
            },
            {
                "arity": 2,  # 0: fib_fn, 1: n
                "num_locals": 2,
                "code": [
                    ["LOAD_LOCAL", 1], ["PUSH_INT", 2], ["LT"], ["JMP_IF_FALSE", 6],
                    ["LOAD_LOCAL", 1], ["RET"],
                    # pc=6: fib(n-1) + fib(n-2)
                    ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 0],
                    ["LOAD_LOCAL", 1], ["PUSH_INT", 1], ["SUB"], ["CALL", 2],
                    ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 0],
                    ["LOAD_LOCAL", 1], ["PUSH_INT", 2], ["SUB"], ["CALL", 2],
                    ["ADD"], ["RET"],
                ],
            },
        ]
    }
    out = _assert_parity(prog, ["--stats"])
    lines = out.strip().splitlines()
    assert lines[0] == "144"
    stats = json.loads(lines[1])
    assert stats["max_frames"] == 13


def test_08_closure_single_capture_counter():
    # fn 1: make_counter(start) -> returns closure fn 2 that increments & returns captured cell
    prog = {
        "functions": [
            {
                "arity": 0,
                "num_locals": 2,
                "code": [
                    ["MAKE_CLOSURE", 1, []], ["PUSH_INT", 10], ["CALL", 1], ["STORE_LOCAL", 0],
                    ["MAKE_CLOSURE", 1, []], ["PUSH_INT", 100], ["CALL", 1], ["STORE_LOCAL", 1],
                    ["LOAD_LOCAL", 0], ["CALL", 0], ["PRINT"],
                    ["LOAD_LOCAL", 0], ["CALL", 0], ["PRINT"],
                    ["LOAD_LOCAL", 1], ["CALL", 0], ["PRINT"],
                    ["LOAD_LOCAL", 0], ["CALL", 0], ["PRINT"],
                    ["HALT"],
                ],
            },
            {
                "arity": 1,  # 0: count
                "num_locals": 1,
                "code": [
                    ["MAKE_CLOSURE", 2, [[True, 0]]],
                    ["RET"],
                ],
            },
            {
                "arity": 0,
                "num_locals": 0,
                "code": [
                    ["LOAD_UPVAL", 0], ["PUSH_INT", 1], ["ADD"], ["DUP"], ["STORE_UPVAL", 0], ["RET"],
                ],
            },
        ]
    }
    out = _assert_parity(prog)
    assert out == "11\n12\n101\n13\n"


def test_09_shared_mutable_upvalue_between_sibling_closures():
    # fn 1: make_pair(init) -> mutates local AFTER creating closures, returns [inc, get] sharing same Cell!
    prog = {
        "functions": [
            {
                "arity": 0,
                "num_locals": 3,  # 0: pair, 1: inc, 2: get
                "code": [
                    ["MAKE_CLOSURE", 1, []], ["PUSH_INT", 5], ["CALL", 1], ["STORE_LOCAL", 0],
                    ["LOAD_LOCAL", 0], ["PUSH_INT", 0], ["LIST_GET"], ["STORE_LOCAL", 1],
                    ["LOAD_LOCAL", 0], ["PUSH_INT", 1], ["LIST_GET"], ["STORE_LOCAL", 2],
                    ["LOAD_LOCAL", 2], ["CALL", 0], ["PRINT"],  # 15 (factory added 10!)
                    ["LOAD_LOCAL", 1], ["PUSH_INT", 4], ["CALL", 1], ["POP"],
                    ["LOAD_LOCAL", 2], ["CALL", 0], ["PRINT"],  # 19
                    ["LOAD_LOCAL", 1], ["PUSH_INT", 6], ["CALL", 1], ["POP"],
                    ["LOAD_LOCAL", 2], ["CALL", 0], ["PRINT"],  # 25
                    ["HALT"],
                ],
            },
            {
                "arity": 1,  # 0: x
                "num_locals": 3,  # 1: inc, 2: get
                "code": [
                    ["MAKE_CLOSURE", 2, [[True, 0]]], ["STORE_LOCAL", 1],
                    ["MAKE_CLOSURE", 3, [[True, 0]]], ["STORE_LOCAL", 2],
                    # Mutate x AFTER creating both closures
                    ["LOAD_LOCAL", 0], ["PUSH_INT", 10], ["ADD"], ["STORE_LOCAL", 0],
                    ["LOAD_LOCAL", 1], ["LOAD_LOCAL", 2], ["MAKE_LIST", 2], ["RET"],
                ],
            },
            {
                "arity": 1,  # inc(delta)
                "num_locals": 1,
                "code": [
                    ["LOAD_UPVAL", 0], ["LOAD_LOCAL", 0], ["ADD"], ["DUP"], ["STORE_UPVAL", 0], ["RET"],
                ],
            },
            {
                "arity": 0,  # get()
                "num_locals": 0,
                "code": [
                    ["LOAD_UPVAL", 0], ["RET"],
                ],
            },
        ]
    }
    out = _assert_parity(prog)
    assert out == "15\n19\n25\n"


def test_10_nested_three_level_closure_upvalue_chain():
    # Grandparent (fn 1) -> Parent (fn 2) -> Child (fn 3) all share grandparent's local 0
    prog = {
        "functions": [
            {
                "arity": 0,
                "num_locals": 1,
                "code": [
                    ["MAKE_CLOSURE", 1, []], ["PUSH_INT", 1], ["CALL", 1], ["STORE_LOCAL", 0],
                    ["LOAD_LOCAL", 0], ["CALL", 0], ["PRINT"],
                    ["LOAD_LOCAL", 0], ["CALL", 0], ["PRINT"],
                    ["HALT"],
                ],
            },
            {
                "arity": 1,  # 0: val
                "num_locals": 1,
                "code": [
                    ["MAKE_CLOSURE", 2, [[True, 0]]], ["CALL", 0], ["RET"],
                ],
            },
            {
                "arity": 0,
                "num_locals": 0,
                "code": [
                    ["LOAD_UPVAL", 0], ["PUSH_INT", 2], ["MUL"], ["STORE_UPVAL", 0],
                    ["MAKE_CLOSURE", 3, [[False, 0]]], ["RET"],
                ],
            },
            {
                "arity": 0,
                "num_locals": 0,
                "code": [
                    ["LOAD_UPVAL", 0], ["PUSH_INT", 3], ["ADD"], ["DUP"], ["STORE_UPVAL", 0], ["RET"],
                ],
            },
        ]
    }
    out = _assert_parity(prog)
    assert out == "5\n8\n"


def test_11_tail_call_optimization_50000_depth():
    # Tail-recursive sum(self, n, acc): if n == 0 return acc else tail_call self(self, n-1, acc+n)
    prog = {
        "functions": [
            {
                "arity": 0,
                "num_locals": 1,
                "code": [
                    ["MAKE_CLOSURE", 1, []], ["STORE_LOCAL", 0],
                    ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 0], ["PUSH_INT", 50000], ["PUSH_INT", 0],
                    ["CALL", 3], ["PRINT"], ["HALT"],
                ],
            },
            {
                "arity": 3,  # 0: self, 1: n, 2: acc
                "num_locals": 3,
                "code": [
                    ["LOAD_LOCAL", 1], ["PUSH_INT", 0], ["EQ"], ["JMP_IF_FALSE", 6],
                    ["LOAD_LOCAL", 2], ["RET"],
                    # pc=6
                    ["LOAD_LOCAL", 0],
                    ["LOAD_LOCAL", 0],
                    ["LOAD_LOCAL", 1], ["PUSH_INT", 1], ["SUB"],
                    ["LOAD_LOCAL", 2], ["LOAD_LOCAL", 1], ["ADD"],
                    ["TAIL_CALL", 3],
                ],
            },
        ]
    }
    out = _assert_parity(prog, ["--gas", "2000000", "--stats"])
    lines = out.strip().splitlines()
    assert lines[0] == "1250025000"
    stats = json.loads(lines[1])
    assert stats["max_frames"] <= 4


def test_12_mutual_tail_recursion_even_odd():
    # is_even(even_fn, odd_fn, n) / is_odd(even_fn, odd_fn, n) with n=20000
    prog = {
        "functions": [
            {
                "arity": 0,
                "num_locals": 2,
                "code": [
                    ["MAKE_CLOSURE", 1, []], ["STORE_LOCAL", 0],
                    ["MAKE_CLOSURE", 2, []], ["STORE_LOCAL", 1],
                    ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 1], ["PUSH_INT", 20000],
                    ["CALL", 3], ["PRINT"],
                    ["LOAD_LOCAL", 1], ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 1], ["PUSH_INT", 19999],
                    ["CALL", 3], ["PRINT"],
                    ["HALT"],
                ],
            },
            {
                "arity": 3,  # is_even(e, o, n)
                "num_locals": 3,
                "code": [
                    ["LOAD_LOCAL", 2], ["PUSH_INT", 0], ["EQ"], ["JMP_IF_FALSE", 6],
                    ["PUSH_BOOL", True], ["RET"],
                    ["LOAD_LOCAL", 1], ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 1],
                    ["LOAD_LOCAL", 2], ["PUSH_INT", 1], ["SUB"], ["TAIL_CALL", 3],
                ],
            },
            {
                "arity": 3,  # is_odd(e, o, n)
                "num_locals": 3,
                "code": [
                    ["LOAD_LOCAL", 2], ["PUSH_INT", 0], ["EQ"], ["JMP_IF_FALSE", 6],
                    ["PUSH_BOOL", False], ["RET"],
                    ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 1],
                    ["LOAD_LOCAL", 2], ["PUSH_INT", 1], ["SUB"], ["TAIL_CALL", 3],
                ],
            },
        ]
    }
    out = _assert_parity(prog, ["--gas", "2000000", "--stats"])
    lines = out.strip().splitlines()
    assert lines[:2] == ["true", "true"]
    stats = json.loads(lines[2])
    assert stats["max_frames"] <= 4


def test_13_try_catch_same_frame_and_try_end():
    prog = {
        "functions": [{
            "arity": 0,
            "num_locals": 0,
            "code": [
                # First try completes normally
                ["TRY_BEGIN", 5],
                ["PUSH_STR", "ok"], ["PRINT"],
                ["TRY_END"],
                ["JMP", 7],
                # pc=5: catch (skipped)
                ["PRINT"], ["HALT"],
                # pc=7: second try throws
                ["TRY_BEGIN", 12],
                ["PUSH_INT", 1], ["PUSH_INT", 2],  # extra stack items to unwind
                ["PUSH_STR", "boom"], ["THROW"],
                # pc=12: catch
                ["PRINT"],
                ["PUSH_STR", "after"], ["PRINT"],
                ["HALT"],
            ],
        }]
    }
    out = _assert_parity(prog)
    assert out == "ok\nboom\nafter\n"


def test_14_nested_try_catch_unwind_across_multiple_frames():
    # main -> try(outer) -> fn1 -> try(inner) -> fn2 -> fn3 -> THROW("deep")
    # inner catches "deep", prints it, rethrows "rethrow" -> outer catches "rethrow"
    prog = {
        "functions": [
            {
                "arity": 0,
                "num_locals": 0,
                "code": [
                    ["TRY_BEGIN", 6],
                    ["PUSH_INT", 999],  # sentinel on stack before try? no, inside try so unwound
                    ["MAKE_CLOSURE", 1, []], ["CALL", 0],
                    ["TRY_END"],
                    ["JMP", 7],
                    # pc=6: outer catch receives "rethrown"
                    ["PRINT"],
                    ["HALT"],
                ],
            },
            {
                "arity": 0,
                "num_locals": 0,
                "code": [
                    ["TRY_BEGIN", 6],
                    ["MAKE_CLOSURE", 2, []], ["CALL", 0],
                    ["TRY_END"],
                    ["PUSH_NULL"], ["RET"],
                    # pc=6: inner catch receives "deep"
                    ["PRINT"],
                    ["PUSH_STR", "rethrown"], ["THROW"],
                ],
            },
            {
                "arity": 0,
                "num_locals": 0,
                "code": [
                    ["PUSH_INT", 42],  # junk left on stack
                    ["MAKE_CLOSURE", 3, []], ["CALL", 0],
                    ["RET"],
                ],
            },
            {
                "arity": 0,
                "num_locals": 0,
                "code": [
                    ["PUSH_STR", "deep"], ["THROW"],
                ],
            },
        ]
    }
    out = _assert_parity(prog)
    assert out == "deep\nrethrown\n"


def test_15_gc_stress_5000_unreachable_lists_preserves_live_closures_and_lists():
    # Hold a live nested list (local 0) and a live counter closure (local 1),
    # then allocate 5,000 temporary unreachable lists in a loop with --gc-threshold 32.
    prog = {
        "functions": [
            {
                "arity": 0,
                "num_locals": 3,  # 0: live_list, 1: counter_closure, 2: i
                "code": [
                    ["PUSH_STR", "alive"], ["PUSH_INT", 777], ["MAKE_LIST", 2],
                    ["MAKE_LIST", 1], ["STORE_LOCAL", 0],
                    ["MAKE_CLOSURE", 1, []], ["PUSH_INT", 10], ["CALL", 1], ["STORE_LOCAL", 1],
                    ["PUSH_INT", 0], ["STORE_LOCAL", 2],
                    # pc=11: loop i < 5000
                    ["LOAD_LOCAL", 2], ["PUSH_INT", 5000], ["LT"], ["JMP_IF_FALSE", 24],
                    ["LOAD_LOCAL", 2], ["PUSH_STR", "garbage"], ["MAKE_LIST", 2], ["POP"],
                    ["LOAD_LOCAL", 2], ["PUSH_INT", 1], ["ADD"], ["STORE_LOCAL", 2],
                    ["JMP", 11],
                    # pc=24: verify live objects survived GC uncorrupted
                    ["LOAD_LOCAL", 0], ["PRINT"],
                    ["LOAD_LOCAL", 1], ["CALL", 0], ["PRINT"],
                    ["LOAD_LOCAL", 1], ["CALL", 0], ["PRINT"],
                    ["HALT"],
                ],
            },
            {
                "arity": 1,
                "num_locals": 1,
                "code": [
                    ["MAKE_CLOSURE", 2, [[True, 0]]], ["RET"],
                ],
            },
            {
                "arity": 0,
                "num_locals": 0,
                "code": [
                    ["LOAD_UPVAL", 0], ["PUSH_INT", 5], ["ADD"], ["DUP"], ["STORE_UPVAL", 0], ["RET"],
                ],
            },
        ]
    }
    out = _assert_parity(prog, ["--gc-threshold", "32", "--stats"])
    lines = out.strip().splitlines()
    assert lines[:3] == ['[["alive", 777]]', "15", "20"]
    stats = json.loads(lines[3])
    assert stats["gc_runs"] >= 100
    assert stats["live_heap"] <= 32


def test_16_gc_cyclic_lists_reclaimed_without_leak():
    # Allocate 200 cyclic lists (lst[0] = lst) in a loop and discard each;
    # Mark-Sweep GC must reclaim cycles!
    prog = {
        "functions": [{
            "arity": 0,
            "num_locals": 2,  # 0: i, 1: tmp
            "code": [
                ["PUSH_INT", 0], ["STORE_LOCAL", 0],
                # pc=2: i < 200
                ["LOAD_LOCAL", 0], ["PUSH_INT", 200], ["LT"], ["JMP_IF_FALSE", 20],
                ["PUSH_NULL"], ["MAKE_LIST", 1], ["STORE_LOCAL", 1],
                ["LOAD_LOCAL", 1], ["PUSH_INT", 0], ["LOAD_LOCAL", 1], ["LIST_SET"],
                ["PUSH_NULL"], ["STORE_LOCAL", 1],
                ["LOAD_LOCAL", 0], ["PUSH_INT", 1], ["ADD"], ["STORE_LOCAL", 0],
                ["JMP", 2],
                # pc=20: done
                ["PUSH_STR", "cycles_ok"], ["PRINT"], ["HALT"],
            ],
        }]
    }
    out = _assert_parity(prog, ["--gc-threshold", "16", "--stats"])
    lines = out.strip().splitlines()
    assert lines[0] == "cycles_ok"
    stats = json.loads(lines[1])
    assert stats["gc_runs"] >= 10
    assert stats["live_heap"] <= 16


def test_17_exit_code_5_frame_overflow():
    # Non-tail infinite recursion hits MAX_FRAMES=64 -> rc=5
    prog = {
        "functions": [
            {
                "arity": 0,
                "num_locals": 1,
                "code": [
                    ["MAKE_CLOSURE", 1, []], ["STORE_LOCAL", 0],
                    ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 0], ["CALL", 1], ["HALT"],
                ],
            },
            {
                "arity": 1,
                "num_locals": 1,
                "code": [
                    ["LOAD_LOCAL", 0], ["LOAD_LOCAL", 0], ["CALL", 1], ["RET"],
                ],
            },
        ]
    }
    _assert_parity(prog, expect_rc=5)


def test_18_exit_code_6_gas_exhausted():
    prog = {
        "functions": [{
            "arity": 0,
            "num_locals": 0,
            "code": [["JMP", 0]],
        }]
    }
    _assert_parity(prog, ["--gas", "200"], expect_rc=6)


def test_19_exit_code_7_uncaught_exception():
    prog = {
        "functions": [{
            "arity": 0,
            "num_locals": 0,
            "code": [["PUSH_STR", "fatal"], ["THROW"]],
        }]
    }
    _assert_parity(prog, expect_rc=7)


def test_20_exit_codes_3_and_8_invalid_program_and_runtime_errors():
    # rc=3: malformed JSON & unknown opcode
    _assert_parity("{bad json", expect_rc=3)
    _assert_parity({"functions": [{"arity": 0, "num_locals": 0, "code": [["NO_SUCH_OP"]]}]}, expect_rc=3)
    # rc=8: div by zero, type mismatch, list OOB, arity mismatch
    _assert_parity({"functions": [{"arity": 0, "num_locals": 0, "code": [["PUSH_INT", 1], ["PUSH_INT", 0], ["DIV"], ["HALT"]]}]}, expect_rc=8)
    _assert_parity({"functions": [{"arity": 0, "num_locals": 0, "code": [["PUSH_INT", 1], ["PUSH_STR", "a"], ["ADD"], ["HALT"]]}]}, expect_rc=8)
    _assert_parity({"functions": [{"arity": 0, "num_locals": 0, "code": [["MAKE_LIST", 0], ["PUSH_INT", 0], ["LIST_GET"], ["HALT"]]}]}, expect_rc=8)
    _assert_parity({
        "functions": [
            {"arity": 0, "num_locals": 0, "code": [["MAKE_CLOSURE", 1, []], ["CALL", 0], ["HALT"]]},
            {"arity": 1, "num_locals": 1, "code": [["PUSH_NULL"], ["RET"]]},
        ]
    }, expect_rc=8)
