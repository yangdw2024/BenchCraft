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

    def _parse_char_class(self) -> _CharClass:
        self.pos += 1
        negated = False
        if self._peek() == "^":
            negated = True
            self.pos += 1
        
        chars: set[str] = set()
        ranges: list[tuple[str, str]] = []
        shorthands: list[str] = []
        
        idx = self.pos
        while idx < self.length:
            if self.pattern[idx] == "]":
                break
            ch = self.pattern[idx]
            if ch == "\\" and idx + 1 < self.length:
                esc = self.pattern[idx + 1]
                idx += 2
                if esc in _SHORTHANDS:
                    shorthands.append(esc)
                elif esc in _SIMPLE_ESCAPES:
                    chars.add(_SIMPLE_ESCAPES[esc])
                else:
                    chars.add(esc)
                continue
            if idx == self.pos and ch == "-":
                chars.add("-")
                idx += 1
                continue
            if ch == "-":
                raise RegexSyntaxError("Invalid leading '-' in character class")
            if idx + 2 < self.length and self.pattern[idx + 1] == "-" and self.pattern[idx + 2] != "]":
                ranges.append((ch, self.pattern[idx + 2]))
                idx += 3
                continue
            if idx + 2 < self.length and self.pattern[idx + 1] == "-" and self.pattern[idx + 2] == "]":
                chars.add(ch)
                chars.add("-")
                idx += 2
                continue
            chars.add(ch)
            idx += 1

        if idx >= self.length or self.pattern[idx] != "]":
            raise RegexSyntaxError("Unclosed character class '['")
        self.pos = idx + 1
        return _CharClass(negated, frozenset(chars), tuple(ranges), tuple(shorthands))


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
        if pos == 0:
            return True
        if multiline and pos > 0 and text[pos - 1] == "\n":
            return True
        return False
    if kind == "$":
        if pos == n:
            return True
        if multiline and pos < n and text[pos] == "\n":
            return True
        return False
    if kind in ("b", "B"):
        if pos == 0 and pos == n:
            is_boundary = False
        elif pos == 0:
            is_boundary = _is_word_char(text[0])
        elif pos == n:
            is_boundary = _is_word_char(text[n - 1])
        else:
            is_boundary = _is_word_char(text[pos - 1]) != _is_word_char(text[pos])
        return is_boundary if kind == "b" else (not is_boundary)
    return False


def _add_thread(
    code: list[_Inst],
    tlist: list[tuple[int, list[int | None]]],
    pc: int,
    saved: list[int | None],
    text: str,
    pos: int,
    multiline: bool,
    visited: set[int] | None = None,
) -> None:
    if visited is None:
        visited = set()
    if pc in visited:
        return
    visited.add(pc)

    inst = code[pc]
    op = inst.op
    if op == "JMP":
        _add_thread(code, tlist, inst.arg1, saved, text, pos, multiline, visited)
    elif op == "SPLIT":
        _add_thread(code, tlist, inst.arg1, list(saved), text, pos, multiline, visited)
        _add_thread(code, tlist, inst.arg2, saved, text, pos, multiline, visited)
    elif op == "SAVE":
        saved[inst.arg1] = pos
        _add_thread(code, tlist, pc + 1, saved, text, pos, multiline, visited)
    elif op == "ASSERT":
        if _check_assert(inst.arg1, text, pos, multiline):
            _add_thread(code, tlist, pc + 1, saved, text, pos, multiline, visited)
    else:
        tlist.append((pc, saved))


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

    clist: list[tuple[int, list[int | None]]] = []
    best_saved: list[int | None] | None = None
    n = len(text)

    for pos in range(n + 1):
        if pos == 0 or (not anchored_full and best_saved is None):
            init_saved: list[int | None] = [None] * (2 * (num_groups + 1))
            _add_thread(code, clist, 0, init_saved, text, pos, multiline)

        nlist: list[tuple[int, list[int | None]]] = []
        ch = text[pos] if pos < n else ""

        for pc, saved in clist:
            inst = code[pc]
            op = inst.op
            if op == "MATCH":
                if not anchored_full or pos == n:
                    best_saved = list(saved)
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
                    _add_thread(code, nlist, pc + 1, list(saved), text, pos + 1, multiline)

        clist = nlist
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
