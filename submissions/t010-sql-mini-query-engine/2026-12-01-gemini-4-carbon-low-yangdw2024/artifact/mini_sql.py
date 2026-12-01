"""Zero-dependency In-Memory Relational SQL Query Engine (BenchCraft T-010)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


# ============================================================================
# Lexer
# ============================================================================

KEYWORDS = {
    "SELECT", "DISTINCT", "AS", "FROM", "JOIN", "INNER", "LEFT", "OUTER", "ON",
    "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT", "OFFSET",
    "AND", "OR", "NOT", "IS", "NULL", "IN", "LIKE", "TRUE", "FALSE",
    "COUNT", "SUM", "AVG", "MIN", "MAX", "BETWEEN",
}

AGG_FUNCS = {"COUNT", "SUM", "AVG", "MIN", "MAX"}


@dataclass(frozen=True)
class Token:
    type: str  # KEYWORD, IDENT, NUMBER, STRING, OP, PUNCT, EOF
    value: Any
    raw: str
    pos: int


_TOKEN_SPEC = re.compile(
    r"""
    (?P<WS>\s+)
    | (?P<COMMENT>--[^\n]*|/\*[\s\S]*?\*/)
    | (?P<OP><=|>=|<>|!=|=|<|>|\+|-|\*|/)
    | (?P<PUNCT>[(),.;])
    | (?P<NUMBER>\d+(?:\.\d+)?)
    | (?P<SQUOTE>'(?:''|\\'|[^'])*')
    | (?P<DQUOTE>"(?:""|\\"|[^"])*")
    | (?P<BQUOTE>`(?:``|[^`])*`)
    | (?P<IDENT>[A-Za-z_][A-Za-z0-9_]*)
    """,
    re.VERBOSE,
)


def tokenize(sql: str) -> list[Token]:
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("Empty SQL query")

    tokens: list[Token] = []
    pos = 0
    n = len(sql)
    while pos < n:
        m = _TOKEN_SPEC.match(sql, pos)
        if not m:
            raise ValueError(f"Unexpected character {sql[pos]!r} at position {pos}")
        kind = m.lastgroup
        raw = m.group()
        start = pos
        pos = m.end()

        if kind in ("WS", "COMMENT"):
            continue
        elif kind == "OP":
            tokens.append(Token("OP", raw, raw, start))
        elif kind == "PUNCT":
            tokens.append(Token("PUNCT", raw, raw, start))
        elif kind == "NUMBER":
            val = float(raw) if "." in raw else int(raw)
            tokens.append(Token("NUMBER", val, raw, start))
        elif kind == "SQUOTE":
            inner = raw[1:-1].replace("''", "'").replace("\\'", "'")
            tokens.append(Token("STRING", inner, raw, start))
        elif kind == "DQUOTE":
            inner = raw[1:-1].replace('""', '"').replace('\\"', '"')
            tokens.append(Token("IDENT", inner, raw, start))
        elif kind == "BQUOTE":
            inner = raw[1:-1].replace("``", "`")
            tokens.append(Token("IDENT", inner, raw, start))
        elif kind == "IDENT":
            upper = raw.upper()
            if upper in KEYWORDS:
                tokens.append(Token("KEYWORD", upper, raw, start))
            else:
                tokens.append(Token("IDENT", raw, raw, start))

    # Strip optional trailing semicolons, reject multiple statements
    while tokens and tokens[-1].type == "PUNCT" and tokens[-1].value == ";":
        tokens.pop()
    for t in tokens:
        if t.type == "PUNCT" and t.value == ";":
            raise ValueError("Multiple SQL statements are not supported")

    if not tokens:
        raise ValueError("Empty SQL query")

    tokens.append(Token("EOF", None, "", pos))
    return tokens


# ============================================================================
# AST Nodes
# ============================================================================

class Expr:
    pass


@dataclass(frozen=True)
class Literal(Expr):
    value: Any


@dataclass(frozen=True)
class ColumnRef(Expr):
    table: str | None
    column: str


@dataclass(frozen=True)
class Star(Expr):
    table: str | None = None


@dataclass(frozen=True)
class AggCall(Expr):
    func: str  # COUNT, SUM, AVG, MIN, MAX
    arg: Expr | Star
    distinct: bool = False


@dataclass(frozen=True)
class UnaryOp(Expr):
    op: str  # NOT, -, +
    operand: Expr


@dataclass(frozen=True)
class BinaryOp(Expr):
    op: str  # AND, OR, =, !=, <>, <, <=, >, >=, +, -, *, /
    left: Expr
    right: Expr


@dataclass(frozen=True)
class IsNullExpr(Expr):
    expr: Expr
    negated: bool


@dataclass(frozen=True)
class InExpr(Expr):
    expr: Expr
    items: tuple[Expr, ...]
    negated: bool


@dataclass(frozen=True)
class LikeExpr(Expr):
    expr: Expr
    pattern: Expr
    negated: bool


@dataclass(frozen=True)
class BetweenExpr(Expr):
    expr: Expr
    low: Expr
    high: Expr
    negated: bool


@dataclass(frozen=True)
class SelectItem:
    expr: Expr | Star
    alias: str | None
    default_name: str


@dataclass(frozen=True)
class TableSource:
    name: str
    alias: str


@dataclass(frozen=True)
class JoinClause:
    join_type: str  # INNER, LEFT
    table: TableSource
    condition: Expr


@dataclass(frozen=True)
class OrderItem:
    expr: Expr
    direction: str  # ASC, DESC


@dataclass(frozen=True)
class SelectQuery:
    distinct: bool
    select_items: list[SelectItem]
    from_table: TableSource
    joins: list[JoinClause]
    where: Expr | None
    group_by: list[Expr]
    having: Expr | None
    order_by: list[OrderItem]
    limit: int | None
    offset: int | None


# ============================================================================
# Parser
# ============================================================================

_DISALLOWED_ALIAS_KEYWORDS = {
    "FROM", "WHERE", "GROUP", "HAVING", "ORDER", "LIMIT", "OFFSET",
    "JOIN", "INNER", "LEFT", "ON", "AND", "OR", "NOT", "AS", "SELECT",
    "DISTINCT", "BY", "ASC", "DESC", "OUTER", "IS", "IN", "LIKE", "NULL",
    "BETWEEN",
}


class Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.pos = 0

    def cur(self) -> Token:
        return self.tokens[self.pos]

    def peek(self, offset: int = 1) -> Token:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        if tok.type != "EOF":
            self.pos += 1
        return tok

    def match_kw(self, *kws: str) -> Token | None:
        tok = self.cur()
        if tok.type == "KEYWORD" and tok.value in kws:
            self.advance()
            return tok
        return None

    def expect_kw(self, kw: str) -> Token:
        tok = self.cur()
        if tok.type == "KEYWORD" and tok.value == kw:
            return self.advance()
        raise ValueError(f"Expected keyword {kw}, got {tok.raw!r} at pos {tok.pos}")

    def match_punct(self, ch: str) -> bool:
        tok = self.cur()
        if tok.type == "PUNCT" and tok.value == ch:
            self.advance()
            return True
        return False

    def expect_punct(self, ch: str) -> None:
        tok = self.cur()
        if tok.type == "PUNCT" and tok.value == ch:
            self.advance()
            return
        raise ValueError(f"Expected {ch!r}, got {tok.raw!r} at pos {tok.pos}")

    def match_op(self, *ops: str) -> str | None:
        tok = self.cur()
        if tok.type == "OP" and tok.value in ops:
            self.advance()
            return tok.value
        return None

    def expect_ident(self) -> str:
        tok = self.cur()
        if tok.type == "IDENT":
            self.advance()
            return tok.value
        # Allow non-reserved agg keywords as column/alias identifiers when not followed by '('
        if tok.type == "KEYWORD" and tok.value in AGG_FUNCS and self.peek().value != "(":
            self.advance()
            return tok.raw
        raise ValueError(f"Expected identifier, got {tok.raw!r} at pos {tok.pos}")

    def parse_optional_alias(self) -> str | None:
        if self.match_kw("AS"):
            tok = self.cur()
            if tok.type == "IDENT":
                self.advance()
                return tok.value
            if tok.type == "STRING":
                self.advance()
                return tok.value
            if tok.type == "KEYWORD" and tok.value not in {"FROM", "WHERE", "GROUP", "HAVING", "ORDER", "LIMIT", "OFFSET"}:
                self.advance()
                return tok.raw
            raise ValueError(f"Expected alias after AS, got {tok.raw!r} at pos {tok.pos}")

        tok = self.cur()
        if tok.type == "IDENT":
            self.advance()
            return tok.value
        if tok.type == "KEYWORD" and tok.value not in _DISALLOWED_ALIAS_KEYWORDS:
            # e.g., COUNT/SUM/MIN/MAX used as bare alias
            if self.peek().value != "(":
                self.advance()
                return tok.raw
        return None

    def parse_query(self) -> SelectQuery:
        self.expect_kw("SELECT")
        distinct = self.match_kw("DISTINCT") is not None

        select_items = self.parse_select_list()

        self.expect_kw("FROM")
        from_table = self.parse_table_source()

        joins: list[JoinClause] = []
        while True:
            join = self.parse_optional_join()
            if join is None:
                break
            joins.append(join)

        where_expr: Expr | None = None
        if self.match_kw("WHERE"):
            where_expr = self.parse_expr()

        group_by: list[Expr] = []
        if self.match_kw("GROUP"):
            self.expect_kw("BY")
            group_by.append(self.parse_expr())
            while self.match_punct(","):
                group_by.append(self.parse_expr())

        having_expr: Expr | None = None
        if self.match_kw("HAVING"):
            having_expr = self.parse_expr()

        order_by: list[OrderItem] = []
        if self.match_kw("ORDER"):
            self.expect_kw("BY")
            order_by.append(self.parse_order_item())
            while self.match_punct(","):
                order_by.append(self.parse_order_item())

        limit_val: int | None = None
        offset_val: int | None = None
        while True:
            if limit_val is None and self.match_kw("LIMIT"):
                limit_val = self.parse_non_negative_int("LIMIT")
            elif offset_val is None and self.match_kw("OFFSET"):
                offset_val = self.parse_non_negative_int("OFFSET")
            else:
                break

        if self.cur().type != "EOF":
            tok = self.cur()
            raise ValueError(f"Unexpected token {tok.raw!r} at pos {tok.pos}")

        return SelectQuery(
            distinct=distinct,
            select_items=select_items,
            from_table=from_table,
            joins=joins,
            where=where_expr,
            group_by=group_by,
            having=having_expr,
            order_by=order_by,
            limit=limit_val,
            offset=offset_val,
        )

    def parse_non_negative_int(self, clause: str) -> int:
        tok = self.cur()
        if tok.type == "NUMBER" and isinstance(tok.value, int) and tok.value >= 0:
            self.advance()
            return tok.value
        raise ValueError(f"{clause} requires a non-negative integer, got {tok.raw!r}")

    def parse_select_list(self) -> list[SelectItem]:
        items: list[SelectItem] = []
        items.append(self.parse_select_item())
        while self.match_punct(","):
            items.append(self.parse_select_item())
        return items

    def parse_select_item(self) -> SelectItem:
        # Handle `*`
        if self.cur().type == "OP" and self.cur().value == "*":
            self.advance()
            if self.cur().type == "KEYWORD" and self.cur().value == "AS":
                raise ValueError("Cannot alias '*'")
            return SelectItem(expr=Star(None), alias=None, default_name="*")

        # Handle `table.*`
        if (
            self.cur().type == "IDENT"
            and self.peek(1).type == "PUNCT"
            and self.peek(1).value == "."
            and self.peek(2).type == "OP"
            and self.peek(2).value == "*"
        ):
            tname = self.advance().value
            self.advance()  # .
            self.advance()  # *
            return SelectItem(expr=Star(tname), alias=None, default_name=f"{tname}.*")

        expr = self.parse_expr()
        alias = self.parse_optional_alias()
        default_name = alias if alias is not None else _expr_default_name(expr)
        return SelectItem(expr=expr, alias=alias, default_name=default_name)

    def parse_table_source(self) -> TableSource:
        name = self.expect_ident()
        alias = self.parse_optional_alias()
        return TableSource(name=name, alias=alias if alias is not None else name)

    def parse_optional_join(self) -> JoinClause | None:
        if self.match_kw("INNER"):
            self.expect_kw("JOIN")
            jtype = "INNER"
        elif self.match_kw("LEFT"):
            self.match_kw("OUTER")
            self.expect_kw("JOIN")
            jtype = "LEFT"
        elif self.match_kw("JOIN"):
            jtype = "INNER"
        else:
            return None

        table = self.parse_table_source()
        self.expect_kw("ON")
        cond = self.parse_expr()
        return JoinClause(join_type=jtype, table=table, condition=cond)

    def parse_order_item(self) -> OrderItem:
        expr = self.parse_expr()
        direction = "ASC"
        if self.match_kw("ASC"):
            direction = "ASC"
        elif self.match_kw("DESC"):
            direction = "DESC"
        return OrderItem(expr=expr, direction=direction)

    # Expression precedence: OR < AND < NOT < Predicates/Comparison < Add/Sub < Mul/Div < Unary < Primary
    def parse_expr(self) -> Expr:
        return self.parse_or()

    def parse_or(self) -> Expr:
        left = self.parse_and()
        while self.match_kw("OR"):
            right = self.parse_and()
            left = BinaryOp("OR", left, right)
        return left

    def parse_and(self) -> Expr:
        left = self.parse_not()
        while self.match_kw("AND"):
            right = self.parse_not()
            left = BinaryOp("AND", left, right)
        return left

    def parse_not(self) -> Expr:
        if self.match_kw("NOT"):
            return UnaryOp("NOT", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self) -> Expr:
        left = self.parse_additive()

        # IS [NOT] NULL
        if self.match_kw("IS"):
            negated = self.match_kw("NOT") is not None
            self.expect_kw("NULL")
            return IsNullExpr(left, negated)

        # [NOT] IN / [NOT] LIKE / [NOT] BETWEEN
        negated = False
        if self.cur().type == "KEYWORD" and self.cur().value == "NOT":
            nxt = self.peek()
            if nxt.type == "KEYWORD" and nxt.value in ("IN", "LIKE", "BETWEEN"):
                self.advance()
                negated = True

        if self.match_kw("IN"):
            self.expect_punct("(")
            items: list[Expr] = []
            if not self.match_punct(")"):
                items.append(self.parse_expr())
                while self.match_punct(","):
                    items.append(self.parse_expr())
                self.expect_punct(")")
            if not items:
                raise ValueError("IN (...) list cannot be empty")
            return InExpr(left, tuple(items), negated)

        if self.match_kw("LIKE"):
            pat = self.parse_additive()
            return LikeExpr(left, pat, negated)

        if self.match_kw("BETWEEN"):
            low = self.parse_additive()
            self.expect_kw("AND")
            high = self.parse_additive()
            return BetweenExpr(left, low, high, negated)

        op = self.match_op("=", "!=", "<>", "<", "<=", ">", ">=")
        if op is not None:
            right = self.parse_additive()
            return BinaryOp("=" if op == "=" else ("!=" if op == "<>" else op), left, right)

        return left

    def parse_additive(self) -> Expr:
        left = self.parse_multiplicative()
        while True:
            op = self.match_op("+", "-")
            if op is None:
                break
            right = self.parse_multiplicative()
            left = BinaryOp(op, left, right)
        return left

    def parse_multiplicative(self) -> Expr:
        left = self.parse_unary()
        while True:
            op = self.match_op("*", "/")
            if op is None:
                break
            right = self.parse_unary()
            left = BinaryOp(op, left, right)
        return left

    def parse_unary(self) -> Expr:
        op = self.match_op("-", "+")
        if op is not None:
            operand = self.parse_unary()
            if op == "-" and isinstance(operand, Literal) and isinstance(operand.value, (int, float)):
                return Literal(-operand.value)
            if op == "+" and isinstance(operand, Literal) and isinstance(operand.value, (int, float)):
                return operand
            return UnaryOp(op, operand)
        return self.parse_primary()

    def parse_primary(self) -> Expr:
        tok = self.cur()

        if self.match_punct("("):
            expr = self.parse_expr()
            self.expect_punct(")")
            return expr

        if tok.type == "NUMBER":
            self.advance()
            return Literal(tok.value)

        if tok.type == "STRING":
            self.advance()
            return Literal(tok.value)

        if tok.type == "KEYWORD":
            if tok.value == "NULL":
                self.advance()
                return Literal(None)
            if tok.value == "TRUE":
                self.advance()
                return Literal(True)
            if tok.value == "FALSE":
                self.advance()
                return Literal(False)
            if tok.value in AGG_FUNCS and self.peek().type == "PUNCT" and self.peek().value == "(":
                func = tok.value
                self.advance()  # func
                self.expect_punct("(")
                agg_distinct = self.match_kw("DISTINCT") is not None
                if self.cur().type == "OP" and self.cur().value == "*":
                    if func != "COUNT" or agg_distinct:
                        raise ValueError(f"{func}(*) is not valid")
                    self.advance()
                    self.expect_punct(")")
                    return AggCall(func, Star(None), False)
                arg = self.parse_expr()
                self.expect_punct(")")
                return AggCall(func, arg, agg_distinct)

        if tok.type == "IDENT" or (tok.type == "KEYWORD" and tok.value in AGG_FUNCS):
            ident = self.expect_ident()
            if self.match_punct("."):
                col = self.expect_ident()
                return ColumnRef(ident, col)
            return ColumnRef(None, ident)

        raise ValueError(f"Unexpected token {tok.raw!r} in expression at pos {tok.pos}")


def _expr_default_name(expr: Expr | Star) -> str:
    if isinstance(expr, Star):
        return "*" if expr.table is None else f"{expr.table}.*"
    if isinstance(expr, ColumnRef):
        return expr.column
    if isinstance(expr, AggCall):
        if isinstance(expr.arg, Star):
            return f"{expr.func}(*)"
        dist = "DISTINCT " if expr.distinct else ""
        return f"{expr.func}({dist}{_expr_sql_str(expr.arg)})"
    return _expr_sql_str(expr)


def _expr_sql_str(expr: Expr | Star) -> str:
    if isinstance(expr, Star):
        return "*" if expr.table is None else f"{expr.table}.*"
    if isinstance(expr, ColumnRef):
        return f"{expr.table}.{expr.column}" if expr.table else expr.column
    if isinstance(expr, Literal):
        return "NULL" if expr.value is None else repr(expr.value)
    if isinstance(expr, AggCall):
        dist = "DISTINCT " if expr.distinct else ""
        return f"{expr.func}({dist}{_expr_sql_str(expr.arg)})"
    if isinstance(expr, UnaryOp):
        return f"{expr.op}({_expr_sql_str(expr.operand)})"
    if isinstance(expr, BinaryOp):
        return f"({_expr_sql_str(expr.left)} {expr.op} {_expr_sql_str(expr.right)})"
    return repr(expr)


# ============================================================================
# Execution Engine
# ============================================================================

@dataclass
class TableSchema:
    name: str
    alias: str
    columns: list[str]
    rows: list[dict[str, Any]]


class CompositeRow:
    """Represents a row across one or more joined tables, keyed by table alias."""
    __slots__ = ("by_alias", "by_name")

    def __init__(
        self,
        by_alias: dict[str, dict[str, Any]],
        by_name: dict[str, list[str]],
    ) -> None:
        self.by_alias = by_alias  # alias -> row dict
        self.by_name = by_name    # original table name -> list of aliases using it

    def resolve(self, table: str | None, col: str, schemas: list[TableSchema]) -> Any:
        if table is not None:
            if table in self.by_alias:
                row = self.by_alias[table]
                if col in row:
                    return row[col]
                # Check schema columns (in case row had missing key)
                for s in schemas:
                    if s.alias == table and col in s.columns:
                        return None
                raise ValueError(f"Unknown column '{table}.{col}'")
            if table in self.by_name:
                aliases = self.by_name[table]
                if len(aliases) > 1:
                    raise ValueError(f"Ambiguous table reference '{table}'")
                alias = aliases[0]
                row = self.by_alias[alias]
                if col in row:
                    return row[col]
                for s in schemas:
                    if s.alias == alias and col in s.columns:
                        return None
                raise ValueError(f"Unknown column '{table}.{col}'")
            raise ValueError(f"Unknown table or alias '{table}'")

        # Unqualified column lookup
        matches: list[Any] = []
        found_in_schema = 0
        for s in schemas:
            row = self.by_alias.get(s.alias)
            if row is not None and col in row:
                matches.append(row[col])
                found_in_schema += 1
            elif col in s.columns:
                matches.append(None)
                found_in_schema += 1

        if found_in_schema == 0:
            raise ValueError(f"Unknown column '{col}'")
        if found_in_schema > 1:
            raise ValueError(f"Ambiguous column '{col}'")
        return matches[0]


def _extract_columns(rows: list[dict[str, Any]]) -> list[str]:
    cols: list[str] = []
    seen: set[str] = set()
    for r in rows:
        for k in r.keys():
            if k not in seen:
                seen.add(k)
                cols.append(k)
    return cols


def _contains_agg(expr: Expr | Star | None) -> bool:
    if expr is None or isinstance(expr, (Literal, ColumnRef, Star)):
        return False
    if isinstance(expr, AggCall):
        return True
    if isinstance(expr, UnaryOp):
        return _contains_agg(expr.operand)
    if isinstance(expr, BinaryOp):
        return _contains_agg(expr.left) or _contains_agg(expr.right)
    if isinstance(expr, IsNullExpr):
        return _contains_agg(expr.expr)
    if isinstance(expr, InExpr):
        return _contains_agg(expr.expr) or any(_contains_agg(it) for it in expr.items)
    if isinstance(expr, LikeExpr):
        return _contains_agg(expr.expr) or _contains_agg(expr.pattern)
    if isinstance(expr, BetweenExpr):
        return _contains_agg(expr.expr) or _contains_agg(expr.low) or _contains_agg(expr.high)
    return False


_LIKE_CACHE: dict[str, re.Pattern[str]] = {}


def _compile_like(pattern: str) -> re.Pattern[str]:
    cached = _LIKE_CACHE.get(pattern)
    if cached is not None:
        return cached
    parts = ["^"]
    for ch in pattern:
        if ch == "%":
            parts.append(".*")
        elif ch == "_":
            parts.append(".")
        else:
            parts.append(re.escape(ch))
    parts.append("$")
    regex = re.compile("".join(parts), re.DOTALL)
    _LIKE_CACHE[pattern] = regex
    return regex


def _is_bool(val: Any) -> bool:
    return isinstance(val, bool)


def _comparable_numbers(a: Any, b: Any) -> bool:
    return isinstance(a, (int, float)) and not _is_bool(a) and isinstance(b, (int, float)) and not _is_bool(b)


def _compare_values(op: str, left: Any, right: Any) -> bool:
    # SQL NULL semantics: any comparison with None evaluates to False (UNKNOWN -> falsy)
    if left is None or right is None:
        return False

    # Prevent Python's True == 1 when comparing bool with non-bool int/str unless both bool or both numeric
    if _is_bool(left) != _is_bool(right):
        if op == "=":
            return False
        if op == "!=":
            return True
        raise ValueError(f"Cannot compare {type(left).__name__} and {type(right).__name__}")

    if op == "=":
        return left == right
    if op == "!=":
        return left != right

    if not (_comparable_numbers(left, right) or (type(left) is type(right))):
        raise ValueError(f"Cannot order-compare {type(left).__name__} and {type(right).__name__}")

    if op == "<":
        return left < right
    if op == "<=":
        return left <= right
    if op == ">":
        return left > right
    if op == ">=":
        return left >= right
    raise ValueError(f"Unknown comparison operator {op}")


# Three-valued logic helpers for WHERE/HAVING/ON
# Represent SQL UNKNOWN as None in boolean context, True/False as bool
def _to_tri_bool(val: Any) -> bool | None:
    if val is None:
        return None
    return bool(val)


def _eval_row_expr(expr: Expr, row: CompositeRow, schemas: list[TableSchema]) -> Any:
    if isinstance(expr, Literal):
        return expr.value

    if isinstance(expr, ColumnRef):
        return row.resolve(expr.table, expr.column, schemas)

    if isinstance(expr, AggCall):
        raise ValueError(f"Aggregate function {expr.func}() is not allowed here")

    if isinstance(expr, UnaryOp):
        if expr.op == "NOT":
            v = _to_tri_bool(_eval_row_expr(expr.operand, row, schemas))
            return None if v is None else (not v)
        val = _eval_row_expr(expr.operand, row, schemas)
        if val is None:
            return None
        if not isinstance(val, (int, float)) or _is_bool(val):
            raise ValueError(f"Unary {expr.op} requires numeric operand")
        return -val if expr.op == "-" else +val

    if isinstance(expr, BinaryOp):
        if expr.op == "AND":
            lv = _to_tri_bool(_eval_row_expr(expr.left, row, schemas))
            if lv is False:
                return False
            rv = _to_tri_bool(_eval_row_expr(expr.right, row, schemas))
            if rv is False:
                return False
            if lv is True and rv is True:
                return True
            return None
        if expr.op == "OR":
            lv = _to_tri_bool(_eval_row_expr(expr.left, row, schemas))
            if lv is True:
                return True
            rv = _to_tri_bool(_eval_row_expr(expr.right, row, schemas))
            if rv is True:
                return True
            if lv is False and rv is False:
                return False
            return None

        left = _eval_row_expr(expr.left, row, schemas)
        right = _eval_row_expr(expr.right, row, schemas)

        if expr.op in ("+", "-", "*", "/"):
            if left is None or right is None:
                return None
            if not _comparable_numbers(left, right):
                raise ValueError(f"Arithmetic operator {expr.op} requires numbers")
            if expr.op == "+":
                return left + right
            if expr.op == "-":
                return left - right
            if expr.op == "*":
                return left * right
            if right == 0:
                raise ZeroDivisionError("Division by zero in SQL expression")
            return left / right

        if left is None or right is None:
            return None
        return _compare_values(expr.op, left, right)

    if isinstance(expr, IsNullExpr):
        val = _eval_row_expr(expr.expr, row, schemas)
        return (val is not None) if expr.negated else (val is None)

    if isinstance(expr, InExpr):
        val = _eval_row_expr(expr.expr, row, schemas)
        if val is None:
            return None
        has_null = False
        matched = False
        for it in expr.items:
            iv = _eval_row_expr(it, row, schemas)
            if iv is None:
                has_null = True
            elif _compare_values("=", val, iv):
                matched = True
                break
        if matched:
            return not expr.negated
        if has_null:
            return None
        return expr.negated

    if isinstance(expr, LikeExpr):
        val = _eval_row_expr(expr.expr, row, schemas)
        pat = _eval_row_expr(expr.pattern, row, schemas)
        if val is None or pat is None:
            return None
        if not isinstance(val, str) or not isinstance(pat, str):
            val = str(val)
            pat = str(pat)
        regex = _compile_like(pat)
        matched = regex.match(val) is not None
        return (not matched) if expr.negated else matched

    if isinstance(expr, BetweenExpr):
        val = _eval_row_expr(expr.expr, row, schemas)
        low = _eval_row_expr(expr.low, row, schemas)
        high = _eval_row_expr(expr.high, row, schemas)
        if val is None or low is None or high is None:
            return None
        in_range = _compare_values(">=", val, low) and _compare_values("<=", val, high)
        return (not in_range) if expr.negated else in_range

    raise ValueError(f"Unsupported expression: {expr!r}")


def _eval_agg_call(agg: AggCall, group_rows: list[CompositeRow], schemas: list[TableSchema]) -> Any:
    if isinstance(agg.arg, Star):
        if agg.func != "COUNT":
            raise ValueError(f"{agg.func}(*) is invalid")
        return len(group_rows)

    values: list[Any] = []
    for r in group_rows:
        v = _eval_row_expr(agg.arg, r, schemas)
        if v is not None:
            values.append(v)

    if agg.distinct:
        dedup: list[Any] = []
        for v in values:
            if not any(_same_sql_val(v, existing) for existing in dedup):
                dedup.append(v)
        values = dedup

    func = agg.func
    if func == "COUNT":
        return len(values)
    if not values:
        return None
    if func == "SUM":
        total: int | float = 0
        for v in values:
            if not isinstance(v, (int, float)) or _is_bool(v):
                raise ValueError(f"SUM requires numeric values, got {v!r}")
            total += v
        return total
    if func == "AVG":
        total_f = 0.0
        for v in values:
            if not isinstance(v, (int, float)) or _is_bool(v):
                raise ValueError(f"AVG requires numeric values, got {v!r}")
            total_f += v
        return total_f / len(values)
    if func == "MIN":
        best = values[0]
        for v in values[1:]:
            if _compare_values("<", v, best):
                best = v
        return best
    if func == "MAX":
        best = values[0]
        for v in values[1:]:
            if _compare_values(">", v, best):
                best = v
        return best
    raise ValueError(f"Unknown aggregate function {func}")


def _same_sql_val(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if _is_bool(a) != _is_bool(b):
        return False
    return a == b


def _make_hashable_key(val: Any) -> tuple[int, Any]:
    if val is None:
        return (0, None)
    if isinstance(val, bool):
        return (1, val)
    if isinstance(val, (int, float)):
        return (2, val)
    if isinstance(val, str):
        return (3, val)
    return (4, repr(val))


def _eval_group_expr(
    expr: Expr,
    group_rows: list[CompositeRow],
    schemas: list[TableSchema],
    alias_values: dict[str, Any],
    group_expr_values: list[tuple[Expr, Any]],
) -> Any:
    # Check if expression directly matches a GROUP BY expression
    for g_expr, g_val in group_expr_values:
        if expr == g_expr:
            return g_val

    if isinstance(expr, Literal):
        return expr.value

    if isinstance(expr, AggCall):
        if _contains_agg(expr.arg if not isinstance(expr.arg, Star) else None):
            raise ValueError("Nested aggregate functions are not allowed")
        return _eval_agg_call(expr, group_rows, schemas)

    if isinstance(expr, ColumnRef):
        # First check SELECT aliases if unqualified (useful for HAVING / ORDER BY)
        if expr.table is None and expr.column in alias_values:
            # Prefer real column if group_rows has it in GROUP BY; otherwise alias
            for g_expr, g_val in group_expr_values:
                if isinstance(g_expr, ColumnRef) and g_expr.column == expr.column:
                    return g_val
            return alias_values[expr.column]
        if group_rows:
            return group_rows[0].resolve(expr.table, expr.column, schemas)
        # Empty group (global aggregate over 0 rows): verify column exists in schema, return None
        dummy_by_alias = {s.alias: {c: None for c in s.columns} for s in schemas}
        by_name: dict[str, list[str]] = {}
        for s in schemas:
            by_name.setdefault(s.name, []).append(s.alias)
        dummy = CompositeRow(dummy_by_alias, by_name)
        return dummy.resolve(expr.table, expr.column, schemas)

    if isinstance(expr, UnaryOp):
        if expr.op == "NOT":
            v = _to_tri_bool(_eval_group_expr(expr.operand, group_rows, schemas, alias_values, group_expr_values))
            return None if v is None else (not v)
        val = _eval_group_expr(expr.operand, group_rows, schemas, alias_values, group_expr_values)
        if val is None:
            return None
        if not isinstance(val, (int, float)) or _is_bool(val):
            raise ValueError(f"Unary {expr.op} requires numeric operand")
        return -val if expr.op == "-" else +val

    if isinstance(expr, BinaryOp):
        if expr.op == "AND":
            lv = _to_tri_bool(_eval_group_expr(expr.left, group_rows, schemas, alias_values, group_expr_values))
            if lv is False:
                return False
            rv = _to_tri_bool(_eval_group_expr(expr.right, group_rows, schemas, alias_values, group_expr_values))
            if rv is False:
                return False
            if lv is True and rv is True:
                return True
            return None
        if expr.op == "OR":
            lv = _to_tri_bool(_eval_group_expr(expr.left, group_rows, schemas, alias_values, group_expr_values))
            if lv is True:
                return True
            rv = _to_tri_bool(_eval_group_expr(expr.right, group_rows, schemas, alias_values, group_expr_values))
            if rv is True:
                return True
            if lv is False and rv is False:
                return False
            return None

        left = _eval_group_expr(expr.left, group_rows, schemas, alias_values, group_expr_values)
        right = _eval_group_expr(expr.right, group_rows, schemas, alias_values, group_expr_values)
        if expr.op in ("+", "-", "*", "/"):
            if left is None or right is None:
                return None
            if not _comparable_numbers(left, right):
                raise ValueError(f"Arithmetic operator {expr.op} requires numbers")
            if expr.op == "+":
                return left + right
            if expr.op == "-":
                return left - right
            if expr.op == "*":
                return left * right
            if right == 0:
                raise ZeroDivisionError("Division by zero in SQL expression")
            return left / right
        if left is None or right is None:
            return None
        return _compare_values(expr.op, left, right)

    if isinstance(expr, IsNullExpr):
        val = _eval_group_expr(expr.expr, group_rows, schemas, alias_values, group_expr_values)
        return (val is not None) if expr.negated else (val is None)

    if isinstance(expr, InExpr):
        val = _eval_group_expr(expr.expr, group_rows, schemas, alias_values, group_expr_values)
        if val is None:
            return None
        has_null = False
        matched = False
        for it in expr.items:
            iv = _eval_group_expr(it, group_rows, schemas, alias_values, group_expr_values)
            if iv is None:
                has_null = True
            elif _compare_values("=", val, iv):
                matched = True
                break
        if matched:
            return not expr.negated
        if has_null:
            return None
        return expr.negated

    if isinstance(expr, LikeExpr):
        val = _eval_group_expr(expr.expr, group_rows, schemas, alias_values, group_expr_values)
        pat = _eval_group_expr(expr.pattern, group_rows, schemas, alias_values, group_expr_values)
        if val is None or pat is None:
            return None
        if not isinstance(val, str) or not isinstance(pat, str):
            val = str(val)
            pat = str(pat)
        regex = _compile_like(pat)
        matched = regex.match(val) is not None
        return (not matched) if expr.negated else matched

    if isinstance(expr, BetweenExpr):
        val = _eval_group_expr(expr.expr, group_rows, schemas, alias_values, group_expr_values)
        low = _eval_group_expr(expr.low, group_rows, schemas, alias_values, group_expr_values)
        high = _eval_group_expr(expr.high, group_rows, schemas, alias_values, group_expr_values)
        if val is None or low is None or high is None:
            return None
        in_range = _compare_values(">=", val, low) and _compare_values("<=", val, high)
        return (not in_range) if expr.negated else in_range

    raise ValueError(f"Unsupported group expression: {expr!r}")


class _SortKey:
    """Custom comparator: None always sorts AFTER non-None values regardless of ASC/DESC."""
    __slots__ = ("val", "desc")

    def __init__(self, val: Any, desc: bool) -> None:
        self.val = val
        self.desc = desc

    def __lt__(self, other: _SortKey) -> bool:
        a, b = self.val, other.val
        if a is None and b is None:
            return False
        if a is None:
            return False  # None is always greater (comes last)
        if b is None:
            return True   # non-None comes before None

        if _same_sql_val(a, b):
            return False

        lt = _compare_values("<", a, b)
        return (not lt) if self.desc else lt

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _SortKey):
            return False
        return _same_sql_val(self.val, other.val)


def _validate_columns_on_empty(expr: Expr | None, schemas: list[TableSchema], allow_aliases: set[str] | None = None) -> None:
    if expr is None or isinstance(expr, (Literal, Star)):
        return
    if isinstance(expr, ColumnRef):
        if expr.table is None and allow_aliases and expr.column in allow_aliases:
            return
        if schemas and all(len(s.columns) == 0 for s in schemas):
            # Tables were completely empty (0 rows, unknown schema): only validate table/alias names
            if expr.table is not None:
                valid_refs = {s.alias for s in schemas} | {s.name for s in schemas}
                if expr.table not in valid_refs:
                    raise ValueError(f"Unknown table or alias '{expr.table}'")
            return
        dummy_by_alias = {s.alias: {c: None for c in s.columns} for s in schemas}
        by_name: dict[str, list[str]] = {}
        for s in schemas:
            by_name.setdefault(s.name, []).append(s.alias)
        dummy = CompositeRow(dummy_by_alias, by_name)
        dummy.resolve(expr.table, expr.column, schemas)
        return
    if isinstance(expr, AggCall):
        if not isinstance(expr.arg, Star):
            _validate_columns_on_empty(expr.arg, schemas, allow_aliases)
        return
    if isinstance(expr, UnaryOp):
        _validate_columns_on_empty(expr.operand, schemas, allow_aliases)
        return
    if isinstance(expr, BinaryOp):
        _validate_columns_on_empty(expr.left, schemas, allow_aliases)
        _validate_columns_on_empty(expr.right, schemas, allow_aliases)
        return
    if isinstance(expr, IsNullExpr):
        _validate_columns_on_empty(expr.expr, schemas, allow_aliases)
        return
    if isinstance(expr, InExpr):
        _validate_columns_on_empty(expr.expr, schemas, allow_aliases)
        for it in expr.items:
            _validate_columns_on_empty(it, schemas, allow_aliases)
        return
    if isinstance(expr, LikeExpr):
        _validate_columns_on_empty(expr.expr, schemas, allow_aliases)
        _validate_columns_on_empty(expr.pattern, schemas, allow_aliases)
        return
    if isinstance(expr, BetweenExpr):
        _validate_columns_on_empty(expr.expr, schemas, allow_aliases)
        _validate_columns_on_empty(expr.low, schemas, allow_aliases)
        _validate_columns_on_empty(expr.high, schemas, allow_aliases)


def execute_sql(tables: dict[str, list[dict[str, Any]]], query: str) -> list[dict[str, Any]]:
    """Execute a SQL SELECT query against in-memory tables."""
    if not isinstance(tables, dict):
        raise ValueError("tables must be a dict")

    tokens = tokenize(query)
    ast = Parser(tokens).parse_query()

    # 1. Resolve FROM and JOIN table schemas
    def load_schema(ts: TableSource, seen_aliases: set[str]) -> TableSchema:
        if ts.name not in tables:
            raise ValueError(f"Unknown table '{ts.name}'")
        if ts.alias in seen_aliases:
            raise ValueError(f"Duplicate table alias '{ts.alias}'")
        seen_aliases.add(ts.alias)
        raw_rows = tables[ts.name]
        cols = _extract_columns(raw_rows)
        return TableSchema(name=ts.name, alias=ts.alias, columns=cols, rows=raw_rows)

    seen_aliases: set[str] = set()
    base_schema = load_schema(ast.from_table, seen_aliases)
    schemas: list[TableSchema] = [base_schema]
    by_name: dict[str, list[str]] = {base_schema.name: [base_schema.alias]}

    current_rows: list[CompositeRow] = [
        CompositeRow({base_schema.alias: dict(r)}, by_name) for r in base_schema.rows
    ]

    # 2. Execute JOINs sequentially
    for j in ast.joins:
        if _contains_agg(j.condition):
            raise ValueError("Aggregate functions are not allowed in JOIN ON condition")
        right_schema = load_schema(j.table, seen_aliases)
        schemas.append(right_schema)
        by_name = {}
        for s in schemas:
            by_name.setdefault(s.name, []).append(s.alias)

        if not current_rows or not right_schema.rows:
            _validate_columns_on_empty(j.condition, schemas)

        null_right_row = {c: None for c in right_schema.columns}
        joined_rows: list[CompositeRow] = []

        for lrow in current_rows:
            matched_any = False
            for rdict in right_schema.rows:
                merged_by_alias = dict(lrow.by_alias)
                merged_by_alias[right_schema.alias] = dict(rdict)
                cand = CompositeRow(merged_by_alias, by_name)
                if _eval_row_expr(j.condition, cand, schemas) is True:
                    joined_rows.append(cand)
                    matched_any = True
            if not matched_any and j.join_type == "LEFT":
                merged_by_alias = dict(lrow.by_alias)
                merged_by_alias[right_schema.alias] = dict(null_right_row)
                joined_rows.append(CompositeRow(merged_by_alias, by_name))

        current_rows = joined_rows

    # 3. Execute WHERE filter
    if ast.where is not None:
        if _contains_agg(ast.where):
            raise ValueError("Aggregate functions are not allowed in WHERE clause")
        if not current_rows:
            _validate_columns_on_empty(ast.where, schemas)
        current_rows = [
            r for r in current_rows if _eval_row_expr(ast.where, r, schemas) is True
        ]

    # Determine if query is an aggregation query
    has_agg_in_select = any(
        not isinstance(item.expr, Star) and _contains_agg(item.expr)
        for item in ast.select_items
    )
    has_agg_in_having = _contains_agg(ast.having)
    has_agg_in_order = any(_contains_agg(o.expr) for o in ast.order_by)
    is_grouped = bool(ast.group_by) or has_agg_in_select or (ast.having is not None) or has_agg_in_order

    select_aliases: set[str] = {
        item.alias for item in ast.select_items if item.alias is not None
    }

    # Validate star usage with grouping
    if is_grouped:
        for item in ast.select_items:
            if isinstance(item.expr, Star):
                raise ValueError("SELECT * is not allowed with GROUP BY or aggregate functions")

    # Collect alias -> SelectItem expression map for GROUP BY / HAVING / ORDER BY resolution
    alias_expr_map: dict[str, Expr] = {}
    for item in ast.select_items:
        if item.alias is not None and not isinstance(item.expr, Star):
            alias_expr_map[item.alias] = item.expr

    # 4. Grouping + HAVING + Projection + ORDER BY
    projected_entries: list[tuple[dict[str, Any], CompositeRow | None, list[CompositeRow], dict[str, Any], list[tuple[Expr, Any]]]] = []
    # Each entry: (output_dict, single_row_if_ungrouped, group_rows, alias_values, group_expr_values)

    if is_grouped:
        for g_expr in ast.group_by:
            if _contains_agg(g_expr):
                raise ValueError("Aggregate functions are not allowed in GROUP BY")

        groups: dict[tuple[Any, ...], tuple[list[CompositeRow], list[tuple[Expr, Any]]]] = {}

        if ast.group_by:
            if not current_rows:
                for g_expr in ast.group_by:
                    _validate_columns_on_empty(g_expr, schemas, select_aliases)
            for r in current_rows:
                key_parts: list[Any] = []
                g_vals: list[tuple[Expr, Any]] = []
                for g_expr in ast.group_by:
                    # Allow GROUP BY to reference a SELECT alias if column doesn't exist directly
                    resolved_expr = g_expr
                    if isinstance(g_expr, ColumnRef) and g_expr.table is None and g_expr.column in alias_expr_map:
                        # Check if it's a real column first
                        col_exists = any(g_expr.column in s.columns or g_expr.column in r.by_alias.get(s.alias, {}) for s in schemas)
                        if not col_exists:
                            resolved_expr = alias_expr_map[g_expr.column]
                    v = _eval_row_expr(resolved_expr, r, schemas)
                    key_parts.append(_make_hashable_key(v))
                    g_vals.append((g_expr, v))
                k = tuple(key_parts)
                if k not in groups:
                    groups[k] = ([], g_vals)
                groups[k][0].append(r)
        else:
            # Implicit single global group (even if current_rows is empty, SQL returns 1 row for global aggregates)
            groups[()] = (current_rows, [])

        if not groups and ast.having is not None:
            _validate_columns_on_empty(ast.having, schemas, select_aliases)

        for _, (g_rows, g_vals) in groups.items():
            out_row: dict[str, Any] = {}
            alias_vals: dict[str, Any] = {}

            # Precompute SELECT expressions so HAVING and ORDER BY can reference aliases
            for item in ast.select_items:
                assert not isinstance(item.expr, Star)
                val = _eval_group_expr(item.expr, g_rows, schemas, alias_vals, g_vals)
                out_row[item.default_name] = val
                if item.alias is not None:
                    alias_vals[item.alias] = val
                alias_vals.setdefault(item.default_name, val)

            if ast.having is not None:
                h_val = _eval_group_expr(ast.having, g_rows, schemas, alias_vals, g_vals)
                if h_val is not True:
                    continue

            projected_entries.append((out_row, None, g_rows, alias_vals, g_vals))
    else:
        if not current_rows:
            for item in ast.select_items:
                if isinstance(item.expr, Star) and item.expr.table is not None:
                    valid_refs = {s.alias for s in schemas} | {s.name for s in schemas}
                    if item.expr.table not in valid_refs:
                        raise ValueError(f"Unknown table or alias '{item.expr.table}'")
                elif not isinstance(item.expr, Star):
                    _validate_columns_on_empty(item.expr, schemas)
            for o in ast.order_by:
                _validate_columns_on_empty(o.expr, schemas, select_aliases)

        for r in current_rows:
            out_row = {}
            alias_vals = {}
            for item in ast.select_items:
                if isinstance(item.expr, Star):
                    if item.expr.table is None:
                        for s in schemas:
                            s_row = r.by_alias.get(s.alias, {})
                            cols = s.columns if s.columns else list(s_row.keys())
                            for c in cols:
                                out_row[c] = s_row.get(c, None)
                    else:
                        tref = item.expr.table
                        target_schema: TableSchema | None = None
                        for s in schemas:
                            if s.alias == tref:
                                target_schema = s
                                break
                        if target_schema is None:
                            matching = [s for s in schemas if s.name == tref]
                            if len(matching) == 1:
                                target_schema = matching[0]
                            elif len(matching) > 1:
                                raise ValueError(f"Ambiguous table reference '{tref}'")
                        if target_schema is None:
                            raise ValueError(f"Unknown table or alias '{tref}'")
                        s_row = r.by_alias.get(target_schema.alias, {})
                        cols = target_schema.columns if target_schema.columns else list(s_row.keys())
                        for c in cols:
                            out_row[c] = s_row.get(c, None)
                else:
                    val = _eval_row_expr(item.expr, r, schemas)
                    out_row[item.default_name] = val
                    if item.alias is not None:
                        alias_vals[item.alias] = val
                    alias_vals.setdefault(item.default_name, val)

            projected_entries.append((out_row, r, [], alias_vals, []))

    # 5. DISTINCT (applied before ORDER BY when ORDER BY references projected columns/aliases,
    #    or after if ORDER BY references non-projected source columns; in standard SQL DISTINCT + ORDER BY
    #    requires ORDER BY items to be in SELECT, handled cleanly here)
    if ast.distinct:
        # If ORDER BY exists, sort first when ORDER BY uses non-selected columns, else dedup preserving order
        pass

    # 6. ORDER BY
    if ast.order_by:
        def compute_order_tuple(
            entry: tuple[dict[str, Any], CompositeRow | None, list[CompositeRow], dict[str, Any], list[tuple[Expr, Any]]]
        ) -> tuple[_SortKey, ...]:
            out_dict, single_row, g_rows, alias_vals, g_vals = entry
            keys: list[_SortKey] = []
            for o in ast.order_by:
                desc = o.direction == "DESC"
                expr = o.expr
                if is_grouped:
                    val = _eval_group_expr(expr, g_rows, schemas, alias_vals, g_vals)
                else:
                    assert single_row is not None
                    if isinstance(expr, ColumnRef) and expr.table is None and expr.column in alias_vals:
                        # If alias was explicitly defined in SELECT, prefer alias; else fallback to row resolution
                        if expr.column in select_aliases:
                            val = alias_vals[expr.column]
                        else:
                            try:
                                val = single_row.resolve(None, expr.column, schemas)
                            except ValueError:
                                val = alias_vals[expr.column]
                    else:
                        val = _eval_row_expr(expr, single_row, schemas)
                keys.append(_SortKey(val, desc))
            return tuple(keys)

        projected_entries.sort(key=compute_order_tuple)

    result_rows: list[dict[str, Any]] = [entry[0] for entry in projected_entries]

    # Apply DISTINCT deduplication while preserving sorted order
    if ast.distinct:
        seen_rows: set[tuple[tuple[str, tuple[int, Any]], ...]] = set()
        deduped: list[dict[str, Any]] = []
        for r in result_rows:
            sig = tuple((k, _make_hashable_key(v)) for k, v in r.items())
            if sig not in seen_rows:
                seen_rows.add(sig)
                deduped.append(r)
        result_rows = deduped

    # 7. OFFSET and LIMIT
    if ast.offset is not None:
        result_rows = result_rows[ast.offset:]
    if ast.limit is not None:
        result_rows = result_rows[:ast.limit]

    return result_rows
