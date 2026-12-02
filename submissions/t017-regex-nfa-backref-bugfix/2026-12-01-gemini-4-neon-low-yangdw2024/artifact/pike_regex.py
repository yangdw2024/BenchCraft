"""
Zero-dependency PikeVM Thompson NFA regular expression engine.
No `re` or `regex` module is imported anywhere.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class RegexSyntaxError(ValueError):
    """Raised when a regex pattern has invalid syntax."""


class Match:
    """Result of a successful regex match."""

    def __init__(
        self,
        text: str,
        slots: list[int | None] | tuple[int | None, ...],
        num_groups: int,
    ) -> None:
        self._text = text
        self._slots = tuple(slots)
        self._num_groups = num_groups

    def span(self, group: int = 0) -> tuple[int, int]:
        if group < 0 or group > self._num_groups:
            raise IndexError(f"no such group: {group}")
        start = self._slots[2 * group]
        end = self._slots[2 * group + 1]
        if start is None or end is None:
            return (-1, -1)
        return (start, end)

    def group(self, group: int = 0) -> str | None:
        start, end = self.span(group)
        if start == -1:
            return None
        return self._text[start:end]

    def groups(self, default: Any = None) -> tuple[Any, ...]:
        result: list[Any] = []
        for idx in range(1, self._num_groups + 1):
            val = self.group(idx)
            result.append(default if val is None else val)
        return tuple(result)


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _match_shorthand(code: str, ch: str) -> bool:
    if code == "d":
        return "0" <= ch <= "9"
    if code == "D":
        return not ("0" <= ch <= "9")
    if code == "w":
        return _is_word_char(ch)
    if code == "W":
        return not _is_word_char(ch)
    if code == "s":
        return ch in " \t\n\r\f\v"
    if code == "S":
        return ch not in " \t\n\r\f\v"
    return False


@dataclass(frozen=True)
class _Literal:
    ch: str


@dataclass(frozen=True)
class _Any:
    pass


@dataclass(frozen=True)
class _CharClass:
    negated: bool
    chars: frozenset[str]
    ranges: tuple[tuple[str, str], ...]
    shorthands: tuple[str, ...]

    def matches(self, ch: str) -> bool:
        hit = ch in self.chars
        if not hit:
            for lo, hi in self.ranges:
                if lo <= ch <= hi:
                    hit = True
                    break
        if not hit:
            for code in self.shorthands:
                if _match_shorthand(code, ch):
                    hit = True
                    break
        return (not hit) if self.negated else hit


@dataclass(frozen=True)
class _Assert:
    kind: str


@dataclass(frozen=True)
class _Seq:
    items: tuple[Any, ...]


@dataclass(frozen=True)
class _Alt:
    branches: tuple[Any, ...]


@dataclass(frozen=True)
class _Repeat:
    node: Any
    min_count: int
    max_count: int | None
    lazy: bool


@dataclass(frozen=True)
class _Group:
    index: int | None
    node: Any


_SIMPLE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "f": "\f", "v": "\v"}
_SHORTHANDS = frozenset({"d", "D", "w", "W", "s", "S"})


class _Parser:
    def __init__(self, pattern: str) -> None:
        self.pattern = pattern
        self.pos = 0
        self.length = len(pattern)
        self.num_groups = 0

    def parse(self) -> Any:
        node = self._parse_alt()
        if self.pos != self.length:
            raise RegexSyntaxError(f"Unexpected character {self.pattern[self.pos]!r} at {self.pos}")
        return node

    def _peek(self) -> str | None:
        if self.pos < self.length:
            return self.pattern[self.pos]
        return None

    def _parse_alt(self) -> Any:
        branches = [self._parse_seq()]
        while self._peek() == "|":
            self.pos += 1
            branches.append(self._parse_seq())
        if len(branches) == 1:
            return branches[0]
        return _Alt(tuple(branches))

    def _parse_seq(self) -> Any:
        items: list[Any] = []
        while self.pos < self.length:
            ch = self.pattern[self.pos]
            if ch in "|)":
                break
            items.append(self._parse_quantified())
        if len(items) == 1:
            return items[0]
        return _Seq(tuple(items))

    def _parse_quantified(self) -> Any:
        atom = self._parse_atom()
        while self.pos < self.length:
            ch = self.pattern[self.pos]
            if ch in "*+?":
                self.pos += 1
                lazy = False
                if self._peek() == "?":
                    lazy = True
                    self.pos += 1
                if ch == "*":
                    atom = _Repeat(atom, 0, None, lazy)
                elif ch == "+":
                    atom = _Repeat(atom, 1, None, lazy)
                else:
                    atom = _Repeat(atom, 0, 1, lazy)
            elif ch == "{":
                parsed = self._try_parse_brace_quantifier()
                if parsed is None:
                    break
                min_c, max_c, lazy = parsed
                atom = _Repeat(atom, min_c, max_c, lazy)
            else:
                break
        return atom

    def _try_parse_brace_quantifier(self) -> tuple[int, int | None, bool] | None:
        save = self.pos
        self.pos += 1
        start_digits = self.pos
        while self.pos < self.length and self.pattern[self.pos].isdigit():
            self.pos += 1
        if self.pos == start_digits or self.pos >= self.length:
            self.pos = save
            return None
        min_c = int(self.pattern[start_digits:self.pos])
        max_c: int | None = min_c
        if self.pattern[self.pos] == ",":
            self.pos += 1
            start_max = self.pos
            while self.pos < self.length and self.pattern[self.pos].isdigit():
                self.pos += 1
            if self.pos == start_max:
                max_c = None
            else:
                max_c = int(self.pattern[start_max:self.pos])
        if self.pos >= self.length or self.pattern[self.pos] != "}":
            self.pos = save
            return None
        self.pos += 1
        if max_c is not None and max_c < min_c:
            raise RegexSyntaxError("Repeat max < min")
        lazy = False
        if self._peek() == "?":
            lazy = True
            self.pos += 1
        return (min_c, max_c, lazy)

    def _parse_atom(self) -> Any:
        ch = self.pattern[self.pos]
        if ch == ".":
            self.pos += 1
            return _Any()
        if ch == "^":
            self.pos += 1
            return _Assert("^")
        if ch == "$":
            self.pos += 1
            return _Assert("$")
        if ch == "(":
            self.pos += 1
            if self.pattern[self.pos:self.pos + 2] == "?:":
                self.pos += 2
                group_idx: int | None = None
            else:
                self.num_groups += 1
                group_idx = self.num_groups
            inner = self._parse_alt()
            if self._peek() != ")":
                raise RegexSyntaxError("Unclosed group '('")
            self.pos += 1
            return _Group(group_idx, inner)
        if ch == "[":
            return self._parse_char_class()
        if ch == "\\":
            return self._parse_escape()
        if ch in "*+?":
            raise RegexSyntaxError(f"Nothing to repeat before {ch!r} at {self.pos}")
        self.pos += 1
        return _Literal(ch)

    def _parse_escape(self) -> Any:
        self.pos += 1
        if self.pos >= self.length:
            raise RegexSyntaxError("Trailing backslash")
        ch = self.pattern[self.pos]
        self.pos += 1
        if ch in ("b", "B"):
            return _Assert(ch)
        if ch in _SHORTHANDS:
            return _CharClass(False, frozenset(), (), (ch,))
        if ch in _SIMPLE_ESCAPES:
            return _Literal(_SIMPLE_ESCAPES[ch])
        return _Literal(ch)

    def _read_class_atom(self) -> tuple[str, str]:
        ch = self.pattern[self.pos]
        self.pos += 1
        if ch == "\\":
            if self.pos >= self.length:
                raise RegexSyntaxError("Trailing backslash in character class")
            esc = self.pattern[self.pos]
            self.pos += 1
            if esc in _SHORTHANDS:
                return ("shorthand", esc)
            if esc in _SIMPLE_ESCAPES:
                return ("char", _SIMPLE_ESCAPES[esc])
            return ("char", esc)
        return ("char", ch)

    def _parse_char_class(self) -> _CharClass:
        self.pos += 1
        negated = False
        if self._peek() == "^":
            negated = True
            self.pos += 1

        chars: set[str] = set()
        ranges: list[tuple[str, str]] = []
        shorthands: list[str] = []
        first = True

        while self.pos < self.length:
            if self.pattern[self.pos] == "]" and not first:
                self.pos += 1
                return _CharClass(negated, frozenset(chars), tuple(ranges), tuple(shorthands))
            first = False

            kind, val = self._read_class_atom()
            if kind == "shorthand":
                shorthands.append(val)
                continue

            if (
                self.pos < self.length
                and self.pattern[self.pos] == "-"
                and self.pos + 1 < self.length
                and self.pattern[self.pos + 1] != "]"
            ):
                self.pos += 1
                hi_kind, hi_val = self._read_class_atom()
                if hi_kind == "char":
                    if ord(val) > ord(hi_val):
                        raise RegexSyntaxError(f"Bad character range {val!r}-{hi_val!r}")
                    ranges.append((val, hi_val))
                else:
                    chars.add(val)
                    chars.add("-")
                    shorthands.append(hi_val)
            else:
                chars.add(val)

        raise RegexSyntaxError("Unclosed character class '['")


@dataclass(frozen=True)
class _Inst:
    op: str
    arg1: Any = None
    arg2: Any = None


class _Compiler:
    def __init__(self) -> None:
        self.code: list[_Inst] = []

    def compile(self, ast_node: Any) -> list[_Inst]:
        self.code.append(_Inst("SAVE", 0))
        self._emit(ast_node)
        self.code.append(_Inst("SAVE", 1))
        self.code.append(_Inst("MATCH"))
        return self.code

    def _emit(self, node: Any) -> None:
        if isinstance(node, _Literal):
            self.code.append(_Inst("CHAR", node.ch))
        elif isinstance(node, _Any):
            self.code.append(_Inst("ANY"))
        elif isinstance(node, _CharClass):
            self.code.append(_Inst("CLASS", node))
        elif isinstance(node, _Assert):
            self.code.append(_Inst("ASSERT", node.kind))
        elif isinstance(node, _Seq):
            for item in node.items:
                self._emit(item)
        elif isinstance(node, _Group):
            if node.index is not None:
                self.code.append(_Inst("SAVE", 2 * node.index))
                self._emit(node.node)
                self.code.append(_Inst("SAVE", 2 * node.index + 1))
            else:
                self._emit(node.node)
        elif isinstance(node, _Alt):
            jmp_patches: list[int] = []
            for idx, branch in enumerate(node.branches):
                is_last = idx == len(node.branches) - 1
                if not is_last:
                    split_pc = len(self.code)
                    self.code.append(_Inst("SPLIT", split_pc + 1, -1))
                    self._emit(branch)
                    jmp_patches.append(len(self.code))
                    self.code.append(_Inst("JMP", -1))
                    self.code[split_pc] = _Inst("SPLIT", split_pc + 1, len(self.code))
                else:
                    self._emit(branch)
            end_pc = len(self.code)
            for jpc in jmp_patches:
                self.code[jpc] = _Inst("JMP", end_pc)
        elif isinstance(node, _Repeat):
            self._emit_repeat(node)

    def _emit_repeat(self, node: _Repeat) -> None:
        for _ in range(node.min_count):
            self._emit(node.node)

        if node.max_count is None:
            loop_pc = len(self.code)
            self.code.append(_Inst("SPLIT", -1, -1))
            body_pc = len(self.code)
            self._emit(node.node)
            self.code.append(_Inst("JMP", loop_pc))
            exit_pc = len(self.code)
            if node.lazy:
                self.code[loop_pc] = _Inst("SPLIT", exit_pc, body_pc)
            else:
                self.code[loop_pc] = _Inst("SPLIT", body_pc, exit_pc)
        else:
            for _ in range(node.max_count - node.min_count):
                split_pc = len(self.code)
                self.code.append(_Inst("SPLIT", -1, -1))
                body_pc = len(self.code)
                self._emit(node.node)
                exit_pc = len(self.code)
                if node.lazy:
                    self.code[split_pc] = _Inst("SPLIT", exit_pc, body_pc)
                else:
                    self.code[split_pc] = _Inst("SPLIT", body_pc, exit_pc)


def _check_assert(kind: str, text: str, pos: int, multiline: bool) -> bool:
    n = len(text)
    if kind == "^":
        return pos == 0 or (multiline and pos > 0 and text[pos - 1] == "\n")
    if kind == "$":
        return pos == n or (multiline and pos < n and text[pos] == "\n")
    if kind in ("b", "B"):
        left_word = pos > 0 and _is_word_char(text[pos - 1])
        right_word = pos < n and _is_word_char(text[pos])
        is_boundary = left_word != right_word
        return is_boundary if kind == "b" else (not is_boundary)
    return False


def _add_thread(
    code: list[_Inst],
    tlist: list[tuple[int, tuple[int | None, ...]]],
    visited: set[int],
    pc: int,
    saved: tuple[int | None, ...],
    text: str,
    pos: int,
    multiline: bool,
) -> None:
    stack: list[tuple[int, tuple[int | None, ...]]] = [(pc, saved)]
    while stack:
        cur_pc, cur_saved = stack.pop()
        if cur_pc in visited:
            continue
        visited.add(cur_pc)
        inst = code[cur_pc]
        op = inst.op
        if op == "JMP":
            stack.append((inst.arg1, cur_saved))
        elif op == "SPLIT":
            stack.append((inst.arg2, cur_saved))
            stack.append((inst.arg1, cur_saved))
        elif op == "SAVE":
            updated = list(cur_saved)
            updated[inst.arg1] = pos
            stack.append((cur_pc + 1, tuple(updated)))
        elif op == "ASSERT":
            if _check_assert(inst.arg1, text, pos, multiline):
                stack.append((cur_pc + 1, cur_saved))
        else:
            tlist.append((cur_pc, cur_saved))


def _run_vm(
    pattern: str,
    text: str,
    *,
    multiline: bool = False,
    anchored_full: bool = False,
) -> Match | None:
    parser = _Parser(pattern)
    ast_node = parser.parse()
    code = _Compiler().compile(ast_node)
    num_groups = parser.num_groups

    clist: list[tuple[int, tuple[int | None, ...]]] = []
    visited_cur: set[int] = set()
    best_saved: tuple[int | None, ...] | None = None
    n = len(text)
    empty_saved: tuple[int | None, ...] = (None,) * (2 * (num_groups + 1))

    for pos in range(n + 1):
        if pos == 0 or (not anchored_full and best_saved is None):
            _add_thread(code, clist, visited_cur, 0, empty_saved, text, pos, multiline)

        nlist: list[tuple[int, tuple[int | None, ...]]] = []
        visited_next: set[int] = set()
        ch = text[pos] if pos < n else ""

        for pc, saved in clist:
            inst = code[pc]
            op = inst.op
            if op == "MATCH":
                if not anchored_full or pos == n:
                    best_saved = saved
                    break
            elif pos < n:
                matched = False
                if op == "CHAR":
                    matched = ch == inst.arg1
                elif op == "ANY":
                    matched = ch != "\n"
                elif op == "CLASS":
                    matched = inst.arg1.matches(ch)
                if matched:
                    _add_thread(code, nlist, visited_next, pc + 1, saved, text, pos + 1, multiline)

        clist = nlist
        visited_cur = visited_next
        if not clist and (anchored_full or best_saved is not None):
            break

    if best_saved is None:
        return None
    return Match(text, best_saved, num_groups)


def search(pattern: str, text: str, multiline: bool = False) -> Match | None:
    """Search for the leftmost-first match of pattern anywhere in text."""
    return _run_vm(pattern, text, multiline=multiline, anchored_full=False)


def fullmatch(pattern: str, text: str, multiline: bool = False) -> Match | None:
    """Match pattern against the entire text string."""
    return _run_vm(pattern, text, multiline=multiline, anchored_full=True)
