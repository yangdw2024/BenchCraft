"""Official Reference Solution for BenchCraft T-010 (passes 16/16 tests, zero sqlite3)."""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

TOKEN_SPEC = [
    ("NUMBER", r"-?\d+(?:\.\d+)?"),
    ("STRING", r"'(?:''|[^'])*'"),
    ("OP", r"<=|>=|<>|!=|=|<|>"),
    ("PUNCT", r"[(),.*]"),
    ("IDENT", r"[A-Za-z_][A-Za-z0-9_]*"),
    ("WS", r"\s+"),
]
TOKEN_RE = re.compile("|".join(f"(?P<{k}>{v})" for k, v in TOKEN_SPEC))

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "INNER", "LEFT", "JOIN", "ON", "WHERE",
    "AND", "OR", "NOT", "IN", "IS", "NULL", "LIKE", "GROUP", "BY", "HAVING",
    "ORDER", "ASC", "DESC", "LIMIT", "OFFSET", "AS",
}
AGG_FUNCS = {"COUNT", "SUM", "AVG", "MIN", "MAX"}


class _Parser:
    def __init__(self, sql: str) -> None:
        self.tokens: list[tuple[str, str]] = []
        pos = 0
        sql = sql.strip().rstrip(";").strip()
        if not sql:
            raise ValueError("Empty SQL query")
        while pos < len(sql):
            m = TOKEN_RE.match(sql, pos)
            if not m:
                raise ValueError(f"Unexpected character at {pos}: {sql[pos:pos+12]!r}")
            kind = m.lastgroup or ""
            val = m.group()
            pos = m.end()
            if kind == "WS":
                continue
            if kind == "IDENT" and val.upper() in KEYWORDS:
                self.tokens.append(("KW", val.upper()))
            else:
                self.tokens.append((kind, val))
        self.i = 0

    def peek(self, offset: int = 0) -> tuple[str, str] | None:
        idx = self.i + offset
        return self.tokens[idx] if idx < len(self.tokens) else None

    def eat(self, kind: str | None = None, val: str | None = None) -> tuple[str, str]:
        tok = self.peek()
        if tok is None:
            raise ValueError(f"Unexpected end of query, expected {kind or val}")
        if kind and tok[0] != kind:
            raise ValueError(f"Expected {kind}, got {tok}")
        if val and tok[1] != val:
            raise ValueError(f"Expected {val}, got {tok}")
        self.i += 1
        return tok

    def match_kw(self, kw: str) -> bool:
        tok = self.peek()
        if tok and tok == ("KW", kw):
            self.i += 1
            return True
        return False

    def parse_colref(self) -> str:
        name = self.eat("IDENT")[1]
        if self.peek() == ("PUNCT", "."):
            self.eat("PUNCT", ".")
            if self.peek() == ("PUNCT", "*"):
                self.eat("PUNCT", "*")
                return f"{name}.*"
            col = self.eat("IDENT")[1]
            return f"{name}.{col}"
        return name

    def parse_literal(self) -> Any:
        tok = self.peek()
        if tok is None:
            raise ValueError("Expected literal")
        if tok[0] == "NUMBER":
            self.i += 1
            return float(tok[1]) if "." in tok[1] else int(tok[1])
        if tok[0] == "STRING":
            self.i += 1
            return tok[1][1:-1].replace("''", "'")
        if tok == ("KW", "NULL"):
            self.i += 1
            return None
        raise ValueError(f"Expected literal, got {tok}")

    def parse_value_expr(self) -> dict[str, Any]:
        tok = self.peek()
        if tok is None:
            raise ValueError("Expected expression")
        if tok[0] in ("NUMBER", "STRING") or tok == ("KW", "NULL"):
            return {"kind": "lit", "val": self.parse_literal()}
        if tok[0] == "IDENT" and tok[1].upper() in AGG_FUNCS and self.peek(1) == ("PUNCT", "("):
            fn = self.eat("IDENT")[1].upper()
            self.eat("PUNCT", "(")
            if self.peek() == ("PUNCT", "*"):
                self.eat("PUNCT", "*")
                arg = "*"
            else:
                arg = self.parse_colref()
            self.eat("PUNCT", ")")
            return {"kind": "agg", "fn": fn, "arg": arg}
        return {"kind": "col", "name": self.parse_colref()}

    def parse_select_items(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        while True:
            if self.peek() == ("PUNCT", "*"):
                self.eat("PUNCT", "*")
                items.append({"kind": "star"})
            else:
                expr = self.parse_value_expr()
                alias = None
                if self.match_kw("AS"):
                    alias = self.eat("IDENT")[1]
                elif self.peek() and self.peek()[0] == "IDENT":
                    alias = self.eat("IDENT")[1]
                items.append({"kind": "expr", "expr": expr, "alias": alias})
            if self.peek() == ("PUNCT", ","):
                self.eat("PUNCT", ",")
                continue
            break
        return items

    def parse_bool_expr(self) -> dict[str, Any]:
        return self._parse_or()

    def _parse_or(self) -> dict[str, Any]:
        node = self._parse_and()
        while self.match_kw("OR"):
            node = {"kind": "or", "left": node, "right": self._parse_and()}
        return node

    def _parse_and(self) -> dict[str, Any]:
        node = self._parse_not()
        while self.match_kw("AND"):
            node = {"kind": "and", "left": node, "right": self._parse_not()}
        return node

    def _parse_not(self) -> dict[str, Any]:
        if self.match_kw("NOT"):
            return {"kind": "not", "expr": self._parse_not()}
        return self._parse_atom()

    def _parse_atom(self) -> dict[str, Any]:
        if self.peek() == ("PUNCT", "("):
            self.eat("PUNCT", "(")
            node = self.parse_bool_expr()
            self.eat("PUNCT", ")")
            return node
        left = self.parse_value_expr()
        if self.match_kw("IS"):
            neg = self.match_kw("NOT")
            self.eat("KW", "NULL")
            return {"kind": "is_null", "expr": left, "neg": neg}
        neg_in = False
        if self.match_kw("NOT"):
            neg_in = True
        if self.match_kw("IN"):
            self.eat("PUNCT", "(")
            vals = []
            while True:
                vals.append(self.parse_literal())
                if self.peek() == ("PUNCT", ","):
                    self.eat("PUNCT", ",")
                    continue
                break
            self.eat("PUNCT", ")")
            return {"kind": "in", "expr": left, "vals": vals, "neg": neg_in}
        if self.match_kw("LIKE"):
            pat = self.parse_literal()
            return {"kind": "like", "expr": left, "pat": str(pat), "neg": neg_in}
        if neg_in:
            raise ValueError("Unexpected NOT without IN or LIKE")
        op = self.eat("OP")[1]
        right = self.parse_value_expr()
        return {"kind": "cmp", "op": op, "left": left, "right": right}

    def parse_query(self) -> dict[str, Any]:
        self.eat("KW", "SELECT")
        distinct = self.match_kw("DISTINCT")
        select_items = self.parse_select_items()
        self.eat("KW", "FROM")
        base_table = self.eat("IDENT")[1]
        base_alias = base_table
        if self.match_kw("AS"):
            base_alias = self.eat("IDENT")[1]
        elif self.peek() and self.peek()[0] == "IDENT":
            base_alias = self.eat("IDENT")[1]

        joins: list[dict[str, Any]] = []
        while self.peek() in (("KW", "INNER"), ("KW", "LEFT"), ("KW", "JOIN")):
            jtype = "INNER"
            if self.match_kw("LEFT"):
                jtype = "LEFT"
                self.eat("KW", "JOIN")
            elif self.match_kw("INNER"):
                self.eat("KW", "JOIN")
            else:
                self.eat("KW", "JOIN")
            jtable = self.eat("IDENT")[1]
            jalias = jtable
            if self.match_kw("AS"):
                jalias = self.eat("IDENT")[1]
            elif self.peek() and self.peek()[0] == "IDENT":
                jalias = self.eat("IDENT")[1]
            self.eat("KW", "ON")
            lcol = self.parse_colref()
            self.eat("OP", "=")
            rcol = self.parse_colref()
            joins.append({"type": jtype, "table": jtable, "alias": jalias, "left": lcol, "right": rcol})

        where = self.parse_bool_expr() if self.match_kw("WHERE") else None

        group_by: list[str] = []
        if self.match_kw("GROUP"):
            self.eat("KW", "BY")
            while True:
                group_by.append(self.parse_colref())
                if self.peek() == ("PUNCT", ","):
                    self.eat("PUNCT", ",")
                    continue
                break

        having = self.parse_bool_expr() if self.match_kw("HAVING") else None

        order_by: list[tuple[str, bool]] = []
        if self.match_kw("ORDER"):
            self.eat("KW", "BY")
            while True:
                col = self.parse_colref()
                desc = False
                if self.match_kw("DESC"):
                    desc = True
                else:
                    self.match_kw("ASC")
                order_by.append((col, desc))
                if self.peek() == ("PUNCT", ","):
                    self.eat("PUNCT", ",")
                    continue
                break

        limit = None
        offset = 0
        if self.match_kw("LIMIT"):
            limit = int(self.eat("NUMBER")[1])
        if self.match_kw("OFFSET"):
            offset = int(self.eat("NUMBER")[1])

        if self.peek() is not None:
            raise ValueError(f"Unexpected trailing token: {self.peek()}")

        return {
            "distinct": distinct,
            "select": select_items,
            "from": (base_table, base_alias),
            "joins": joins,
            "where": where,
            "group_by": group_by,
            "having": having,
            "order_by": order_by,
            "limit": limit,
            "offset": offset,
        }


def _resolve_col(row: dict[str, Any], name: str) -> Any:
    if name in row:
        return row[name]
    if "." not in name:
        suffix = f".{name}"
        matches = [v for k, v in row.items() if k.endswith(suffix)]
        if matches:
            return matches[0]
    return None


def _eval_agg(fn: str, arg: str, group_rows: list[dict[str, Any]]) -> Any:
    if fn == "COUNT":
        if arg == "*":
            return len(group_rows)
        return sum(1 for r in group_rows if _resolve_col(r, arg) is not None)
    vals = [_resolve_col(r, arg) for r in group_rows if _resolve_col(r, arg) is not None]
    if not vals:
        return None
    if fn == "SUM":
        return sum(vals)
    if fn == "AVG":
        return sum(vals) / len(vals)
    if fn == "MIN":
        return min(vals)
    if fn == "MAX":
        return max(vals)
    raise ValueError(f"Unknown aggregate {fn}")


def _eval_val(expr: dict[str, Any], row: dict[str, Any], group_rows: list[dict[str, Any]] | None = None) -> Any:
    k = expr["kind"]
    if k == "lit":
        return expr["val"]
    if k == "col":
        return _resolve_col(row, expr["name"])
    if k == "agg":
        if group_rows is None:
            raise ValueError("Aggregate function used outside grouped context")
        return _eval_agg(expr["fn"], expr["arg"], group_rows)
    raise ValueError(f"Unknown value expr {k}")


def _like_match(val: Any, pat: str) -> bool:
    if val is None:
        return False
    regex = "^" + "".join(".*" if c == "%" else ("." if c == "_" else re.escape(c)) for c in pat) + "$"
    return re.match(regex, str(val)) is not None


def _eval_bool(node: dict[str, Any], row: dict[str, Any], group_rows: list[dict[str, Any]] | None = None) -> bool:
    k = node["kind"]
    if k == "and":
        return _eval_bool(node["left"], row, group_rows) and _eval_bool(node["right"], row, group_rows)
    if k == "or":
        return _eval_bool(node["left"], row, group_rows) or _eval_bool(node["right"], row, group_rows)
    if k == "not":
        return not _eval_bool(node["expr"], row, group_rows)
    if k == "is_null":
        is_n = _eval_val(node["expr"], row, group_rows) is None
        return (not is_n) if node["neg"] else is_n
    if k == "in":
        v = _eval_val(node["expr"], row, group_rows)
        hit = False if v is None else (v in node["vals"])
        return (not hit) if node["neg"] else hit
    if k == "like":
        hit = _like_match(_eval_val(node["expr"], row, group_rows), node["pat"])
        return (not hit) if node["neg"] else hit
    if k == "cmp":
        lv = _eval_val(node["left"], row, group_rows)
        rv = _eval_val(node["right"], row, group_rows)
        if lv is None or rv is None:
            return False
        op = node["op"]
        if op == "=":
            return lv == rv
        if op in ("!=", "<>"):
            return lv != rv
        if op == "<":
            return lv < rv
        if op == "<=":
            return lv <= rv
        if op == ">":
            return lv > rv
        if op == ">=":
            return lv >= rv
    raise ValueError(f"Unknown predicate {k}")


def _default_col_name(expr: dict[str, Any]) -> str:
    if expr["kind"] == "col":
        return expr["name"].split(".")[-1]
    if expr["kind"] == "agg":
        return f"{expr['fn'].lower()}({expr['arg']})"
    return "expr"


def _sort_pairs(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
    order_by: list[tuple[str, bool]],
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    result = list(pairs)
    for col, desc in reversed(order_by):
        non_null = [p for p in result if _resolve_col(p[0], col) is not None]
        nulls = [p for p in result if _resolve_col(p[0], col) is None]
        non_null.sort(key=lambda p: _resolve_col(p[0], col), reverse=desc)
        result = non_null + nulls
    return result


def execute_sql(tables: dict[str, list[dict[str, Any]]], query: str) -> list[dict[str, Any]]:
    ast = _Parser(query).parse_query()
    base_tbl, base_alias = ast["from"]
    if base_tbl not in tables:
        raise ValueError(f"Unknown table: {base_tbl}")

    rows: list[dict[str, Any]] = []
    for raw in tables[base_tbl]:
        r = {f"{base_alias}.{k}": v for k, v in raw.items()}
        for k, v in raw.items():
            r.setdefault(k, v)
        rows.append(r)

    for j in ast["joins"]:
        jtbl = j["table"]
        if jtbl not in tables:
            raise ValueError(f"Unknown table in JOIN: {jtbl}")
        jalias = j["alias"]
        right_rows = tables[jtbl]
        right_cols = list(right_rows[0].keys()) if right_rows else []
        joined: list[dict[str, Any]] = []
        for lrow in rows:
            lv = _resolve_col(lrow, j["left"])
            matched = False
            for rr in right_rows:
                rpref = {f"{jalias}.{k}": v for k, v in rr.items()}
                cand = {**lrow, **rpref}
                for k, v in rr.items():
                    cand.setdefault(k, v)
                rv = _resolve_col(cand, j["right"])
                if lv is not None and rv is not None and lv == rv:
                    joined.append(cand)
                    matched = True
            if not matched and j["type"] == "LEFT":
                cand = dict(lrow)
                for k in right_cols:
                    cand[f"{jalias}.{k}"] = None
                    cand.setdefault(k, None)
                joined.append(cand)
        rows = joined

    if ast["where"] is not None:
        rows = [r for r in rows if _eval_bool(ast["where"], r)]

    has_agg = any(
        item["kind"] == "expr" and item["expr"]["kind"] == "agg"
        for item in ast["select"]
    )
    grouped_mode = bool(ast["group_by"]) or has_agg

    projected_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    if grouped_mode:
        groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
        if ast["group_by"]:
            for r in rows:
                key = tuple(_resolve_col(r, col) for col in ast["group_by"])
                groups[key].append(r)
        else:
            groups[()] = rows

        for _, g_rows in groups.items():
            rep = g_rows[0] if g_rows else {}
            out_row: dict[str, Any] = {}
            eval_ctx = dict(rep)
            for item in ast["select"]:
                if item["kind"] == "star":
                    out_row.update(rep)
                else:
                    val = _eval_val(item["expr"], rep, g_rows)
                    out_name = item["alias"] or _default_col_name(item["expr"])
                    out_row[out_name] = val
                    eval_ctx[out_name] = val
            if ast["having"] is not None and not _eval_bool(ast["having"], eval_ctx, g_rows):
                continue
            projected_pairs.append((eval_ctx, out_row))
    else:
        for r in rows:
            out_row = {}
            eval_ctx = dict(r)
            for item in ast["select"]:
                if item["kind"] == "star":
                    for k, v in r.items():
                        if "." not in k:
                            out_row[k] = v
                else:
                    val = _eval_val(item["expr"], r)
                    out_name = item["alias"] or _default_col_name(item["expr"])
                    out_row[out_name] = val
                    eval_ctx[out_name] = val
            projected_pairs.append((eval_ctx, out_row))

    if ast["distinct"]:
        seen: list[dict[str, Any]] = []
        dedup_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for ctx, out_row in projected_pairs:
            if out_row not in seen:
                seen.append(out_row)
                dedup_pairs.append((ctx, out_row))
        projected_pairs = dedup_pairs

    if ast["order_by"]:
        projected_pairs = _sort_pairs(projected_pairs, ast["order_by"])

    projected = [out_row for _, out_row in projected_pairs]
    if ast["offset"]:
        projected = projected[ast["offset"]:]
    if ast["limit"] is not None:
        projected = projected[: ast["limit"]]

    return projected
