"""Zero-dependency GFM Subset Markdown Parser for BenchCraft T-001."""

from __future__ import annotations

import html
import re
import urllib.parse
from dataclasses import dataclass, field

# ASCII punctuation characters escapable by backslash in GFM
_ESCAPABLE_CHARS = set(r"""!"#$%&'()*+,-./:;<=>?@[\]^_`{|}~""")

# Safe URL schemes allowed in links/images
_ALLOWED_SCHEMES = {"http", "https", "mailto"}
_DANGEROUS_SCHEMES = {"javascript", "data", "vbscript"}

# Block-level regex patterns (designed to be linear-time O(N), ReDoS-free)
_ATX_HEADER_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_ATX_CLOSING_HASH_RE = re.compile(r"[ \t]+#+[ \t]*$")
_HR_RE = re.compile(r"^ {0,3}(?:-[ \t]*-[ \t]*-[- \t]*|\*[ \t]*\*[ \t]*\*[* \t]*|_[ \t]*_[ \t]*_[_ \t]*)$")
_FENCE_OPEN_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})([^`~]*)$")
_BLOCKQUOTE_RE = re.compile(r"^ {0,3}> ?(.*)$")
_UL_ITEM_RE = re.compile(r"^( *)([-+*])(?:([ \t]+)(.*)|())$")
_OL_ITEM_RE = re.compile(r"^( *)(\d{1,9})([.)])(?:([ \t]+)(.*)|())$")
_TABLE_CELL_ALIGN_RE = re.compile(r"^[ \t]*(:?)-+(:?)[ \t]*$")


def _escape_html_text(s: str) -> str:
    """Escape &, <, > for HTML text nodes and code blocks."""
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_html_attr(s: str) -> str:
    """Escape &, <, >, " for HTML attribute values."""
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _expand_tabs(line: str, tabstop: int = 4) -> str:
    """Expand leading indentation tabs consistently."""
    if "\t" not in line:
        return line
    return line.expandtabs(tabstop)


def _sanitize_url(raw_url: str) -> str | None:
    """Validate and sanitize URLs. Return None if unsafe (e.g., javascript:, data:, vbscript:)."""
    url = raw_url.strip()
    if not url:
        return ""

    # Strip ASCII control characters and whitespace for scheme inspection
    # (prevents bypasses like `java\nscript:alert(1)` or `&#106;avascript:...`)
    unescaped = html.unescape(url)
    cleaned_for_check = "".join(
        ch for ch in unescaped if ord(ch) > 0x20 and ord(ch) != 0x7F
    ).lower()

    if cleaned_for_check.startswith(("#", "/")):
        # Note: reject protocol-relative `//` only if needed? Spec says `/` or relative path is allowed.
        # Even `//example.com` is http/https relative, safe against js/data/vbscript.
        return _escape_html_attr(url)

    # Check if there is a scheme `scheme:...` before any `/`, `?`, `#`
    colon_idx = cleaned_for_check.find(":")
    if colon_idx != -1:
        first_delim = len(cleaned_for_check)
        for d in ("/", "?", "#"):
            idx = cleaned_for_check.find(d)
            if idx != -1 and idx < first_delim:
                first_delim = idx
        if colon_idx < first_delim:
            scheme = cleaned_for_check[:colon_idx]
            if scheme in _DANGEROUS_SCHEMES or scheme not in _ALLOWED_SCHEMES:
                return None
            return _escape_html_attr(url)

    # No explicit scheme -> relative path
    parsed = urllib.parse.urlsplit(cleaned_for_check)
    if parsed.scheme and parsed.scheme not in _ALLOWED_SCHEMES:
        return None

    return _escape_html_attr(url)


# ============================================================================
# Linear-time O(N) Inline Parser (Immune to ReDoS)
# ============================================================================


@dataclass
class _DelimNode:
    token_idx: int
    char: str  # '*', '_', '~'
    count: int
    orig_count: int
    can_open: bool
    can_close: bool


def _is_whitespace(ch: str) -> bool:
    return not ch or ch.isspace()


def _is_punctuation(ch: str) -> bool:
    return bool(ch) and (ch in _ESCAPABLE_CHARS or not ch.isalnum() and not ch.isspace())


def _compute_flanking(text: str, start: int, end: int, char: str) -> tuple[bool, bool]:
    """Compute CommonMark left-flanking / right-flanking rules for emphasis/strikethrough."""
    prev_ch = text[start - 1] if start > 0 else ""
    next_ch = text[end] if end < len(text) else ""

    prev_ws = _is_whitespace(prev_ch)
    next_ws = _is_whitespace(next_ch)
    prev_punct = _is_punctuation(prev_ch)
    next_punct = _is_punctuation(next_ch)

    left_flanking = (not next_ws) and (not next_punct or prev_ws or prev_punct)
    right_flanking = (not prev_ws) and (not prev_punct or next_ws or next_punct)

    if char == "_":
        can_open = left_flanking and (not right_flanking or prev_punct)
        can_close = right_flanking and (not left_flanking or next_punct)
    elif char == "~":
        can_open = left_flanking
        can_close = right_flanking
    else:  # '*'
        can_open = left_flanking
        can_close = right_flanking
    return can_open, can_close


def _parse_link_destination_and_title(text: str, pos: int) -> tuple[str, str | None, int] | None:
    """
    Parse `(url "optional title")` starting immediately after `[`...`]`, where `text[pos] == '('`.
    Returns `(url, title, end_pos)` or `None` if invalid. Strictly O(k) scan.
    """
    n = len(text)
    if pos >= n or text[pos] != "(":
        return None
    i = pos + 1

    # Skip leading whitespace
    while i < n and text[i] in " \t\n\r":
        i += 1
    if i >= n:
        return None

    if text[i] == ")":
        return ("", None, i + 1)

    # Parse URL destination
    url_chars: list[str] = []
    if text[i] == "<":
        i += 1
        while i < n:
            ch = text[i]
            if ch == "\\":
                if i + 1 < n and text[i + 1] in _ESCAPABLE_CHARS:
                    url_chars.append(text[i + 1])
                    i += 2
                    continue
                url_chars.append("\\")
                i += 1
            elif ch == ">":
                i += 1
                break
            elif ch in "\n\r<":
                return None
            else:
                url_chars.append(ch)
                i += 1
        else:
            return None
    else:
        paren_depth = 0
        while i < n:
            ch = text[i]
            if ch == "\\":
                if i + 1 < n and text[i + 1] in _ESCAPABLE_CHARS:
                    url_chars.append(text[i + 1])
                    i += 2
                    continue
                url_chars.append("\\")
                i += 1
            elif ch == "(":
                paren_depth += 1
                url_chars.append(ch)
                i += 1
            elif ch == ")":
                if paren_depth == 0:
                    break
                paren_depth -= 1
                url_chars.append(ch)
                i += 1
            elif ch in " \t\n\r" or ord(ch) < 0x20:
                break
            else:
                url_chars.append(ch)
                i += 1
        if paren_depth != 0:
            return None

    url = "".join(url_chars)

    # Optional whitespace + optional title
    ws_start = i
    while i < n and text[i] in " \t\n\r":
        i += 1
    if i >= n:
        return None

    title: str | None = None
    if text[i] == ")":
        return (url, None, i + 1)

    if i == ws_start:
        # Must have whitespace before title
        return None

    quote_ch = text[i]
    if quote_ch in ('"', "'", "("):
        close_ch = ")" if quote_ch == "(" else quote_ch
        i += 1
        title_chars: list[str] = []
        while i < n:
            ch = text[i]
            if ch == "\\":
                if i + 1 < n and text[i + 1] in _ESCAPABLE_CHARS:
                    title_chars.append(text[i + 1])
                    i += 2
                    continue
                title_chars.append("\\")
                i += 1
            elif ch == close_ch:
                i += 1
                break
            else:
                title_chars.append(ch)
                i += 1
        else:
            return None
        title = "".join(title_chars)

        while i < n and text[i] in " \t\n\r":
            i += 1
        if i < n and text[i] == ")":
            return (url, title, i + 1)

    return None


def _precompute_backtick_runs(text: str) -> dict[int, list[int]]:
    """
    Pre-scan `text` in O(N) to group unescaped backtick runs by run length.
    Prevents O(N^2) scanning on pathological inputs like ` ` ` ` ... (10,000 unclosed backticks).
    Note: Inside a code span backslashes are NOT escapes, so we record ALL backtick runs
    in raw text; opening backticks escaped by `\\` are skipped by the main scanner anyway.
    """
    runs_by_len: dict[int, list[int]] = {}
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "`":
            start = i
            while i < n and text[i] == "`":
                i += 1
            length = i - start
            runs_by_len.setdefault(length, []).append(start)
        else:
            i += 1
    return runs_by_len


def render_inline(text: str) -> str:
    """
    Render GFM inline syntax (escapes, code spans, links, images, strong, em, strikethrough)
    with guaranteed O(N) time complexity and strict HTML/URL sanitization.
    """
    if not text:
        return ""

    n = len(text)
    tokens: list[str] = []
    delims: list[_DelimNode] = []
    bracket_stack: list[tuple[int, int, bool]] = []  # (token_idx, delim_stack_len, is_image)

    backtick_runs = _precompute_backtick_runs(text)
    backtick_cursors: dict[int, int] = {k: 0 for k in backtick_runs}

    i = 0
    while i < n:
        ch = text[i]

        # 1. Backslash escape
        if ch == "\\":
            if i + 1 < n:
                nxt = text[i + 1]
                if nxt in _ESCAPABLE_CHARS:
                    tokens.append(_escape_html_text(nxt))
                    i += 2
                    continue
                if nxt == "\n":
                    tokens.append("<br />\n")
                    i += 2
                    continue
            tokens.append("\\")
            i += 1
            continue

        # 2. Inline code span (`...` or `` `...` ``)
        if ch == "`":
            start = i
            while i < n and text[i] == "`":
                i += 1
            run_len = i - start

            # Find next matching exact-length backtick run in O(1) amortized time
            positions = backtick_runs.get(run_len, [])
            cursor = backtick_cursors.get(run_len, 0)
            while cursor < len(positions) and positions[cursor] <= start:
                cursor += 1
            backtick_cursors[run_len] = cursor

            if cursor < len(positions):
                close_pos = positions[cursor]
                backtick_cursors[run_len] = cursor + 1
                code_content = text[i:close_pos]
                # GFM line endings inside code spans normalized to single spaces
                code_content = code_content.replace("\r\n", " ").replace("\n", " ")
                # GFM rule: strip one leading and one trailing space if both exist
                # and string is not exclusively spaces
                if (
                    len(code_content) >= 2
                    and code_content[0] == " "
                    and code_content[-1] == " "
                    and code_content.strip(" ") != ""
                ):
                    code_content = code_content[1:-1]
                tokens.append(f"<code>{_escape_html_text(code_content)}</code>")
                i = close_pos + run_len
            else:
                # Unclosed backtick run -> literal backticks
                tokens.append("`" * run_len)
            continue

        # 3. Image opener `![` or Link opener `[`
        if ch == "!" and i + 1 < n and text[i + 1] == "[":
            tok_idx = len(tokens)
            tokens.append("![")
            bracket_stack.append((tok_idx, len(delims), True))
            i += 2
            continue

        if ch == "[":
            tok_idx = len(tokens)
            tokens.append("[")
            bracket_stack.append((tok_idx, len(delims), False))
            i += 1
            continue

        # 4. Closing bracket `]` -> check `(url)`
        if ch == "]" and bracket_stack:
            open_tok_idx, open_delim_idx, is_image = bracket_stack.pop()
            parsed = _parse_link_destination_and_title(text, i + 1)
            if parsed is not None:
                raw_url, raw_title, next_pos = parsed
                safe_url = _sanitize_url(raw_url)

                if is_image:
                    # Extract plain alt text from inner tokens (strip tags or use raw inner)
                    inner_html = _process_emphasis_slice(tokens, delims, open_delim_idx)
                    del tokens[open_tok_idx + 1 :]
                    del delims[open_delim_idx:]
                    alt_plain = re.sub(r"<[^>]+>", "", inner_html)
                    if safe_url is not None:
                        title_attr = (
                            f' title="{_escape_html_attr(raw_title)}"'
                            if raw_title is not None
                            else ""
                        )
                        tokens[open_tok_idx] = (
                            f'<img src="{safe_url}" alt="{_escape_html_attr(html.unescape(alt_plain))}"{title_attr} />'
                        )
                    else:
                        # Dangerous image URL: render safe alt text only
                        tokens[open_tok_idx] = alt_plain
                else:
                    # Resolve emphasis inside link label first
                    inner_html = _process_emphasis_slice(tokens, delims, open_delim_idx)
                    del tokens[open_tok_idx + 1 :]
                    del delims[open_delim_idx:]
                    if safe_url is not None:
                        title_attr = (
                            f' title="{_escape_html_attr(raw_title)}"'
                            if raw_title is not None
                            else ""
                        )
                        tokens[open_tok_idx] = f'<a href="{safe_url}"{title_attr}>{inner_html}</a>'
                    else:
                        # Dangerous protocol (javascript:, data:, vbscript:):
                        # Strip dangerous href completely; emit harmless label text without dangerous URL
                        tokens[open_tok_idx] = inner_html

                    # CommonMark rule: links cannot contain nested links; deactivate earlier `[` openers
                    bracket_stack = [
                        entry for entry in bracket_stack if entry[2] is True
                    ]

                i = next_pos
                continue
            else:
                tokens.append("]")
                i += 1
                continue

        # 5. Emphasis / Strikethrough delimiter runs: `*`, `_`, `~`
        if ch in ("*", "_", "~"):
            start = i
            while i < n and text[i] == ch:
                i += 1
            count = i - start
            can_open, can_close = _compute_flanking(text, start, i, ch)
            # GFM strikethrough allows `~` or `~~` (commonly `~~`)
            if ch == "~" and count not in (1, 2):
                # More than 2 tildes don't form GFM strikethrough
                tokens.append("~" * count)
                continue
            tok_idx = len(tokens)
            tokens.append(ch * count)
            if can_open or can_close:
                delims.append(
                    _DelimNode(
                        token_idx=tok_idx,
                        char=ch,
                        count=count,
                        orig_count=count,
                        can_open=can_open,
                        can_close=can_close,
                    )
                )
            continue

        # 6. Plain text run (batch consecutive normal characters for high speed)
        start = i
        i += 1
        while i < n and text[i] not in "\\`![]*_~&<>":
            i += 1
        if i == start + 1 and ch in "&<>":
            tokens.append(_escape_html_text(ch))
        else:
            tokens.append(text[start:i])

    return _process_emphasis_slice(tokens, delims, 0)


def _process_emphasis_slice(
    tokens: list[str], delims: list[_DelimNode], stack_bottom: int
) -> str:
    """
    CommonMark / GFM delimiter stack algorithm with `openers_bottom` table.
    Guaranteed O(N) even on 10,000+ unmatched `*` or `~` delimiters.
    """
    if len(delims) <= stack_bottom:
        return "".join(tokens[delims[stack_bottom].token_idx :] if stack_bottom < len(delims) else tokens)

    # Key: (char, closer_orig_mod_3, closer_can_open) -> lowest index to search
    openers_bottom: dict[tuple[str, int, bool], int] = {}

    closer_idx = stack_bottom
    while closer_idx < len(delims):
        closer = delims[closer_idx]
        if not closer.can_close or closer.count == 0:
            closer_idx += 1
            continue

        if closer.char == "~" and closer.count < 2:
            # GFM strikethrough requires `~~...~~`
            closer_idx += 1
            continue

        key = (closer.char, closer.orig_count % 3, closer.can_open)
        bottom = max(stack_bottom, openers_bottom.get(key, stack_bottom))

        opener_idx = closer_idx - 1
        found_opener = False
        while opener_idx >= bottom:
            opener = delims[opener_idx]
            if opener.char == closer.char and opener.can_open and opener.count > 0:
                if opener.char == "~":
                    if opener.count >= 2 and closer.count >= 2:
                        found_opener = True
                        break
                else:
                    # CommonMark Rule 9/10: sum of lengths multiple of 3 check for intraword/both-flanking
                    odd_match = (opener.can_close or closer.can_open) and (
                        (opener.orig_count + closer.orig_count) % 3 == 0
                        and (opener.orig_count % 3 != 0 or closer.orig_count % 3 != 0)
                    )
                    if not odd_match:
                        found_opener = True
                        break
            opener_idx -= 1

        if not found_opener:
            openers_bottom[key] = closer_idx
            if not closer.can_open:
                closer.count = 0
            closer_idx += 1
            continue

        opener = delims[opener_idx]
        if opener.char == "~":
            use_delims = 2
            open_tag, close_tag = "<del>", "</del>"
        elif opener.count >= 2 and closer.count >= 2:
            use_delims = 2
            open_tag, close_tag = "<strong>", "</strong>"
        else:
            use_delims = 1
            open_tag, close_tag = "<em>", "</em>"

        opener.count -= use_delims
        closer.count -= use_delims

        # Update token strings around the matched span
        # Keep remaining literal chars outside the tags:
        # opener token: (remaining literals) + (inserted open_tags)
        # closer token: (inserted close_tags) + (remaining literals)
        tokens[opener.token_idx] = (
            opener.char * opener.count
            + open_tag
            + tokens[opener.token_idx][opener.count + use_delims :]
        )
        closer_tail = tokens[closer.token_idx][: len(tokens[closer.token_idx]) - (closer.count + use_delims)]
        tokens[closer.token_idx] = (
            closer_tail + close_tag + closer.char * closer.count
        )

        # Remove any unmatched intermediate delimiters between opener and closer
        if opener_idx + 1 < closer_idx:
            del delims[opener_idx + 1 : closer_idx]
            closer_idx = opener_idx + 1

        if closer.count == 0:
            closer_idx += 1

    # Slice return depending on whether we are rendering a sub-slice (like inside `[...]`) or whole line
    if stack_bottom == 0:
        return "".join(tokens)
    return ""


def _process_emphasis_subslice(
    tokens: list[str], delims: list[_DelimNode], open_tok_idx: int, open_delim_idx: int
) -> str:
    """Helper used if needed; note `_process_emphasis_slice` mutates tokens in-place."""
    _process_emphasis_slice(tokens, delims, open_delim_idx)
    return "".join(tokens[open_tok_idx + 1 :])


# Patching link/image slice extraction cleanly:
def _extract_resolved_subslice(
    tokens: list[str], delims: list[_DelimNode], open_tok_idx: int, open_delim_idx: int
) -> str:
    _process_emphasis_slice(tokens, delims, open_delim_idx)
    return "".join(tokens[open_tok_idx + 1 :])


# Re-bind clean subslice helper in render_inline for link/image inner HTML:
def _render_inline_impl(text: str) -> str:
    if not text:
        return ""

    n = len(text)
    tokens: list[str] = []
    delims: list[_DelimNode] = []
    bracket_stack: list[tuple[int, int, bool]] = []

    backtick_runs = _precompute_backtick_runs(text)
    backtick_cursors: dict[int, int] = {k: 0 for k in backtick_runs}

    i = 0
    while i < n:
        ch = text[i]

        if ch == "\\":
            if i + 1 < n:
                nxt = text[i + 1]
                if nxt in _ESCAPABLE_CHARS:
                    tokens.append(_escape_html_text(nxt))
                    i += 2
                    continue
                if nxt == "\n":
                    tokens.append("<br />\n")
                    i += 2
                    continue
            tokens.append("\\")
            i += 1
            continue

        if ch == "`":
            start = i
            while i < n and text[i] == "`":
                i += 1
            run_len = i - start

            positions = backtick_runs.get(run_len, [])
            cursor = backtick_cursors.get(run_len, 0)
            while cursor < len(positions) and positions[cursor] <= start:
                cursor += 1
            backtick_cursors[run_len] = cursor

            if cursor < len(positions):
                close_pos = positions[cursor]
                backtick_cursors[run_len] = cursor + 1
                code_content = text[i:close_pos]
                code_content = code_content.replace("\r\n", " ").replace("\n", " ")
                if (
                    len(code_content) >= 2
                    and code_content[0] == " "
                    and code_content[-1] == " "
                    and code_content.strip(" ") != ""
                ):
                    code_content = code_content[1:-1]
                tokens.append(f"<code>{_escape_html_text(code_content)}</code>")
                i = close_pos + run_len
            else:
                tokens.append("`" * run_len)
            continue

        if ch == "!" and i + 1 < n and text[i + 1] == "[":
            tok_idx = len(tokens)
            tokens.append("![")
            bracket_stack.append((tok_idx, len(delims), True))
            i += 2
            continue

        if ch == "[":
            tok_idx = len(tokens)
            tokens.append("[")
            bracket_stack.append((tok_idx, len(delims), False))
            i += 1
            continue

        if ch == "]" and bracket_stack:
            open_tok_idx, open_delim_idx, is_image = bracket_stack.pop()
            parsed = _parse_link_destination_and_title(text, i + 1)
            if parsed is not None:
                raw_url, raw_title, next_pos = parsed
                safe_url = _sanitize_url(raw_url)
                inner_html = _extract_resolved_subslice(
                    tokens, delims, open_tok_idx, open_delim_idx
                )
                del tokens[open_tok_idx + 1 :]
                del delims[open_delim_idx:]

                if is_image:
                    alt_plain = re.sub(r"<[^>]+>", "", inner_html)
                    if safe_url is not None:
                        title_attr = (
                            f' title="{_escape_html_attr(raw_title)}"'
                            if raw_title is not None
                            else ""
                        )
                        tokens[open_tok_idx] = (
                            f'<img src="{safe_url}" alt="{_escape_html_attr(html.unescape(alt_plain))}"{title_attr} />'
                        )
                    else:
                        tokens[open_tok_idx] = alt_plain
                else:
                    if safe_url is not None:
                        title_attr = (
                            f' title="{_escape_html_attr(raw_title)}"'
                            if raw_title is not None
                            else ""
                        )
                        tokens[open_tok_idx] = (
                            f'<a href="{safe_url}"{title_attr}>{inner_html}</a>'
                        )
                    else:
                        tokens[open_tok_idx] = inner_html

                    bracket_stack = [
                        entry for entry in bracket_stack if entry[2] is True
                    ]

                i = next_pos
                continue
            else:
                tokens.append("]")
                i += 1
                continue

        if ch in ("*", "_", "~"):
            start = i
            while i < n and text[i] == ch:
                i += 1
            count = i - start
            if ch == "~" and count != 2:
                tokens.append("~" * count)
                continue
            can_open, can_close = _compute_flanking(text, start, i, ch)
            tok_idx = len(tokens)
            tokens.append(ch * count)
            if can_open or can_close:
                delims.append(
                    _DelimNode(
                        token_idx=tok_idx,
                        char=ch,
                        count=count,
                        orig_count=count,
                        can_open=can_open,
                        can_close=can_close,
                    )
                )
            continue

        start = i
        i += 1
        while i < n and text[i] not in "\\`![]*_~&<>":
            i += 1
        if i == start + 1 and ch in "&<>":
            tokens.append(_escape_html_text(ch))
        else:
            tokens.append(text[start:i])

    _process_emphasis_slice(tokens, delims, 0)
    return "".join(tokens)


# ============================================================================
# GFM Table Helpers
# ============================================================================


def _split_table_row(line: str) -> list[str]:
    """
    Split a GFM table row on unescaped `|` pipes (respecting `\\|` and inline backticks).
    Strips optional leading and trailing outer pipe.
    """
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    # Strip trailing pipe only if not escaped by an odd number of backslashes
    if s.endswith("|"):
        bs_count = 0
        idx = len(s) - 2
        while idx >= 0 and s[idx] == "\\":
            bs_count += 1
            idx -= 1
        if bs_count % 2 == 0:
            s = s[:-1]

    cells: list[str] = []
    cur: list[str] = []
    i = 0
    n = len(s)
    in_code_ticks = 0

    while i < n:
        ch = s[i]
        if ch == "\\" and in_code_ticks == 0 and i + 1 < n:
            if s[i + 1] == "|":
                cur.append("|")
                i += 2
                continue
            cur.append("\\")
            cur.append(s[i + 1])
            i += 2
            continue
        if ch == "`":
            start = i
            while i < n and s[i] == "`":
                i += 1
            tick_len = i - start
            if in_code_ticks == 0:
                in_code_ticks = tick_len
            elif in_code_ticks == tick_len:
                in_code_ticks = 0
            cur.append("`" * tick_len)
            continue
        if ch == "|" and in_code_ticks == 0:
            cells.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1

    cells.append("".join(cur).strip())
    return cells


def _parse_table_delimiter(line: str) -> list[str | None] | None:
    """
    If `line` is a valid GFM table delimiter row (e.g. `| :--- | :---: | ---: | --- |`),
    return list of alignments (`'left'`, `'center'`, `'right'`, or `None`). Otherwise `None`.
    """
    stripped = line.strip()
    if "|" not in stripped and not stripped.startswith(":"):
        # Require at least one pipe to distinguish from thematic break `---` or Setext
        return None
    if "|" not in stripped:
        return None

    cells = _split_table_row(stripped)
    if not cells:
        return None

    alignments: list[str | None] = []
    for cell in cells:
        m = _TABLE_CELL_ALIGN_RE.match(cell)
        if not m:
            return None
        left_colon, right_colon = bool(m.group(1)), bool(m.group(2))
        if left_colon and right_colon:
            alignments.append("center")
        elif left_colon:
            alignments.append("left")
        elif right_colon:
            alignments.append("right")
        else:
            alignments.append(None)
    return alignments


def _is_valid_table_start(lines: list[str], idx: int) -> tuple[list[str], list[str | None]] | None:
    """Check if `lines[idx]` and `lines[idx + 1]` form a valid GFM table header + delimiter."""
    if idx + 1 >= len(lines):
        return None
    header_line = lines[idx]
    delim_line = lines[idx + 1]
    if "|" not in header_line:
        return None
    alignments = _parse_table_delimiter(delim_line)
    if alignments is None:
        return None
    headers = _split_table_row(header_line)
    if len(headers) != len(alignments):
        return None
    return headers, alignments


# ============================================================================
# Block-Level Parser (Recursive for Blockquotes & Nested Lists)
# ============================================================================


@dataclass
class _ListItem:
    lines: list[str] = field(default_factory=list)


def _match_list_marker(line: str) -> tuple[str, str, int, int, str] | None:
    """
    Match unordered or ordered list item on `line` (with tabs expanded).
    Returns `(list_type, marker_char, indent, content_indent, first_line_rest)` or `None`.
    `list_type` is `'ul'` or `'ol'`.
    """
    expanded = _expand_tabs(line)

    # Check HR before UL so `* * *` or `---` is treated as <hr />, not a list item
    if _HR_RE.match(expanded):
        return None

    m_ul = _UL_ITEM_RE.match(expanded)
    if m_ul:
        indent_str, marker, ws, rest = (
            m_ul.group(1),
            m_ul.group(2),
            m_ul.group(3),
            m_ul.group(4),
        )
        indent = len(indent_str)
        if ws is None:
            # Empty list item like `-` at EOL
            return ("ul", marker, indent, indent + 2, "")
        spaces_after = len(ws)
        content_indent = indent + 1 + (spaces_after if spaces_after <= 4 else 1)
        if spaces_after > 4:
            rest = " " * (spaces_after - 1) + (rest or "")
        return ("ul", marker, indent, content_indent, rest or "")

    m_ol = _OL_ITEM_RE.match(expanded)
    if m_ol:
        indent_str, digits, delim, ws, rest = (
            m_ol.group(1),
            m_ol.group(2),
            m_ol.group(3),
            m_ol.group(4),
            m_ol.group(5),
        )
        indent = len(indent_str)
        marker_len = len(digits) + 1
        if ws is None:
            return ("ol", delim, indent, indent + marker_len + 1, "")
        spaces_after = len(ws)
        content_indent = indent + marker_len + (spaces_after if spaces_after <= 4 else 1)
        if spaces_after > 4:
            rest = " " * (spaces_after - 1) + (rest or "")
        return ("ol", delim, indent, content_indent, rest or "")

    return None


def _strip_blockquote_marker(line: str) -> tuple[bool, str]:
    """
    Strip a single level of blockquote `>` marker (handles `> text`, `>> text`, `>>> text`).
    Because `>> text` strips `>` leaving `> text`, recursive `_parse_blocks` naturally handles
    arbitrary nesting depths (3+ levels and beyond).
    """
    m = _BLOCKQUOTE_RE.match(line)
    if not m:
        return False, line
    return True, m.group(1)


def _starts_other_block(lines: list[str], idx: int, in_paragraph: bool = False) -> bool:
    """Determine if `lines[idx]` interrupts a paragraph or list item continuation."""
    line = lines[idx]
    if not line.strip():
        return True
    if _FENCE_OPEN_RE.match(line):
        return True
    if _ATX_HEADER_RE.match(line):
        return True
    if _HR_RE.match(line):
        return True
    if _BLOCKQUOTE_RE.match(line):
        return True
    if _is_valid_table_start(lines, idx) is not None:
        return True
    lm = _match_list_marker(line)
    if lm is not None and lm[2] <= 3:
        if not in_paragraph:
            return True
        # CommonMark: non-empty list item can interrupt paragraph (for ol, usually 1., here allow standard)
        if lm[4].strip() != "":
            return True
    return False


def _render_list_item_contents(item_lines: list[str], tight: bool) -> str:
    """
    Render the lines inside a `<li>...</li>`.
    Supports nested sub-lists (`<ul>`/`<ol>`), blockquotes, code blocks, and tight/loose paragraphs.
    """
    if not item_lines or all(not ln.strip() for ln in item_lines):
        return ""

    if not tight:
        return _parse_blocks(item_lines)

    # Tight list: render inline directly for plain paragraphs, while still rendering nested blocks
    blocks_html: list[str] = []
    i = 0
    n = len(item_lines)
    while i < n:
        line = item_lines[i]
        if not line.strip():
            i += 1
            continue

        # Check if this line starts a non-paragraph block (nested list, fence, blockquote, header, hr, table)
        if (
            _FENCE_OPEN_RE.match(line)
            or _ATX_HEADER_RE.match(line)
            or _HR_RE.match(line)
            or _BLOCKQUOTE_RE.match(line)
            or _is_valid_table_start(item_lines, i) is not None
            or (_match_list_marker(line) is not None and _match_list_marker(line)[2] <= 3)  # type: ignore[index]
        ):
            # Find where sub-blocks go by delegating remaining or single block
            sub_html, next_i = _parse_single_block(item_lines, i)
            blocks_html.append(sub_html)
            i = next_i
            continue

        # Collect tight text lines (no <p> wrapper)
        para_lines: list[str] = []
        while i < n and not _starts_other_block(item_lines, i, in_paragraph=True):
            para_lines.append(item_lines[i].strip())
            i += 1
        blocks_html.append(_render_inline_impl("\n".join(para_lines)))

    return "\n".join(blocks_html)


def _parse_single_block(lines: list[str], i: int) -> tuple[str, int]:
    """Parse exactly one block starting at `lines[i]`, returning `(html_str, next_index)`."""
    n = len(lines)
    line = lines[i]

    # 1. Fenced Code Block (
