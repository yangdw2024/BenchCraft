"""GLM-5 1-shot submission for T-001."""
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
            end = s.find("`", i + 1)
            if end != -1:
                out.append(f"<code>{html.escape(s[i + 1 : end])}</code>")
                i = end + 1
                continue
        if s[i] == "[":
            rb = s.find("]", i + 1)
            if rb != -1 and rb + 1 < n and s[rb + 1] == "(":
                rp = s.find(")", rb + 2)
                if rp != -1:
                    url = s[rb + 2 : rp].strip()
                    lbl = _inline(s[i + 1 : rb])
                    out.append(lbl if url.lower().startswith("javascript:") else f'<a href="{html.escape(url, quote=True)}">{lbl}</a>')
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
            out.append(f"<blockquote><p>{_inline(s[1:].strip())}</p></blockquote>")
            i += 1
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
