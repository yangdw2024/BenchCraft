import time
from md_parser import render_markdown


def test_01_empty_and_whitespace():
    assert render_markdown("") == ""
    assert render_markdown("   \n\n\t ") == ""


def test_02_headings_h1_to_h6():
    html = render_markdown("# H1\n## H2\n#### H4\n###### H6")
    assert "<h1>H1</h1>" in html
    assert "<h2>H2</h2>" in html
    assert "<h4>H4</h4>" in html
    assert "<h6>H6</h6>" in html


def test_03_paragraphs_and_hr():
    html = render_markdown("Line one\nline two.\n\n---\n\n***\n\nNext para.")
    assert "<p>Line one line two.</p>" in html
    assert html.count("<hr") == 2
    assert "<p>Next para.</p>" in html


def test_04_inline_bold_italic_strikethrough():
    html = render_markdown("Hello **bold**, *italic*, and ~~removed~~.")
    assert "<strong>bold</strong>" in html
    assert "<em>italic</em>" in html
    assert "<del>removed</del>" in html


def test_05_nested_inline_bold_inside_italic():
    html = render_markdown("Mix **bold *and italic*** text.")
    assert "<strong>" in html and "<em>" in html


def test_06_inline_code_single_backtick_escapes_html():
    html = render_markdown("Check `a < b & c > d` inline.")
    assert "<code>a &lt; b &amp; c &gt; d</code>" in html


def test_07_inline_code_multi_backtick_delimiter():
    html = render_markdown("Use `` `x < y` `` safely.")
    assert "<code>`x &lt; y`</code>" in html
    assert "<y" not in html


def test_08_fenced_code_with_lang_and_xss_escape():
    md = "```python\ndef f(x):\n    return '<script>alert(1)</script>'\n```"
    html = render_markdown(md)
    assert '<pre><code class="language-python">' in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<script>" not in html


def test_09_fenced_code_without_lang_and_unclosed_fence():
    md = "```\nplain & raw <tag>\n"
    html = render_markdown(md)
    assert "<pre><code>" in html
    assert "plain &amp; raw &lt;tag&gt;" in html


def test_10_nested_blockquotes_three_levels():
    md = "> level 1\n>> level 2\n>>> level 3"
    html = render_markdown(md)
    assert html.count("<blockquote>") >= 3
    assert "level 1" in html and "level 2" in html and "level 3" in html


def test_11_nested_unordered_lists():
    md = "- item A\n  - sub A1\n    - leaf A1a\n  - sub A2\n- item B"
    html = render_markdown(md)
    assert html.count("<ul>") >= 3
    assert "leaf A1a" in html and "item B" in html


def test_12_ordered_lists():
    md = "1. first\n2. second\n3. third"
    html = render_markdown(md)
    assert "<ol>" in html
    assert "<li>first</li>" in html and "<li>third</li>" in html


def test_13_gfm_table_with_left_center_right_alignment():
    md = "| Name | Role | Score |\n| :--- | :---: | ---: |\n| Alice | Admin | 98 |\n| Bob | Dev | 85 |"
    html = render_markdown(md)
    assert "<table>" in html and "<thead>" in html and "<tbody>" in html
    assert "text-align:left" in html
    assert "text-align:center" in html
    assert "text-align:right" in html
    assert "Alice" in html and "85" in html


def test_14_safe_https_and_mailto_links():
    md = "[Docs](https://example.com/docs?a=1&b=2) and [Mail](mailto:dev@example.com)"
    html = render_markdown(md)
    assert 'href="https://example.com/docs?a=1&amp;b=2"' in html
    assert 'href="mailto:dev@example.com"' in html


def test_15_xss_javascript_protocol_blocked():
    md = "[click](javascript:alert(1)) and [mixed](  JaVaScRiPt:alert(2))"
    html = render_markdown(md)
    assert "javascript:" not in html.lower()
    assert "click" in html and "mixed" in html


def test_16_xss_data_and_vbscript_blocked():
    md = "[bad1](data:text/html,<script>alert(1)</script>) [bad2](vbscript:msgbox(1))"
    html = render_markdown(md)
    assert "data:text/html" not in html.lower()
    assert "vbscript:" not in html.lower()


def test_17_backslash_escapes_prevent_formatting():
    html = render_markdown(r"Literal \*stars\* and \`code\` and \~~no\~~.")
    assert "<em>" not in html
    assert "<code>" not in html
    assert "*stars*" in html


def test_18_raw_html_in_paragraph_escaped():
    html = render_markdown("Inline <img src=x onerror=alert(1)> should be escaped.")
    assert "<img" not in html
    assert "&lt;img" in html


def test_19_redos_unclosed_markers_linear_time():
    evil = ("*" * 5000) + " " + ("`" * 5000) + " " + ("~" * 2000) + " end"
    t0 = time.perf_counter()
    out = render_markdown(evil)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert "end" in out
    assert elapsed_ms < 150.0


def test_20_deep_blockquote_and_mixed_blocks():
    md = "# Intro\n\n> Quote **bold**\n>\n> - list in quote\n\nFinal."
    html = render_markdown(md)
    assert "<h1>Intro</h1>" in html
    assert "<blockquote>" in html
    assert "<strong>bold</strong>" in html
    assert "<ul><li>list in quote</li></ul>" in html
    assert "<p>Final.</p>" in html
