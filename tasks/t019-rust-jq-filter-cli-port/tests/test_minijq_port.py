from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
import pytest

WORK_ROOT = Path.cwd()
PY_CLI = WORK_ROOT / "minijq.py"
RS_SRC = WORK_ROOT / "src" / "main.rs"
CARGO_TOML = WORK_ROOT / "Cargo.toml"

_BUILD_DIR = Path(tempfile.mkdtemp(prefix="minijq_build_"))
RS_BIN = _BUILD_DIR / ("minijq.exe" if os.name == "nt" else "minijq")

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
    args: list[str],
    stdin_text: str,
) -> tuple[subprocess.CompletedProcess[bytes], subprocess.CompletedProcess[bytes]]:
    comp = _ensure_compiled()
    assert comp.returncode == 0, f"Rust compile failed:\n{comp.stderr}"
    raw = stdin_text.encode("utf-8")
    py_res = subprocess.run([sys.executable, str(PY_CLI), *args], input=raw, capture_output=True, timeout=10)
    rs_res = subprocess.run([str(RS_BIN), *args], input=raw, capture_output=True, timeout=10)
    return py_res, rs_res


def _assert_parity(args: list[str], stdin_text: str, expect_rc: int = 0) -> str:
    py_res, rs_res = _run_pair(args, stdin_text)
    assert py_res.returncode == expect_rc, f"Python rc={py_res.returncode}, stderr={py_res.stderr.decode('utf-8', 'replace')}"
    assert rs_res.returncode == expect_rc, f"Rust rc={rs_res.returncode}, stderr={rs_res.stderr.decode('utf-8', 'replace')}"
    if expect_rc == 0:
        py_out = py_res.stdout.decode("utf-8").replace("\r\n", "\n")
        rs_out = rs_res.stdout.decode("utf-8").replace("\r\n", "\n")
        assert rs_out == py_out, f"Output mismatch for {args}:\nPY:\n{py_out!r}\nRS:\n{rs_out!r}"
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


def test_03_identity_and_nested_json_sorted_keys():
    doc = '{"z": [3, {"b": true, "a": null}], "a": -42, "m": 1.5}'
    out = _assert_parity(["."], doc)
    assert out == '{"a":-42,"m":1.5,"z":[3,{"a":null,"b":true}]}\n'


def test_04_unicode_escapes_and_surrogate_pairs():
    doc = r'{"greeting":"Hello \u4e16\u754c","emoji":"\uD83D\uDE00","esc":"a\"b\\c\nd\te"}'
    out = _assert_parity(["."], doc)
    assert "世界" in out and "😀" in out
    out_raw = _assert_parity(["-r", ".emoji"], doc)
    assert out_raw == "😀\n"


def test_05_chained_fields_and_missing_null():
    doc = '{"a":{"b":{"c":99}}}'
    assert _assert_parity([".a.b.c"], doc) == "99\n"
    assert _assert_parity([".a.b.missing"], doc) == "null\n"
    assert _assert_parity([".a.missing.deep"], doc) == "null\n"
    assert _assert_parity(['.a["b"]["c"]'], doc) == "99\n"


def test_06_optional_field_access_on_non_object():
    assert _assert_parity([".a?"], "123") == "null\n"
    assert _assert_parity([".a?"], "[1, 2, 3]") == "null\n"
    assert _assert_parity([".a?.b?"], '"hello"') == "null\n"


def test_07_array_positive_negative_and_oob_indices():
    doc = '["alpha", "beta", "gamma", "delta"]'
    assert _assert_parity([".[0]"], doc) == '"alpha"\n'
    assert _assert_parity([".[-1]"], doc) == '"delta"\n'
    assert _assert_parity([".[-2]"], doc) == '"gamma"\n'
    assert _assert_parity([".[99]"], doc) == "null\n"
    assert _assert_parity([".[-99]"], doc) == "null\n"


def test_08_array_and_string_slices():
    arr = "[10, 20, 30, 40, 50]"
    assert _assert_parity([".[1:3]"], arr) == "[20,30]\n"
    assert _assert_parity([".[:2]"], arr) == "[10,20]\n"
    assert _assert_parity([".[-2:]"], arr) == "[40,50]\n"
    assert _assert_parity([".[3:1]"], arr) == "[]\n"
    assert _assert_parity([".[1:4]"], '"αβγδε"') == '"βγδ"\n'


def test_09_iterator_fanout_array_and_object_sorted():
    assert _assert_parity([".[]"], "[1, 2, 3]") == "1\n2\n3\n"
    assert _assert_parity([".[]"], '{"c": 3, "a": 1, "b": 2}') == "1\n2\n3\n"
    assert _assert_parity([".[]?"], "42") == ""


def test_10_pipe_chaining_and_fanout():
    doc = '{"teams":[{"members":["ann","bob"]},{"members":["cat"]}]}'
    out = _assert_parity([".teams[] | .members[]"], doc)
    assert out == '"ann"\n"bob"\n"cat"\n'


def test_11_select_comparisons_and_boolean_logic():
    doc = '[{"n":"a","v":1,"ok":true},{"n":"b","v":1.0,"ok":false},{"n":"c","v":5,"ok":true},{"n":"d","v":10,"ok":true}]'
    out = _assert_parity([".[] | select(.v >= 1 and .v <= 5 and .ok) | .n"], doc)
    assert out == '"a"\n"c"\n'
    out2 = _assert_parity([".[] | select(.v == 1.0 and not .ok) | .n"], doc)
    assert out2 == '"b"\n'
    assert _assert_parity(["true == 1"], "null") == "false\n"
    assert _assert_parity(["1 == 1.0"], "null") == "true\n"
    assert _assert_parity(["false | not"], "null") == "true\n"


def test_12_map_transform_and_filter():
    doc = '[{"id":1,"score":40},{"id":2,"score":85},{"id":3,"score":92}]'
    out = _assert_parity(["map(select(.score >= 80) | .id)"], doc)
    assert out == "[2,3]\n"


def test_13_array_and_object_constructors():
    doc = '{"name":"Ada","scores":[10,20,30],"active":true}'
    out = _assert_parity(['{user: .name, "total": (.scores | add), meta: [.active, (.scores | length)]}'], doc)
    assert out == '{"meta":[true,3],"total":60,"user":"Ada"}\n'


def test_14_builtins_length_keys_type():
    assert _assert_parity(["length"], "null") == "0\n"
    assert _assert_parity(["length"], '"你好!"') == "3\n"
    assert _assert_parity(["length"], "[1,2,3,4]") == "4\n"
    assert _assert_parity(["length"], '{"b":1,"a":2}') == "2\n"
    assert _assert_parity(["length"], "-7") == "7\n"
    assert _assert_parity(["keys"], '{"z":1,"a":2,"m":3}') == '["a","m","z"]\n'
    assert _assert_parity(["keys"], "[10,20,30]") == "[0,1,2]\n"
    assert _assert_parity(["map(type)"], '[null,true,1,"x",[],{}]') == '["null","boolean","number","string","array","object"]\n'


def test_15_builtin_sort_by_stable_and_mixed_types():
    doc = '[{"id":"a","k":2},{"id":"b","k":1},{"id":"c","k":2},{"id":"d","k":1}]'
    out = _assert_parity(["sort_by(.k) | map(.id)"], doc)
    assert out == '["b","d","a","c"]\n'


def test_16_builtin_add_numbers_strings_arrays_objects_nulls():
    assert _assert_parity(["add"], "[]") == "null\n"
    assert _assert_parity(["add"], "[null, null]") == "null\n"
    assert _assert_parity(["add"], "[1, 2, null, 3]") == "6\n"
    assert _assert_parity(["add"], "[1, 2.5]") == "3.5\n"
    assert _assert_parity(["add"], '["foo", null, "bar"]') == '"foobar"\n'
    assert _assert_parity(["add"], "[[1,2],[3]]") == "[1,2,3]\n"
    assert _assert_parity(["add"], '[{"a":1,"b":2},{"b":9,"c":3}]') == '{"a":1,"b":9,"c":3}\n'


def test_17_raw_and_compact_flags():
    doc = '["hello world", 42, true]'
    out_r = _assert_parity(["-r", ".[]"], doc)
    assert out_r == "hello world\n42\ntrue\n"
    out_rc = _assert_parity(["-rc", ".[0]"], doc)
    assert out_rc == "hello world\n"
    out_c = _assert_parity(["-c", "."], '{"b": 1, "a": 2}')
    assert out_c == '{"a":2,"b":1}\n'


def test_18_exit_code_2_syntax_and_cli_errors():
    _assert_parity([".a |"], '{"a":1}', expect_rc=2)
    _assert_parity(["select(.a"], '{"a":1}', expect_rc=2)
    _assert_parity(["-z", "."], "1", expect_rc=2)
    _assert_parity([], "1", expect_rc=2)


def test_19_exit_code_3_invalid_input_json():
    _assert_parity(["."], "{bad json}", expect_rc=3)
    _assert_parity(["."], "[1, 2,]", expect_rc=3)
    _assert_parity(["."], "123 trailing", expect_rc=3)


def test_20_exit_code_4_runtime_type_errors():
    _assert_parity([".a"], "42", expect_rc=4)
    _assert_parity([".[0]"], '{"a":1}', expect_rc=4)
    _assert_parity([".[]"], "true", expect_rc=4)
    _assert_parity(["add"], '[1, "two"]', expect_rc=4)
    _assert_parity(["length"], "true", expect_rc=4)
