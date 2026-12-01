"""Zero-dependency in-memory relational SQL query engine."""
from __future__ import annotations

import functools
import re
from dataclasses import dataclass
from typing import Any


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Token:
    kind: str  # 'WORD', 'NUMBER', 'STRING', 'OP', 'PUNCT', 'STAR', 'EOF'
    value: Any
    pos: int


_KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "JOIN", "ON",
    "WHERE", "AND", "OR", "NOT", "IS", "NULL", "IN", "LIKE",
    "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT", "OFFSET",
    "TRUE", "FALSE",
}

_AGG_FUNCS = {"COUNT", "SUM", "AVG", "MIN", "MAX"}


def tokenize(sql: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue

        # Single-quoted string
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

        # Two-char operators
        if i + 1 < n and sql[i : i + 2] in ("<=", ">=", "<>", "!="):
            tokens.append(Token("OP", sql[i : i + 2], i))
            i += 2
            continue

        # Single-char operators
        if ch in ("=", "<", ">"):
            tokens.append(Token("OP", ch, i))
            i += 1
            continue

        if ch == "*":
            tokens.append(Token("STAR", "*", i))
            i += 1
            continue

        if ch in (",", ".", "(", ")", ";"):
            tokens.append(Token("PUNCT", ch, i))
            i += 1
            continue

        # Numbers (including negative sign handled in parser or unary, here unsigned)
        if ch.isdigit():
            start = i
            has_dot = False
            while i < n and (sql[i].isdigit() or (sql[i] == "." and not has_dot)):
                if sql[i] == ".":
                    if i + 1 < n and sql[i + 1].isdigit():
                        has_dot = True
                    else:
                        break
                i += 1
            num_str = sql[start:i]
            val: int | float = float(num_str) if has_dot else int(num_str)
            tokens.append(Token("NUMBER", val, start))
            continue

        # Identifiers / keywords
        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (sql[i].isalnum() or sql[i] == "_"):
                i += 1
            word = sql[start:i]
            tokens.append(Token("WORD", word, start))
            continue

        raise ValueError(f"Unexpected character {ch!r} at position {i}")

    tokens.append(Token("EOF", "", n))
    return tokens


# ---------------------------------------------------------------------------
# AST Nodes
# ---------------------------------------------------------------------------

@dataclass
class Literal:
    value: Any


@dataclass
class ColumnRef:
    table: str | None
    name: str


@dataclass
class AggCall:
    func: str  # COUNT, SUM, AVG, MIN, MAX
    arg: ColumnRef | None  # None means '*'


@dataclass
class UnaryOp:
    op: str  # 'NOT'
    operand: Any


@dataclass
class BinaryOp:
    op: str  # 'AND', 'OR', '=', '!=', '<>', '<', '<=', '>', '>='
    left: Any
    right: Any


@dataclass
class IsNullOp:
    expr: Any
    negated: bool


@dataclass
class InOp:
    expr: Any
    values: list[Any]
    negated: bool


@dataclass
class LikeOp:
    expr: Any
    pattern: str
    negated: bool


@dataclass
class SelectItem:
    expr: Any  # '*' string, ColumnRef, AggCall, or general expr
    alias: str | None


@dataclass
class TableRef:
    name: str
    alias: str


@dataclass
class JoinClause:
    join_type: str  # 'INNER' or 'LEFT'
    table: TableRef
    left_col: ColumnRef
    right_col: ColumnRef


@dataclass
class OrderItem:
    expr: Any
    desc: bool


@dataclass
class SelectQuery:
    distinct: bool
    select_items: list[SelectItem]
    from_table: TableRef
    joins: list[JoinClause]
    where: Any | None
    group_by: list[ColumnRef]
    having: Any | None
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

    def peek(self) -> Token:
        return self.tokens[self.pos]

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def match_word(self, *words: str) -> str | None:
        tok = self.peek()
        if tok.kind == "WORD" and tok.value.upper() in words:
            self.advance()
            return tok.value.upper()
        return None

    def expect_word(self, word: str) -> str:
        tok = self.peek()
        if tok.kind == "WORD" and tok.value.upper() == word:
            self.advance()
            return tok.value.upper()
        raise ValueError(f"Expected {word!r}, got {tok.value!r} at pos {tok.pos}")

    def expect_punct(self, ch: str) -> None:
        tok = self.peek()
        if tok.kind == "PUNCT" and tok.value == ch:
            self.advance()
            return
        raise ValueError(f"Expected {ch!r}, got {tok.value!r} at pos {tok.pos}")

    def parse_identifier(self) -> str:
        tok = self.peek()
        if tok.kind == "WORD":
            self.advance()
            return tok.value
        raise ValueError(f"Expected identifier, got {tok.value!r} at pos {tok.pos}")

    def parse_column_ref(self) -> ColumnRef:
        first = self.parse_identifier()
        if self.peek().kind == "PUNCT" and self.peek().value == ".":
            self.advance()
            second = self.parse_identifier()
            return ColumnRef(table=first, name=second)
        return ColumnRef(table=None, name=first)

    def parse(self) -> SelectQuery:
        if self.peek().kind == "EOF":
            raise ValueError("Empty SQL query")

        self.expect_word("SELECT")
        distinct = self.match_word("DISTINCT") is not None
        select_items = self.parse_select_list()

        self.expect_word("FROM")
        from_table = self.parse_table_ref()

        joins: list[JoinClause] = []
        while True:
            if self.match_word("INNER"):
                self.expect_word("JOIN")
                joins.append(self.parse_join("INNER"))
            elif self.match_word("LEFT"):
                self.match_word("OUTER")
                self.expect_word("JOIN")
                joins.append(self.parse_join("LEFT"))
            elif self.match_word("JOIN"):
                joins.append(self.parse_join("INNER"))
            else:
                break

        where = None
        if self.match_word("WHERE"):
            where = self.parse_or()

        group_by: list[ColumnRef] = []
        if self.match_word("GROUP"):
            self.expect_word("BY")
            group_by.append(self.parse_column_ref())
            while self.peek().kind == "PUNCT" and self.peek().value == ",":
                self.advance()
                group_by.append(self.parse_column_ref())

        having = None
        if self.match_word("HAVING"):
            having = self.parse_or()

        order_by: list[OrderItem] = []
        if self.match_word("ORDER"):
            self.expect_word("BY")
            order_by.append(self.parse_order_item())
            while self.peek().kind == "PUNCT" and self.peek().value == ",":
                self.advance()
                order_by.append(self.parse_order_item())

        limit = None
        if self.match_word("LIMIT"):
            limit = self.parse_int_literal()

        offset = None
        if self.match_word("OFFSET"):
            offset = self.parse_int_literal()

        # Optional trailing semicolon
        if self.peek().kind == "PUNCT" and self.peek().value == ";":
            self.advance()

        if self.peek().kind != "EOF":
            tok = self.peek()
            raise ValueError(f"Unexpected token {tok.value!r} at pos {tok.pos}")

        return SelectQuery(
            distinct=distinct,
            select_items=select_items,
            from_table=from_table,
            joins=joins,
            where=where,
            group_by=group_by,
            having=having,
            order_by=order_by,
            limit=limit,
            offset=offset,
        )

    def parse_int_literal(self) -> int:
        tok = self.peek()
        if tok.kind == "NUMBER" and isinstance(tok.value, int):
            self.advance()
            return tok.value
        raise ValueError(f"Expected integer, got {tok.value!r} at pos {tok.pos}")

    def parse_select_list(self) -> list[SelectItem]:
        items: list[SelectItem] = []
        items.append(self.parse_select_item())
        while self.peek().kind == "PUNCT" and self.peek().value == ",":
            self.advance()
            items.append(self.parse_select_item())
        return items

    def parse_select_item(self) -> SelectItem:
        if self.peek().kind == "STAR":
            self.advance()
            return SelectItem(expr="*", alias=None)

        expr = self.parse_primary()
        alias = None
        if self.match_word("AS"):
            alias = self.parse_identifier()
        elif self.peek().kind == "WORD" and self.peek().value.upper() not in _KEYWORDS:
            alias = self.parse_identifier()
        return SelectItem(expr=expr, alias=alias)

    def parse_table_ref(self) -> TableRef:
        name = self.parse_identifier()
        alias = name
        if self.match_word("AS"):
            alias = self.parse_identifier()
        elif self.peek().kind == "WORD" and self.peek().value.upper() not in _KEYWORDS:
            alias = self.parse_identifier()
        return TableRef(name=name, alias=alias)

    def parse_join(self, join_type: str) -> JoinClause:
        table = self.parse_table_ref()
        self.expect_word("ON")
        left_col = self.parse_column_ref()
        tok = self.peek()
        if tok.kind != "OP" or tok.value != "=":
            raise ValueError(f"Expected '=' in JOIN ON, got {tok.value!r} at pos {tok.pos}")
        self.advance()
        right_col = self.parse_column_ref()
        return JoinClause(join_type=join_type, table=table, left_col=left_col, right_col=right_col)

    def parse_order_item(self) -> OrderItem:
        expr = self.parse_primary()
        desc = False
        if self.match_word("DESC"):
            desc = True
        elif self.match_word("ASC"):
            desc = False
        return OrderItem(expr=expr, desc=desc)

    def parse_or(self) -> Any:
        left = self.parse_and()
        while self.match_word("OR"):
            right = self.parse_and()
            left = BinaryOp("OR", left, right)
        return left

    def parse_and(self) -> Any:
        left = self.parse_not()
        while self.match_word("AND"):
            right = self.parse_not()
            left = BinaryOp("AND", left, right)
        return left

    def parse_not(self) -> Any:
        if self.match_word("NOT"):
            return UnaryOp("NOT", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self) -> Any:
        left = self.parse_primary()

        # IS [NOT] NULL
        if self.match_word("IS"):
            negated = self.match_word("NOT") is not None
            self.expect_word("NULL")
            return IsNullOp(expr=left, negated=negated)

        # [NOT] IN (...) or [NOT] LIKE '...'
        if self.match_word("NOT"):
            if self.match_word("IN"):
                return self.parse_in(left, negated=True)
            if self.match_word("LIKE"):
                return self.parse_like(left, negated=True)
            raise ValueError(f"Expected IN or LIKE after NOT at pos {self.peek().pos}")

        if self.match_word("IN"):
            return self.parse_in(left, negated=False)

        if self.match_word("LIKE"):
            return self.parse_like(left, negated=False)

        tok = self.peek()
        if tok.kind == "OP" and tok.value in ("=", "!=", "<>", "<", "<=", ">", ">="):
            self.advance()
            right = self.parse_primary()
            return BinaryOp(tok.value, left, right)

        return left

    def parse_in(self, left: Any, negated: bool) -> InOp:
        self.expect_punct("(")
        values: list[Any] = []
        if not (self.peek().kind == "PUNCT" and self.peek().value == ")"):
            values.append(self.parse_literal_value())
            while self.peek().kind == "PUNCT" and self.peek().value == ",":
                self.advance()
                values.append(self.parse_literal_value())
        self.expect_punct(")")
        return InOp(expr=left, values=values, negated=negated)

    def parse_like(self, left: Any, negated: bool) -> LikeOp:
        tok = self.peek()
        if tok.kind != "STRING":
            raise ValueError(f"Expected string pattern after LIKE at pos {tok.pos}")
        self.advance()
        return LikeOp(expr=left, pattern=tok.value, negated=negated)

    def parse_literal_value(self) -> Any:
        tok = self.peek()
        if tok.kind == "NUMBER":
            self.advance()
            return tok.value
        if tok.kind == "STRING":
            self.advance()
            return tok.value
        if tok.kind == "WORD":
            up = tok.value.upper()
            if up == "NULL":
                self.advance()
                return None
            if up == "TRUE":
                self.advance()
                return True
            if up == "FALSE":
                self.advance()
                return False
        raise ValueError(f"Expected literal value, got {tok.value!r} at pos {tok.pos}")

    def parse_primary(self) -> Any:
        tok = self.peek()

        if tok.kind == "PUNCT" and tok.value == "(":
            self.advance()
            expr = self.parse_or()
            self.expect_punct(")")
            return expr

        if tok.kind in ("NUMBER", "STRING"):
            self.advance()
            return Literal(tok.value)

        if tok.kind == "WORD":
            up = tok.value.upper()
            if up == "NULL":
                self.advance()
                return Literal(None)
            if up == "TRUE":
                self.advance()
                return Literal(True)
            if up == "FALSE":
                self.advance()
                return Literal(False)

            # Aggregate function call
            if up in _AGG_FUNCS and self.pos + 1 < len(self.tokens):
                nxt = self.tokens[self.pos + 1]
                if nxt.kind == "PUNCT" and nxt.value == "(":
                    self.advance()  # func name
                    self.advance()  # '('
                    if self.peek().kind == "STAR":
                        if up != "COUNT":
                            raise ValueError(f"'{up}(*)' is not supported")
                        self.advance()
                        self.expect_punct(")")
                        return AggCall(func=up, arg=None)
                    col = self.parse_column_ref()
                    self.expect_punct(")")
                    return AggCall(func=up, arg=col)

            return self.parse_column_ref()

        raise ValueError(f"Unexpected token {tok.value!r} at pos {tok.pos}")


# ---------------------------------------------------------------------------
# Execution Engine
# ---------------------------------------------------------------------------

def _like_to_regex(pattern: str) -> re.Pattern[str]:
    parts = ["^"]
    for ch in pattern:
        if ch == "%":
            parts.append(".*")
        elif ch == "_":
            parts.append(".")
        else:
            parts.append(re.escape(ch))
    parts.append("$")
    return re.compile("".join(parts), re.DOTALL)


class _RowEnv:
    """Represents a joined row with column resolution across table aliases."""

    def __init__(
        self,
        table_data: dict[str, dict[str, Any]],
        table_order: list[str],
    ) -> None:
        self.table_data = table_data  # alias -> {col: val}
        self.table_order = table_order

    def get_col(self, ref: ColumnRef) -> Any:
        if ref.table is not None:
            if ref.table not in self.table_data:
                raise ValueError(f"Unknown table alias {ref.table!r}")
            return self.table_data[ref.table].get(ref.name)

        matches: list[Any] = []
        for alias in self.table_order:
            tdata = self.table_data[alias]
            if ref.name in tdata:
                matches.append(tdata[ref.name])
        if len(matches) == 1:
            return matches[0]
        if len(matches) == 0:
            return None
        raise ValueError(f"Ambiguous column {ref.name!r}")

    def all_columns_flat(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for alias in self.table_order:
            for k, v in self.table_data[alias].items():
                result[k] = v
        return result


def _get_table_columns(rows: list[dict[str, Any]]) -> list[str]:
    cols: list[str] = []
    seen: set[str] = set()
    for r in rows:
        for k in r:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    return cols


def _eval_expr(
    expr: Any,
    row: _RowEnv | None,
    group_rows: list[_RowEnv] | None = None,
    aliases: dict[str, Any] | None = None,
) -> Any:
    if isinstance(expr, Literal):
        return expr.value

    if isinstance(expr, ColumnRef):
        if expr.table is None and aliases is not None and expr.name in aliases:
            return aliases[expr.name]
        if row is not None:
            return row.get_col(expr)
        if group_rows:
            return group_rows[0].get_col(expr)
        return None

    if isinstance(expr, AggCall):
        if group_rows is None:
            raise ValueError("Aggregate function used outside aggregation context")
        if expr.func == "COUNT":
            if expr.arg is None:
                return len(group_rows)
            return sum(1 for r in group_rows if r.get_col(expr.arg) is not None)
        vals = [r.get_col(expr.arg) for r in group_rows if expr.arg is not None]
        non_null = [v for v in vals if v is not None]
        if not non_null:
            return None
        if expr.func == "SUM":
            return sum(non_null)
        if expr.func == "AVG":
            return sum(non_null) / len(non_null)
        if expr.func == "MIN":
            return min(non_null)
        if expr.func == "MAX":
            return max(non_null)
        raise ValueError(f"Unknown aggregate function {expr.func!r}")

    if isinstance(expr, UnaryOp):
        if expr.op == "NOT":
            return not bool(_eval_expr(expr.operand, row, group_rows, aliases))
        raise ValueError(f"Unknown unary op {expr.op!r}")

    if isinstance(expr, IsNullOp):
        val = _eval_expr(expr.expr, row, group_rows, aliases)
        res = val is None
        return (not res) if expr.negated else res

    if isinstance(expr, InOp):
        val = _eval_expr(expr.expr, row, group_rows, aliases)
        if val is None:
            return False
        res = val in expr.values
        return (not res) if expr.negated else res

    if isinstance(expr, LikeOp):
        val = _eval_expr(expr.expr, row, group_rows, aliases)
        if val is None:
            return False
        regex = _like_to_regex(expr.pattern)
        res = regex.match(str(val)) is not None
        return (not res) if expr.negated else res

    if isinstance(expr, BinaryOp):
        if expr.op == "AND":
            return bool(_eval_expr(expr.left, row, group_rows, aliases)) and bool(
                _eval_expr(expr.right, row, group_rows, aliases)
            )
        if expr.op == "OR":
            return bool(_eval_expr(expr.left, row, group_rows, aliases)) or bool(
                _eval_expr(expr.right, row, group_rows, aliases)
            )

        left_val = _eval_expr(expr.left, row, group_rows, aliases)
        right_val = _eval_expr(expr.right, row, group_rows, aliases)
        if left_val is None or right_val is None:
            return False
        if expr.op == "=":
            return left_val == right_val
        if expr.op in ("!=", "<>"):
            return left_val != right_val
        if expr.op == "<":
            return left_val < right_val
        if expr.op == "<=":
            return left_val <= right_val
        if expr.op == ">":
            return left_val > right_val
        if expr.op == ">=":
            return left_val >= right_val
        raise ValueError(f"Unknown binary op {expr.op!r}")

    raise ValueError(f"Unsupported expression: {expr!r}")


def _has_agg(expr: Any) -> bool:
    if isinstance(expr, AggCall):
        return True
    if isinstance(expr, UnaryOp):
        return _has_agg(expr.operand)
    if isinstance(expr, BinaryOp):
        return _has_agg(expr.left) or _has_agg(expr.right)
    if isinstance(expr, IsNullOp):
        return _has_agg(expr.expr)
    if isinstance(expr, InOp):
        return _has_agg(expr.expr)
    if isinstance(expr, LikeOp):
        return _has_agg(expr.expr)
    return False


def _default_col_name(expr: Any) -> str:
    if isinstance(expr, ColumnRef):
        return expr.name
    if isinstance(expr, AggCall):
        arg_str = "*" if expr.arg is None else expr.arg.name
        return f"{expr.func}({arg_str})"
    return str(expr)


def _compare_values(a: Any, b: Any, desc: bool) -> int:
    if a is None and b is None:
        return 0
    if a is None:
        return 1  # None always sorts after non-null
    if b is None:
        return -1
    if a == b:
        return 0
    cmp = -1 if a < b else 1
    return -cmp if desc else cmp


def execute_sql(tables: dict[str, list[dict[str, Any]]], query: str) -> list[dict[str, Any]]:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Empty SQL query")

    tokens = tokenize(query)
    ast = Parser(tokens).parse()

    # Validate FROM table
    if ast.from_table.name not in tables:
        raise ValueError(f"Unknown table {ast.from_table.name!r}")

    base_rows = tables[ast.from_table.name]
    env_rows: list[_RowEnv] = [
        _RowEnv({ast.from_table.alias: dict(r)}, [ast.from_table.alias])
        for r in base_rows
    ]
    table_order = [ast.from_table.alias]

    # Execute JOINs
    for join in ast.joins:
        if join.table.name not in tables:
            raise ValueError(f"Unknown table {join.table.name!r}")
        right_rows = tables[join.table.name]
        right_cols = _get_table_columns(right_rows)
        null_right = {c: None for c in right_cols}
        new_order = table_order + [join.table.alias]
        joined: list[_RowEnv] = []

        for left_env in env_rows:
            matched = False
            for r_row in right_rows:
                candidate_data = dict(left_env.table_data)
                candidate_data[join.table.alias] = dict(r_row)
                candidate_env = _RowEnv(candidate_data, new_order)
                l_val = candidate_env.get_col(join.left_col)
                r_val = candidate_env.get_col(join.right_col)
                if l_val is not None and r_val is not None and l_val == r_val:
                    joined.append(candidate_env)
                    matched = True
            if not matched and join.join_type == "LEFT":
                candidate_data = dict(left_env.table_data)
                candidate_data[join.table.alias] = dict(null_right)
                joined.append(_RowEnv(candidate_data, new_order))

        env_rows = joined
        table_order = new_order

    # WHERE
    if ast.where is not None:
        env_rows = [r for r in env_rows if _eval_expr(ast.where, r)]

    # Determine aggregation
    is_agg = bool(ast.group_by) or any(
        _has_agg(item.expr) for item in ast.select_items if item.expr != "*"
    ) or (ast.having is not None and _has_agg(ast.having))

    result_rows: list[dict[str, Any]] = []

    if is_agg:
        groups: dict[tuple[Any, ...], list[_RowEnv]] = {}
        if ast.group_by:
            for r in env_rows:
                key = tuple(r.get_col(col) for col in ast.group_by)
                groups.setdefault(key, []).append(r)
        else:
            groups[()] = env_rows

        for g_rows in groups.values():
            # Compute SELECT items & aliases first so HAVING can reference aliases
            projected: dict[str, Any] = {}
            aliases: dict[str, Any] = {}
            for item in ast.select_items:
                if item.expr == "*":
                    if g_rows:
                        projected.update(g_rows[0].all_columns_flat())
                else:
                    val = _eval_expr(item.expr, None, g_rows, aliases)
                    out_name = item.alias if item.alias is not None else _default_col_name(item.expr)
                    projected[out_name] = val
                    if item.alias is not None:
                        aliases[item.alias] = val

            if ast.having is not None:
                if not _eval_expr(ast.having, None, g_rows, aliases):
                    continue

            result_rows.append(projected)
    else:
        for r in env_rows:
            projected = {}
            for item in ast.select_items:
                if item.expr == "*":
                    projected.update(r.all_columns_flat())
                else:
                    val = _eval_expr(item.expr, r)
                    out_name = item.alias if item.alias is not None else _default_col_name(item.expr)
                    projected[out_name] = val
            result_rows.append(projected)

    # DISTINCT
    if ast.distinct:
        seen_rows: list[dict[str, Any]] = []
        seen_keys: set[tuple[tuple[str, Any], ...]] = set()
        for r in result_rows:
            key = tuple(sorted(r.items()))
            if key not in seen_keys:
                seen_keys.add(key)
                seen_rows.append(r)
        result_rows = seen_rows

    # ORDER BY
    if ast.order_by:
        def _cmp_rows(r1: dict[str, Any], r2: dict[str, Any]) -> int:
            for oi in ast.order_by:
                col_name = _default_col_name(oi.expr)
                v1 = r1.get(col_name)
                v2 = r2.get(col_name)
                c = _compare_values(v1, v2, oi.desc)
                if c != 0:
                    return c
            return 0

        result_rows.sort(key=functools.cmp_to_key(_cmp_rows))

    # OFFSET & LIMIT
    offset = ast.offset if ast.offset is not None else 0
    if ast.limit is not None:
        result_rows = result_rows[offset : offset + ast.limit]
    elif offset > 0:
        result_rows = result_rows[offset:]

    return result_rows
