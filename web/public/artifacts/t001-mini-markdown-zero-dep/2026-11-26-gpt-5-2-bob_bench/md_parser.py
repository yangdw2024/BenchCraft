"""GPT-5.2 1-shot submission for T-001 (misses multi-backtick & multi-line paragraph)."""
from __future__ import annotations

import html
import re


def _inline(text: str) -> str:
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == "\\" and i + 1 < n:
            out.append(html.escape(text[i + 1]))
            i += 2
            continue
        if text[i] == "`":
            end = text.find("`", i + 1)
            if end != -1:
                out.append(f"<code>{html.escape(text[i + 1 : end])}</code>")
                i = end + 1
                continue
        if text[i] == "[":
            rb = text.find("]", i + 1)
            if rb != -1 and rb + 1 < n and text[rb + 1] == "(":
                rp = text.find(")", rb + 2)
                if rp != -1:
                    url = text[rb + 2 : rp].strip()
                    lbl = _inline(text[i + 1 : rb])
                    out.append(lbl if url.lower().startswith(("javascript:", "data:", "vbscript:")) else f'<a href="{html.escape(url, quote=True)}">{lbl}</a>')
                    i = rp + 1
                    continue
        if text.startswith("**", i):
            end = text.find("**", i + 2)
            if end != -1:
                out.append(f"<strong>{_inline(text[i + 2 : end])}</strong>")
                i = end + 2
                continue
        if text.startswith("~~", i):
            end = text.find("~~", i + 2)
            if end != -1:
                out.append(f"<del>{_inline(text[i + 2 : end])}</del>")
                i = end + 2
                continue
        if text[i] == "*":
            end = text.find("*", i + 1)
            if end != -1:
                out.append(f"<em>{_inline(text[i + 1 : end])}</em>")
                i = end + 1
                continue
        out.append(html.escape(text[i]))
        i += 1
    return "".join(out)


def _render_list(lines: list[str], idx: int, base: int, ordered: bool) -> tuple[str, int]:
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
            sub, idx = _render_list(lines, idx, ind, is_ord)
            items[-1] = items[-1][:-5] + sub + "</li>"
            continue
        items.append(f"<li>{_inline(m.group(3))}</li>")
        idx += 1
    return f"<{tag}>{''.join(items)}</{tag}>", idx


def render_markdown(text: str) -> str:
    if not text.strip():
        return ""
    lines = text.splitlines()
    out: list[str] = []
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
            i += 1
            cls = f' class="language-{html.escape(lang)}"' if lang else ""
            out.append(f"<pre><code{cls}>{html.escape(chr(10).join(buf))}</code></pre>")
            continue
        hm = re.match(r"^(#{1,6})\s+(.*)$", s)
        if hm:
            out.append(f"<h{len(hm.group(1))}>{_inline(hm.group(2))}</h{len(hm.group(1))}>")
            i += 1
            continue
        if s in ("---", "***"):
            out.append("<hr />")
            i += 1
            continue
        if s.startswith(">"):
            q = []
            while i < n and lines[i].lstrip().startswith(">"):
                q.append(lines[i].lstrip()[1:].lstrip())
                i += 1
            out.append(f"<blockquote>{render_markdown(chr(10).join(q))}</blockquote>")
            continue
        if i + 1 < n and "|" in s and "---" in lines[i + 1]:
            aligns = ["center" if c.strip().startswith(":") and c.strip().endswith(":") else ("right" if c.strip().endswith(":") else "left") for c in lines[i + 1].strip().strip("|").split("|")]
            hs = [c.strip() for c in s.strip("|").split("|")]
            th = "".join(f'<th style="text-align:{aligns[k]}">{_inline(h)}</th>' for k, h in enumerate(hs))
            i += 2
            rows = []
            while i < n and "|" in lines[i]:
                cs = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                rows.append("<tr>" + "".join(f'<td style="text-align:{aligns[k]}">{_inline(c)}</td>' for k, c in enumerate(cs)) + "</tr>")
                i += 1
            out.append(f"<table><thead><tr>{th}</tr></thead><tbody>{''.join(rows)}</tbody></table>")
            continue
        lm = re.match(r"^(\s*)(\d+\.\s+|[-*]\s+)", lines[i])
        if lm:
            lst, i = _render_list(lines, i, len(lm.group(1)), lm.group(2)[0].isdigit())
            out.append(lst)
            continue
        out.append(f"<p>{_inline(s)}</p>")
        i += 1
    return "\n".join(out)
