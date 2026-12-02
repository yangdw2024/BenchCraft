from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple, Union


class TypeInferenceError(Exception):
    code: str

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


# ============================================================================
# Lexer & S-expression Parser
# ============================================================================

RESERVED_KEYWORDS = frozenset({"fun", "app", "let", "letrec", "if", "match"})
RESERVED_LITERALS = frozenset({"true", "false"})


@dataclass(frozen=True)
class Token:
    kind: str  # 'LPAREN', 'RPAREN', 'INT', 'BOOL', 'STR', 'SYM'
    value: Union[str, int, bool]


def tokenize(source: str) -> List[Token]:
    tokens: List[Token] = []
    n = len(source)
    i = 0

    while i < n:
        ch = source[i]
        if ch in (" ", "\t", "\r", "\n"):
            i += 1
            continue
        if ch == ";":
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "(":
            tokens.append(Token("LPAREN", "("))
            i += 1
            continue
        if ch == ")":
            tokens.append(Token("RPAREN", ")"))
            i += 1
            continue
        if ch == '"':
            i += 1
            chars: List[str] = []
            closed = False
            while i < n:
                c = source[i]
                if c == '"':
                    i += 1
                    closed = True
                    break
                if c == "\n" or c == "\r":
                    raise TypeInferenceError("SYNTAX_ERROR", "Unterminated string literal")
                if c == "\\":
                    i += 1
                    if i >= n:
                        raise TypeInferenceError("SYNTAX_ERROR", "Trailing backslash in string")
                    esc = source[i]
                    if esc == '"':
                        chars.append('"')
                    elif esc == "\\":
                        chars.append("\\")
                    elif esc == "n":
                        chars.append("\n")
                    elif esc == "t":
                        chars.append("\t")
                    else:
                        raise TypeInferenceError("SYNTAX_ERROR", f"Invalid string escape \\{esc}")
                    i += 1
                else:
                    chars.append(c)
                    i += 1
            if not closed:
                raise TypeInferenceError("SYNTAX_ERROR", "Unterminated string literal")
            if i < n and source[i] not in (" ", "\t", "\r", "\n", "(", ")", ";"):
                raise TypeInferenceError("SYNTAX_ERROR", "Invalid token immediately after string")
            tokens.append(Token("STR", "".join(chars)))
            continue

        start = i
        while i < n and source[i] not in (" ", "\t", "\r", "\n", "(", ")", ";", '"'):
            i += 1
        raw = source[start:i]
        if raw == "true":
            tokens.append(Token("BOOL", True))
        elif raw == "false":
            tokens.append(Token("BOOL", False))
        elif _is_int_token(raw):
            tokens.append(Token("INT", int(raw)))
        elif _starts_like_invalid_number(raw):
            raise TypeInferenceError("SYNTAX_ERROR", f"Invalid numeric literal: {raw}")
        else:
            tokens.append(Token("SYM", raw))

    return tokens


def _is_int_token(raw: str) -> bool:
    if not raw:
        return False
    if raw[0] == "-":
        return len(raw) > 1 and raw[1:].isdigit()
    return raw.isdigit()


def _starts_like_invalid_number(raw: str) -> bool:
    if not raw:
        return False
    if raw[0].isdigit():
        return True
    if raw[0] == "-" and len(raw) > 1 and (raw[1].isdigit() or raw[1] == "."):
        return True
    if raw[0] == "+" and len(raw) > 1 and raw[1].isdigit():
        return True
    return False


SExp = Union[Token, List["SExp"]]


def parse_sexp(tokens: Sequence[Token]) -> SExp:
    if not tokens:
        raise TypeInferenceError("SYNTAX_ERROR", "Empty input")

    pos = 0
    n = len(tokens)

    def read_one() -> SExp:
        nonlocal pos
        if pos >= n:
            raise TypeInferenceError("SYNTAX_ERROR", "Unexpected end of input")
        tok = tokens[pos]
        if tok.kind == "RPAREN":
            raise TypeInferenceError("SYNTAX_ERROR", "Unexpected ')'")
        if tok.kind == "LPAREN":
            pos += 1
            items: List[SExp] = []
            while pos < n and tokens[pos].kind != "RPAREN":
                items.append(read_one())
            if pos >= n:
                raise TypeInferenceError("SYNTAX_ERROR", "Unclosed '('")
            pos += 1  # consume ')'
            return items
        pos += 1
        return tok

    expr = read_one()
    if pos != n:
        raise TypeInferenceError("SYNTAX_ERROR", "Trailing tokens after expression")
    return expr


# ============================================================================
# AST Nodes & Parser
# ============================================================================


@dataclass(frozen=True)
class IntLit:
    value: int


@dataclass(frozen=True)
class BoolLit:
    value: bool


@dataclass(frozen=True)
class StrLit:
    value: str


@dataclass(frozen=True)
class Var:
    name: str


@dataclass(frozen=True)
class Fun:
    param: str
    body: "Expr"


@dataclass(frozen=True)
class App:
    fn: "Expr"
    arg: "Expr"


@dataclass(frozen=True)
class Let:
    name: str
    value: "Expr"
    body: "Expr"


@dataclass(frozen=True)
class LetRec:
    name: str
    value: "Expr"
    body: "Expr"


@dataclass(frozen=True)
class If:
    cond: "Expr"
    then_branch: "Expr"
    else_branch: "Expr"


@dataclass(frozen=True)
class MatchBranch:
    ctor: str  # 'none', 'some', 'nil', 'cons'
    vars: Tuple[str, ...]
    body: "Expr"


@dataclass(frozen=True)
class Match:
    scrutinee: "Expr"
    branches: Tuple[MatchBranch, ...]


Expr = Union[IntLit, BoolLit, StrLit, Var, Fun, App, Let, LetRec, If, Match]


def _expect_identifier(sexp: SExp, allow_ctor_names: bool = True) -> str:
    if not isinstance(sexp, Token) or sexp.kind != "SYM":
        raise TypeInferenceError("SYNTAX_ERROR", "Expected identifier")
    name = str(sexp.value)
    if name in RESERVED_KEYWORDS or name in RESERVED_LITERALS:
        raise TypeInferenceError("SYNTAX_ERROR", f"Reserved keyword cannot be identifier: {name}")
    if not allow_ctor_names and name in ("none", "some", "nil", "cons"):
        raise TypeInferenceError("SYNTAX_ERROR", f"Constructor name not allowed here: {name}")
    return name


def parse_expr(sexp: SExp) -> Expr:
    if isinstance(sexp, Token):
        if sexp.kind == "INT":
            return IntLit(int(sexp.value))
        if sexp.kind == "BOOL":
            return BoolLit(bool(sexp.value))
        if sexp.kind == "STR":
            return StrLit(str(sexp.value))
        if sexp.kind == "SYM":
            name = str(sexp.value)
            if name in RESERVED_KEYWORDS:
                raise TypeInferenceError("SYNTAX_ERROR", f"Unexpected keyword '{name}'")
            return Var(name)
        raise TypeInferenceError("SYNTAX_ERROR", f"Unexpected token {sexp}")

    # List S-expression
    if len(sexp) == 0:
        raise TypeInferenceError("SYNTAX_ERROR", "Empty list expression '()'")

    head = sexp[0]
    if isinstance(head, Token) and head.kind == "SYM":
        kw = str(head.value)
        if kw == "fun":
            if len(sexp) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "fun expects (fun (params...) body)")
            raw_params = sexp[1]
            if not isinstance(raw_params, list) or len(raw_params) == 0:
                raise TypeInferenceError("SYNTAX_ERROR", "fun requires non-empty parameter list")
            params: List[str] = []
            seen: Set[str] = set()
            for p in raw_params:
                pname = _expect_identifier(p)
                if pname in seen:
                    raise TypeInferenceError("SYNTAX_ERROR", f"Duplicate parameter '{pname}' in fun")
                seen.add(pname)
                params.append(pname)
            body = parse_expr(sexp[2])
            for pname in reversed(params):
                body = Fun(pname, body)
            return body

        if kw == "app":
            if len(sexp) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "app expects exactly 2 arguments: (app f arg)")
            fn_expr = parse_expr(sexp[1])
            arg_expr = parse_expr(sexp[2])
            return App(fn_expr, arg_expr)

        if kw == "let":
            if len(sexp) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "let expects (let (x e1) e2)")
            binding = sexp[1]
            if not isinstance(binding, list) or len(binding) != 2:
                raise TypeInferenceError("SYNTAX_ERROR", "let binding must be (x e1)")
            bname = _expect_identifier(binding[0])
            val_expr = parse_expr(binding[1])
            body_expr = parse_expr(sexp[2])
            return Let(bname, val_expr, body_expr)

        if kw == "letrec":
            if len(sexp) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "letrec expects (letrec (f e1) e2)")
            binding = sexp[1]
            if not isinstance(binding, list) or len(binding) != 2:
                raise TypeInferenceError("SYNTAX_ERROR", "letrec binding must be (f e1)")
            bname = _expect_identifier(binding[0])
            val_expr = parse_expr(binding[1])
            body_expr = parse_expr(sexp[2])
            return LetRec(bname, val_expr, body_expr)

        if kw == "if":
            if len(sexp) != 4:
                raise TypeInferenceError("SYNTAX_ERROR", "if expects (if cond then else)")
            return If(parse_expr(sexp[1]), parse_expr(sexp[2]), parse_expr(sexp[3]))

        if kw == "match":
            if len(sexp) < 3:
                raise TypeInferenceError("SYNTAX_ERROR", "match expects (match expr branch1 ...)")
            scrutinee = parse_expr(sexp[1])
            branches: List[MatchBranch] = []
            seen_ctors: Set[str] = set()
            for raw_br in sexp[2:]:
                br = _parse_match_branch(raw_br)
                if br.ctor in seen_ctors:
                    raise TypeInferenceError("SYNTAX_ERROR", f"Duplicate match branch '{br.ctor}'")
                seen_ctors.add(br.ctor)
                branches.append(br)
            return Match(scrutinee, tuple(branches))

    # Multi-argument function application sugar: (f a1 a2 ...)
    if len(sexp) < 2:
        raise TypeInferenceError("SYNTAX_ERROR", "Application requires at least 1 argument")
    cur = parse_expr(sexp[0])
    for arg_sexp in sexp[1:]:
        cur = App(cur, parse_expr(arg_sexp))
    return cur


def _parse_match_branch(raw_br: SExp) -> MatchBranch:
    if not isinstance(raw_br, list) or len(raw_br) != 2:
        raise TypeInferenceError("SYNTAX_ERROR", "Match branch must have form (pattern body)")
    pat, body_sexp = raw_br[0], raw_br[1]

    if isinstance(pat, Token) and pat.kind == "SYM":
        cname = str(pat.value)
        if cname in ("none", "nil"):
            return MatchBranch(cname, (), parse_expr(body_sexp))
        raise TypeInferenceError("SYNTAX_ERROR", f"Invalid pattern '{cname}' in match")

    if isinstance(pat, list) and len(pat) >= 1 and isinstance(pat[0], Token) and pat[0].kind == "SYM":
        cname = str(pat[0].value)
        if cname == "some":
            if len(pat) != 2:
                raise TypeInferenceError("SYNTAX_ERROR", "Pattern 'some' expects 1 variable: (some x)")
            v = _expect_identifier(pat[1])
            return MatchBranch("some", (v,), parse_expr(body_sexp))
        if cname == "cons":
            if len(pat) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "Pattern 'cons' expects 2 variables: (cons h t)")
            h = _expect_identifier(pat[1])
            t = _expect_identifier(pat[2])
            if h == t:
                raise TypeInferenceError("SYNTAX_ERROR", "Variables in (cons h t) must be distinct")
            return MatchBranch("cons", (h, t), parse_expr(body_sexp))
        raise TypeInferenceError("SYNTAX_ERROR", f"Unknown constructor '{cname}' in match pattern")

    raise TypeInferenceError("SYNTAX_ERROR", "Invalid pattern in match branch")


# ============================================================================
# Types, Schemes, Substitutions & Algorithm W
# ============================================================================


@dataclass(frozen=True)
class TVar:
    name: str


@dataclass(frozen=True)
class TCon:
    name: str
    args: Tuple["Type", ...] = ()


Type = Union[TVar, TCon]

T_INT = TCon("Int")
T_BOOL = TCon("Bool")
T_STR = TCon("Str")


def t_arrow(left: Type, right: Type) -> TCon:
    return TCon("->", (left, right))


def t_list(elem: Type) -> TCon:
    return TCon("List", (elem,))


def t_option(elem: Type) -> TCon:
    return TCon("Option", (elem,))


def t_pair(first: Type, second: Type) -> TCon:
    return TCon("Pair", (first, second))


@dataclass(frozen=True)
class Scheme:
    vars: Tuple[str, ...]
    type: Type


Subst = Dict[str, Type]
TypeEnv = Dict[str, Scheme]


class FreshSupply:
    def __init__(self) -> None:
        self._counter = 0

    def fresh(self) -> TVar:
        name = f"~v{self._counter}"
        self._counter += 1
        return TVar(name)


def apply_type(subst: Subst, t: Type) -> Type:
    if not subst:
        return t
    if isinstance(t, TVar):
        if t.name in subst:
            resolved = subst[t.name]
            if resolved != t:
                return apply_type(subst, resolved)
        return t
    if isinstance(t, TCon):
        if not t.args:
            return t
        return TCon(t.name, tuple(apply_type(subst, a) for a in t.args))
    raise AssertionError(f"Unreachable type: {t}")


def apply_scheme(subst: Subst, scheme: Scheme) -> Scheme:
    if not subst:
        return scheme
    restricted = {k: v for k, v in subst.items() if k not in scheme.vars}
    return Scheme(scheme.vars, apply_type(restricted, scheme.type))


def apply_env(subst: Subst, env: TypeEnv) -> TypeEnv:
    if not subst:
        return env
    return {k: apply_scheme(subst, sc) for k, sc in env.items()}


def compose_subst(s2: Subst, s1: Subst) -> Subst:
    """Return substitution equivalent to applying s1 first, then s2."""
    if not s2:
        return dict(s1)
    if not s1:
        return dict(s2)
    out: Subst = {k: apply_type(s2, v) for k, v in s1.items()}
    for k, v in s2.items():
        if k not in out:
            out[k] = v
    return out


def ftv_type(t: Type) -> Set[str]:
    if isinstance(t, TVar):
        return {t.name}
    out: Set[str] = set()
    for arg in t.args:
        out.update(ftv_type(arg))
    return out


def ftv_scheme(scheme: Scheme) -> Set[str]:
    return ftv_type(scheme.type) - set(scheme.vars)


def ftv_env(env: TypeEnv) -> Set[str]:
    out: Set[str] = set()
    for sc in env.values():
        out.update(ftv_scheme(sc))
    return out


def generalize(env: TypeEnv, t: Type) -> Scheme:
    env_vars = ftv_env(env)
    ordered_vars: List[str] = []
    seen: Set[str] = set()
    for v in _ordered_ftv(t):
        if v not in env_vars and v not in seen:
            seen.add(v)
            ordered_vars.append(v)
    return Scheme(tuple(ordered_vars), t)


def instantiate(scheme: Scheme, supply: FreshSupply) -> Type:
    if not scheme.vars:
        return scheme.type
    mapping: Subst = {v: supply.fresh() for v in scheme.vars}
    return apply_type(mapping, scheme.type)


def unify(t1: Type, t2: Type) -> Subst:
    if isinstance(t1, TVar) and isinstance(t2, TVar) and t1.name == t2.name:
        return {}
    if isinstance(t1, TVar):
        return _bind_var(t1.name, t2)
    if isinstance(t2, TVar):
        return _bind_var(t2.name, t1)
    if isinstance(t1, TCon) and isinstance(t2, TCon):
        if t1.name != t2.name or len(t1.args) != len(t2.args):
            raise TypeInferenceError(
                "UNIFICATION_MISMATCH",
                f"Cannot unify {format_type_raw(t1)} with {format_type_raw(t2)}",
            )
        subst: Subst = {}
        for a1, a2 in zip(t1.args, t2.args):
            s = unify(apply_type(subst, a1), apply_type(subst, a2))
            subst = compose_subst(s, subst)
        return subst
    raise AssertionError("Unreachable unify case")


def _bind_var(var_name: str, t: Type) -> Subst:
    if isinstance(t, TVar) and t.name == var_name:
        return {}
    if var_name in ftv_type(t):
        raise TypeInferenceError("OCCURS_CHECK", f"Infinite type: {var_name} occurs in {format_type_raw(t)}")
    return {var_name: t}


def default_builtins() -> TypeEnv:
    a = TVar("a")
    b = TVar("b")
    int_binop = Scheme((), t_arrow(T_INT, t_arrow(T_INT, T_INT)))
    return {
        "+": int_binop,
        "-": int_binop,
        "*": int_binop,
        "==": Scheme(("a",), t_arrow(a, t_arrow(a, T_BOOL))),
        "<": Scheme((), t_arrow(T_INT, t_arrow(T_INT, T_BOOL))),
        "not": Scheme((), t_arrow(T_BOOL, T_BOOL)),
        "pair": Scheme(("a", "b"), t_arrow(a, t_arrow(b, t_pair(a, b)))),
        "fst": Scheme(("a", "b"), t_arrow(t_pair(a, b), a)),
        "snd": Scheme(("a", "b"), t_arrow(t_pair(a, b), b)),
        "nil": Scheme(("a",), t_list(a)),
        "cons": Scheme(("a",), t_arrow(a, t_arrow(t_list(a), t_list(a)))),
        "none": Scheme(("a",), t_option(a)),
        "some": Scheme(("a",), t_arrow(a, t_option(a))),
    }


def algorithm_w(env: TypeEnv, expr: Expr, supply: FreshSupply) -> Tuple[Subst, Type]:
    if isinstance(expr, IntLit):
        return {}, T_INT

    if isinstance(expr, BoolLit):
        return {}, T_BOOL

    if isinstance(expr, StrLit):
        return {}, T_STR

    if isinstance(expr, Var):
        scheme = env.get(expr.name)
        if scheme is None:
            raise TypeInferenceError("UNBOUND_VAR", f"Unbound variable '{expr.name}'")
        return {}, instantiate(scheme, supply)

    if isinstance(expr, Fun):
        tv = supply.fresh()
        new_env = dict(env)
        new_env[expr.param] = Scheme((), tv)
        s1, t1 = algorithm_w(new_env, expr.body, supply)
        return s1, t_arrow(apply_type(s1, tv), t1)

    if isinstance(expr, App):
        tv = supply.fresh()
        s1, t1 = algorithm_w(env, expr.fn, supply)
        s2, t2 = algorithm_w(apply_env(s1, env), expr.arg, supply)
        s3 = unify(apply_type(s2, t1), t_arrow(t2, tv))
        s = compose_subst(s3, compose_subst(s2, s1))
        return s, apply_type(s3, tv)

    if isinstance(expr, Let):
        s1, t1 = algorithm_w(env, expr.value, supply)
        env1 = apply_env(s1, env)
        poly_scheme = generalize(env1, t1)
        env2 = dict(env1)
        env2[expr.name] = poly_scheme
        s2, t2 = algorithm_w(env2, expr.body, supply)
        return compose_subst(s2, s1), t2

    if isinstance(expr, LetRec):
        tv = supply.fresh()
        env_rec = dict(env)
        env_rec[expr.name] = Scheme((), tv)
        s1, t1 = algorithm_w(env_rec, expr.value, supply)
        s2 = unify(apply_type(s1, tv), t1)
        s12 = compose_subst(s2, s1)
        resolved_fn_type = apply_type(s12, tv)
        outer_env_applied = apply_env(s12, env)
        poly_scheme = generalize(outer_env_applied, resolved_fn_type)
        env_body = dict(outer_env_applied)
        env_body[expr.name] = poly_scheme
        s3, t3 = algorithm_w(env_body, expr.body, supply)
        return compose_subst(s3, s12), t3

    if isinstance(expr, If):
        s1, t_cond = algorithm_w(env, expr.cond, supply)
        s_cond = unify(t_cond, T_BOOL)
        s = compose_subst(s_cond, s1)

        s2, t_then = algorithm_w(apply_env(s, env), expr.then_branch, supply)
        s = compose_subst(s2, s)

        s3, t_else = algorithm_w(apply_env(s, env), expr.else_branch, supply)
        s = compose_subst(s3, s)

        s_br = unify(apply_type(s3, t_then), t_else)
        s = compose_subst(s_br, s)
        return s, apply_type(s_br, t_else)

    if isinstance(expr, Match):
        return _infer_match(env, expr, supply)

    raise AssertionError(f"Unhandled AST node: {expr}")


def _infer_match(env: TypeEnv, expr: Match, supply: FreshSupply) -> Tuple[Subst, Type]:
    ctors = {b.ctor for b in expr.branches}
    has_option = bool(ctors & {"none", "some"})
    has_list = bool(ctors & {"nil", "cons"})

    if has_option and has_list:
        raise TypeInferenceError("UNIFICATION_MISMATCH", "Cannot mix Option and List patterns in match")

    s, t_scrut = algorithm_w(env, expr.scrutinee, supply)
    elem_tv = supply.fresh()

    if has_option:
        expected_adt = t_option(elem_tv)
        s_adt = unify(t_scrut, expected_adt)
        s = compose_subst(s_adt, s)
        if ctors != {"none", "some"}:
            raise TypeInferenceError("NON_EXHAUSTIVE_MATCH", "Non-exhaustive Option match")
    elif has_list:
        expected_adt = t_list(elem_tv)
        s_adt = unify(t_scrut, expected_adt)
        s = compose_subst(s_adt, s)
        if ctors != {"nil", "cons"}:
            raise TypeInferenceError("NON_EXHAUSTIVE_MATCH", "Non-exhaustive List match")
    else:
        raise TypeInferenceError("SYNTAX_ERROR", "Empty or invalid match branches")

    ret_tv: Optional[Type] = None
    for br in expr.branches:
        cur_env = dict(apply_env(s, env))
        cur_elem = apply_type(s, elem_tv)
        if br.ctor == "none" or br.ctor == "nil":
            pass
        elif br.ctor == "some":
            cur_env[br.vars[0]] = Scheme((), cur_elem)
        elif br.ctor == "cons":
            cur_env[br.vars[0]] = Scheme((), cur_elem)
            cur_env[br.vars[1]] = Scheme((), t_list(cur_elem))
        else:
            raise AssertionError(f"Unexpected ctor: {br.ctor}")

        s_br, t_br = algorithm_w(cur_env, br.body, supply)
        s = compose_subst(s_br, s)
        if ret_tv is None:
            ret_tv = t_br
        else:
            s_u = unify(apply_type(s_br, ret_tv), t_br)
            s = compose_subst(s_u, s)
            ret_tv = apply_type(s_u, t_br)

    assert ret_tv is not None
    return s, apply_type(s, ret_tv)


# ============================================================================
# Canonical Alpha-Normalization & Formatting
# ============================================================================


def _ordered_ftv(t: Type) -> List[str]:
    order: List[str] = []
    seen: Set[str] = set()

    def visit(node: Type) -> None:
        if isinstance(node, TVar):
            if node.name not in seen:
                seen.add(node.name)
                order.append(node.name)
            return
        for arg in node.args:
            visit(arg)

    visit(t)
    return order


def _canonical_var_name(index: int) -> str:
    if index < 26:
        return chr(ord("a") + index)
    return f"t{index - 26}"


def format_type_raw(t: Type) -> str:
    if isinstance(t, TVar):
        return t.name
    if t.name == "->":
        left, right = t.args
        left_s = f"({format_type_raw(left)})" if isinstance(left, TCon) and left.name == "->" else format_type_raw(left)
        return f"{left_s} -> {format_type_raw(right)}"
    if not t.args:
        return t.name
    args_s = ", ".join(format_type_raw(a) for a in t.args)
    return f"{t.name}[{args_s}]"


def normalize_and_format(t: Type) -> str:
    raw_vars = _ordered_ftv(t)
    if not raw_vars:
        return format_type_raw(t)
    renaming: Subst = {old: TVar(_canonical_var_name(idx)) for idx, old in enumerate(raw_vars)}
    normalized = apply_type(renaming, t)
    canonical_names = [_canonical_var_name(idx) for idx in range(len(raw_vars))]
    return f"forall {' '.join(canonical_names)}. {format_type_raw(normalized)}"


# ============================================================================
# Public Entry Point
# ============================================================================


def infer(source: str) -> str:
    if not isinstance(source, str):
        raise TypeInferenceError("SYNTAX_ERROR", "Source must be a string")
    tokens = tokenize(source)
    sexp = parse_sexp(tokens)
    ast = parse_expr(sexp)
    supply = FreshSupply()
    env = default_builtins()
    subst, inferred_type = algorithm_w(env, ast, supply)
    final_type = apply_type(subst, inferred_type)
    return normalize_and_format(final_type)
