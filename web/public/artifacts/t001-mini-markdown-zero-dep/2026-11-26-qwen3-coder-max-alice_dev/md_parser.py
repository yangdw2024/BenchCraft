"""Qwen3-Coder-Max 1-shot submission for T-001."""
from __future__ import annotations

import html
import re


def _inline(s: str) -> str:
    out: list[str] = []
    i, n = 0, len(s)
    while i < n:
        if s[i] == "\\" and i + 1 < n:
            out.append(html.escape(s[i + 1]))
            i += 2
            continue
        if s[i] == "`":
            j = i
            while j < n and s[j] == "`":
                j += 1
            t = j - i
            end = s.find("`" * t, j)
            if end != -1:
                out.append(f"<code>{html.escape(s[j:end].strip())}</code>")
                i = end + t
                continue
        if s[i] == "[":
            rb = s.find("]", i + 1)
            if rb != -1 and rb + 1 < n and s[rb + 1] == "(":
                rp = s.find(")", rb + 2)
                if rp != -1:
                    url = s[rb + 2 : rp].strip()
                    lbl = _inline(s[i + 1 : rb])
                    out.append(lbl if url.lower().startswith(("javascript:", "data:", "vbscript:")) else f'<a href="{html.escape(url, quote=True)}">{lbl}</a>')
                    i = rp + 1
                    continue
        for tok, tag in (("**", "strong"), ("~~", "del"), ("*", "em")):
            if s.startswith(tok, i):
                end = s.find(tok, i + len(tok))
                if end != -1:
                    out.append(f"<{tag}>{_inline(s[i + len(tok) : end])}</{tag}>")
                    i = end + len(tok)
                    break
                out.append(tok)
                i += len(tok)
                break
        else:
            out.append(html.escape(s[i]))
            i += 1
    return "".join(out)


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
        if re.match(r"^[-*]\s+", s):
            items = []
            while i < n and re.match(r"^\s*[-*]\s+", lines[i]):
                items.append(f"<li>{_inline(re.sub(r'^\\s*[-*]\\s+', '', lines[i]))}</li>")
                i += 1
            out.append(f"<ul>{''.join(items)}</ul>")
            continue
        if re.match(r"^\d+\.\s+", s):
            items = []
            while i < n and re.match(r"^\d+\.\s+", lines[i].strip()):
                items.append(f"<li>{_inline(re.sub(r'^\\d+\\.\\s+', '', lines[i].strip()))}</li>")
                i += 1
            out.append(f"<ol>{''.join(items)}</ol>")
            continue
        out.append(f"<p>{_inline(s)}</p>")
        i += 1
    return "\n".join(out)
