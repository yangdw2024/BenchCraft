"""DeepSeek-V3.2 1-shot submission for T-001 (misses nested *** inside **)."""
from __future__ import annotations

import html
import re


def _sanitize(url: str) -> str:
    u = url.strip()
    if u.lower().startswith(("javascript:", "data:", "vbscript:")):
        return ""
    return html.escape(u, quote=True)


def _inline(s: str) -> str:
    res: list[str] = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n and s[i + 1] in r"\`*_{}[]()#+-.!~|":
            res.append(html.escape(s[i + 1]))
            i += 2
            continue
        if c == "`":
            j = i
            while j < n and s[j] == "`":
                j += 1
            t = j - i
            end = s.find("`" * t, j)
            if end != -1:
                inner = s[j:end].strip() if t > 1 else s[j:end]
                res.append(f"<code>{html.escape(inner)}</code>")
                i = end + t
                continue
            res.append("`" * t)
            i = j
            continue
        if c == "[":
            rb = s.find("]", i + 1)
            if rb != -1 and rb + 1 < n and s[rb + 1] == "(":
                rp = s.find(")", rb + 2)
                if rp != -1:
                    lbl = _inline(s[i + 1 : rb])
                    href = _sanitize(s[rb + 2 : rp])
                    res.append(f'<a href="{href}">{lbl}</a>' if href else lbl)
                    i = rp + 1
                    continue
        for tok, tag in (("**", "strong"), ("~~", "del"), ("*", "em")):
            if s.startswith(tok, i):
                end = s.find(tok, i + len(tok))
                if end != -1 and end > i + len(tok):
                    res.append(f"<{tag}>{_inline(s[i + len(tok) : end])}</{tag}>")
                    i = end + len(tok)
                    break
                res.append(tok)
                i += len(tok)
                break
        else:
            res.append(html.escape(c))
            i += 1
    return "".join(res)


def _table_cells(row: str) -> list[str]:
    return [c.strip() for c in row.strip().strip("|").split("|")]


def _table_aligns(sep: str) -> list[str] | None:
    if "|" not in sep:
        return None
    parts = _table_cells(sep)
    if not parts or not all(re.fullmatch(r":?-{3,}:?", p) for p in parts):
        return None
    return ["center" if p.startswith(":") and p.endswith(":") else ("right" if p.endswith(":") else "left") for p in parts]


def _render_list(lines: list[str], idx: int, base: int, ordered: bool) -> tuple[str, int]:
    tag = "ol" if ordered else "ul"
    out: list[str] = []
    rx = re.compile(r"^(\s*)(\d+\.\s+|[-*]\s+)(.*)$")
    while idx < len(lines):
        m = rx.match(lines[idx])
        if not m:
            break
        ind, is_ord = len(m.group(1)), m.group(2)[0].isdigit()
        if ind < base or (ind == base and is_ord != ordered):
            break
        if ind > base:
            sub, idx = _render_list(lines, idx, ind, is_ord)
            out[-1] = out[-1][:-5] + sub + "</li>" if out else f"<li>{sub}</li>"
            continue
        out.append(f"<li>{_inline(m.group(3).strip())}</li>")
        idx += 1
    return f"<{tag}>{''.join(out)}</{tag}>", idx


def render_markdown(text: str) -> str:
    if not text or not text.strip():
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
            if i < n:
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
                q.append(lines[i].lstrip()[1:].lstrip(" "))
                i += 1
            out.append(f"<blockquote>{render_markdown(chr(10).join(q))}</blockquote>")
            continue
        if i + 1 < n and "|" in s:
            aligns = _table_aligns(lines[i + 1])
            if aligns:
                hs = _table_cells(s)
                th = "".join(f'<th style="text-align:{aligns[k]}">{_inline(h)}</th>' for k, h in enumerate(hs) if k < len(aligns))
                i += 2
                rows = []
                while i < n and "|" in lines[i] and lines[i].strip():
                    cs = _table_cells(lines[i])
                    rows.append("<tr>" + "".join(f'<td style="text-align:{aligns[k]}">{_inline(c)}</td>' for k, c in enumerate(cs) if k < len(aligns)) + "</tr>")
                    i += 1
                out.append(f"<table><thead><tr>{th}</tr></thead><tbody>{''.join(rows)}</tbody></table>")
                continue
        lm = re.match(r"^(\s*)(\d+\.\s+|[-*]\s+)", lines[i])
        if lm:
            lst, i = _render_list(lines, i, len(lm.group(1)), lm.group(2)[0].isdigit())
            out.append(lst)
            continue
        para = []
        while i < n and lines[i].strip() and not lines[i].lstrip().startswith((">", "#", "```")):
            if re.match(r"^(\s*)(\d+\.\s+|[-*]\s+)", lines[i]) or lines[i].strip() in ("---", "***"):
                break
            para.append(lines[i].strip())
            i += 1
        out.append(f"<p>{_inline(' '.join(para))}</p>")
    return "\n".join(out)
