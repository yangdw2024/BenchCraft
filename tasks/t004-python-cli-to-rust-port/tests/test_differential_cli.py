from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
import pytest

WORK_ROOT = Path.cwd()
PY_CLI = WORK_ROOT / "logslice.py"
RS_SRC = WORK_ROOT / "src" / "main.rs"
CARGO_TOML = WORK_ROOT / "Cargo.toml"
RS_BIN = Path(tempfile.gettempdir()) / (f"logslice_rs_{os.getpid()}.exe" if os.name == "nt" else f"logslice_rs_{os.getpid()}")

SAMPLE_LOGS = (
    b'{"ts":"2026-11-26T01:00:00Z","level":"INFO","msg":"boot ok"}\n'
    b"NOT_JSON_LINE\n"
    b'{"ts":"2026-11-26T02:00:00Z","level":"error","msg":"db timeout"}\n'
    b'{"ts":"2026-11-26T03:00:00Z","level":"WARN","msg":"cache miss"}\n'
    b'{"ts":"2026-11-26T04:00:00+02:00","level":"ERROR","msg":"retry failed"}\n'
    b'{"ts":"2026-11-26T05:00:00Z","level":"DEBUG","msg":"trace step"}\n'
    b"\n"
)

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


def _run_pair(args: list[str], stdin_bytes: bytes = SAMPLE_LOGS) -> tuple[subprocess.CompletedProcess[bytes], subprocess.CompletedProcess[bytes]]:
    comp = _ensure_compiled()
    assert comp.returncode == 0, f"Rust compile failed: {comp.stderr}"
    py_res = subprocess.run([sys.executable, str(PY_CLI), *args], input=stdin_bytes, capture_output=True, timeout=10)
    rs_res = subprocess.run([str(RS_BIN), *args], input=stdin_bytes, capture_output=True, timeout=10)
    return py_res, rs_res


def _assert_line_parity(py_res: subprocess.CompletedProcess[bytes], rs_res: subprocess.CompletedProcess[bytes]) -> None:
    assert rs_res.returncode == py_res.returncode
    py_objs = [json.loads(l) for l in py_res.stdout.decode("utf-8").splitlines() if l.strip()]
    rs_objs = [json.loads(l) for l in rs_res.stdout.decode("utf-8").splitlines() if l.strip()]
    assert rs_objs == py_objs


def test_01_rust_compiles_cleanly():
    comp = _ensure_compiled()
    assert comp.returncode == 0, comp.stderr
    assert RS_BIN.exists()


def test_02_zero_external_crates_in_cargo_toml():
    if CARGO_TOML.exists():
        parsed = tomllib.loads(CARGO_TOML.read_text(encoding="utf-8"))
        assert not parsed.get("dependencies"), "External crates forbidden in Cargo.toml"


def test_03_compile_zero_warnings():
    comp = _ensure_compiled()
    assert comp.returncode == 0
    assert "warning:" not in comp.stderr.lower()


def test_04_level_case_insensitive_error():
    py_res, rs_res = _run_pair(["--level", "error"])
    _assert_line_parity(py_res, rs_res)
    assert len(py_res.stdout.splitlines()) == 2


def test_05_level_info():
    py_res, rs_res = _run_pair(["--level", "INFO"])
    _assert_line_parity(py_res, rs_res)
    assert len(py_res.stdout.splitlines()) == 1


def test_06_since_inclusive():
    py_res, rs_res = _run_pair(["--since", "2026-11-26T03:00:00Z"])
    _assert_line_parity(py_res, rs_res)


def test_07_until_inclusive():
    py_res, rs_res = _run_pair(["--until", "2026-11-26T02:00:00Z"])
    _assert_line_parity(py_res, rs_res)


def test_08_since_and_until_window_with_timezone():
    py_res, rs_res = _run_pair(["--since", "2026-11-26T01:30:00Z", "--until", "2026-11-26T03:00:00Z"])
    _assert_line_parity(py_res, rs_res)


def test_09_grep_case_sensitive():
    py_res, rs_res = _run_pair(["--grep", "timeout"])
    _assert_line_parity(py_res, rs_res)
    py_miss, rs_miss = _run_pair(["--grep", "TIMEOUT"])
    _assert_line_parity(py_miss, rs_miss)
    assert len(py_miss.stdout.splitlines()) == 0


def test_10_limit_truncates_output():
    py_res, rs_res = _run_pair(["--limit", "2"])
    _assert_line_parity(py_res, rs_res)
    assert len(py_res.stdout.splitlines()) == 2


def test_11_summary_counts_and_malformed():
    py_res, rs_res = _run_pair(["--summary"])
    assert rs_res.returncode == 0
    assert json.loads(rs_res.stdout.decode("utf-8")) == json.loads(py_res.stdout.decode("utf-8"))


def test_12_summary_combined_with_level_and_since():
    py_res, rs_res = _run_pair(["--level", "error", "--since", "2026-11-26T02:00:00Z", "--summary"])
    assert rs_res.returncode == 0
    assert json.loads(rs_res.stdout.decode("utf-8")) == json.loads(py_res.stdout.decode("utf-8"))


def test_13_file_flag_reads_disk_file(tmp_path: Path):
    f = tmp_path / "app.jsonl"
    f.write_bytes(SAMPLE_LOGS)
    py_res, rs_res = _run_pair(["--file", str(f), "--level", "WARN"], stdin_bytes=b"")
    _assert_line_parity(py_res, rs_res)


def test_14_empty_stdin_summary_zeros():
    py_res, rs_res = _run_pair(["--summary"], stdin_bytes=b"")
    assert rs_res.returncode == 0
    assert json.loads(rs_res.stdout.decode("utf-8")) == json.loads(py_res.stdout.decode("utf-8"))


def test_15_non_utf8_invalid_bytes_no_panic():
    dirty = b'\xff\xfe{"bad":1}\n{"ts":"2026-11-26T01:00:00Z","level":"INFO","msg":"ok \xff"}\n'
    py_res, rs_res = _run_pair(["--summary"], stdin_bytes=dirty)
    assert rs_res.returncode == 0
    rs_json = json.loads(rs_res.stdout.decode("utf-8"))
    py_json = json.loads(py_res.stdout.decode("utf-8"))
    assert rs_json["total"] == py_json["total"]
    assert rs_json["matched"] == py_json["matched"]
    assert rs_json["skipped_malformed"] == py_json["skipped_malformed"]


def test_16_invalid_since_exits_2():
    _, rs_res = _run_pair(["--since", "not-a-timestamp"])
    assert rs_res.returncode == 2
    assert rs_res.stderr.strip()


def test_17_invalid_limit_zero_or_negative_exits_2():
    _, r0 = _run_pair(["--limit", "0"])
    _, r1 = _run_pair(["--limit", "-3"])
    assert r0.returncode == 2
    assert r1.returncode == 2


def test_18_missing_flag_value_and_unknown_flag_exit_2():
    _, rm = _run_pair(["--level"])
    _, ru = _run_pair(["--unknown-opt"])
    assert rm.returncode == 2
    assert ru.returncode == 2
