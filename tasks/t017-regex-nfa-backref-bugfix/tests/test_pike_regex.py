import ast
import inspect
import subprocess
import sys
from pathlib import Path

import pytest

import pike_regex
from pike_regex import fullmatch, search


def test_01_ast_forbids_re_and_regex_imports():
    tree = ast.parse(inspect.getsource(pike_regex))
    banned = {"re", "regex"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root not in banned, f"Forbidden import: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            assert root not in banned, f"Forbidden from-import: {node.module}"


def test_02_basic_literal_and_dot_search():
    m = search("a.c", "zzabczz")
    assert m is not None
    assert m.group(0) == "abc"
    assert m.span(0) == (2, 5)
    assert search("a.c", "a\nc") is None


def test_03_fullmatch_vs_search_semantics():
    assert fullmatch("ab|abc", "abc") is not None
    assert fullmatch("ab|abc", "abc").group(0) == "abc"
    assert fullmatch("ab", "abc") is None
    m = search("ab", "xxabyy")
    assert m is not None and m.span() == (2, 4)


def test_04_nullable_repetition_star_of_star_no_hang():
    m1 = search("(a*)*b", "aaab")
    assert m1 is not None and m1.group(0) == "aaab"
    m2 = search("(a*)*b", "b")
    assert m2 is not None and m2.group(0) == "b"
    assert search("(a*)*b", "aaaa") is None


def test_05_nullable_alternation_loop_no_hang():
    m1 = search("(|a)*b", "aab")
    assert m1 is not None and m1.group(0) == "aab"
    m2 = search("(|a)+b", "b")
    assert m2 is not None and m2.group(0) == "b"
    assert fullmatch("(|a)+", "aaa") is not None


def test_06_redos_linear_time_proof():
    mod_dir = str(Path(pike_regex.__file__).resolve().parent)
    script = (
        "import sys, time\n"
        f"sys.path.insert(0, {mod_dir!r})\n"
        "import pike_regex\n"
        "t0 = time.perf_counter()\n"
        "m = pike_regex.search('(a?){25}a{25}', 'a' * 25)\n"
        "dt = time.perf_counter() - t0\n"
        "assert m is not None and m.group(0) == 'a' * 25\n"
        "print(f'{dt:.6f}')\n"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("ReDoS timeout: (a?){25}a{25} exceeded 1.5s (exponential blowup)")
    assert proc.returncode == 0, f"Child failed: {proc.stderr}"
    elapsed = float(proc.stdout.strip())
    assert elapsed < 0.2, f"Expected linear time < 0.2s, got {elapsed:.4f}s"


def test_07_greedy_vs_lazy_plus_capture():
    m_lazy = search("(a+?)(a+)", "aaaa")
    assert m_lazy is not None
    assert m_lazy.groups() == ("a", "aaa")

    m_greedy = search("(a+)(a+)", "aaaa")
    assert m_greedy is not None
    assert m_greedy.groups() == ("aaa", "a")


def test_08_lazy_star_and_question_quantifiers():
    m_tag = search("<.*?>", "<a><b><c>")
    assert m_tag is not None and m_tag.group(0) == "<a>"

    m_star = search("a*?", "aaa")
    assert m_star is not None and m_star.span() == (0, 0) and m_star.group(0) == ""

    m_q = search("a??", "a")
    assert m_q is not None and m_q.span() == (0, 0)


def test_09_lazy_brace_quantifier():
    m_lazy = search("a{1,4}?", "aaaa")
    assert m_lazy is not None and m_lazy.group(0) == "a"
    m_greedy = search("a{1,4}", "aaaa")
    assert m_greedy is not None and m_greedy.group(0) == "aaaa"


def test_10_competing_alternation_capture_isolation():
    m = search("(a|ab)(c|bc)", "abc")
    assert m is not None
    assert m.group(0) == "abc"
    assert m.groups() == ("a", "bc")
    assert m.span(1) == (0, 1)
    assert m.span(2) == (1, 3)


def test_11_parallel_capture_branches_no_corruption():
    m1 = search("(foo|foobar)(baz|barbaz)", "foobarbaz")
    assert m1 is not None
    assert m1.groups() == ("foo", "barbaz")

    m2 = search("(x+y|x+)(y+z|z)", "xxyyz")
    assert m2 is not None
    assert m2.groups() == ("xxy", "yz")


def test_12_unmatched_optional_capture_group():
    m = fullmatch("(a)(b)?(c)", "ac")
    assert m is not None
    assert m.group(1) == "a"
    assert m.group(2) is None
    assert m.span(2) == (-1, -1)
    assert m.group(3) == "c"
    assert m.groups() == ("a", None, "c")
    assert m.groups(default="") == ("a", "", "c")


def test_13_non_capturing_group_preserves_indices():
    m = search(r"(?:foo|bar)-(\d+)", "xx bar-42 yy")
    assert m is not None
    assert m.group(0) == "bar-42"
    assert m.groups() == ("42",)


def test_14_char_class_ranges_and_shorthands():
    m1 = search(r"[a-z]+_\d+", "ID: item_2026!")
    assert m1 is not None and m1.group(0) == "item_2026"

    m2 = search(r"[\w]+@\w+\.\w+", "mail=dev_1@bench.org;")
    assert m2 is not None and m2.group(0) == "dev_1@bench.org"

    m3 = search(r"\s+", "abc \t\n def")
    assert m3 is not None and m3.group(0) == " \t\n "


def test_15_negated_char_class_matches_newline():
    m = search("[^a-z]+", "abc\n123def")
    assert m is not None
    assert m.group(0) == "\n123"
    assert m.span() == (3, 7)


def test_16_char_class_escaped_bracket_and_leading_dash():
    m1 = search(r"[-a\]b]+", "zz-a]b-yy")
    assert m1 is not None and m1.group(0) == "-a]b-"

    m2 = search(r"[a-]+", "xxa-a-yy")
    assert m2 is not None and m2.group(0) == "a-a-"


def test_17_multiline_caret_and_dollar_anchors():
    text = "alpha\nbeta\ngamma"
    assert search("^beta$", text, multiline=False) is None
    m = search("^beta$", text, multiline=True)
    assert m is not None
    assert m.group(0) == "beta"
    assert m.span() == (6, 10)


def test_18_empty_string_anchors_and_word_boundary():
    m_empty = search("^$", "")
    assert m_empty is not None and m_empty.span() == (0, 0)
    assert search(r"\b", "") is None
    assert search(r"\b", "   ---   ") is None


def test_19_word_boundary_extraction():
    m = search(r"\bcat\b", "concatenate cat!")
    assert m is not None
    assert m.group(0) == "cat"
    assert m.span() == (12, 15)
    assert search(r"\bcat\b", "scatter") is None


def test_20_match_index_error_and_structured_log_parse():
    m = search(r"^\[([A-Z]+)\]\s+user=([\w-]+)\s+msg=(.*?)$", "[WARN]  user=alice-1 msg=disk full", multiline=True)
    assert m is not None
    assert m.groups() == ("WARN", "alice-1", "disk full")
    with pytest.raises(IndexError):
        m.group(4)
    with pytest.raises(IndexError):
        m.span(-1)
