"""Zero-dependency GFM subset Markdown parser using Python 3.11+ standard library."""

from __future__ import annotations

import bisect
import html
import re

_ASCII_PUNCTUATION = set(r"""!"#$%&'()*+,-./:;<=>?@[\]^_`{|}~""")

_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_HR_RE = re.compile(r"^ {0,3}(?:(\*[ \t]*){3,}|(-[ \t]*){3,}|(_[ \t]*){3,})$")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_UL_RE = re.compile(r"^([ \t]*)([-*+])[ \t]+(.*)$")
_OL_RE = re.compile(r"^([ \t]*)(\d+)\.[ \t]+(.*)$")
_TABLE_SEP_CELL_RE = re.compile(r"^:?-+:?$")

_SAFE_SCHEMES = {"http", "https", "mailto"}


def render_markdown(text: str) -> str:
    """Convert a GFM subset Markdown string into sanitized HTML."""
    if not text or not text.strip():
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    blocks = _parse_blocks(lines)
    return "\n".join(blocks)


def _expand_indent(ws: str) -> int:
    return len(ws.replace("\t", "    "))


def _is_safe_url(url: str) -> bool:
    cleaned = url.strip()
    if not cleaned:
        return False
    # Strip ASCII control characters and whitespace for scheme inspection
    compact = "".join(ch for ch in cleaned if ord(ch) > 0x20)
    if not compact:
        return False
    if compact.startswith(("#", "/")):
        return True
    # Check if there is a scheme before any path/query/fragment delimiter
    colon_idx = compact.find(":")
    if colon_idx == -1:
        return True
    for delim in ("/", "?", "#"):
        delim_idx = compact.find(delim)
        if delim_idx != -1 and delim_idx < colon_idx:
            return True
    scheme = compact[:colon_idx].lower()
    return scheme in _SAFE_SCHEMES


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith(r"\|"):
        stripped = stripped[:-1]

    cells: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(stripped)
    while i < n:
        ch = stripped[i]
        if ch == "\\" and i + 1 < n and stripped[i + 1] == "|":
            buf.append("|")
            i += 2
        elif ch == "|":
            cells.append("".join(buf).strip())
            buf = []
            i += 1
        else:
            buf.append(ch)
            i += 1
    cells.append("".join(buf).strip())
    return cells


def _parse_table_alignments(sep_line: str) -> list[str | None] | None:
    if "|" not in sep_line:
        return None
    cells = _split_table_row(sep_line)
    if not cells:
        return None
    alignments: list[str | None] = []
    for cell in cells:
        if not cell or not _TABLE_SEP_CELL_RE.match(cell):
            return None
        left = cell.startswith(":")
        right = cell.endswith(":")
        if left and right:
            alignments.append("center")
        elif left:
            alignments.append("left")
        elif right:
            alignments.append("right")
        else:
            alignments.append(None)
    return alignments


def _is_table_start(lines: list[str], idx: int) -> list[str | None] | None:
    if idx + 1 >= len(lines):
        return None
    header_line = lines[idx]
    sep_line = lines[idx + 1]
    if not header_line.strip() or "|" not in header_line:
        return None
    alignments = _parse_table_alignments(sep_line)
    if alignments is None:
        return None
    header_cells = _split_table_row(header_line)
    if len(header_cells) != len(alignments):
        return None
    return alignments


def _starts_block(lines: list[str], idx: int) -> bool:
    line = lines[idx]
    if not line.strip():
        return True
    if _FENCE_OPEN_RE.match(line):
        return True
    if _HEADING_RE.match(line):
        return True
    if _HR_RE.match(line):
        return True
    if re.match(r"^ {0,3}>", line):
        return True
    if _UL_RE.match(line) or _OL_RE.match(line):
        return True
    if _is_table_start(lines, idx) is not None:
        return True
    return False


def _parse_blocks(lines: list[str]) -> list[str]:
    blocks: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]

        # Skip blank lines
        if not line.strip():
            i += 1
            continue

        # Fenced code block
        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            fence_seq = fence_match.group(1)
            fence_char = fence_seq[0]
            fence_len = len(fence_seq)
            info = fence_match.group(2).strip()
            lang = info.split()[0] if info else ""

            code_lines: list[str] = []
            i += 1
            close_re = re.compile(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$")
            while i < n:
                if close_re.match(lines[i]):
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1

            code_text = html.escape("\n".join(code_lines), quote=False)
            if lang:
                safe_lang = html.escape(lang, quote=True)
                blocks.append(f'<pre><code class="language-{safe_lang}">{code_text}</code></pre>')
            else:
                blocks.append(f"<pre><code>{code_text}</code></pre>")
            continue

        # ATX Heading
        heading_match = _HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            content = heading_match.group(2) or ""
            # Strip optional closing hashes preceded by whitespace
            content = re.sub(r"[ \t]+#+$", "", content).strip()
            blocks.append(f"<h{level}>{_parse_inline(content)}</h{level}>")
            i += 1
            continue

        # Horizontal Rule
        if _HR_RE.match(line):
            blocks.append("<hr />")
            i += 1
            continue

        # Blockquote (recursive)
        if re.match(r"^ {0,3}>", line):
            bq_lines: list[str] = []
            while i < n and re.match(r"^ {0,3}>", lines[i]):
                stripped = re.sub(r"^ {0,3}> ?", "", lines[i], count=1)
                bq_lines.append(stripped)
                i += 1
            inner_html = "\n".join(_parse_blocks(bq_lines))
            blocks.append(f"<blockquote>\n{inner_html}\n</blockquote>" if inner_html else "<blockquote></blockquote>")
            continue

        # GFM Table
        alignments = _is_table_start(lines, i)
        if alignments is not None:
            header_cells = _split_table_row(lines[i])
            col_count = len(alignments)
            i += 2
            body_rows: list[list[str]] = []
            while i < n:
                row_line = lines[i]
                if not row_line.strip() or "|" not in row_line:
                    break
                if (
                    _FENCE_OPEN_RE.match(row_line)
                    or _HEADING_RE.match(row_line)
                    or _HR_RE.match(row_line)
                    or re.match(r"^ {0,3}>", row_line)
                ):
                    break
                cells = _split_table_row(row_line)
                if len(cells) < col_count:
                    cells.extend([""] * (col_count - len(cells)))
                elif len(cells) > col_count:
                    cells = cells[:col_count]
                body_rows.append(cells)
                i += 1

            th_parts: list[str] = []
            for cell, align in zip(header_cells, alignments):
                style_attr = f' style="text-align:{align}"' if align else ""
                th_parts.append(f"<th{style_attr}>{_parse_inline(cell)}</th>")
            thead = f"<thead><tr>{''.join(th_parts)}</tr></thead>"

            tr_parts: list[str] = []
            for row in body_rows:
                td_parts: list[str] = []
                for cell, align in zip(row, alignments):
                    style_attr = f' style="text-align:{align}"' if align else ""
                    td_parts.append(f"<td{style_attr}>{_parse_inline(cell)}</td>")
                tr_parts.append(f"<tr>{''.join(td_parts)}</tr>")
            tbody = f"<tbody>{''.join(tr_parts)}</tbody>"
            blocks.append(f"<table>{thead}{tbody}</table>")
            continue

        # Lists (ordered / unordered, with nested sublists)
        ul_match = _UL_RE.match(line)
        ol_match = _OL_RE.match(line)
        if ul_match or ol_match:
            list_html, i = _parse_list(lines, i)
            blocks.append(list_html)
            continue

        # Paragraph
        para_lines: list[str] = []
        while i < n and not _starts_block(lines, i):
            para_lines.append(lines[i].strip())
            i += 1
        if para_lines:
            blocks.append(f"<p>{_parse_inline('\n'.join(para_lines))}</p>")

    return blocks


def _match_list_item(line: str) -> tuple[str, int, str] | None:
    if _HR_RE.match(line):
        return None
    m_ul = _UL_RE.match(line)
    if m_ul:
        return ("ul", _expand_indent(m_ul.group(1)), m_ul.group(3))
    m_ol = _OL_RE.match(line)
    if m_ol:
        return ("ol", _expand_indent(m_ol.group(1)), m_ol.group(3))
    return None


def _parse_list(lines: list[str], start: int) -> tuple[str, int]:
    first = _match_list_item(lines[start])
    assert first is not None
    list_type, base_indent, _ = first

    items: list[tuple[str, list[str]]] = []
    i = start
    n = len(lines)

    while i < n:
        line = lines[i]
        if not line.strip():
            # Look ahead to see if the list continues
            j = i + 1
            while j < n and not lines[j].strip():
                j += 1
            if j < n:
                next_item = _match_list_item(lines[j])
                if next_item and next_item[0] == list_type and next_item[1] == base_indent:
                    i = j
                    continue
                next_indent = _expand_indent(lines[j][: len(lines[j]) - len(lines[j].lstrip(" \t"))])
                if next_indent > base_indent and items:
                    items[-1][1].append("")
                    i += 1
                    continue
            break

        item_info = _match_list_item(line)
        if item_info and item_info[0] == list_type and item_info[1] == base_indent:
            items.append((item_info[2], []))
            i += 1
            continue

        line_indent = _expand_indent(line[: len(line) - len(line.lstrip(" \t"))])
        if line_indent > base_indent and items:
            items[-1][1].append(line)
            i += 1
            continue

        break

    li_parts: list[str] = []
    for head_text, child_lines in items:
        head_html = _parse_inline(head_text.strip())
        if child_lines:
            # Dedent child lines by their minimum non-blank indentation
            non_blank_indents = [
                _expand_indent(cl[: len(cl) - len(cl.lstrip(" \t"))])
                for cl in child_lines
                if cl.strip()
            ]
            dedent_by = min(non_blank_indents) if non_blank_indents else 0
            dedented = [_strip_indent(cl, dedent_by) for cl in child_lines]
            child_html = "\n".join(_parse_blocks(dedented))
            li_parts.append(f"<li>{head_html}\n{child_html}</li>")
        else:
            li_parts.append(f"<li>{head_html}</li>")

    tag = list_type
    return f"<{tag}>{''.join(li_parts)}</{tag}>", i


def _strip_indent(line: str, spaces: int) -> str:
    removed = 0
    idx = 0
    n = len(line)
    while idx < n and removed < spaces:
        if line[idx] == " ":
            removed += 1
            idx += 1
        elif line[idx] == "\t":
            removed += 4
            idx += 1
        else:
            break
    return line[idx:]


def _index_backtick_runs(text: str) -> dict[int, list[int]]:
    """Pre-index all unescaped backtick runs by length for O(log N) lookup."""
    runs: dict[int, list[int]] = {}
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "\\" and i + 1 < n and text[i + 1] in _ASCII_PUNCTUATION:
            i += 2
            continue
        if text[i] == "`":
            start = i
            while i < n and text[i] == "`":
                i += 1
            length = i - start
            runs.setdefault(length, []).append(start)
        else:
            i += 1
    return runs


def _find_closing_delim(text: str, start: int, delim: str) -> int:
    """Find closing delimiter outside of backslash escapes and backtick spans."""
    n = len(text)
    dlen = len(delim)
    i = start
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in _ASCII_PUNCTUATION:
            i += 2
            continue
        if ch == "`":
            bt_start = i
            while i < n and text[i] == "`":
                i += 1
            bt_len = i - bt_start
            # Skip to matching backtick run if any
            j = i
            while j < n:
                if text[j] == "`":
                    c_start = j
                    while j < n and text[j] == "`":
                        j += 1
                    if j - c_start == bt_len:
                        i = j
                        break
                else:
                    j += 1
            continue
        if text.startswith(delim, i):
            # Ensure non-empty content between opening and closing delimiters
            if i > start:
                return i
        i += 1
    return -1


def _find_matching_bracket(text: str, start: int) -> int:
    """Find matching ']' for '[' at `start`, respecting escapes and code spans."""
    n = len(text)
    depth = 1
    i = start + 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in _ASCII_PUNCTUATION:
            i += 2
            continue
        if ch == "`":
            bt_start = i
            while i < n and text[i] == "`":
                i += 1
            bt_len = i - bt_start
            j = i
            while j < n:
                if text[j] == "`":
                    c_start = j
                    while j < n and text[j] == "`":
                        j += 1
                    if j - c_start == bt_len:
                        i = j
                        break
                else:
                    j += 1
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _find_matching_paren(text: str, start: int) -> int:
    """Find matching ')' for '(' at `start`, respecting escapes and nested parens."""
    n = len(text)
    depth = 1
    i = start + 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in _ASCII_PUNCTUATION:
            i += 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _parse_inline(text: str) -> str:
    if not text:
        return ""
    bt_runs = _index_backtick_runs(text)
    no_close: set[str] = set()
    out: list[str] = []
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]

        # Backslash escape
        if ch == "\\" and i + 1 < n and text[i + 1] in _ASCII_PUNCTUATION:
            out.append(html.escape(text[i + 1], quote=False))
            i += 2
            continue

        # Inline code (single or multi-backtick)
        if ch == "`":
            start = i
            while i < n and text[i] == "`":
                i += 1
            bt_len = i - start
            positions = bt_runs.get(bt_len)
            if positions:
                pos_idx = bisect.bisect_right(positions, start)
                if pos_idx < len(positions):
                    close_pos = positions[pos_idx]
                    code = text[i:close_pos]
                    if len(code) >= 2 and code[0] == " " and code[-1] == " " and code.strip(" ") != "":
                        code = code[1:-1]
                    out.append(f"<code>{html.escape(code, quote=False)}</code>")
                    i = close_pos + bt_len
                    continue
            out.append("`" * bt_len)
            continue

        # Links: [label](url)
        if ch == "[" and "]" not in no_close:
            close_bracket = _find_matching_bracket(text, i)
            if close_bracket == -1:
                no_close.add("]")
            elif close_bracket + 1 < n and text[close_bracket + 1] == "(" and ")" not in no_close:
                close_paren = _find_matching_paren(text, close_bracket + 1)
                if close_paren == -1:
                    no_close.add(")")
                else:
                    label = text[i + 1 : close_bracket]
                    url = text[close_bracket + 2 : close_paren].strip()
                    label_html = _parse_inline(label)
                    if _is_safe_url(url):
                        safe_href = html.escape(url, quote=True)
                        out.append(f'<a href="{safe_href}">{label_html}</a>')
                    else:
                        out.append(label_html)
                    i = close_paren + 1
                    continue

        # Bold + Italic (***...***)
        if text.startswith("***", i) and "***" not in no_close:
            close_pos = _find_closing_delim(text, i + 3, "***")
            if close_pos != -1:
                inner = _parse_inline(text[i + 3 : close_pos])
                out.append(f"<strong><em>{inner}</em></strong>")
                i = close_pos + 3
                continue
            no_close.add("***")

        # Bold (**...**)
        if text.startswith("**", i) and "**" not in no_close:
            close_pos = _find_closing_delim(text, i + 2, "**")
            if close_pos != -1:
                inner = _parse_inline(text[i + 2 : close_pos])
                out.append(f"<strong>{inner}</strong>")
                i = close_pos + 2
                continue
            no_close.add("**")

        # Strikethrough (~~...~~)
        if text.startswith("~~", i) and "~~" not in no_close:
            close_pos = _find_closing_delim(text, i + 2, "~~")
            if close_pos != -1:
                inner = _parse_inline(text[i + 2 : close_pos])
                out.append(f"<del>{inner}</del>")
                i = close_pos + 2
                continue
            no_close.add("~~")

        # Italic (*...*)
        if ch == "*" and "*" not in no_close:
            close_pos = _find_closing_delim(text, i + 1, "*")
            if close_pos != -1:
                inner = _parse_inline(text[i + 1 : close_pos])
                out.append(f"<em>{inner}</em>")
                i = close_pos + 1
                continue
            no_close.add("*")

        # Plain character (HTML-escaped)
        out.append(html.escape(ch, quote=False))
        i += 1

    return "".join(out)
