#!/usr/bin/env python3
"""Zero-dependency mini-jq JSON filter CLI (reference implementation)."""
from __future__ import annotations

import functools
import json
import sys
from typing import Any


class FilterSyntaxError(Exception):
    pass


class RuntimeTypeError(Exception):
    pass


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_truthy(v: Any) -> bool:
    return v is not None and v is not False


def _type_name(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def _type_rank(v: Any) -> int:
    if v is None:
        return 0
    if isinstance(v, bool):
        return 2 if v else 1
    if isinstance(v, (int, float)):
        return 3
    if isinstance(v, str):
        return 4
    if isinstance(v, list):
        return 5
    return 6


def _jq_cmp(a: Any, b: Any) -> int:
    ra, rb = _type_rank(a), _type_rank(b)
    if ra != rb:
        return -1 if ra < rb else 1
    if ra <= 2:
        return 0
    if ra == 3 or ra == 4:
        return -1 if a < b else (1 if a > b else 0)
    if ra == 5:
        for x, y in zip(a, b):
            c = _jq_cmp(x, y)
            if c != 0:
                return c
        return -1 if len(a) < len(b) else (1 if len(a) > len(b) else 0)
    ka, kb = sorted(a.keys()), sorted(b.keys())
    if ka != kb:
        return -1 if ka < kb else 1
    for k in ka:
        c = _jq_cmp(a[k], b[k])
        if c != 0:
            return c
    return 0


def tokenize(src: str) -> list[tuple[str, Any]]:
    tokens: list[tuple[str, Any]] = []
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        if ch.isspace():
            i += 1
            continue
        two = src[i : i + 2]
        if two in ("==", "!=", "<=", ">="):
            tokens.append((two, two))
            i += 2
            continue
        if ch in "|.,:?()[]{}<>":
            tokens.append((ch, ch))
            i += 1
            continue
        if ch == '"':
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                elif src[j] == '"':
                    break
                else:
                    j += 1
            if j >= n:
                raise FilterSyntaxError("Unterminated string literal")
            try:
                val = json.loads(src[i : j + 1])
            except json.JSONDecodeError as exc:
                raise FilterSyntaxError(f"Invalid string literal: {exc}") from exc
            tokens.append(("STR", val))
            i = j + 1
            continue
        if ch.isdigit() or (ch == "-" and i + 1 < n and src[i + 1].isdigit()):
            j = i + (1 if ch == "-" else 0)
            while j < n and src[j].isdigit():
                j += 1
            is_float = False
            if j < n and src[j] == "." and j + 1 < n and src[j + 1].isdigit():
                is_float = True
                j += 1
                while j < n and src[j].isdigit():
                    j += 1
            raw = src[i:j]
            tokens.append(("NUM", float(raw) if is_float else int(raw)))
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            tokens.append(("IDENT", src[i:j]))
            i = j
            continue
        raise FilterSyntaxError(f"Unexpected character {ch!r} at position {i}")
    tokens.append(("EOF", None))
    return tokens


class Parser:
    def __init__(self, tokens: list[tuple[str, Any]]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> tuple[str, Any]:
        return self.tokens[self.pos]

    def eat(self, kind: str) -> Any:
        tok = self.peek()
        if tok[0] != kind:
            raise FilterSyntaxError(f"Expected {kind}, got {tok[0]} ({tok[1]!r})")
        self.pos += 1
        return tok[1]

    def match_kw(self, kw: str) -> bool:
        tok = self.peek()
        if tok[0] == "IDENT" and tok[1] == kw:
            self.pos += 1
            return True
        return False

    def parse(self) -> tuple[Any, ...]:
        node = self.parse_pipe()
        if self.peek()[0] != "EOF":
            raise FilterSyntaxError(f"Unexpected trailing token {self.peek()!r}")
        return node

    def parse_pipe(self) -> tuple[Any, ...]:
        left = self.parse_or()
        while self.peek()[0] == "|":
            self.pos += 1
            left = ("pipe", left, self.parse_or())
        return left

    def parse_or(self) -> tuple[Any, ...]:
        left = self.parse_and()
        while self.match_kw("or"):
            left = ("or", left, self.parse_and())
        return left

    def parse_and(self) -> tuple[Any, ...]:
        left = self.parse_not()
        while self.match_kw("and"):
            left = ("and", left, self.parse_not())
        return left

    def parse_not(self) -> tuple[Any, ...]:
        if self.peek() == ("IDENT", "not"):
            nxt = self.tokens[self.pos + 1][0]
            if nxt not in ("EOF", "|", ")", "]", "}", ","):
                self.pos += 1
                return ("not", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self) -> tuple[Any, ...]:
        left = self.parse_postfix()
        if self.peek()[0] in ("==", "!=", "<", "<=", ">", ">="):
            op = self.tokens[self.pos][0]
            self.pos += 1
            return ("cmp", op, left, self.parse_postfix())
        return left

    def parse_postfix(self) -> tuple[Any, ...]:
        node = self.parse_primary()
        while True:
            kind = self.peek()[0]
            if kind == ".":
                self.pos += 1
                name = self.eat("IDENT")
                opt = self._eat_opt()
                node = ("field", node, name, opt)
            elif kind == "[":
                node = self._parse_bracket(node)
            else:
                break
        return node

    def _eat_opt(self) -> bool:
        if self.peek()[0] == "?":
            self.pos += 1
            return True
        return False

    def _parse_bracket(self, base: tuple[Any, ...]) -> tuple[Any, ...]:
        self.eat("[")
        if self.peek()[0] == "]":
            self.pos += 1
            return ("iter", base, self._eat_opt())
        if self.peek()[0] == "STR":
            key = self.eat("STR")
            self.eat("]")
            return ("field", base, key, self._eat_opt())
        start: int | None = None
        if self.peek()[0] == ":":
            self.pos += 1
            end = self._parse_opt_int()
            self.eat("]")
            return ("slice", base, None, end, self._eat_opt())
        if self.peek()[0] == "NUM" and isinstance(self.peek()[1], int):
            start = self.eat("NUM")
            if self.peek()[0] == ":":
                self.pos += 1
                end = self._parse_opt_int()
                self.eat("]")
                return ("slice", base, start, end, self._eat_opt())
            self.eat("]")
            return ("index", base, start, self._eat_opt())
        raise FilterSyntaxError(f"Invalid bracket expression near {self.peek()!r}")

    def _parse_opt_int(self) -> int | None:
        if self.peek()[0] == "]":
            return None
        val = self.eat("NUM")
        if not isinstance(val, int):
            raise FilterSyntaxError("Slice bound must be an integer")
        return val

    def parse_primary(self) -> tuple[Any, ...]:
        kind, val = self.peek()
        if kind == ".":
            self.pos += 1
            if self.peek()[0] == "IDENT":
                name = self.eat("IDENT")
                return ("field", ("id",), name, self._eat_opt())
            if self.peek()[0] == "?":
                self.pos += 1
            return ("id",)
        if kind == "(":
            self.pos += 1
            inner = self.parse_pipe()
            self.eat(")")
            return inner
        if kind == "[":
            self.pos += 1
            items: list[tuple[Any, ...]] = []
            if self.peek()[0] != "]":
                items.append(self.parse_pipe())
                while self.peek()[0] == ",":
                    self.pos += 1
                    items.append(self.parse_pipe())
            self.eat("]")
            return ("arr", items)
        if kind == "{":
            self.pos += 1
            pairs: list[tuple[str, tuple[Any, ...]]] = []
            if self.peek()[0] != "}":
                while True:
                    k_tok = self.peek()
                    if k_tok[0] in ("IDENT", "STR"):
                        self.pos += 1
                        key = k_tok[1]
                    else:
                        raise FilterSyntaxError(f"Expected object key, got {k_tok!r}")
                    self.eat(":")
                    pairs.append((key, self.parse_pipe()))
                    if self.peek()[0] == ",":
                        self.pos += 1
                    else:
                        break
            self.eat("}")
            return ("obj", pairs)
        if kind in ("NUM", "STR"):
            self.pos += 1
            return ("lit", val)
        if kind == "IDENT":
            self.pos += 1
            if val == "null":
                return ("lit", None)
            if val == "true":
                return ("lit", True)
            if val == "false":
                return ("lit", False)
            if val in ("length", "keys", "type", "add", "not"):
                return ("builtin", val)
            if val in ("select", "map", "sort_by"):
                self.eat("(")
                arg = self.parse_pipe()
                self.eat(")")
                return ("call", val, arg)
            raise FilterSyntaxError(f"Unknown identifier {val!r}")
        raise FilterSyntaxError(f"Unexpected token {self.peek()!r}")


def _single(node: tuple[Any, ...], val: Any) -> Any:
    res = evaluate(node, val)
    if len(res) != 1:
        raise RuntimeTypeError(f"Expected single value, got {len(res)}")
    return res[0]


def evaluate(node: tuple[Any, ...], val: Any) -> list[Any]:
    op = node[0]
    if op == "id":
        return [val]
    if op == "lit":
        return [node[1]]
    if op == "pipe":
        out: list[Any] = []
        for mid in evaluate(node[1], val):
            out.extend(evaluate(node[2], mid))
        return out
    if op == "field":
        _, base, key, opt = node
        out = []
        for cur in evaluate(base, val):
            if cur is None:
                out.append(None)
            elif isinstance(cur, dict):
                out.append(cur.get(key, None))
            elif opt:
                out.append(None)
            else:
                raise RuntimeTypeError(f"Cannot index {_type_name(cur)} with string {key!r}")
        return out
    if op == "index":
        _, base, idx, opt = node
        out = []
        for cur in evaluate(base, val):
            if cur is None:
                out.append(None)
            elif isinstance(cur, list):
                pos = idx if idx >= 0 else len(cur) + idx
                out.append(cur[pos] if 0 <= pos < len(cur) else None)
            elif opt:
                out.append(None)
            else:
                raise RuntimeTypeError(f"Cannot index {_type_name(cur)} with number {idx}")
        return out
    if op == "slice":
        _, base, start, end, opt = node
        out = []
        for cur in evaluate(base, val):
            if cur is None:
                out.append(None)
            elif isinstance(cur, (list, str)):
                out.append(cur[start:end])
            elif opt:
                out.append(None)
            else:
                raise RuntimeTypeError(f"Cannot slice {_type_name(cur)}")
        return out
    if op == "iter":
        _, base, opt = node
        out = []
        for cur in evaluate(base, val):
            if isinstance(cur, list):
                out.extend(cur)
            elif isinstance(cur, dict):
                for k in sorted(cur.keys()):
                    out.append(cur[k])
            elif opt:
                continue
            else:
                raise RuntimeTypeError(f"Cannot iterate over {_type_name(cur)}")
        return out
    if op == "arr":
        arr: list[Any] = []
        for item in node[1]:
            arr.extend(evaluate(item, val))
        return [arr]
    if op == "obj":
        obj: dict[str, Any] = {}
        for k, vnode in node[1]:
            obj[k] = _single(vnode, val)
        return [obj]
    if op == "not":
        return [not _is_truthy(_single(node[1], val))]
    if op == "and":
        lv = _is_truthy(_single(node[1], val))
        return [lv and _is_truthy(_single(node[2], val))]
    if op == "or":
        lv = _is_truthy(_single(node[1], val))
        return [lv or _is_truthy(_single(node[2], val))]
    if op == "cmp":
        _, cmp_op, left, right = node
        c = _jq_cmp(_single(left, val), _single(right, val))
        checks = {"==": c == 0, "!=": c != 0, "<": c < 0, "<=": c <= 0, ">": c > 0, ">=": c >= 0}
        return [checks[cmp_op]]
    if op == "builtin":
        name = node[1]
        if name == "type":
            return [_type_name(val)]
        if name == "not":
            return [not _is_truthy(val)]
        if name == "length":
            if val is None:
                return [0]
            if isinstance(val, (str, list, dict)):
                return [len(val)]
            if _is_num(val):
                return [abs(val)]
            raise RuntimeTypeError(f"length not supported on {_type_name(val)}")
        if name == "keys":
            if isinstance(val, dict):
                return [sorted(val.keys())]
            if isinstance(val, list):
                return [list(range(len(val)))]
            raise RuntimeTypeError(f"keys not supported on {_type_name(val)}")
        if name == "add":
            if not isinstance(val, list):
                raise RuntimeTypeError(f"add requires array, got {_type_name(val)}")
            items = [x for x in val if x is not None]
            if not items:
                return [None]
            first = items[0]
            if _is_num(first):
                if not all(_is_num(x) for x in items):
                    raise RuntimeTypeError("Cannot add mixed types")
                return [sum(items)]
            if isinstance(first, str):
                if not all(isinstance(x, str) for x in items):
                    raise RuntimeTypeError("Cannot add mixed types")
                return ["".join(items)]
            if isinstance(first, list):
                if not all(isinstance(x, list) for x in items):
                    raise RuntimeTypeError("Cannot add mixed types")
                merged_list: list[Any] = []
                for x in items:
                    merged_list.extend(x)
                return [merged_list]
            if isinstance(first, dict):
                if not all(isinstance(x, dict) for x in items):
                    raise RuntimeTypeError("Cannot add mixed types")
                merged_obj: dict[str, Any] = {}
                for x in items:
                    merged_obj.update(x)
                return [merged_obj]
            raise RuntimeTypeError(f"Cannot add elements of type {_type_name(first)}")
    if op == "call":
        _, name, arg = node
        if name == "select":
            return [val] if any(_is_truthy(x) for x in evaluate(arg, val)) else []
        if name == "map":
            if not isinstance(val, list):
                raise RuntimeTypeError(f"map requires array, got {_type_name(val)}")
            out = []
            for elem in val:
                out.extend(evaluate(arg, elem))
            return [out]
        if name == "sort_by":
            if not isinstance(val, list):
                raise RuntimeTypeError(f"sort_by requires array, got {_type_name(val)}")
            keyed = [(_single(arg, elem), idx, elem) for idx, elem in enumerate(val)]
            keyed.sort(key=functools.cmp_to_key(lambda a, b: _jq_cmp(a[0], b[0]) or (a[1] - b[1])))
            return [[elem for _, _, elem in keyed]]
    raise FilterSyntaxError(f"Unsupported AST node {op!r}")


def main(argv: list[str]) -> int:
    raw_output = False
    compact = True
    pos_args: list[str] = []
    for arg in argv:
        if arg.startswith("-") and len(arg) > 1:
            for flag in arg[1:]:
                if flag == "r":
                    raw_output = True
                elif flag == "c":
                    compact = True
                else:
                    print(f"minijq: unknown flag -{flag}", file=sys.stderr)
                    return 2
        else:
            pos_args.append(arg)
    if len(pos_args) != 1:
        print("usage: minijq [-r] [-c] <filter>", file=sys.stderr)
        return 2
    try:
        ast = Parser(tokenize(pos_args[0])).parse()
    except FilterSyntaxError as exc:
        print(f"minijq: filter syntax error: {exc}", file=sys.stderr)
        return 2
    try:
        raw_stdin = sys.stdin.buffer.read().decode("utf-8")
        data = json.loads(raw_stdin)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"minijq: invalid input JSON: {exc}", file=sys.stderr)
        return 3
    try:
        results = evaluate(ast, data)
    except RuntimeTypeError as exc:
        print(f"minijq: runtime type error: {exc}", file=sys.stderr)
        return 4
    _ = compact
    out_buf = sys.stdout.buffer
    for item in results:
        if raw_output and isinstance(item, str):
            line = item + "\n"
        else:
            line = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        out_buf.write(line.encode("utf-8"))
    out_buf.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
