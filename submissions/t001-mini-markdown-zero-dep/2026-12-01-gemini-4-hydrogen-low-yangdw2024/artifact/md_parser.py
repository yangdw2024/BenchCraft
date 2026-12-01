"""Zero-dependency GFM subset Markdown parser."""

from __future__ import annotations

import html
import re

_HEADING_RE = re.compile(r"^(#{1,6})(?:\s+(.*))?$")
_HR_RE = re.compile(r"^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*([^\s`~]*)[ \t]*$")
_UL_RE = re.compile(r"^([ \t]*)([-*+])[ \t]+(.*)$")
_OL_RE = re.compile(r"^([ \t]*)(\d+)[.)][ \t]+(.*)$")
_TABLE_SEP_CELL_RE = re.compile(r"^:?-{1,}:?$")

_ESCAPABLE_CHARS = set(r"""!"#$%&'()*+,-./:;<=>?@[\]^_`{|}~""")
_SAFE_SCHEMES = {"http", "https", "mailto"}


def _escape_html(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _escape_attr(text: str) -> str:
    return html.escape(text, quote=True)


def _is_safe_url(url: str) -> bool:
    cleaned = "".join(ch for ch in url.strip() if ord(ch) >= 32).lower()
    if not cleaned:
        return False
    if cleaned.startswith(("#", "/", "./", "../")):
        return True
    colon_idx = cleaned.find(":")
    if colon_idx == -1:
        return True
    slash_idx = cleaned.find("/")
    q_idx = cleaned.find("?")
    hash_idx = cleaned.find("#")
    sep_indices = [idx for idx in (slash_idx, q_idx, hash_idx) if idx != -1]
    if sep_indices and colon_idx > min(sep_indices):
        return True
    scheme = cleaned[:colon_idx]
    return scheme in _SAFE_SCHEMES


def _find_closing_bracket(text: str, start: int) -> int:
    depth = 1
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _find_closing_paren(text: str, start: int) -> int:
    depth = 1
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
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


def _find_delim_end(text: str, start: int, delim: str) -> int:
    i = start
    n = len(text)
    dlen = len(delim)
    while i <= n - dlen:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "`":
            bt_end = i
            while bt_end < n and text[bt_end] == "`":
                bt_end += 1
            bt_len = bt_end - i
            close_bt = text.find("`" * bt_len, bt_end)
            if close_bt != -1:
                i = close_bt + bt_len
                continue
            i = bt_end
            continue
        if text.startswith(delim, i):
            if delim == "*" and i + 1 < n and text[i + 1] == "*":
                # Skip '**' when looking for single '*'
                i += 2
                continue
            return i
        i += 1
    return -1


def _render_inline(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    no_more_delim: set[str] = set()

    while i < n:
        ch = text[i]

        # Backslash escape
        if ch == "\\" and i + 1 < n and text[i + 1] in _ESCAPABLE_CHARS:
            out.append(_escape_html(text[i + 1]))
            i += 2
            continue

        # Inline code span
        if ch == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            tick_count = j - i
            ticks = "`" * tick_count
            if ticks not in no_more_delim:
                close_idx = text.find(ticks, j)
                while close_idx != -1:
                    # Ensure exact backtick count match
                    after = close_idx + tick_count
                    if after < n and text[after] == "`":
                        while after < n and text[after] == "`":
                            after += 1
                        close_idx = text.find(ticks, after)
                        continue
                    break
                if close_idx != -1:
                    code_content = text[j:close_idx]
                    if (
                        len(code_content) >= 2
                        and code_content.startswith(" ")
                        and code_content.endswith(" ")
                        and code_content.strip(" ") != ""
                    ):
                        code_content = code_content[1:-1]
                    out.append(f"<code>{_escape_html(code_content)}</code>")
                    i = close_idx + tick_count
                    continue
                no_more_delim.add(ticks)
            out.append(ticks)
            i = j
            continue

        # Links: [label](url)
        if ch == "[":
            close_br = _find_closing_bracket(text, i + 1)
            if close_br != -1 and close_br + 1 < n and text[close_br + 1] == "(":
                close_paren = _find_closing_paren(text, close_br + 2)
                if close_paren != -1:
                    label = text[i + 1 : close_br]
                    raw_url = text[close_br + 2 : close_paren].strip()
                    # Strip optional title if present
                    url = raw_url
                    if raw_url.startswith("<") and ">" in raw_url:
                        url = raw_url[1 : raw_url.find(">")]
                    else:
                        parts = raw_url.split(None, 1)
                        if parts:
                            url = parts[0]
                    rendered_label = _render_inline(label)
                    if _is_safe_url(url):
                        out.append(
                            f'<a href="{_escape_attr(url)}">{rendered_label}</a>'
                        )
                    else:
                        out.append(rendered_label)
                    i = close_paren + 1
                    continue

        # Strikethrough: ~~text~~
        if ch == "~" and i + 1 < n and text[i + 1] == "~":
            if "~~" not in no_more_delim:
                end_idx = _find_delim_end(text, i + 2, "~~")
                if end_idx != -1 and end_idx > i + 2:
                    inner = _render_inline(text[i + 2 : end_idx])
                    out.append(f"<del>{inner}</del>")
                    i = end_idx + 2
                    continue
                if end_idx == -1:
                    no_more_delim.add("~~")
            out.append("~~")
            i += 2
            continue

        # Bold: **text**
        if ch == "*" and i + 1 < n and text[i + 1] == "*":
            if "**" not in no_more_delim:
                end_idx = _find_delim_end(text, i + 2, "**")
                if end_idx != -1 and end_idx > i + 2:
                    inner = _render_inline(text[i + 2 : end_idx])
                    out.append(f"<strong>{inner}</strong>")
                    i = end_idx + 2
                    continue
                if end_idx == -1:
                    no_more_delim.add("**")
            out.append("**")
            i += 2
            continue

        # Italic: *text*
        if ch == "*":
            if "*" not in no_more_delim:
                end_idx = _find_delim_end(text, i + 1, "*")
                if end_idx != -1 and end_idx > i + 1:
                    inner = _render_inline(text[i + 1 : end_idx])
                    out.append(f"<em>{inner}</em>")
                    i = end_idx + 1
                    continue
                if end_idx == -1:
                    no_more_delim.add("*")
            out.append("*")
            i += 1
            continue

        # Plain character
        if ch == "&":
            out.append("&amp;")
        elif ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        else:
            out.append(ch)
        i += 1

    return "".join(out)


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    cells: list[str] = []
    cur: list[str] = []
    i = 0
    n = len(stripped)
    while i < n:
        ch = stripped[i]
        if ch == "\\" and i + 1 < n and stripped[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    cells.append("".join(cur).strip())
    return cells


def _parse_table_alignments(sep_line: str) -> list[str | None] | None:
    if "|" not in sep_line:
        return None
    cells = _split_table_row(sep_line)
    if not cells:
        return None
    alignments: list[str | None] = []
    for cell in cells:
        if not _TABLE_SEP_CELL_RE.match(cell):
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


def _is_block_start(lines: list[str], idx: int) -> bool:
    line = lines[idx]
    if not line.strip():
        return True
    if _FENCE_RE.match(line):
        return True
    if _HEADING_RE.match(line):
        return True
    if _HR_RE.match(line):
        return True
    if line.lstrip().startswith(">"):
        return True
    if _UL_RE.match(line) or _OL_RE.match(line):
        return True
    return False


def _parse_list(lines: list[str], start: int) -> tuple[str, int]:
    first_ul = _UL_RE.match(lines[start])
    first_ol = _OL_RE.match(lines[start])
    is_ordered = first_ol is not None
    base_indent = len((first_ol or first_ul).group(1).expandtabs(4))  # type: ignore[union-attr]
    tag = "ol" if is_ordered else "ul"

    items: list[str] = []
    i = start
    n = len(lines)

    while i < n:
        line = lines[i]
        if not line.strip():
            # Look ahead to see if list continues at same indent
            j = i + 1
            while j < n and not lines[j].strip():
                j += 1
            if j < n:
                m_ul = _UL_RE.match(lines[j])
                m_ol = _OL_RE.match(lines[j])
                m = m_ol if is_ordered else m_ul
                if m and len(m.group(1).expandtabs(4)) == base_indent:
                    i = j
                    continue
            break

        m_ul = _UL_RE.match(line)
        m_ol = _OL_RE.match(line)
        m = m_ol if is_ordered else m_ul
        other_m = m_ul if is_ordered else m_ol

        if m:
            indent = len(m.group(1).expandtabs(4))
            if indent < base_indent:
                break
            if indent > base_indent:
                # Nested list of same type
                nested_html, i = _parse_list(lines, i)
                if items:
                    items[-1] = items[-1][:-5] + "\n" + nested_html + "</li>"
                else:
                    items.append(f"<li>{nested_html}</li>")
                continue

            item_text = m.group(3)
            i += 1
            # Collect continuation lines or nested lists
            sub_lines: list[str] = []
            while i < n:
                nxt = lines[i]
                if not nxt.strip():
                    break
                nxt_ul = _UL_RE.match(nxt)
                nxt_ol = _OL_RE.match(nxt)
                if nxt_ul or nxt_ol:
                    nxt_m = nxt_ul or nxt_ol
                    nxt_indent = len(nxt_m.group(1).expandtabs(4))  # type: ignore[union-attr]
                    if nxt_indent <= base_indent:
                        break
                    nested_html, i = _parse_list(lines, i)
                    sub_lines.append(nested_html)
                    continue
                if _is_block_start(lines, i):
                    break
                item_text += " " + nxt.strip()
                i += 1

            rendered = _render_inline(item_text.strip())
            if sub_lines:
                rendered += "\n" + "\n".join(sub_lines)
            items.append(f"<li>{rendered}</li>")
            continue

        if other_m:
            indent = len(other_m.group(1).expandtabs(4))
            if indent > base_indent:
                nested_html, i = _parse_list(lines, i)
                if items:
                    items[-1] = items[-1][:-5] + "\n" + nested_html + "</li>"
                continue
            break

        break

    return f"<{tag}>\n" + "\n".join(items) + f"\n</{tag}>", i


def _parse_blocks(lines: list[str]) -> list[str]:
    blocks: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]

        # Blank line
        if not line.strip():
            i += 1
            continue

        # Fenced code block
        fence_m = _FENCE_RE.match(line)
        if fence_m:
            fence_seq = fence_m.group(1)
            fence_char = fence_seq[0]
            fence_len = len(fence_seq)
            lang = fence_m.group(2).strip()
            code_lines: list[str] = []
            i += 1
            while i < n:
                cur = lines[i]
                stripped = cur.strip()
                if (
                    len(stripped) >= fence_len
                    and stripped == fence_char * len(stripped)
                ):
                    i += 1
                    break
                code_lines.append(cur)
                i += 1
            escaped_code = _escape_html("\n".join(code_lines))
            if lang:
                blocks.append(
                    f'<pre><code class="language-{_escape_attr(lang)}">{escaped_code}</code></pre>'
                )
            else:
                blocks.append(f"<pre><code>{escaped_code}</code></pre>")
            continue

        # Horizontal rule
        if _HR_RE.match(line):
            blocks.append("<hr />")
            i += 1
            continue

        # ATX Heading
        heading_m = _HEADING_RE.match(line)
        if heading_m:
            level = len(heading_m.group(1))
            content = (heading_m.group(2) or "").strip()
            content = re.sub(r"[ \t]+#+[ \t]*$", "", content)
            blocks.append(f"<h{level}>{_render_inline(content)}</h{level}>")
            i += 1
            continue

        # Blockquote
        if line.lstrip().startswith(">"):
            quote_lines: list[str] = []
            while i < n:
                cur = lines[i]
                stripped = cur.lstrip()
                if stripped.startswith(">"):
                    inner = stripped[1:]
                    if inner.startswith(" "):
                        inner = inner[1:]
                    quote_lines.append(inner)
                    i += 1
                elif cur.strip() and not _is_block_start(lines, i):
                    quote_lines.append(cur)
                    i += 1
                else:
                    break
            inner_html = "\n".join(_parse_blocks(quote_lines))
            blocks.append(f"<blockquote>\n{inner_html}\n</blockquote>")
            continue

        # Lists
        if _UL_RE.match(line) or _OL_RE.match(line):
            list_html, i = _parse_list(lines, i)
            blocks.append(list_html)
            continue

        # GFM Table
        if "|" in line and i + 1 < n:
            alignments = _parse_table_alignments(lines[i + 1])
            if alignments is not None:
                headers = _split_table_row(line)
                col_count = len(alignments)
                th_cells: list[str] = []
                for col_idx in range(col_count):
                    cell_text = headers[col_idx] if col_idx < len(headers) else ""
                    align = alignments[col_idx]
                    style_attr = f' style="text-align:{align}"' if align else ""
                    th_cells.append(f"<th{style_attr}>{_render_inline(cell_text)}</th>")
                thead = f"<thead>\n<tr>{''.join(th_cells)}</tr>\n</thead>"

                i += 2
                body_rows: list[str] = []
                while i < n and lines[i].strip() and "|" in lines[i]:
                    row_cells = _split_table_row(lines[i])
                    td_cells: list[str] = []
                    for col_idx in range(col_count):
                        cell_text = row_cells[col_idx] if col_idx < len(row_cells) else ""
                        align = alignments[col_idx]
                        style_attr = f' style="text-align:{align}"' if align else ""
                        td_cells.append(
                            f"<td{style_attr}>{_render_inline(cell_text)}</td>"
                        )
                    body_rows.append(f"<tr>{''.join(td_cells)}</tr>")
                    i += 1

                tbody = "<tbody>\n" + "\n".join(body_rows) + "\n</tbody>" if body_rows else "<tbody></tbody>"
                blocks.append(f"<table>\n{thead}\n{tbody}\n</table>")
                continue

        # Paragraph
        para_lines: list[str] = [line.strip()]
        i += 1
        while i < n:
            cur = lines[i]
            if not cur.strip():
                break
            if _is_block_start(lines, i):
                break
            if "|" in cur and i + 1 < n and _parse_table_alignments(lines[i + 1]) is not None:
                break
            para_lines.append(cur.strip())
            i += 1
        blocks.append(f"<p>{_render_inline('\n'.join(para_lines))}</p>")

    return blocks


def render_markdown(text: str) -> str:
    """Convert a GFM subset Markdown string into sanitized HTML."""
    if not text or not text.strip():
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    blocks = _parse_blocks(lines)
    return "\n".join(blocks)
