"""Zero-dependency in-memory relational SQL query engine (BenchCraft T-010)."""
from __future__ import annotations

from dataclasses import dataclass
from functools import cmp_to_key
import re
from typing import Any


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Token:
    kind: str  # KEYWORD, IDENT, NUMBER, STRING, OP, PUNCT, EOF
    value: Any
    pos: int


KEYWORDS: frozenset[str] = frozenset({
    "SELECT", "DISTINCT", "FROM", "AS",
    "INNER", "LEFT", "OUTER", "JOIN", "ON",
    "WHERE", "AND", "OR", "NOT",
    "IS", "NULL", "IN", "LIKE",
    "GROUP", "BY", "HAVING",
    "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET",
    "TRUE", "FALSE",
})

AGG_FUNCS: frozenset[str] = frozenset({"COUNT", "SUM", "AVG", "MIN", "MAX"})

_TWO_CHAR_OPS = {"!=", "<>", "<=", ">="}
_ONE_CHAR_OPS = {"=", "<", ">", "+", "-"}
_PUNCT = {"(", ")", ",", ".", "*", ";"}


def tokenize(sql: str) -> list[Token]:
    tokens: list[Token] = []
    n = len(sql)
    i = 0

    while i < n:
        ch = sql[i]

        # Whitespace
        if ch.isspace():
            i += 1
            continue

        # Line comment -- ...
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            continue

        # String literal '...' (with '' escape)
        if ch == "'":
            start = i
            i += 1
            chars: list[str] = []
            closed = False
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        chars.append("'")
                        i += 2
                    else:
                        i += 1
                        closed = True
                        break
                else:
                    chars.append(sql[i])
                    i += 1
            if not closed:
                raise ValueError(f"Unterminated string literal at position {start}")
            tokens.append(Token("STRING", "".join(chars), start))
            continue

        # Number literal (int or float)
        if ch.isdigit():
            start = i
            has_dot = False
            while i < n and (sql[i].isdigit() or (sql[i] == "." and not has_dot)):
                if sql[i] == ".":
                    has_dot = True
                i += 1
            num_str = sql[start:i]
            val: int | float = float(num_str) if has_dot else int(num_str)
            tokens.append(Token("NUMBER", val, start))
            continue

        # Identifier or Keyword
        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (sql[i].isalnum() or sql[i] == "_"):
                i += 1
            word = sql[start:i]
            upper = word.upper()
            if upper in KEYWORDS:
                tokens.append(Token("KEYWORD", upper, start))
            else:
                tokens.append(Token("IDENT", word, start))
            continue

        # Two-character operators
        if i + 1 < n and sql[i:i + 2] in _TWO_CHAR_OPS:
            tokens.append(Token("OP", sql[i:i + 2], i))
            i += 2
            continue

        # One-character operators
        if ch in _ONE_CHAR_OPS:
            tokens.append(Token("OP", ch, i))
            i += 1
            continue

        # Punctuation
        if ch in _PUNCT:
            tokens.append(Token("PUNCT", ch, i))
            i += 1
            continue

        raise ValueError(f"Unexpected character {ch!r} at position {i}")

    tokens.append(Token("EOF", None, n))
    return tokens


# ---------------------------------------------------------------------------
# AST Nodes
# ---------------------------------------------------------------------------

class Expr:
    pass


@dataclass(frozen=True)
class Literal(Expr):
    value: Any


@dataclass(frozen=True)
class ColumnRef(Expr):
    table: str | None
    name: str


@dataclass(frozen=True)
class Star(Expr):
    table: str | None


@dataclass(frozen=True)
class AggFunc(Expr):
    func: str
    arg: Expr


@dataclass(frozen=True)
class UnaryOp(Expr):
    op: str
    operand: Expr


@dataclass(frozen=True)
class BinaryOp(Expr):
    op: str
    left: Expr
    right: Expr


@dataclass(frozen=True)
class IsNull(Expr):
    expr: Expr
    negated: bool


@dataclass(frozen=True)
class InList(Expr):
    expr: Expr
    values: list[Expr]
    negated: bool


@dataclass(frozen=True)
class LikeOp(Expr):
    expr: Expr
    pattern: str
    negated: bool


@dataclass(frozen=True)
class SelectItem:
    expr: Expr
    alias: str | None


@dataclass(frozen=True)
class TableRef:
    name: str
    alias: str | None

    @property
    def effective_name(self) -> str:
        return self.alias if self.alias is not None else self.name


@dataclass(frozen=True)
class JoinClause:
    join_type: str  # "INNER" or "LEFT"
    table: TableRef
    on_expr: Expr


@dataclass(frozen=True)
class OrderItem:
    expr: Expr
    desc: bool


@dataclass(frozen=True)
class SelectQuery:
    distinct: bool
    items: list[SelectItem]
    from_table: TableRef
    joins: list[JoinClause]
    where: Expr | None
    group_by: list[Expr]
    having: Expr | None
    order_by: list[OrderItem]
    limit: int | None
    offset: int | None


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self, offset: int = 0) -> Token:
        idx = self.pos + offset
        if idx >= len(self.tokens):
            return self.tokens[-1]
        return self.tokens[idx]

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        if self.pos < len(self.tokens) - 1:
            self.pos += 1
        return tok

    def match_keyword(self, kw: str) -> bool:
        tok = self.peek()
        if tok.kind == "KEYWORD" and tok.value == kw:
            self.advance()
            return True
        return False

    def expect_keyword(self, kw: str) -> Token:
        tok = self.peek()
        if tok.kind == "KEYWORD" and tok.value == kw:
            return self.advance()
        raise ValueError(f"Expected keyword {kw!r} at position {tok.pos}, got {tok.value!r}")

    def match_punct(self, p: str) -> bool:
        tok = self.peek()
        if tok.kind == "PUNCT" and tok.value == p:
            self.advance()
            return True
        return False

    def expect_punct(self, p: str) -> Token:
        tok = self.peek()
        if tok.kind == "PUNCT" and tok.value == p:
            return self.advance()
        raise ValueError(f"Expected {p!r} at position {tok.pos}, got {tok.value!r}")

    def expect_ident(self) -> str:
        tok = self.peek()
        if tok.kind == "IDENT":
            self.advance()
            return str(tok.value)
        raise ValueError(f"Expected identifier at position {tok.pos}, got {tok.value!r}")

    def parse_query(self) -> SelectQuery:
        if self.peek().kind == "EOF":
            raise ValueError("Empty SQL query")

        self.expect_keyword("SELECT")
        distinct = self.match_keyword("DISTINCT")
        items = self.parse_select_items()

        self.expect_keyword("FROM")
        from_table = self.parse_table_ref()
        joins = self.parse_joins()

        where: Expr | None = None
        if self.match_keyword("WHERE"):
            where = self.parse_expr()

        group_by: list[Expr] = []
        if self.match_keyword("GROUP"):
            self.expect_keyword("BY")
            group_by.append(self.parse_primary())
            while self.match_punct(","):
                group_by.append(self.parse_primary())

        having: Expr | None = None
        if self.match_keyword("HAVING"):
            having = self.parse_expr()

        order_by: list[OrderItem] = []
        if self.match_keyword("ORDER"):
            self.expect_keyword("BY")
            order_by.append(self.parse_order_item())
            while self.match_punct(","):
                order_by.append(self.parse_order_item())

        limit: int | None = None
        offset: int | None = None
        if self.match_keyword("LIMIT"):
            limit = self.parse_non_negative_int("LIMIT")
            if self.match_keyword("OFFSET"):
                offset = self.parse_non_negative_int("OFFSET")
        elif self.match_keyword("OFFSET"):
            offset = self.parse_non_negative_int("OFFSET")
            if self.match_keyword("LIMIT"):
                limit = self.parse_non_negative_int("LIMIT")

        self.match_punct(";")
        if self.peek().kind != "EOF":
            tok = self.peek()
            raise ValueError(f"Unexpected token {tok.value!r} at position {tok.pos}")

        return SelectQuery(
            distinct=distinct,
            items=items,
            from_table=from_table,
            joins=joins,
            where=where,
            group_by=group_by,
            having=having,
            order_by=order_by,
            limit=limit,
            offset=offset,
        )

    def parse_non_negative_int(self, clause: str) -> int:
        tok = self.peek()
        if tok.kind == "NUMBER" and isinstance(tok.value, int) and tok.value >= 0:
            self.advance()
            return tok.value
        raise ValueError(f"{clause} requires a non-negative integer at position {tok.pos}")

    def parse_select_items(self) -> list[SelectItem]:
        items: list[SelectItem] = [self.parse_select_item()]
        while self.match_punct(","):
            items.append(self.parse_select_item())
        return items

    def parse_select_item(self) -> SelectItem:
        if self.match_punct("*"):
            return SelectItem(Star(None), None)

        # Check for table.*
        if self.peek().kind == "IDENT" and self.peek(1).kind == "PUNCT" and self.peek(1).value == "." and self.peek(2).kind == "PUNCT" and self.peek(2).value == "*":
            tbl = self.expect_ident()
            self.expect_punct(".")
            self.expect_punct("*")
            return SelectItem(Star(tbl), None)

        expr = self.parse_expr()
        alias: str | None = None
        if self.match_keyword("AS"):
            alias = self.expect_ident()
        elif self.peek().kind == "IDENT":
            alias = self.expect_ident()
        return SelectItem(expr, alias)

    def parse_table_ref(self) -> TableRef:
        name = self.expect_ident()
        alias: str | None = None
        if self.match_keyword("AS"):
            alias = self.expect_ident()
        elif self.peek().kind == "IDENT":
            alias = self.expect_ident()
        return TableRef(name, alias)

    def parse_joins(self) -> list[JoinClause]:
        joins: list[JoinClause] = []
        while True:
            join_type: str | None = None
            if self.match_keyword("INNER"):
                self.expect_keyword("JOIN")
                join_type = "INNER"
            elif self.match_keyword("LEFT"):
                self.match_keyword("OUTER")
                self.expect_keyword("JOIN")
                join_type = "LEFT"
            elif self.match_keyword("JOIN"):
                join_type = "INNER"

            if join_type is None:
                break

            table = self.parse_table_ref()
            self.expect_keyword("ON")
            on_expr = self.parse_expr()
            joins.append(JoinClause(join_type, table, on_expr))
        return joins

    def parse_order_item(self) -> OrderItem:
        expr = self.parse_expr()
        desc = False
        if self.match_keyword("DESC"):
            desc = True
        elif self.match_keyword("ASC"):
            desc = False
        return OrderItem(expr, desc)

    # Expression precedence: OR < AND < NOT < comparison < primary
    def parse_expr(self) -> Expr:
        return self.parse_or()

    def parse_or(self) -> Expr:
        left = self.parse_and()
        while self.match_keyword("OR"):
            right = self.parse_and()
            left = BinaryOp("OR", left, right)
        return left

    def parse_and(self) -> Expr:
        left = self.parse_not()
        while self.match_keyword("AND"):
            right = self.parse_not()
            left = BinaryOp("AND", left, right)
        return left

    def parse_not(self) -> Expr:
        if self.match_keyword("NOT"):
            return UnaryOp("NOT", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self) -> Expr:
        left = self.parse_primary()

        # IS [NOT] NULL
        if self.match_keyword("IS"):
            negated = self.match_keyword("NOT")
            self.expect_keyword("NULL")
            return IsNull(left, negated)

        # [NOT] IN (...) or [NOT] LIKE '...'
        if self.peek().kind == "KEYWORD" and self.peek().value == "NOT":
            nxt = self.peek(1)
            if nxt.kind == "KEYWORD" and nxt.value in ("IN", "LIKE"):
                self.advance()  # consume NOT
                if self.match_keyword("IN"):
                    return self.parse_in_list(left, negated=True)
                self.expect_keyword("LIKE")
                return self.parse_like(left, negated=True)

        if self.match_keyword("IN"):
            return self.parse_in_list(left, negated=False)

        if self.match_keyword("LIKE"):
            return self.parse_like(left, negated=False)

        # Comparison operators: =, !=, <>, <, <=, >, >=
        tok = self.peek()
        if tok.kind == "OP" and tok.value in ("=", "!=", "<>", "<", "<=", ">", ">="):
            op = self.advance().value
            right = self.parse_primary()
            return BinaryOp(op, left, right)

        return left

    def parse_in_list(self, left: Expr, negated: bool) -> InList:
        self.expect_punct("(")
        values: list[Expr] = []
        if not self.match_punct(")"):
            values.append(self.parse_expr())
            while self.match_punct(","):
                values.append(self.parse_expr())
            self.expect_punct(")")
        return InList(left, values, negated)

    def parse_like(self, left: Expr, negated: bool) -> LikeOp:
        tok = self.peek()
        if tok.kind != "STRING":
            raise ValueError(f"LIKE expects a string pattern at position {tok.pos}")
        self.advance()
        return LikeOp(left, str(tok.value), negated)

    def parse_primary(self) -> Expr:
        tok = self.peek()

        # Parenthesized expression
        if self.match_punct("("):
            expr = self.parse_expr()
            self.expect_punct(")")
            return expr

        # Unary minus / plus for numeric literals
        if tok.kind == "OP" and tok.value in ("-", "+"):
            op = self.advance().value
            num_tok = self.peek()
            if num_tok.kind == "NUMBER":
                self.advance()
                val = -num_tok.value if op == "-" else num_tok.value
                return Literal(val)
            raise ValueError(f"Expected number after {op!r} at position {num_tok.pos}")

        # Literals
        if tok.kind == "NUMBER" or tok.kind == "STRING":
            self.advance()
            return Literal(tok.value)

        if tok.kind == "KEYWORD":
            if tok.value == "NULL":
                self.advance()
                return Literal(None)
            if tok.value == "TRUE":
                self.advance()
                return Literal(True)
            if tok.value == "FALSE":
                self.advance()
                return Literal(False)

        # Aggregate function or ColumnRef
        if tok.kind == "IDENT":
            name = self.advance().value
            upper = name.upper()
            if upper in AGG_FUNCS and self.match_punct("("):
                if upper == "COUNT" and self.match_punct("*"):
                    arg: Expr = Star(None)
                else:
                    arg = self.parse_expr()
                self.expect_punct(")")
                return AggFunc(upper, arg)

            if self.match_punct("."):
                col = self.expect_ident()
                return ColumnRef(name, col)
            return ColumnRef(None, name)

        raise ValueError(f"Unexpected token {tok.value!r} at position {tok.pos}")


# ---------------------------------------------------------------------------
# Execution Engine
# ---------------------------------------------------------------------------

@dataclass
class JoinedRow:
    table_order: list[str]
    table_data: dict[str, dict[str, Any]]


def _table_columns(rows: list[dict[str, Any]]) -> list[str]:
    cols: list[str] = []
    seen: set[str] = set()
    for r in rows:
        for k in r:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    return cols


def _like_match(value: Any, pattern: str) -> bool:
    if value is None:
        return False
    text = str(value)
    regex_parts: list[str] = [r"\A"]
    for ch in pattern:
        if ch == "%":
            regex_parts.append(".*")
        elif ch == "_":
            regex_parts.append(".")
        else:
            regex_parts.append(re.escape(ch))
    regex_parts.append(r"\Z")
    return re.match("".join(regex_parts), text, re.DOTALL) is not None


def _has_agg(expr: Expr | None) -> bool:
    if expr is None:
        return False
    if isinstance(expr, AggFunc):
        return True
    if isinstance(expr, UnaryOp):
        return _has_agg(expr.operand)
    if isinstance(expr, BinaryOp):
        return _has_agg(expr.left) or _has_agg(expr.right)
    if isinstance(expr, IsNull):
        return _has_agg(expr.expr)
    if isinstance(expr, InList):
        return _has_agg(expr.expr) or any(_has_agg(v) for v in expr.values)
    if isinstance(expr, LikeOp):
        return _has_agg(expr.expr)
    return False


def _default_col_name(expr: Expr) -> str:
    if isinstance(expr, ColumnRef):
        return expr.name
    if isinstance(expr, AggFunc):
        if isinstance(expr.arg, Star):
            return f"{expr.func}(*)"
        return f"{expr.func}({_default_col_name(expr.arg)})"
    if isinstance(expr, Literal):
        return str(expr.value)
    return repr(expr)


def _eval_column(row: JoinedRow, col: ColumnRef, alias_map: dict[str, Any] | None = None) -> Any:
    if col.table is not None:
        if col.table not in row.table_data:
            raise ValueError(f"Unknown table or alias {col.table!r}")
        return row.table_data[col.table].get(col.name)

    if alias_map is not None and col.name in alias_map:
        return alias_map[col.name]

    for tbl in row.table_order:
        data = row.table_data[tbl]
        if col.name in data:
            return data[col.name]
    return None


def _eval_expr(
    expr: Expr,
    row: JoinedRow | None,
    group: list[JoinedRow] | None = None,
    alias_map: dict[str, Any] | None = None,
) -> Any:
    if isinstance(expr, Literal):
        return expr.value

    if isinstance(expr, ColumnRef):
        if row is None:
            if alias_map is not None and col_in_alias(expr, alias_map):
                return alias_map[expr.name]
            return None
        return _eval_column(row, expr, alias_map)

    if isinstance(expr, AggFunc):
        if group is None:
            raise ValueError(f"Aggregate function {expr.func} cannot be used in this context")
        return _eval_agg(expr, group)

    if isinstance(expr, UnaryOp):
        if expr.op == "NOT":
            val = _eval_expr(expr.operand, row, group, alias_map)
            return not bool(val)
        raise ValueError(f"Unknown unary operator {expr.op!r}")

    if isinstance(expr, IsNull):
        val = _eval_expr(expr.expr, row, group, alias_map)
        is_null = val is None
        return (not is_null) if expr.negated else is_null

    if isinstance(expr, InList):
        left_val = _eval_expr(expr.expr, row, group, alias_map)
        if left_val is None:
            return False
        vals = [_eval_expr(v, row, group, alias_map) for v in expr.values]
        in_set = any(v is not None and left_val == v for v in vals)
        return (not in_set) if expr.negated else in_set

    if isinstance(expr, LikeOp):
        left_val = _eval_expr(expr.expr, row, group, alias_map)
        if left_val is None:
            return False
        matched = _like_match(left_val, expr.pattern)
        return (not matched) if expr.negated else matched

    if isinstance(expr, BinaryOp):
        if expr.op == "AND":
            return bool(_eval_expr(expr.left, row, group, alias_map)) and bool(
                _eval_expr(expr.right, row, group, alias_map)
            )
        if expr.op == "OR":
            return bool(_eval_expr(expr.left, row, group, alias_map)) or bool(
                _eval_expr(expr.right, row, group, alias_map)
            )

        lval = _eval_expr(expr.left, row, group, alias_map)
        rval = _eval_expr(expr.right, row, group, alias_map)
        if lval is None or rval is None:
            return False

        if expr.op == "=":
            return lval == rval
        if expr.op in ("!=", "<>"):
            return lval != rval
        if expr.op == "<":
            return lval < rval
        if expr.op == "<=":
            return lval <= rval
        if expr.op == ">":
            return lval > rval
        if expr.op == ">=":
            return lval >= rval
        raise ValueError(f"Unknown binary operator {expr.op!r}")

    raise ValueError(f"Unsupported expression {expr!r}")


def col_in_alias(col: ColumnRef, alias_map: dict[str, Any]) -> bool:
    return col.table is None and col.name in alias_map


def _eval_agg(agg: AggFunc, group: list[JoinedRow]) -> Any:
    if agg.func == "COUNT":
        if isinstance(agg.arg, Star):
            return len(group)
        return sum(1 for r in group if _eval_expr(agg.arg, r) is not None)

    vals = [v for r in group if (v := _eval_expr(agg.arg, r)) is not None]
    if not vals:
        return None

    if agg.func == "SUM":
        return sum(vals)
    if agg.func == "AVG":
        return sum(vals) / len(vals)
    if agg.func == "MIN":
        return min(vals)
    if agg.func == "MAX":
        return max(vals)
    raise ValueError(f"Unknown aggregate function {agg.func!r}")


def _project_row(
    items: list[SelectItem],
    row: JoinedRow | None,
    group: list[JoinedRow] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    out: dict[str, Any] = {}
    alias_map: dict[str, Any] = {}

    for item in items:
        if isinstance(item.expr, Star):
            if row is None:
                continue
            if item.expr.table is not None:
                if item.expr.table not in row.table_data:
                    raise ValueError(f"Unknown table or alias {item.expr.table!r}")
                for k, v in row.table_data[item.expr.table].items():
                    out[k] = v
            else:
                for tbl in row.table_order:
                    for k, v in row.table_data[tbl].items():
                        out[k] = v
        else:
            val = _eval_expr(item.expr, row, group)
            col_name = item.alias if item.alias is not None else _default_col_name(item.expr)
            out[col_name] = val
            if item.alias is not None:
                alias_map[item.alias] = val

    return out, alias_map


def _cmp_values(a: Any, b: Any, desc: bool) -> int:
    if a is None and b is None:
        return 0
    if a is None:
        return 1  # None always sorts after non-None
    if b is None:
        return -1
    if a == b:
        return 0
    res = -1 if a < b else 1
    return -res if desc else res


def execute_sql(tables: dict[str, list[dict[str, Any]]], query: str) -> list[dict[str, Any]]:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Empty SQL query")

    tokens = tokenize(query)
    parsed = Parser(tokens).parse_query()

    # 1. FROM
    from_ref = parsed.from_table
    if from_ref.name not in tables:
        raise ValueError(f"Unknown table {from_ref.name!r}")

    eff_from = from_ref.effective_name
    rows: list[JoinedRow] = [
        JoinedRow([eff_from], {eff_from: dict(r)}) for r in tables[from_ref.name]
    ]

    # 2. JOINs
    for join in parsed.joins:
        if join.table.name not in tables:
            raise ValueError(f"Unknown table {join.table.name!r}")
        right_raw = tables[join.table.name]
        right_alias = join.table.effective_name
        right_cols = _table_columns(right_raw)
        new_rows: list[JoinedRow] = []

        for left_row in rows:
            matched = False
            for r_dict in right_raw:
                combined = JoinedRow(
                    left_row.table_order + [right_alias],
                    {**left_row.table_data, right_alias: dict(r_dict)},
                )
                if _eval_expr(join.on_expr, combined):
                    new_rows.append(combined)
                    matched = True
            if not matched and join.join_type == "LEFT":
                null_right = {c: None for c in right_cols}
                new_rows.append(
                    JoinedRow(
                        left_row.table_order + [right_alias],
                        {**left_row.table_data, right_alias: null_right},
                    )
                )
        rows = new_rows

    # 3. WHERE
    if parsed.where is not None:
        rows = [r for r in rows if _eval_expr(parsed.where, r)]

    # 4. GROUP BY / Aggregation / HAVING / SELECT projection
    is_aggregate = (
        bool(parsed.group_by)
        or any(_has_agg(item.expr) for item in parsed.items)
        or _has_agg(parsed.having)
        or any(_has_agg(item.expr) for item in parsed.order_by)
    )

    # Each entry: (projected_dict, alias_map, representative_row, group_or_none)
    projected: list[tuple[dict[str, Any], dict[str, Any], JoinedRow | None, list[JoinedRow] | None]] = []

    if is_aggregate:
        groups: list[list[JoinedRow]] = []
        if parsed.group_by:
            group_map: dict[tuple[Any, ...], list[JoinedRow]] = {}
            for r in rows:
                key = tuple(_eval_expr(g, r) for g in parsed.group_by)
                if key not in group_map:
                    group_map[key] = []
                group_map[key].append(r)
            groups = list(group_map.values())
        else:
            # Global aggregation: always produces 1 group even if rows is empty
            groups = [rows]

        for grp in groups:
            rep = grp[0] if grp else None
            out_row, alias_map = _project_row(parsed.items, rep, grp)
            if parsed.having is not None:
                if not _eval_expr(parsed.having, rep, grp, alias_map):
                    continue
            projected.append((out_row, alias_map, rep, grp))
    else:
        for r in rows:
            out_row, alias_map = _project_row(parsed.items, r, None)
            if parsed.having is not None:
                if not _eval_expr(parsed.having, r, [r], alias_map):
                    continue
            projected.append((out_row, alias_map, r, None))

    # 5. DISTINCT
    if parsed.distinct:
        deduped: list[tuple[dict[str, Any], dict[str, Any], JoinedRow | None, list[JoinedRow] | None]] = []
        seen_rows: set[tuple[tuple[str, Any], ...]] = set()
        for entry in projected:
            key = tuple(entry[0].items())
            if key not in seen_rows:
                seen_rows.add(key)
                deduped.append(entry)
        projected = deduped

    # 6. ORDER BY
    if parsed.order_by:
        keyed: list[tuple[list[Any], int, dict[str, Any]]] = []
        for idx, (out_row, alias_map, rep, grp) in enumerate(projected):
            sort_vals = [
                _eval_expr(oi.expr, rep, grp, alias_map) for oi in parsed.order_by
            ]
            keyed.append((sort_vals, idx, out_row))

        descs = [oi.desc for oi in parsed.order_by]

        def _cmp_entries(
            a: tuple[list[Any], int, dict[str, Any]],
            b: tuple[list[Any], int, dict[str, Any]],
        ) -> int:
            for va, vb, d in zip(a[0], b[0], descs):
                c = _cmp_values(va, vb, d)
                if c != 0:
                    return c
            return a[1] - b[1]

        keyed.sort(key=cmp_to_key(_cmp_entries))
        result = [entry[2] for entry in keyed]
    else:
        result = [entry[0] for entry in projected]

    # 7. OFFSET & LIMIT
    start = parsed.offset if parsed.offset is not None else 0
    if parsed.limit is not None:
        result = result[start : start + parsed.limit]
    elif start > 0:
        result = result[start:]

    return result
