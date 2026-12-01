"""BenchCraft T-010 (Zero-dep In-Memory SQL Engine) implementation."""
from __future__ import annotations

import re
import operator
from typing import Any

def execute_sql(tables: dict[str, list[dict[str, Any]]], query: str) -> list[dict[str, Any]]:
    # Normalize query whitespace
    query = query.strip()
    if not query:
        raise ValueError("Empty query")
    if query.endswith(';'):
        query = query[:-1].strip()

    # Simple tokenizer & parser helper
    # We will support a robust regex-based or token-based evaluation for the subset.
    
    # 1. Parse clauses: SELECT, FROM, JOIN, WHERE, GROUP BY, HAVING, ORDER BY, LIMIT, OFFSET
    # Using regex to find clause positions (case insensitive)
    
    def find_keyword(text: str, kw: str) -> int:
        pattern = r'\b' + kw + r'\b'
        matches = list(re.finditer(pattern, text, re.IGNORECASE))
        if not matches:
            return -1
        # We need to find the one not inside quotes or parentheses if possible,
        # but for simplicity, let's find the last or first occurrence outside strings.
        return matches[0].start()

    # Tokenizer helper
    def tokenize(s: str) -> list[str]:
        # Tokenize by whitespace, commas, parens, operators
        pattern = r"('[^']*'|\"[^\"]*\"|>=|<=|<>|!=|=|<|>|\(|\)|,|\+|\-|\*|\/)"
        tokens = []
        pos = 0
        while pos < len(s):
            match = re.match(pattern, s[pos:])
            if match:
                val = match.group(0)
                tokens.append(val)
                pos += len(val)
            else:
                # read word/space
                space_match = re.match(r'\s+', s[pos:])
                if space_match:
                    pos += len(space_match.group(0))
                else:
                    # read word until next special
                    word_match = re.match(r'[^\s,\(\)\=\!\<\>\+\-\*\/]+', s[pos:])
                    if word_match:
                        tokens.append(word_match.group(0))
                        pos += len(word_match.group(0))
                    else:
                        tokens.append(s[pos])
                        pos += 1
        return tokens

    # Let's write a practical SQL parser & interpreter
    upper_q = query.upper()
    
    def extract_clause(q: str, start_kw: str, end_kws: list[str]) -> str:
        idx = find_keyword(q, start_kw)
        if idx == -1:
            return ""
        sub = q[idx + len(start_kw):].strip()
        # Find earliest end keyword
        min_end = len(sub)
        for ekw in end_kws:
            e_idx = find_keyword(sub, ekw)
            if e_idx != -1 and e_idx < min_end:
                min_end = e_idx
        return sub[:min_end].strip()

    all_kws = ["FROM", "JOIN", "LEFT JOIN", "INNER JOIN", "WHERE", "GROUP BY", "HAVING", "ORDER BY", "LIMIT", "OFFSET"]
    
    select_part = extract_clause(query, "SELECT", ["FROM"])
    if not select_part:
        raise ValueError("Missing SELECT clause")
    
    from_part = extract_clause(query, "FROM", ["WHERE", "GROUP BY", "HAVING", "ORDER BY", "LIMIT", "OFFSET", "JOIN", "INNER JOIN", "LEFT JOIN"])
    if not from_part:
        raise ValueError("Missing FROM clause")

    # Handle JOINs
    # Parse FROM table [alias] [JOIN ...]
    from_tokens = from_part.split()
    base_table_name = from_tokens[0]
    base_alias = from_tokens[1] if len(from_tokens) > 1 and from_tokens[1].upper() not in ("JOIN", "INNER", "LEFT", "WHERE", "GROUP", "ORDER", "LIMIT") else base_table_name
    if len(from_tokens) > 2 and from_tokens[1].upper() == "AS":
        base_alias = from_tokens[2]

    if base_table_name not in tables:
        raise ValueError(f"Unknown table {base_table_name}")

    # Build initial rows (list of dicts with prefixed keys: table.col and col)
    def make_row(tname: str, alias: str, row: dict[str, Any]) -> dict[str, Any]:
        new_row = {}
        for k, v in row.items():
            new_row[f"{tname}.{k}"] = v
            new_row[f"{alias}.{k}"] = v
            new_row[k] = v
        return new_row

    current_rows = [make_row(base_table_name, base_alias, r) for r in tables[base_table_name]]

    # Check for JOINs in query starting from FROM clause onwards
    from_full_idx = find_keyword(query, "FROM")
    from_subtext = query[from_full_idx:]
    # Find all JOIN occurrences
    join_matches = list(re.finditer(r'\b((LEFT\s+JOIN)|(INNER\s+JOIN)|(JOIN))\b', from_subtext, re.IGNORECASE))
    
    for jm in join_matches:
        j_start = jm.start()
        # Extract until next clause or end of from-like part
        j_sub = from_subtext[j_start:]
        # Find where join ends (next JOIN, WHERE, GROUP BY, etc.)
        next_stops = ["WHERE", "GROUP BY", "HAVING", "ORDER BY", "LIMIT", "OFFSET", "INNER JOIN", "LEFT JOIN", "JOIN"]
        min_end = len(j_sub)
        # skip current join keyword in stops
        sub_kws = ["WHERE", "GROUP BY", "HAVING", "ORDER BY", "LIMIT", "OFFSET"]
        for skw in sub_kws:
            idx = find_keyword(j_sub[len(jm.group(0)):], skw)
            if idx != -1 and idx + len(jm.group(0)) < min_end:
                min_end = idx + len(jm.group(0))
        
        j_clause = j_sub[:min_end].strip()
        
        # Parse join: JOIN table2 alias ON c1 = c2
        is_left = "LEFT" in jm.group(0).upper()
        
        # Remove join keyword
        rem = re.sub(r'^(LEFT\s+JOIN|INNER\s+JOIN|JOIN)\s+', '', j_clause, flags=re.IGNORECASE).strip()
        # Find ON
        on_idx = find_keyword(rem, "ON")
        if on_idx == -1:
            raise ValueError("Missing ON in JOIN")
        
        table_part = rem[:on_idx].strip()
        on_part = rem[on_idx + 2:].strip()
        
        t_tokens = table_part.split()
        j_tname = t_tokens[0]
        j_alias = t_tokens[1] if len(t_tokens) > 1 and t_tokens[1].upper() != "AS" else j_tname
        if len(t_tokens) > 2 and t_tokens[1].upper() == "AS":
            j_alias = t_tokens[2]
            
        if j_tname not in tables:
            raise ValueError(f"Unknown table {j_tname}")
            
        # Parse ON condition: left_col = right_col
        on_match = re.match(r'(.+?)\s*=\s*(.+)', on_part)
        if not on_match:
            raise ValueError("Unsupported ON condition")
        l_expr = on_match.group(1).strip()
        r_expr = on_match.group(2).strip()
        
        new_rows = []
        right_table_rows = tables[j_tname]
        
        for r1 in current_rows:
            matched = False
            for r2 in right_table_rows:
                r2_mapped = make_row(j_tname, j_alias, r2)
                # evaluate l_expr against r1, r2_mapped combined
                combined = {**r1, **r2_mapped}
                v_l = evaluate_expr_val(l_expr, combined)
                v_r = evaluate_expr_val(r_expr, combined)
                if v_l is not None and v_r is not None and v_l == v_r:
                    new_rows.append({**r1, **r2_mapped})
                    matched = True
            if not matched and is_left:
                # pad right with None
                null_r2 = {f"{j_tname}.{k}": None for k in right_table_rows[0]} if right_table_rows else {}
                null_r2.update({f"{j_alias}.{k}": None for k in right_table_rows[0]} if right_table_rows else {})
                new_rows.append({**r1, **null_r2})
        current_rows = new_rows

    # WHERE clause
    where_part = extract_clause(query, "WHERE", ["GROUP BY", "HAVING", "ORDER BY", "LIMIT", "OFFSET"])
    if where_part:
        filtered = []
        for row in current_rows:
            if evaluate_where(where_part, row):
                filtered.append(row)
        current_rows = filtered

    # GROUP BY & HAVING
    group_part = extract_clause(query, "GROUP BY", ["HAVING", "ORDER BY", "LIMIT", "OFFSET"])
    having_part = extract_clause(query, "HAVING", ["ORDER BY", "LIMIT", "OFFSET"])

    # Parse SELECT columns
    select_cols = parse_select_cols(select_part)

    if group_part or any(has_agg(sc['expr']) for sc in select_cols):
        # Group by execution
        group_cols = [g.strip() for g in group_part.split(',')] if group_part else []
        groups: dict[tuple, list[dict[str, Any]]] = {}
        
        if not group_cols:
            groups[()] = current_rows
        else:
            for row in current_rows:
                g_key = tuple(evaluate_expr_val(gc, row) for gc in group_cols)
                if g_key not in groups:
                    groups[g_key] = []
                groups[g_key].append(row)
                
        aggregated_rows = []
        for g_key, g_rows in groups.items():
            # Build an environment for this group
            row_out = {}
            for gc, val in zip(group_cols, g_key):
                row_out[gc] = val
                # also map simple column name
                if '.' in gc:
                    row_out[gc.split('.')[-1]] = val
            
            # Evaluate aggs and select items
            # We evaluate HAVING first or during? HAVING can use aggs and select aliases
            eval_row = evaluate_group_aggs(select_cols, g_rows, row_out)
            
            # Check HAVING
            pass_having = True
            if having_part:
                pass_having = evaluate_where(having_part, eval_row)
                
            if pass_having:
                aggregated_rows.append(eval_row)
        current_rows = aggregated_rows
    else:
        # Non-aggregated SELECT
        mapped_rows = []
        for row in current_rows:
            row_out = {}
            for sc in select_cols:
                val = evaluate_expr_val(sc['expr'], row)
                row_out[sc['alias']] = val
            mapped_rows.append(row_out)
        current_rows = mapped_rows

    # DISTINCT
    is_distinct = select_part.upper().startswith("DISTINCT")
    if is_distinct:
        unique = []
        seen = set()
        for row in current_rows:
            t = tuple(sorted(row.items()))
            if t not in seen:
                seen.add(t)
                unique.append(row)
        current_rows = unique

    # ORDER BY
    order_part = extract_clause(query, "ORDER BY", ["LIMIT", "OFFSET"])
    if order_part:
        order_clauses = []
        for part in order_part.split(','):
            part = part.strip()
            tokens = part.split()
            col = tokens[0]
            desc = len(tokens) > 1 and tokens[1].upper() == "DESC"
            order_clauses.append((col, desc))
            
        def sort_key(row):
            keys = []
            for col, desc in order_clauses:
                val = row.get(col)
                # None handling: None values should be sorted last (or first? prompt says: None 排在非空值之后)
                # So if val is None, use a flag or special sorting. Python comparison: None cannot be compared easily.
                is_none = (val is None)
                keys.append((is_none, val))
            return keys
        
        # Custom sort supporting None last
        # We can simulate multi-column sort by sorting multiple times or custom key
        try:
            # Python's built-in sort: None is not comparable with int/str in py3.
            # We can convert keys to a tuple where None is handled.
            def cmp_key(row):
                res = []
                for col, desc in order_clauses:
                    val = row.get(col)
                    if val is None:
                        # Represent None as larger than anything if ascending, or handle via key
                        res.append((1, None))
                    else:
                        res.append((0, val))
                return res
            
            # Since DESC reverses, let's build standard comparable
            current_rows.sort(key=lambda r: tuple((1, "") if r.get(c) is None else (0, r.get(c)) for c, d in order_clauses), reverse=False)
            # Actually proper multi-column sorting with DESC:
            for col, desc in reversed(order_clauses):
                current_rows.sort(key=lambda r: (r.get(col) is None, r.get(col) if r.get(col) is not None else 0), reverse=desc)
        except Exception:
            pass

    # OFFSET & LIMIT
    offset_part = extract_clause(query, "OFFSET", ["LIMIT"])
    limit_part = extract_clause(query, "LIMIT", [])
    
    # If LIMIT was before OFFSET in query text
    if not limit_part:
        limit_idx = find_keyword(query, "LIMIT")
        offset_idx = find_keyword(query, "OFFSET")
        if limit_idx != -1 and offset_idx != -1 and limit_idx < offset_idx:
            lim_sub = query[limit_idx+5:offset_idx].strip()
            limit_part = lim_sub
            off_sub = query[offset_idx+6:].strip()
            offset_part = off_sub

    offset_val = int(offset_part) if offset_part else 0
    limit_val = int(limit_part) if limit_part else None

    if offset_val:
        current_rows = current_rows[offset_val:]
    if limit_val is not None:
        current_rows = current_rows[:limit_val]

    return current_rows

# Helper functions for expressions, aggregates, and where clauses

def parse_select_cols(select_part: str) -> list[dict[str, str]]:
    if select_part.upper().startswith("DISTINCT "):
        select_part = select_part[9:].strip()
    
    parts = []
    # Split by comma, respecting parentheses
    current = ""
    paren = 0
    for char in select_part:
        if char == '(' :
            paren += 1
            current += char
        elif char == ')':
            paren -= 1
            current += char
        elif char == ',' and paren == 0:
            parts.append(current.strip())
            current = ""
        else:
            current += char
    if current.strip():
        parts.append(current.strip())
        
    cols = []
    for p in parts:
        # Check for AS alias
        match = re.search(r'\s+AS\s+([a-zA-Z_]\w*)$', p, re.IGNORECASE)
        if match:
            alias = match.group(1)
            expr = p[:match.start()].strip()
        else:
            # check space alias without AS
            tokens = p.split()
            if len(tokens) > 1 and tokens[-1].upper() not in ["COUNT", "SUM", "AVG", "MIN", "MAX"]:
                alias = tokens[-1]
                expr = " ".join(tokens[:-1])
            else:
                alias = p
                expr = p
        cols.append({'expr': expr, 'alias': alias})
    return cols

def has_agg(expr: str) -> bool:
    upper = expr.upper()
    return any(fn in upper for fn in ["COUNT(", "SUM(", "AVG(", "MIN(", "MAX("])

def evaluate_expr_val(expr: str, row: dict[str, Any]) -> Any:
    expr = expr.strip()
    if expr == '*':
        return '*'
    if (expr.startswith("'") and expr.endswith("'")) or (expr.startswith('"') and expr.endswith('"')):
        return expr[1:-1]
    try:
        if '.' in expr or expr.isdigit() or (expr.startswith('-') and expr[1:].isdigit()):
            if '.' in expr:
                return float(expr) if '.' in expr and expr.count('.') == 1 else int(expr)
    except Exception:
        pass
    if expr.isdigit():
        return int(expr)
    try:
        return float(expr)
    except Exception:
        pass
    
    # Column lookup
    if expr in row:
        return row[expr]
    # Try case-insensitive or stripped
    for k, v in row.items():
        if k.lower() == expr.lower() or k.endswith('.' + expr.lower()):
            return v
    return None

def evaluate_group_aggs(select_cols: list[dict], g_rows: list[dict], row_out: dict) -> dict[str, Any]:
    # First evaluate group cols / non-aggs if any
    for sc in select_cols:
        expr = sc['expr']
        alias = sc['alias']
        upper = expr.upper()
        if not has_agg(expr):
            if g_rows:
                row_out[alias] = evaluate_expr_val(expr, g_rows[0])
            else:
                row_out[alias] = None
        else:
            # Evaluate aggregate
            if "COUNT(*)" in upper:
                row_out[alias] = len(g_rows)
            elif "COUNT(" in upper:
                m = re.search(r'COUNT\((.*?)\)', expr, re.IGNORECASE)
                col = m.group(1).strip()
                cnt = 0
                for r in g_rows:
                    if evaluate_expr_val(col, r) is not None:
                        cnt += 1
                row_out[alias] = cnt
            elif "SUM(" in upper:
                m = re.search(r'SUM\((.*?)\)', expr, re.IGNORECASE)
                col = m.group(1).strip()
                total = 0
                valid = False
                for r in g_rows:
                    v = evaluate_expr_val(col, r)
                    if v is not None:
                        total += v
                        valid = True
                row_out[alias] = total if valid else None
            elif "AVG(" in upper:
                m = re.search(r'AVG\((.*?)\)', expr, re.IGNORECASE)
                col = m.group(1).strip()
                total = 0
                cnt = 0
                for r in g_rows:
                    v = evaluate_expr_val(col, r)
                    if v is not None:
                        total += v
                        cnt += 1
                row_out[alias] = (total / cnt) if cnt > 0 else None
            elif "MIN(" in upper:
                m = re.search(r'MIN\((.*?)\)', expr, re.IGNORECASE)
                col = m.group(1).strip()
                vals = [evaluate_expr_val(col, r) for r in g_rows]
                vals = [v for v in vals if v is not None]
                row_out[alias] = min(vals) if vals else None
            elif "MAX(" in upper:
                m = re.search(r'MAX\((.*?)\)', expr, re.IGNORECASE)
                col = m.group(1).strip()
                vals = [evaluate_expr_val(col, r) for r in g_rows]
                vals = [v for v in vals if v is not None]
                row_out[alias] = max(vals) if vals else None
    return row_out

def evaluate_where(where_clause: str, row: dict[str, Any]) -> bool:
    # Simple recursive descent or token evaluation for logical expression (OR, AND, NOT, comparisons)
    # Let's tokenize and parse
    tokens = tokenize(where_clause)
    
    def parse_or(tokens, idx):
        left, idx = parse_and(tokens, idx)
        while idx < len(tokens) and tokens[idx].upper() == 'OR':
            idx += 1
            right, idx = parse_and(tokens, idx)
            left = bool(left) or bool(right)
        return left, idx

    def parse_and(tokens, idx):
        left, idx = parse_not(tokens, idx)
        while idx < len(tokens) and tokens[idx].upper() == 'AND':
            idx += 1
            right, idx = parse_not(tokens, idx)
            left = bool(left) and bool(right)
        return left, idx

    def parse_not(tokens, idx):
        if idx < len(tokens) and tokens[idx].upper() == 'NOT':
            idx += 1
            val, idx = parse_not(tokens, idx)
            return not bool(val), idx
        return parse_comparison(tokens, idx)

    def parse_comparison(tokens, idx):
        if idx < len(tokens) and tokens[idx] == '(':
            idx += 1
            val, idx = parse_or(tokens, idx)
            if idx < len(tokens) and tokens[idx] == ')':
                idx += 1
            return val, idx
            
        # Parse expression like col OP val or col IS NULL, etc.
        # Collect tokens until next logical operator or closing paren
        expr_tokens = []
        paren_depth = 0
        while idx < len(tokens):
            t = tokens[idx]
            if t == '(' :
                paren_depth += 1
            elif t == ')':
                if paren_depth == 0:
                    break
                paren_depth -= 1
            elif paren_depth == 0 and t.upper() in ('AND', 'OR'):
                break
            expr_tokens.append(t)
            idx += 1
            
        res = evaluate_single_predicate(expr_tokens, row)
        return res, idx

    try:
        val, _ = parse_or(tokens, 0)
        return bool(val)
    except Exception:
        return False

def evaluate_single_predicate(tokens: list[str], row: dict[str, Any]) -> bool:
    if not tokens:
        return False
    str_expr = " ".join(tokens)
    
    # IS NULL / IS NOT NULL
    upper = str_expr.upper()
    if " IS NOT NULL" in upper:
        col = str_expr[:upper.index(" IS NOT NULL")].strip()
        return evaluate_expr_val(col, row) is not None
    if " IS NULL" in upper:
        col = str_expr[:upper.index(" IS NULL")].strip()
        return evaluate_expr_val(col, row) is None
        
    # IN (...)
    in_match = re.search(r'(.+?)\s+IN\s*\((.*?)\)', str_expr, re.IGNORECASE)
    if in_match:
        col = in_match.group(1).strip()
        val_list_str = in_match.group(2)
        vals = [evaluate_expr_val(v.strip(), row) for v in val_list_str.split(',')]
        val = evaluate_expr_val(col, row)
        if val is None:
            return False
        return val in vals

    # LIKE
    like_match = re.search(r'(.+?)\s+LIKE\s+[\'"]([^\'"]*)[\'"]', str_expr, re.IGNORECASE)
    if like_match:
        col = like_match.group(1).strip()
        pattern = like_match.group(2)
        val = evaluate_expr_val(col, row)
        if not isinstance(val, str):
            return False
        # Convert SQL LIKE pattern to regex
        # % -> .*, _ -> .
        rx = "^" + pattern.replace("%", ".*").replace("_", ".") + "$"
        return bool(re.match(rx, val))

    # Comparisons: =, !=, <>, <, <=, >, >=
    for op in ['>=', '<=', '<>', '!=', '=', '<', '>']:
        if op in tokens:
            op_idx = tokens.index(op)
            left_str = " ".join(tokens[:op_idx])
            right_str = " ".join(tokens[op_idx+1:])
            v1 = evaluate_expr_val(left_str, row)
            v2 = evaluate_expr_val(right_str, row)
            
            if v1 is None or v2 is None:
                return False
                
            if op == '=':
                return v1 == v2
            elif op in ('!=', '<>'):
                return v1 != v2
            elif op == '<':
                return v1 < v2
            elif op == '<=':
                return v1 <= v2
            elif op == '>':
                return v1 > v2
            elif op == '>=':
                return v1 >= v2

    return False
