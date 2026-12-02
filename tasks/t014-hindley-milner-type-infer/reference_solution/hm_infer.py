"""Zero-dependency Hindley-Milner (Algorithm W) type inference engine."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

VALID_ERROR_CODES = frozenset(
    {
        "SYNTAX_ERROR",
        "UNBOUND_VAR",
        "UNIFICATION_MISMATCH",
        "OCCURS_CHECK",
        "NON_EXHAUSTIVE_MATCH",
    }
)

RESERVED_KEYWORDS = frozenset(
    {"fun", "app", "let", "letrec", "if", "match", "true", "false"}
)

_INT_RE = re.compile(r"^-?\d+$")


class TypeInferenceError(Exception):
    """Structured error raised during lexing, parsing, or Hindley-Milner inference."""

    def __init__(self, code: str, message: str = "") -> None:
        if code not in VALID_ERROR_CODES:
            raise ValueError(f"Unknown TypeInferenceError code: {code!r}")
        self.code = code
        super().__init__(f"{code}: {message}" if message else code)


# ---------------------------------------------------------------------------
# AST Definitions
# ---------------------------------------------------------------------------

class Expr:
    pass


@dataclass(frozen=True)
class IntLit(Expr):
    value: int


@dataclass(frozen=True)
class BoolLit(Expr):
    value: bool


@dataclass(frozen=True)
class StrLit(Expr):
    value: str


@dataclass(frozen=True)
class Var(Expr):
    name: str


@dataclass(frozen=True)
class Fun(Expr):
    param: str
    body: Expr


@dataclass(frozen=True)
class App(Expr):
    func: Expr
    arg: Expr


@dataclass(frozen=True)
class Let(Expr):
    name: str
    value: Expr
    body: Expr


@dataclass(frozen=True)
class LetRec(Expr):
    name: str
    value: Expr
    body: Expr


@dataclass(frozen=True)
class If(Expr):
    cond: Expr
    then_branch: Expr
    else_branch: Expr


@dataclass(frozen=True)
class MatchBranch:
    tag: str  # "some", "none", "cons", "nil"
    binders: tuple[str, ...]
    body: Expr


@dataclass(frozen=True)
class Match(Expr):
    scrutinee: Expr
    adt: str  # "Option" or "List"
    branches: tuple[MatchBranch, ...]


# ---------------------------------------------------------------------------
# Tokenizer & S-expression Parser
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _Token:
    kind: str  # "LPAREN", "RPAREN", "STRING", "ATOM"
    value: str


def _tokenize(source: str) -> list[_Token]:
    if not isinstance(source, str):
        raise TypeInferenceError("SYNTAX_ERROR", "source must be a string")
    tokens: list[_Token] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        if ch.isspace():
            i += 1
            continue
        if ch == ";":
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "(":
            tokens.append(_Token("LPAREN", "("))
            i += 1
            continue
        if ch == ")":
            tokens.append(_Token("RPAREN", ")"))
            i += 1
            continue
        if ch == '"':
            i += 1
            chars: list[str] = []
            closed = False
            while i < n:
                c = source[i]
                if c == '"':
                    i += 1
                    closed = True
                    break
                if c == "\\":
                    i += 1
                    if i >= n:
                        raise TypeInferenceError("SYNTAX_ERROR", "Unterminated escape in string")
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
                        raise TypeInferenceError("SYNTAX_ERROR", f"Invalid string escape: \\{esc}")
                    i += 1
                    continue
                chars.append(c)
                i += 1
            if not closed:
                raise TypeInferenceError("SYNTAX_ERROR", "Unterminated string literal")
            tokens.append(_Token("STRING", "".join(chars)))
            continue

        # Atom
        start = i
        while i < n and not source[i].isspace() and source[i] not in '();"':
            i += 1
        tokens.append(_Token("ATOM", source[start:i]))
    return tokens


def _parse_sexpr(tokens: list[_Token], pos: int) -> tuple[Any, int]:
    if pos >= len(tokens):
        raise TypeInferenceError("SYNTAX_ERROR", "Unexpected end of input")
    tok = tokens[pos]
    if tok.kind == "RPAREN":
        raise TypeInferenceError("SYNTAX_ERROR", "Unexpected ')'")
    if tok.kind in ("STRING", "ATOM"):
        return tok, pos + 1
    # LPAREN
    pos += 1
    items: list[Any] = []
    while pos < len(tokens) and tokens[pos].kind != "RPAREN":
        elem, pos = _parse_sexpr(tokens, pos)
        items.append(elem)
    if pos >= len(tokens) or tokens[pos].kind != "RPAREN":
        raise TypeInferenceError("SYNTAX_ERROR", "Unclosed '('")
    return items, pos + 1


def _require_ident(node: Any, context: str) -> str:
    if not isinstance(node, _Token) or node.kind != "ATOM":
        raise TypeInferenceError("SYNTAX_ERROR", f"Expected identifier in {context}")
    name = node.value
    if _INT_RE.match(name) or name in RESERVED_KEYWORDS:
        raise TypeInferenceError("SYNTAX_ERROR", f"Invalid binder name {name!r} in {context}")
    return name


def _build_ast(sexpr: Any) -> Expr:
    if isinstance(sexpr, _Token):
        if sexpr.kind == "STRING":
            return StrLit(sexpr.value)
        val = sexpr.value
        if val == "true":
            return BoolLit(True)
        if val == "false":
            return BoolLit(False)
        if _INT_RE.match(val):
            return IntLit(int(val))
        if val in RESERVED_KEYWORDS:
            raise TypeInferenceError("SYNTAX_ERROR", f"Reserved keyword {val!r} cannot be used as variable")
        return Var(val)

    # List S-expression
    if not isinstance(sexpr, list) or len(sexpr) == 0:
        raise TypeInferenceError("SYNTAX_ERROR", "Empty application '()'")

    head = sexpr[0]
    if isinstance(head, _Token) and head.kind == "ATOM":
        kw = head.value
        if kw == "fun":
            if len(sexpr) != 3 or not isinstance(sexpr[1], list) or len(sexpr[1]) == 0:
                raise TypeInferenceError("SYNTAX_ERROR", "fun expects (fun (param ...) body)")
            params = [_require_ident(p, "fun parameter") for p in sexpr[1]]
            if len(set(params)) != len(params):
                raise TypeInferenceError("SYNTAX_ERROR", "Duplicate parameter name in fun")
            body = _build_ast(sexpr[2])
            expr: Expr = body
            for p in reversed(params):
                expr = Fun(p, expr)
            return expr

        if kw == "app":
            if len(sexpr) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "app expects exactly 2 arguments: (app f arg)")
            return App(_build_ast(sexpr[1]), _build_ast(sexpr[2]))

        if kw in ("let", "letrec"):
            if len(sexpr) != 3 or not isinstance(sexpr[1], list) or len(sexpr[1]) != 2:
                raise TypeInferenceError("SYNTAX_ERROR", f"{kw} expects ({kw} (x e1) e2)")
            name = _require_ident(sexpr[1][0], f"{kw} binding")
            val_expr = _build_ast(sexpr[1][1])
            body_expr = _build_ast(sexpr[2])
            return Let(name, val_expr, body_expr) if kw == "let" else LetRec(name, val_expr, body_expr)

        if kw == "if":
            if len(sexpr) != 4:
                raise TypeInferenceError("SYNTAX_ERROR", "if expects (if cond then else)")
            return If(_build_ast(sexpr[1]), _build_ast(sexpr[2]), _build_ast(sexpr[3]))

        if kw == "match":
            return _build_match(sexpr)

    # Multi-argument application sugar: (f a1 a2 ...)
    if len(sexpr) < 2:
        raise TypeInferenceError("SYNTAX_ERROR", "Application requires at least one argument")
    func_expr = _build_ast(sexpr[0])
    for arg_node in sexpr[1:]:
        func_expr = App(func_expr, _build_ast(arg_node))
    return func_expr


def _build_match(sexpr: list[Any]) -> Match:
    if len(sexpr) < 3:
        raise TypeInferenceError("SYNTAX_ERROR", "match expects (match expr branch ...)")
    scrutinee = _build_ast(sexpr[1])
    branches: list[MatchBranch] = []
    seen_tags: set[str] = set()
    families: set[str] = set()

    for raw_branch in sexpr[2:]:
        if not isinstance(raw_branch, list) or len(raw_branch) != 2:
            raise TypeInferenceError("SYNTAX_ERROR", "match branch must be (pattern body)")
        raw_pat, raw_body = raw_branch
        body = _build_ast(raw_body)

        if isinstance(raw_pat, _Token) and raw_pat.kind == "ATOM":
            if raw_pat.value == "none":
                tag, binders, fam = "none", (), "Option"
            elif raw_pat.value == "nil":
                tag, binders, fam = "nil", (), "List"
            else:
                raise TypeInferenceError("SYNTAX_ERROR", f"Unknown match pattern {raw_pat.value!r}")
        elif isinstance(raw_pat, list) and len(raw_pat) >= 1 and isinstance(raw_pat[0], _Token) and raw_pat[0].kind == "ATOM":
            ctor = raw_pat[0].value
            if ctor == "some":
                if len(raw_pat) != 2:
                    raise TypeInferenceError("SYNTAX_ERROR", "(some x) pattern takes 1 binder")
                x = _require_ident(raw_pat[1], "some pattern")
                tag, binders, fam = "some", (x,), "Option"
            elif ctor == "cons":
                if len(raw_pat) != 3:
                    raise TypeInferenceError("SYNTAX_ERROR", "(cons h t) pattern takes 2 binders")
                h = _require_ident(raw_pat[1], "cons head pattern")
                t = _require_ident(raw_pat[2], "cons tail pattern")
                if h == t:
                    raise TypeInferenceError("SYNTAX_ERROR", "Duplicate binder in (cons h t) pattern")
                tag, binders, fam = "cons", (h, t), "List"
            else:
                raise TypeInferenceError("SYNTAX_ERROR", f"Unknown match constructor {ctor!r}")
        else:
            raise TypeInferenceError("SYNTAX_ERROR", "Malformed match pattern")

        if tag in seen_tags:
            raise TypeInferenceError("SYNTAX_ERROR", f"Duplicate match branch for {tag!r}")
        seen_tags.add(tag)
        families.add(fam)
        branches.append(MatchBranch(tag=tag, binders=binders, body=body))

    if len(families) > 1:
        raise TypeInferenceError(
            "UNIFICATION_MISMATCH",
            "Cannot mix Option and List patterns in the same match expression",
        )

    adt = next(iter(families))
    required = {"some", "none"} if adt == "Option" else {"cons", "nil"}
    if seen_tags != required:
        missing = sorted(required - seen_tags)
        raise TypeInferenceError(
            "NON_EXHAUSTIVE_MATCH",
            f"Non-exhaustive match on {adt}: missing {', '.join(missing)}",
        )

    return Match(scrutinee=scrutinee, adt=adt, branches=tuple(branches))


def _parse(source: str) -> Expr:
    tokens = _tokenize(source)
    if not tokens:
        raise TypeInferenceError("SYNTAX_ERROR", "Empty input")
    sexpr, pos = _parse_sexpr(tokens, 0)
    if pos != len(tokens):
        raise TypeInferenceError("SYNTAX_ERROR", "Unexpected trailing tokens")
    return _build_ast(sexpr)


# ---------------------------------------------------------------------------
# Types, Schemes, Substitutions & Algorithm W
# ---------------------------------------------------------------------------

class Type:
    pass


@dataclass(frozen=True)
class TVar(Type):
    name: str


@dataclass(frozen=True)
class TCon(Type):
    name: str
    args: tuple[Type, ...] = ()


@dataclass(frozen=True)
class TArrow(Type):
    param: Type
    ret: Type


@dataclass(frozen=True)
class Scheme:
    quantified: tuple[str, ...]
    typ: Type


T_INT = TCon("Int")
T_BOOL = TCon("Bool")
T_STR = TCon("Str")

Subst = dict[str, Type]
TypeEnv = dict[str, Scheme]


def _ftv_type(t: Type) -> set[str]:
    if isinstance(t, TVar):
        return {t.name}
    if isinstance(t, TArrow):
        return _ftv_type(t.param) | _ftv_type(t.ret)
    if isinstance(t, TCon):
        out: set[str] = set()
        for a in t.args:
            out |= _ftv_type(a)
        return out
    return set()


def _ftv_scheme(s: Scheme) -> set[str]:
    return _ftv_type(s.typ) - set(s.quantified)


def _ftv_env(env: TypeEnv) -> set[str]:
    out: set[str] = set()
    for sc in env.values():
        out |= _ftv_scheme(sc)
    return out


def _apply_type(subst: Subst, t: Type) -> Type:
    if not subst:
        return t
    if isinstance(t, TVar):
        return subst.get(t.name, t)
    if isinstance(t, TArrow):
        return TArrow(_apply_type(subst, t.param), _apply_type(subst, t.ret))
    if isinstance(t, TCon):
        if not t.args:
            return t
        return TCon(t.name, tuple(_apply_type(subst, a) for a in t.args))
    return t


def _apply_scheme(subst: Subst, scheme: Scheme) -> Scheme:
    if not subst:
        return scheme
    filtered = {k: v for k, v in subst.items() if k not in scheme.quantified}
    return Scheme(scheme.quantified, _apply_type(filtered, scheme.typ))


def _apply_env(subst: Subst, env: TypeEnv) -> TypeEnv:
    if not subst:
        return env
    return {k: _apply_scheme(subst, sc) for k, sc in env.items()}


def _compose(s1: Subst, s2: Subst) -> Subst:
    """Return substitution equivalent to applying s2 first, then s1."""
    if not s1:
        return dict(s2)
    if not s2:
        return dict(s1)
    out = {k: _apply_type(s1, v) for k, v in s2.items()}
    out.update(s1)
    return out


def _bind_var(name: str, t: Type) -> Subst:
    if isinstance(t, TVar) and t.name == name:
        return {}
    if name in _ftv_type(t):
        raise TypeInferenceError("OCCURS_CHECK", f"Infinite type: {name} occurs in {t}")
    return {name: t}


def _unify(t1: Type, t2: Type) -> Subst:
    if isinstance(t1, TVar):
        return _bind_var(t1.name, t2)
    if isinstance(t2, TVar):
        return _bind_var(t2.name, t1)
    if isinstance(t1, TArrow) and isinstance(t2, TArrow):
        s1 = _unify(t1.param, t2.param)
        s2 = _unify(_apply_type(s1, t1.ret), _apply_type(s1, t2.ret))
        return _compose(s2, s1)
    if isinstance(t1, TCon) and isinstance(t2, TCon):
        if t1.name != t2.name or len(t1.args) != len(t2.args):
            raise TypeInferenceError(
                "UNIFICATION_MISMATCH",
                f"Cannot unify {t1.name} with {t2.name}",
            )
        s: Subst = {}
        for a1, a2 in zip(t1.args, t2.args):
            s_i = _unify(_apply_type(s, a1), _apply_type(s, a2))
            s = _compose(s_i, s)
        return s
    raise TypeInferenceError("UNIFICATION_MISMATCH", f"Cannot unify {t1} with {t2}")


def _generalize(env: TypeEnv, t: Type) -> Scheme:
    qvars = tuple(sorted(_ftv_type(t) - _ftv_env(env)))
    return Scheme(qvars, t)


class _Inferencer:
    def __init__(self) -> None:
        self._counter = 0

    def fresh(self) -> TVar:
        name = f"$t{self._counter}"
        self._counter += 1
        return TVar(name)

    def instantiate(self, scheme: Scheme) -> Type:
        if not scheme.quantified:
            return scheme.typ
        mapping: Subst = {v: self.fresh() for v in scheme.quantified}
        return _apply_type(mapping, scheme.typ)

    def infer(self, env: TypeEnv, expr: Expr) -> tuple[Subst, Type]:
        if isinstance(expr, IntLit):
            return {}, T_INT
        if isinstance(expr, BoolLit):
            return {}, T_BOOL
        if isinstance(expr, StrLit):
            return {}, T_STR

        if isinstance(expr, Var):
            scheme = env.get(expr.name)
            if scheme is None:
                raise TypeInferenceError("UNBOUND_VAR", f"Unbound variable {expr.name!r}")
            return {}, self.instantiate(scheme)

        if isinstance(expr, Fun):
            tv = self.fresh()
            env2 = dict(env)
            env2[expr.param] = Scheme((), tv)
            s1, t1 = self.infer(env2, expr.body)
            return s1, TArrow(_apply_type(s1, tv), t1)

        if isinstance(expr, App):
            tv_ret = self.fresh()
            s1, t_func = self.infer(env, expr.func)
            s2, t_arg = self.infer(_apply_env(s1, env), expr.arg)
            s3 = _unify(_apply_type(s2, t_func), TArrow(t_arg, tv_ret))
            s_all = _compose(s3, _compose(s2, s1))
            return s_all, _apply_type(s3, tv_ret)

        if isinstance(expr, Let):
            s1, t1 = self.infer(env, expr.value)
            env1 = _apply_env(s1, env)
            scheme = _generalize(env1, t1)
            env2 = dict(env1)
            env2[expr.name] = scheme
            s2, t2 = self.infer(env2, expr.body)
            return _compose(s2, s1), t2

        if isinstance(expr, LetRec):
            tv_f = self.fresh()
            env_rec = dict(env)
            env_rec[expr.name] = Scheme((), tv_f)
            s1, t1 = self.infer(env_rec, expr.value)
            s2 = _unify(_apply_type(s1, tv_f), t1)
            s12 = _compose(s2, s1)
            env1 = _apply_env(s12, env)
            t_f = _apply_type(s12, tv_f)
            scheme = _generalize(env1, t_f)
            env2 = dict(env1)
            env2[expr.name] = scheme
            s3, t3 = self.infer(env2, expr.body)
            return _compose(s3, s12), t3

        if isinstance(expr, If):
            s1, t_cond = self.infer(env, expr.cond)
            s_bool = _unify(t_cond, T_BOOL)
            s1b = _compose(s_bool, s1)

            s2, t_then = self.infer(_apply_env(s1b, env), expr.then_branch)
            s12 = _compose(s2, s1b)

            s3, t_else = self.infer(_apply_env(s12, env), expr.else_branch)
            s123 = _compose(s3, s12)

            s4 = _unify(_apply_type(s3, t_then), t_else)
            s_all = _compose(s4, s123)
            return s_all, _apply_type(s4, t_else)

        if isinstance(expr, Match):
            s, t_scrut = self.infer(env, expr.scrutinee)
            elem_tv = self.fresh()
            expected_scrut = TCon(expr.adt, (elem_tv,))
            s_adt = _unify(t_scrut, expected_scrut)
            s = _compose(s_adt, s)

            res_tv = self.fresh()
            for br in expr.branches:
                env_b = _apply_env(s, env)
                elem_t = _apply_type(s, elem_tv)
                if br.tag == "some":
                    env_b[br.binders[0]] = Scheme((), elem_t)
                elif br.tag == "cons":
                    env_b[br.binders[0]] = Scheme((), elem_t)
                    env_b[br.binders[1]] = Scheme((), TCon("List", (elem_t,)))
                s_b, t_b = self.infer(env_b, br.body)
                s = _compose(s_b, s)
                s_u = _unify(_apply_type(s, res_tv), t_b)
                s = _compose(s_u, s)

            return s, _apply_type(s, res_tv)

        raise TypeInferenceError("SYNTAX_ERROR", f"Unsupported AST node: {expr!r}")


# ---------------------------------------------------------------------------
# Default Builtin Environment & Canonical Alpha-Normalization
# ---------------------------------------------------------------------------

def _default_env() -> TypeEnv:
    a, b = TVar("a"), TVar("b")
    int_bin = Scheme((), TArrow(T_INT, TArrow(T_INT, T_INT)))
    return {
        "+": int_bin,
        "-": int_bin,
        "*": int_bin,
        "==": Scheme(("a",), TArrow(a, TArrow(a, T_BOOL))),
        "<": Scheme((), TArrow(T_INT, TArrow(T_INT, T_BOOL))),
        "not": Scheme((), TArrow(T_BOOL, T_BOOL)),
        "pair": Scheme(("a", "b"), TArrow(a, TArrow(b, TCon("Pair", (a, b))))),
        "fst": Scheme(("a", "b"), TArrow(TCon("Pair", (a, b)), a)),
        "snd": Scheme(("a", "b"), TArrow(TCon("Pair", (a, b)), b)),
        "nil": Scheme(("a",), TCon("List", (a,))),
        "cons": Scheme(("a",), TArrow(a, TArrow(TCon("List", (a,)), TCon("List", (a,))))),
        "none": Scheme(("a",), TCon("Option", (a,))),
        "some": Scheme(("a",), TArrow(a, TCon("Option", (a,)))),
    }


def _fresh_alpha_name(index: int) -> str:
    if index < 26:
        return chr(ord("a") + index)
    return f"t{index - 26}"


def _format_canonical(t: Type) -> str:
    mapping: dict[str, str] = {}
    ordered_vars: list[str] = []

    def rename(node: Type) -> str:
        if isinstance(node, TVar):
            if node.name not in mapping:
                canon = _fresh_alpha_name(len(ordered_vars))
                mapping[node.name] = canon
                ordered_vars.append(canon)
            return mapping[node.name]
        if isinstance(node, TCon):
            if not node.args:
                return node.name
            inner = ", ".join(rename(arg) for arg in node.args)
            return f"{node.name}[{inner}]"
        if isinstance(node, TArrow):
            left = rename(node.param)
            if isinstance(node.param, TArrow):
                left = f"({left})"
            right = rename(node.ret)
            return f"{left} -> {right}"
        raise TypeInferenceError("SYNTAX_ERROR", f"Unexpected type node: {node!r}")

    body = rename(t)
    if ordered_vars:
        return f"forall {' '.join(ordered_vars)}. {body}"
    return body


def infer(source: str) -> str:
    """Parse an S-expression program and return its canonical HM type string."""
    ast_node = _parse(source)
    engine = _Inferencer()
    subst, typ = engine.infer(_default_env(), ast_node)
    final_type = _apply_type(subst, typ)
    return _format_canonical(final_type)
