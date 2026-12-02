"""Rigorous 22-test differential suite for MiniWasm Python-to-Rust port (T-031)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

WORK_ROOT = Path.cwd()
PY_CLI = WORK_ROOT / "miniwasm.py"
RS_SRC = WORK_ROOT / "src" / "main.rs"
CARGO_TOML = WORK_ROOT / "Cargo.toml"

_BUILD_DIR = Path(tempfile.mkdtemp(prefix="miniwasm_build_"))
RS_BIN = _BUILD_DIR / ("miniwasm.exe" if os.name == "nt" else "miniwasm")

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
    wat: str,
    args: list[str] | None = None,
) -> tuple[subprocess.CompletedProcess[bytes], subprocess.CompletedProcess[bytes]]:
    comp = _ensure_compiled()
    assert comp.returncode == 0, f"Rust compile failed:\n{comp.stderr}"
    cli_args = args or []
    raw = wat.encode("utf-8")
    py_res = subprocess.run(
        [sys.executable, str(PY_CLI), *cli_args],
        input=raw,
        capture_output=True,
        timeout=20,
    )
    rs_res = subprocess.run(
        [str(RS_BIN), *cli_args],
        input=raw,
        capture_output=True,
        timeout=20,
    )
    return py_res, rs_res


def _assert_parity(
    wat: str,
    args: list[str] | None = None,
    expect_rc: int = 0,
) -> str:
    py_res, rs_res = _run_pair(wat, args)
    assert py_res.returncode == expect_rc, (
        f"Python rc={py_res.returncode} (expected {expect_rc}), "
        f"stderr={py_res.stderr.decode('utf-8', 'replace')}"
    )
    assert rs_res.returncode == expect_rc, (
        f"Rust rc={rs_res.returncode} (expected {expect_rc}), "
        f"stderr={rs_res.stderr.decode('utf-8', 'replace')}"
    )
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


def test_03_i32_wraparound_arithmetic_and_nested_comments():
    wat = """
    ;; Top-level line comment
    (; outer block comment (; nested block comment ;) still outer ;)
    (module
      (func $main (result i32)
        ;; 0x7fffffff + 1 == -2147483648
        i32.const 0x7fffffff
        i32.const 1
        i32.add
        call $host.print

        ;; -2147483648 - 1 == 2147483647
        i32.const -2147483648
        i32.const 1
        i32.sub
        call $host.print

        ;; 0x10000 * 0x10000 == 0 (mod 2^32)
        i32.const 0x10000
        i32.const 0x10000
        i32.mul
        call $host.print

        ;; 100000 * 100000 wraps cleanly
        i32.const 100000
        i32.const 100000
        i32.mul
      )
    )
    """
    out = _assert_parity(wat)
    assert out == "-2147483648\n2147483647\n0\n1410065408\n"


def test_04_signed_vs_unsigned_div_rem():
    wat = """
    (module
      (func $main (result i32)
        ;; Truncated signed division & remainder
        i32.const -7  i32.const 2   i32.div_s  call $host.print
        i32.const -7  i32.const 2   i32.rem_s  call $host.print
        i32.const 7   i32.const -2  i32.div_s  call $host.print
        i32.const 7   i32.const -2  i32.rem_s  call $host.print
        ;; Wasm spec: INT32_MIN rem_s -1 == 0 (no trap!)
        i32.const -2147483648  i32.const -1  i32.rem_s  call $host.print
        ;; Unsigned division on 0xffffffff (-1)
        i32.const -1  i32.const 2   i32.div_u  call $host.print
        i32.const -1  i32.const 10  i32.rem_u
      )
    )
    """
    out = _assert_parity(wat)
    assert out == "-3\n-1\n-3\n1\n0\n2147483647\n5\n"


def test_05_bitwise_shifts_rotl_clz_popcnt():
    wat = """
    (module
      (func $main (result i32)
        i32.const 0x0f0f0f0f  i32.const 0x00ff00ff  i32.and  call $host.print
        i32.const 0x12340000  i32.const 0x00005678  i32.or   call $host.print
        i32.const -1          i32.const 0x0f0f0f0f  i32.xor  call $host.print
        ;; Shift count masked by & 31 (33 -> 1)
        i32.const 1           i32.const 33          i32.shl  call $host.print
        ;; Arithmetic vs logical right shift on negative value
        i32.const -16         i32.const 2           i32.shr_s call $host.print
        i32.const -16         i32.const 2           i32.shr_u call $host.print
        ;; Rotate left
        i32.const 0x80000001  i32.const 1           i32.rotl  call $host.print
        ;; clz & popcnt
        i32.const 0           i32.clz   call $host.print
        i32.const 16          i32.clz   call $host.print
        i32.const -1          i32.clz   call $host.print
        i32.const 0x55555555  i32.popcnt call $host.print
        i32.const -1          i32.popcnt
      )
    )
    """
    out = _assert_parity(wat)
    lines = out.strip().splitlines()
    assert lines == [
        str(0x000F000F),
        str(0x12345678),
        str(-252645136),
        "2",
        "-4",
        str(0x3FFFFFFC),
        "3",
        "32",
        "27",
        "0",
        "16",
        "32",
    ]


def test_06_comparisons_signed_vs_unsigned_and_select():
    wat = """
    (module
      (func $main (result i32)
        i32.const 0   i32.eqz   call $host.print
        i32.const 7   i32.eqz   call $host.print
        i32.const -1  i32.const 1  i32.lt_s  call $host.print
        i32.const -1  i32.const 1  i32.lt_u  call $host.print
        i32.const -1  i32.const 1  i32.gt_s  call $host.print
        i32.const -1  i32.const 1  i32.gt_u  call $host.print
        i32.const -5  i32.const -5 i32.le_s  call $host.print
        i32.const -5  i32.const -5 i32.ge_s  call $host.print
        ;; select: pushes v1=100 if cond!=0 else v2=200
        i32.const 100  i32.const 200  i32.const 1  select  call $host.print
        i32.const 100  i32.const 200  i32.const 0  select
      )
    )
    """
    out = _assert_parity(wat)
    assert out == "1\n0\n1\n0\n0\n1\n1\n1\n100\n200\n"


def test_07_nested_block_loop_if_else_multi_level_br():
    wat = """
    (module
      (func $main (result i32)
        (local $i i32)
        (local $sum i32)
        ;; Outer block returns i32 via br 2 from deep inside if->loop
        block (result i32)
          i32.const 1
          local.set $i
          loop
            local.get $i
            i32.const 10
            i32.gt_s
            if
              ;; Push garbage then break out of outer block with result $sum
              i32.const 9999
              local.get $sum
              br 2
            else
              ;; Skip i == 5 using br 1 (back to loop start after incrementing)
              local.get $i
              i32.const 5
              i32.eq
              if
                local.get $i
                i32.const 1
                i32.add
                local.set $i
                br 2
              end
              local.get $sum
              local.get $i
              i32.add
              local.set $sum
              local.get $i
              i32.const 1
              i32.add
              local.set $i
            end
            br 0
          end
          i32.const -1
        end
      )
    )
    """
    # Sum 1..10 excluding 5 => 55 - 5 = 50
    out = _assert_parity(wat)
    assert out == "50\n"


def test_08_void_entry_and_host_print_stream():
    wat = """
    (module
      (func $emit (param $n i32)
        (local $k i32)
        i32.const 0
        local.set $k
        block
          loop
            local.get $k
            local.get $n
            i32.ge_s
            br_if 1
            local.get $k
            i32.const 10
            i32.mul
            call $host.print
            local.get $k
            i32.const 1
            i32.add
            local.set $k
            br 0
          end
        end
      )
    )
    """
    out = _assert_parity(wat, ["--entry", "emit", "--args", "4"])
    assert out == "0\n10\n20\n30\n\n"


def test_09_recursive_factorial_and_entry_args():
    wat = """
    (module
      (func $fact (param $n i32) (result i32)
        local.get $n
        i32.const 1
        i32.le_s
        if
          i32.const 1
          return
        end
        local.get $n
        local.get $n
        i32.const 1
        i32.sub
        call $fact
        i32.mul
      )
    )
    """
    out1 = _assert_parity(wat, ["--entry", "fact", "--args", "12"])
    assert out1 == "479001600\n"
    out2 = _assert_parity(wat, ["--entry", "$fact", "--args", "0"])
    assert out2 == "1\n"


def test_10_mutual_recursion_even_odd():
    wat = """
    (module
      (func $is_even (param $n i32) (result i32)
        local.get $n
        i32.eqz
        if (result i32)
          i32.const 1
        else
          local.get $n
          i32.const 1
          i32.sub
          call $is_odd
        end
      )
      (func $is_odd (param $n i32) (result i32)
        local.get $n
        i32.eqz
        if (result i32)
          i32.const 0
        else
          local.get $n
          i32.const 1
          i32.sub
          call $is_even
        end
      )
    )
    """
    assert _assert_parity(wat, ["--entry", "is_even", "--args", "26"]) == "1\n"
    assert _assert_parity(wat, ["--entry", "is_even", "--args", "25"]) == "0\n"


def test_11_local_tee_and_mutable_globals():
    wat = """
    (module
      (global $acc (mut i32) (i32.const 10))
      (global $scale i32 (i32.const 3))

      (func $bump (param $delta i32) (result i32)
        (local $tmp i32)
        global.get $acc
        local.get $delta
        global.get $scale
        i32.mul
        i32.add
        local.tee $tmp
        global.set $acc
        local.get $tmp
      )

      (func $main (result i32)
        i32.const 5  call $bump  call $host.print
        i32.const -2 call $bump  call $host.print
        global.get 0
      )
    )
    """
    out = _assert_parity(wat)
    assert out == "25\n19\n19\n"


def test_12_call_indirect_dispatch_table():
    wat = """
    (module
      (table $add $sub $mul $host.print)

      (func $add (param i32 i32) (result i32)
        local.get 0
        local.get 1
        i32.add
      )
      (func $sub (param i32 i32) (result i32)
        local.get 0
        local.get 1
        i32.sub
      )
      (func $mul (param i32 i32) (result i32)
        local.get 0
        local.get 1
        i32.mul
      )
      (func $main (param $a i32) (param $b i32) (result i32)
        (local $acc i32)
        ;; dispatch table[0] = add(a, b)
        local.get $a  local.get $b  i32.const 0
        call_indirect (param i32 i32) (result i32)
        local.tee $acc
        ;; dispatch table[3] = $host.print(acc)
        i32.const 3
        call_indirect (param i32)

        ;; dispatch table[2] = mul(acc, sub(a, b))
        local.get $acc
        local.get $a  local.get $b  i32.const 1
        call_indirect (param i32 i32) (result i32)
        i32.const 2
        call_indirect (param i32 i32) (result i32)
      )
    )
    """
    # a=12, b=5 => add=17, sub=7, mul=119
    out = _assert_parity(wat, ["--args", "12,5"])
    assert out == "17\n119\n"


def test_13_call_indirect_traps_oob_and_sig_mismatch():
    # Out of bounds (index >= table len) -> rc=7
    wat_oob = """
    (module
      (table $f0)
      (func $f0 (result i32) i32.const 1)
      (func $main (result i32)
        i32.const 1
        call_indirect (result i32)
      )
    )
    """
    _assert_parity(wat_oob, expect_rc=7)

    # Negative index -> rc=7
    wat_neg = """
    (module
      (table $f0)
      (func $f0 (result i32) i32.const 1)
      (func $main (result i32)
        i32.const -1
        call_indirect (result i32)
      )
    )
    """
    _assert_parity(wat_neg, expect_rc=7)

    # Signature mismatch (param count) -> rc=7
    wat_sig = """
    (module
      (table $f0)
      (func $f0 (param i32) (result i32) local.get 0)
      (func $main (result i32)
        i32.const 10
        i32.const 20
        i32.const 0
        call_indirect (param i32 i32) (result i32)
      )
    )
    """
    _assert_parity(wat_sig, expect_rc=7)

    # Signature mismatch (result void vs i32) -> rc=7
    wat_ret_sig = """
    (module
      (table $f0)
      (func $f0 (param i32) nop)
      (func $main (result i32)
        i32.const 10
        i32.const 0
        call_indirect (param i32) (result i32)
      )
    )
    """
    _assert_parity(wat_ret_sig, expect_rc=7)


def test_14_linear_memory_little_endian_and_offset():
    wat = """
    (module
      (memory 1)
      (func $main (result i32)
        ;; Store 0x12345678 at addr 100 + offset=4 = 104
        i32.const 100
        i32.const 0x12345678
        i32.store offset=4

        ;; Read back bytes in little-endian order
        i32.const 104  i32.load8_u           call $host.print
        i32.const 104  i32.load8_u offset=1  call $host.print
        i32.const 104  i32.load8_u offset=2  call $host.print
        i32.const 104  i32.load8_u offset=3  call $host.print

        ;; Unaligned load at 105 (bytes: 56, 34, 12, 00 => 0x00123456)
        i32.const 105  i32.load
      )
    )
    """
    out = _assert_parity(wat)
    assert out == f"{0x78}\n{0x56}\n{0x34}\n{0x12}\n{0x00123456}\n"


def test_15_linear_memory_load8_s_load8_u_store8():
    wat = """
    (module
      (memory 1)
      (func $main (result i32)
        ;; store8 truncates 0x1280 to 0x80
        i32.const 10  i32.const 0x1280  i32.store8
        ;; store8 truncates -1 to 0xff at offset=1
        i32.const 10  i32.const -1      i32.store8 offset=1
        ;; store8 0x7f at offset=2
        i32.const 10  i32.const 0x7f    i32.store8 offset=2

        i32.const 10  i32.load8_u           call $host.print
        i32.const 10  i32.load8_s           call $host.print
        i32.const 10  i32.load8_u offset=1  call $host.print
        i32.const 10  i32.load8_s offset=1  call $host.print
        i32.const 10  i32.load8_s offset=2
      )
    )
    """
    out = _assert_parity(wat)
    assert out == "128\n-128\n255\n-1\n127\n"


def test_16_linear_memory_oob_wraparound_and_unreachable_traps():
    # Page boundary OOB: 1 page = 65536 bytes; 4-byte load at 65533 overflows -> rc=9
    wat_page = """
    (module
      (memory 1)
      (func $main (result i32)
        i32.const 65533
        i32.load
      )
    )
    """
    _assert_parity(wat_page, expect_rc=9)

    # 32-bit address wraparound attack: addr = -4 (0xfffffffc) + offset=8 MUST NOT wrap to 4 -> rc=9
    wat_wrap = """
    (module
      (memory 1)
      (func $main (result i32)
        i32.const -4
        i32.load offset=8
      )
    )
    """
    _assert_parity(wat_wrap, expect_rc=9)

    # Zero-page memory store -> rc=9
    wat_zero = """
    (module
      (func $main
        i32.const 0
        i32.const 42
        i32.store8
      )
    )
    """
    _assert_parity(wat_zero, expect_rc=9)

    # Explicit unreachable trap -> rc=9
    wat_unreach = """
    (module
      (func $main
        unreachable
      )
    )
    """
    _assert_parity(wat_unreach, expect_rc=9)


def test_17_arithmetic_traps_div_zero_and_int32_min_div_neg1():
    for expr in (
        "i32.const 10 i32.const 0 i32.div_s",
        "i32.const 10 i32.const 0 i32.div_u",
        "i32.const 10 i32.const 0 i32.rem_s",
        "i32.const 10 i32.const 0 i32.rem_u",
        "i32.const -2147483648 i32.const -1 i32.div_s",
    ):
        wat = f"(module (func $main (result i32) {expr}))"
        _assert_parity(wat, expect_rc=8)


def test_18_fuel_exhaustion_trap():
    wat = """
    (module
      (func $main
        loop
          br 0
        end
      )
    )
    """
    _assert_parity(wat, ["--fuel", "500"], expect_rc=6)


def test_19_call_stack_overflow_trap():
    wat = """
    (module
      (func $boom (param $n i32) (result i32)
        local.get $n
        i32.const 1
        i32.add
        call $boom
      )
      (func $main (result i32)
        i32.const 0
        call $boom
      )
    )
    """
    _assert_parity(wat, expect_rc=5)


def test_20_parse_and_static_validation_errors():
    # Unclosed paren
    _assert_parity("(module (func $main", expect_rc=2)
    # Unterminated block comment
    _assert_parity("(; unclosed (module (func $main))", expect_rc=2)
    # Mutating immutable global
    _assert_parity(
        "(module (global $c i32 (i32.const 5)) (func $main i32.const 1 global.set $c))",
        expect_rc=2,
    )
    # Invalid br depth
    _assert_parity("(module (func $main block br 2 end))", expect_rc=2)
    # Memory > 16 pages
    _assert_parity("(module (memory 17) (func $main nop))", expect_rc=2)
    # Wrong entry arg count
    _assert_parity("(module (func $main (param i32) nop))", ["--args", "1,2"], expect_rc=2)


def test_21_in_memory_bubble_sort_in_wat():
    # Sort 10 signed i32 values in linear memory using nested loops, print sorted sequence & checksum
    wat = """
    (module
      (memory 1)
      (func $put (param $idx i32) (param $val i32)
        local.get $idx
        i32.const 4
        i32.mul
        local.get $val
        i32.store
      )
      (func $get (param $idx i32) (result i32)
        local.get $idx
        i32.const 4
        i32.mul
        i32.load
      )
      (func $bubble (param $n i32)
        (local $i i32)
        (local $j i32)
        (local $a i32)
        (local $b i32)
        i32.const 0
        local.set $i
        block
          loop
            local.get $i
            local.get $n
            i32.ge_s
            br_if 1
            i32.const 0
            local.set $j
            block
              loop
                local.get $j
                local.get $n
                local.get $i
                i32.sub
                i32.const 1
                i32.sub
                i32.ge_s
                br_if 1
                local.get $j
                call $get
                local.set $a
                local.get $j
                i32.const 1
                i32.add
                call $get
                local.set $b
                local.get $a
                local.get $b
                i32.gt_s
                if
                  local.get $j
                  local.get $b
                  call $put
                  local.get $j
                  i32.const 1
                  i32.add
                  local.get $a
                  call $put
                end
                local.get $j
                i32.const 1
                i32.add
                local.set $j
                br 0
              end
            end
            local.get $i
            i32.const 1
            i32.add
            local.set $i
            br 0
          end
        end
      )
      (func $main (result i32)
        (local $k i32)
        (local $chk i32)
        i32.const 0  i32.const 42    call $put
        i32.const 1  i32.const -17   call $put
        i32.const 2  i32.const 0     call $put
        i32.const 3  i32.const 999   call $put
        i32.const 4  i32.const -500  call $put
        i32.const 5  i32.const 13    call $put
        i32.const 6  i32.const 13    call $put
        i32.const 7  i32.const -1    call $put
        i32.const 8  i32.const 256   call $put
        i32.const 9  i32.const -256  call $put

        i32.const 10
        call $bubble

        i32.const 0
        local.set $k
        block
          loop
            local.get $k
            i32.const 10
            i32.ge_s
            br_if 1
            local.get $k
            call $get
            call $host.print
            local.get $chk
            i32.const 31
            i32.mul
            local.get $k
            call $get
            i32.add
            local.set $chk
            local.get $k
            i32.const 1
            i32.add
            local.set $k
            br 0
          end
        end
        local.get $chk
      )
    )
    """
    out = _assert_parity(wat)
    lines = out.strip().splitlines()
    assert lines[:10] == ["-500", "-256", "-17", "-1", "0", "13", "13", "42", "256", "999"]


def test_22_in_memory_recursive_quicksort_in_wat():
    # Recursive Lomuto quicksort over 12 signed integers stored at offset=64 in linear memory
    wat = """
    (module
      (memory 1)
      (func $swap (param $i i32) (param $j i32)
        (local $ai i32)
        (local $aj i32)
        (local $tmp i32)
        local.get $i  i32.const 4  i32.mul  local.tee $ai  i32.load offset=64  local.set $tmp
        local.get $ai
        local.get $j  i32.const 4  i32.mul  local.tee $aj  i32.load offset=64
        i32.store offset=64
        local.get $aj
        local.get $tmp
        i32.store offset=64
      )
      (func $partition (param $lo i32) (param $hi i32) (result i32)
        (local $pivot i32)
        (local $i i32)
        (local $j i32)
        local.get $hi  i32.const 4  i32.mul  i32.load offset=64  local.set $pivot
        local.get $lo  local.set $i
        local.get $lo  local.set $j
        block
          loop
            local.get $j
            local.get $hi
            i32.ge_s
            br_if 1
            local.get $j  i32.const 4  i32.mul  i32.load offset=64
            local.get $pivot
            i32.le_s
            if
              local.get $i
              local.get $j
              call $swap
              local.get $i
              i32.const 1
              i32.add
              local.set $i
            end
            local.get $j
            i32.const 1
            i32.add
            local.set $j
            br 0
          end
        end
        local.get $i
        local.get $hi
        call $swap
        local.get $i
      )
      (func $qsort (param $lo i32) (param $hi i32)
        (local $p i32)
        local.get $lo
        local.get $hi
        i32.ge_s
        if
          return
        end
        local.get $lo
        local.get $hi
        call $partition
        local.set $p
        local.get $lo
        local.get $p
        i32.const 1
        i32.sub
        call $qsort
        local.get $p
        i32.const 1
        i32.add
        local.get $hi
        call $qsort
      )
      (func $main (result i32)
        (local $k i32)
        (local $xor_hash i32)
        ;; Populate 12 elements at byte offset 64 + 4*k
        i32.const 0   i32.const 88         i32.store offset=64
        i32.const 4   i32.const -1000      i32.store offset=64
        i32.const 8   i32.const 7          i32.store offset=64
        i32.const 12  i32.const 2147483647 i32.store offset=64
        i32.const 16  i32.const -2147483648 i32.store offset=64
        i32.const 20  i32.const 0          i32.store offset=64
        i32.const 24  i32.const -42        i32.store offset=64
        i32.const 28  i32.const 42         i32.store offset=64
        i32.const 32  i32.const 7          i32.store offset=64
        i32.const 36  i32.const 19         i32.store offset=64
        i32.const 40  i32.const -99        i32.store offset=64
        i32.const 44  i32.const 3          i32.store offset=64

        i32.const 0
        i32.const 11
        call $qsort

        i32.const 0
        local.set $k
        block
          loop
            local.get $k
            i32.const 12
            i32.ge_s
            br_if 1
            local.get $k  i32.const 4  i32.mul  i32.load offset=64
            call $host.print
            local.get $xor_hash
            i32.const 5
            i32.rotl
            local.get $k  i32.const 4  i32.mul  i32.load offset=64
            i32.xor
            local.set $xor_hash
            local.get $k  i32.const 1  i32.add  local.set $k
            br 0
          end
        end
        local.get $xor_hash
      )
    )
    """
    out = _assert_parity(wat)
    lines = out.strip().splitlines()
    assert lines[:12] == [
        "-2147483648",
        "-1000",
        "-99",
        "-42",
        "0",
        "3",
        "7",
        "7",
        "19",
        "42",
        "88",
        "2147483647",
    ]
