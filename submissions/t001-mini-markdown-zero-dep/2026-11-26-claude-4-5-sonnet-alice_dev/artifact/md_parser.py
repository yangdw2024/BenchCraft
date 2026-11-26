"""Claude 4.5 Sonnet 1-shot submission for T-001."""
from __future__ import annotations

import html
import re

SAFE_PREFIXES = ("http://", "https://", "mailto:", "#", "/")


def _sanitize_url(url: str) -> str:
    u = url.strip()
    low = u.lower()
    if any(low.startswith(p) for p in SAFE_PREFIXES):
        return html.escape(u, quote=True)
    if ":" not in u.split("/", 1)[0]:
        return html.escape(u, quote=True)
    return ""


def _render_inline(text: str, depth: int = 0) -> str:
    if depth > 16:
        return html.escape(text)
    out: list[str] = []
    i, n = 0, len(text)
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
    s = line.strip().strip("|")
    return [c.strip() for c in s.split("|")]


def _parse_aligns(line: str) -> list[str] | None:
    if "|" not in line:
        return None
    cells = _split_row(line)
    if not cells or not all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
        return None
    return [
        "center" if c.startswith(":") and c.endswith(":") else ("right" if c.endswith(":") else "left")
        for c in cells
    ]


def _parse_list(lines: list[str], idx: int, base: int, ordered: bool) -> tuple[str, int]:
    tag = "ol" if ordered else "ul"
    items: list[str] = []
    pat = re.compile(r"^(\s*)(\d+\.\s+|[-*]\s+)(.*)$")
    while idx < len(lines):
        m = pat.match(lines[idx])
        if not m:
            break
        ind, is_ord = len(m.group(1)), m.group(2)[0].isdigit()
        if ind < base or (ind == base and is_ord != ordered):
            break
        if ind > base:
            sub, idx = _parse_list(lines, idx, ind, is_ord)
            items[-1] = items[-1][:-5] + sub + "</li>" if items else f"<li>{sub}</li>"
            continue
        items.append(f"<li>{_render_inline(m.group(3).strip())}</li>")
        idx += 1
    return f"<{tag}>{''.join(items)}</{tag}>", idx


def _parse_blocks(lines: list[str]) -> str:
    blocks: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        if s.startswith("```"):
            lang = s[3:].strip()
            i += 1
            buf = []
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            if i < n:
                i += 1
            cls = f' class="language-{html.escape(lang)}"' if lang else ""
            blocks.append(f"<pre><code{cls}>{html.escape(chr(10).join(buf))}</code></pre>")
            continue
        hm = re.match(r"^(#{1,6})\s+(.*)$", s)
        if hm:
            blocks.append(f"<h{len(hm.group(1))}>{_render_inline(hm.group(2).strip())}</h{len(hm.group(1))}>")
            i += 1
            continue
        if re.fullmatch(r"(-{3,}|\*{3,})", s):
            blocks.append("<hr />")
            i += 1
            continue
        if s.startswith(">"):
            q = []
            while i < n and lines[i].lstrip().startswith(">"):
                after = lines[i].lstrip()[1:]
                q.append(after[1:] if after.startswith(" ") else after)
                i += 1
            blocks.append(f"<blockquote>{_parse_blocks(q)}</blockquote>")
            continue
        if i + 1 < n and "|" in s:
            aligns = _parse_aligns(lines[i + 1])
            if aligns is not None:
                hs = _split_row(lines[i])
                th = "".join(f'<th style="text-align:{aligns[k] if k < len(aligns) else "left"}">{_render_inline(h)}</th>' for k, h in enumerate(hs))
                i += 2
                rows = []
                while i < n and "|" in lines[i] and lines[i].strip():
                    cs = _split_row(lines[i])
                    rows.append("<tr>" + "".join(f'<td style="text-align:{aligns[k] if k < len(aligns) else "left"}">{_render_inline(c)}</td>' for k, c in enumerate(cs)) + "</tr>")
                    i += 1
                blocks.append(f"<table><thead><tr>{th}</tr></thead><tbody>{''.join(rows)}</tbody></table>")
                continue
        lm = re.match(r"^(\s*)(\d+\.\s+|[-*]\s+)", lines[i])
        if lm:
            lst, i = _parse_list(lines, i, len(lm.group(1)), lm.group(2)[0].isdigit())
            blocks.append(lst)
            continue
        para = []
        while i < n and lines[i].strip() and not lines[i].lstrip().startswith((">", "#", "```")):
            if re.match(r"^(\s*)(\d+\.\s+|[-*]\s+)", lines[i]) or re.fullmatch(r"(-{3,}|\*{3,})", lines[i].strip()):
                break
            para.append(lines[i].strip())
            i += 1
        blocks.append(f"<p>{_render_inline(' '.join(para))}</p>")
    return "\n".join(blocks)


def render_markdown(text: str) -> str:
    return "" if not text or not text.strip() else _parse_blocks(text.splitlines())
