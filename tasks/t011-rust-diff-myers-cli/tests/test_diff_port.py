import os
import subprocess
import sys
import tempfile
from pathlib import Path
import pytest

WORK = Path.cwd()
PY_REF = WORK / "minidiff.py"
RS_SRC = WORK / "src" / "main.rs"


@pytest.fixture(scope="module")
def rust_bin():
    assert RS_SRC.is_file(), f"Missing Rust source at {RS_SRC}"
    tmp_dir = Path(tempfile.mkdtemp(prefix="benchcraft_t011_"))
    exe = tmp_dir / ("minidiff.exe" if os.name == "nt" else "minidiff")
    res = subprocess.run(
        ["rustc", "-O", "--edition", "2021", str(RS_SRC), "-o", str(exe)],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert res.returncode == 0, f"rustc failed:\n{res.stderr}"
    return exe


def _run_both(rust_bin: Path, args: list[str]):
    py = subprocess.run([sys.executable, str(PY_REF), *args], capture_output=True, text=True, timeout=15)
    rs = subprocess.run([str(rust_bin), *args], capture_output=True, text=True, timeout=15)
    return py, rs


def _write(tmp: Path, name: str, content: str | bytes) -> str:
    p = tmp / name
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_text(content, encoding="utf-8")
    return str(p)


def test_01_identical_files_exit_0(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "line1\nline2\nline3\n")
    b = _write(tmp_path, "b.txt", "line1\nline2\nline3\n")
    py, rs = _run_both(rust_bin, [a, b])
    assert rs.returncode == 0 == py.returncode
    assert rs.stdout == "" == py.stdout


def test_02_identical_files_stat(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "x\ny\n")
    b = _write(tmp_path, "b.txt", "x\ny\n")
    py, rs = _run_both(rust_bin, ["--stat", a, b])
    assert rs.returncode == 0 == py.returncode
    assert rs.stdout.strip() == py.stdout.strip() == "+0 -0 =2"


def test_03_single_line_replacement(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "alpha\nbeta\ngamma\n")
    b = _write(tmp_path, "b.txt", "alpha\nBETA\ngamma\n")
    py, rs = _run_both(rust_bin, [a, b])
    assert rs.returncode == 1 == py.returncode
    assert rs.stdout == py.stdout


def test_04_pure_insertion(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "1\n3\n")
    b = _write(tmp_path, "b.txt", "1\n2\n3\n")
    py, rs = _run_both(rust_bin, [a, b])
    assert rs.returncode == 1 == py.returncode
    assert rs.stdout == py.stdout


def test_05_pure_deletion(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "1\n2\n3\n")
    b = _write(tmp_path, "b.txt", "1\n3\n")
    py, rs = _run_both(rust_bin, [a, b])
    assert rs.returncode == 1 == py.returncode
    assert rs.stdout == py.stdout


def test_06_stat_counts_parity(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "a\nb\nc\nd\n")
    b = _write(tmp_path, "b.txt", "a\nX\nc\nY\nZ\n")
    py, rs = _run_both(rust_bin, ["--stat", a, b])
    assert rs.returncode == 1 == py.returncode
    assert rs.stdout == py.stdout


def test_07_ignore_space_flag_matches(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "  hello   world \nfoo\n")
    b = _write(tmp_path, "b.txt", "hello world\n  foo  \n")
    py, rs = _run_both(rust_bin, ["-w", a, b])
    assert rs.returncode == 0 == py.returncode
    assert rs.stdout == ""


def test_08_ignore_space_long_flag_with_real_diff(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "a   b\nc\n")
    b = _write(tmp_path, "b.txt", "a b\nd\n")
    py, rs = _run_both(rust_bin, ["--ignore-space", "--stat", a, b])
    assert rs.returncode == 1 == py.returncode
    assert rs.stdout == py.stdout


def test_09_unified_zero_context(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "\n".join(f"L{i}" for i in range(10)) + "\n")
    b = _write(tmp_path, "b.txt", "\n".join("CHG" if i == 5 else f"L{i}" for i in range(10)) + "\n")
    py, rs = _run_both(rust_bin, ["-u", "0", a, b])
    assert rs.returncode == 1 == py.returncode
    assert rs.stdout == py.stdout


def test_10_multiple_separated_hunks(rust_bin, tmp_path):
    lines_a = [f"row{i}" for i in range(20)]
    lines_b = list(lines_a)
    lines_b[1] = "MOD1"
    lines_b[17] = "MOD17"
    a = _write(tmp_path, "a.txt", "\n".join(lines_a) + "\n")
    b = _write(tmp_path, "b.txt", "\n".join(lines_b) + "\n")
    py, rs = _run_both(rust_bin, ["--unified", "2", a, b])
    assert rs.returncode == 1 == py.returncode
    assert rs.stdout == py.stdout
    assert rs.stdout.count("@@") == 4


def test_11_empty_vs_nonempty_file(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "")
    b = _write(tmp_path, "b.txt", "new1\nnew2\n")
    py, rs = _run_both(rust_bin, [a, b])
    assert rs.returncode == 1 == py.returncode
    assert rs.stdout == py.stdout


def test_12_both_empty_files(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "")
    b = _write(tmp_path, "b.txt", "")
    py, rs = _run_both(rust_bin, [a, b])
    assert rs.returncode == 0 == py.returncode
    assert rs.stdout == ""


def test_13_non_utf8_bytes_no_panic(rust_bin, tmp_path):
    a = _write(tmp_path, "a.bin", b"ok\n\xff\xfe bad\n")
    b = _write(tmp_path, "b.bin", b"ok\n\xff\xfe changed\n")
    py, rs = _run_both(rust_bin, ["--stat", a, b])
    assert rs.returncode == 1 == py.returncode
    assert rs.stdout == py.stdout


def test_14_missing_file_returns_2(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "hi\n")
    py, rs = _run_both(rust_bin, [a, str(tmp_path / "nope.txt")])
    assert rs.returncode == 2 == py.returncode
    assert rs.stderr.strip() != ""


def test_15_invalid_unified_arg_returns_2(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "hi\n")
    b = _write(tmp_path, "b.txt", "hi\n")
    py, rs = _run_both(rust_bin, ["--unified", "-1", a, b])
    assert rs.returncode == 2 == py.returncode
    py2, rs2 = _run_both(rust_bin, ["--unified", "abc", a, b])
    assert rs2.returncode == 2 == py2.returncode


def test_16_unknown_flag_and_wrong_argc_return_2(rust_bin, tmp_path):
    a = _write(tmp_path, "a.txt", "hi\n")
    py, rs = _run_both(rust_bin, ["--bogus", a, a])
    assert rs.returncode == 2 == py.returncode
    py2, rs2 = _run_both(rust_bin, [a])
    assert rs2.returncode == 2 == py2.returncode
