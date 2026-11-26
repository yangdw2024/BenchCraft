"""Agentic zero-dependency Markdown renderer (Claude 4.5 Sonnet via claude-code)."""
from __future__ import annotations

import html
import re

SAFE_SCHEMES = ("http://", "https://", "mailto:", "#", "/")


def _sanitize_url(url: str) -> str:
    u = url.strip()
    low = u.lower()
    if any(low.startswith(s) for s in SAFE_SCHEMES):
        return html.escape(u, quote=True)
    if ":" not in u.split("/", 1)[0]:
        return html.escape(u, quote=True)
    return ""


def _render_inline(text: str, depth: int = 0) -> str:
    if depth > 16:
        return html.escape(text)
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in r"\`*_{}[]()#+-.!~|":
            out.append(html.escape(text[i + 1]))
            i += 2
            continue
        if ch == "`":
            ticks = 0
            while i + ticks < n and text[i + ticks] == "`":
                ticks += 1
            end = text.find("`" * ticks, i + ticks)
            if end != -1:
                inner = text[i + ticks : end]
                if len(inner) >= 2 and inner[0] == " " and inner[-1] == " " and inner.strip():
                    inner = inner[1:-1]
                out.append(f"<code>{html.escape(inner)}</code>")
                i = end + ticks
                continue
            out.append("`" * ticks)
            i += ticks
            continue
        if ch == "[":
            rb = text.find("]", i + 1)
            if rb != -1 and rb + 1 < n and text[rb + 1] == "(":
                rp = text.find(")", rb + 2)
                if rp != -1:
                    label = _render_inline(text[i + 1 : rb], depth + 1)
                    href = _sanitize_url(text[rb + 2 : rp])
                    out.append(f'<a href="{href}">{label}</a>' if href else label)
                    i = rp + 1
                    continue
        if text.startswith("****", i):
            run = 0
            while i + run < n and text[i + run] == "*":
                run += 1
            out.append("*" * run)
            i += run
            continue
        if text.startswith("**", i):
            end = text.find("**", i + 2)
            if end != -1 and end + 2 < n and text[end + 2] == "*" and (end + 3 >= n or text[end + 3] != "*"):
                end += 1
            if end != -1 and end > i + 2:
                out.append(f"<strong>{_render_inline(text[i + 2 : end], depth + 1)}</strong>")
                i = end + 2
                continue
            out.append("**")
            i += 2
            continue
        if text.startswith("~~", i):
            end = text.find("~~", i + 2)
            if end != -1 and end > i + 2:
                out.append(f"<del>{_render_inline(text[i + 2 : end], depth + 1)}</del>")
                i = end + 2
                continue
            out.append("~~")
            i += 2
            continue
        if ch == "*":
            end = text.find("*", i + 1)
            if end != -1 and end > i + 1:
                out.append(f"<em>{_render_inline(text[i + 1 : end], depth + 1)}</em>")
                i = end + 1
                continue
        out.append(html.escape(ch))
        i += 1
    return "".join(out)


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _parse_aligns(line: str) -> list[str] | None:
    if "|" not in line:
        return None
    cells = _split_row(line)
    if not cells:
        return None
    aligns: list[str] = []
    for c in cells:
        if not re.fullmatch(r":?-{3,}:?", c):
            return None
        if c.startswith(":") and c.endswith(":"):
            aligns.append("center")
        elif c.endswith(":"):
            aligns.append("right")
        else:
            aligns.append("left")
    return aligns


def _parse_list(lines: list[str], idx: int, base_indent: int, ordered: bool) -> tuple[str, int]:
    tag = "ol" if ordered else "ul"
    items: list[str] = []
    pat = re.compile(r"^(\s*)(\d+\.\s+|[-*]\s+)(.*)$")
    while idx < len(lines):
        m = pat.match(lines[idx])
        if not m:
            break
        indent = len(m.group(1))
        is_ord = m.group(2)[0].isdigit()
        if indent < base_indent or (indent == base_indent and is_ord != ordered):
            break
        if indent > base_indent:
            sub_html, idx = _parse_list(lines, idx, indent, is_ord)
            if items:
                items[-1] = items[-1][:-5] + sub_html + "</li>"
            else:
                items.append(f"<li>{sub_html}</li>")
            continue
        items.append(f"<li>{_render_inline(m.group(3).strip())}</li>")
        idx += 1
    return f"<{tag}>{''.join(items)}</{tag}>", idx


def _parse_blocks(lines: list[str]) -> str:
    blocks: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            i += 1
            code_lines: list[str] = []
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            cls = f' class="language-{html.escape(lang)}"' if lang else ""
            blocks.append(f"<pre><code{cls}>{html.escape(chr(10).join(code_lines))}</code></pre>")
            continue
        hm = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if hm:
            lvl = len(hm.group(1))
            blocks.append(f"<h{lvl}>{_render_inline(hm.group(2).strip())}</h{lvl}>")
            i += 1
            continue
        if re.fullmatch(r"(-{3,}|\*{3,})", stripped):
            blocks.append("<hr />")
            i += 1
            continue
        if stripped.startswith(">"):
            q_lines: list[str] = []
            while i < n and lines[i].lstrip().startswith(">"):
                after = lines[i].lstrip()[1:]
                if after.startswith(" "):
                    after = after[1:]
                q_lines.append(after)
                i += 1
            blocks.append(f"<blockquote>{_parse_blocks(q_lines)}</blockquote>")
            continue
        if i + 1 < n and "|" in stripped:
            aligns = _parse_aligns(lines[i + 1])
            if aligns is not None:
                headers = _split_row(line)
                th_html = "".join(
                    f'<th style="text-align:{aligns[k] if k < len(aligns) else "left"}">{_render_inline(h)}</th>'
                    for k, h in enumerate(headers)
                )
                i += 2
                rows_html: list[str] = []
                while i < n and "|" in lines[i] and lines[i].strip():
                    cells = _split_row(lines[i])
                    tds = "".join(
                        f'<td style="text-align:{aligns[k] if k < len(aligns) else "left"}">{_render_inline(c)}</td>'
                        for k, c in enumerate(cells)
                    )
                    rows_html.append(f"<tr>{tds}</tr>")
                    i += 1
                blocks.append(f"<table><thead><tr>{th_html}</tr></thead><tbody>{''.join(rows_html)}</tbody></table>")
                continue
        lm = re.match(r"^(\s*)(\d+\.\s+|[-*]\s+)", line)
        if lm:
            list_html, i = _parse_list(lines, i, len(lm.group(1)), lm.group(2)[0].isdigit())
            blocks.append(list_html)
            continue
        para: list[str] = []
        while i < n and lines[i].strip() and not lines[i].lstrip().startswith((">", "#", "```")):
            if re.match(r"^(\s*)(\d+\.\s+|[-*]\s+)", lines[i]) or re.fullmatch(r"(-{3,}|\*{3,})", lines[i].strip()):
                break
            para.append(lines[i].strip())
            i += 1
        blocks.append(f"<p>{_render_inline(' '.join(para))}</p>")
    return "\n".join(blocks)


def render_markdown(text: str) -> str:
    if not text or not text.strip():
        return ""
    return _parse_blocks(text.splitlines())
