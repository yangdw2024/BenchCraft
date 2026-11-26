"""Llama 4 Maverick 1-shot submission for T-001 (regex subset)."""
from __future__ import annotations

import html
import re


def render_markdown(text: str) -> str:
    if not text.strip():
        return ""
    out: list[str] = []
    in_code = False
    code_lang = ""
    code_buf: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("```"):
            if not in_code:
                in_code = True
                code_lang = s[3:].strip()
                code_buf = []
            else:
                cls = f' class="language-{html.escape(code_lang)}"' if code_lang else ""
                out.append(f"<pre><code{cls}>{html.escape(chr(10).join(code_buf))}</code></pre>")
                in_code = False
            continue
        if in_code:
            code_buf.append(line)
            continue
        if not s:
            continue
        hm = re.match(r"^(#{1,6})\s+(.*)$", s)
        if hm:
            out.append(f"<h{len(hm.group(1))}>{html.escape(hm.group(2))}</h{len(hm.group(1))}>")
            continue
        if s in ("---", "***"):
            out.append("<hr />")
            continue
        body = html.escape(s)
        body = re.sub(r"\*\*([^*]{1,200})\*\*", r"<strong>\1</strong>", body)
        body = re.sub(r"\*([^*]{1,200})\*", r"<em>\1</em>", body)
        body = re.sub(r"~~([^~]{1,200})~~", r"<del>\1</del>", body)
        out.append(f"<p>{body}</p>")
    if in_code:
        cls = f' class="language-{html.escape(code_lang)}"' if code_lang else ""
        out.append(f"<pre><code{cls}>{html.escape(chr(10).join(code_buf))}</code></pre>")
    return "\n".join(out)
