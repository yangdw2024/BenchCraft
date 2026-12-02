from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple, Union


class TypeInferenceError(Exception):
    code: str

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


# ============================================================================
# Lexer & S-Expression Parser
# ============================================================================

@dataclass(frozen=True)
class TokLParen:
    pass


@dataclass(frozen=True)
class TokRParen:
    pass


@dataclass(frozen=True)
class TokStr:
    value: str


@dataclass(frozen=True)
class TokAtom:
    value: str


Token = Union[TokLParen, TokRParen, TokStr, TokAtom]


def _tokenize(source: str) -> List[Token]:
    tokens: List[Token] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        if ch in " \t\n\r":
            i += 1
        elif ch == ";":
            while i < n and source[i] != "\n":
                i += 1
        elif ch == "(":
            tokens.append(TokLParen())
            i += 1
        elif ch == ")":
            tokens.append(TokRParen())
            i += 1
        elif ch == '"':
            i += 1
            chars: List[str] = []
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
                        raise TypeInferenceError("SYNTAX_ERROR", "Unterminated escape in string literal")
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
                        raise TypeInferenceError("SYNTAX_ERROR", f"Invalid escape sequence: \\{esc}")
                    i += 1
                else:
                    chars.append(c)
                    i += 1
            if not closed:
                raise TypeInferenceError("SYNTAX_ERROR", "Unterminated string literal")
            tokens.append(TokStr("".join(chars)))
        else:
            start = i
            while i < n and source[i] not in ' \t\n\r();"':
                i += 1
            tokens.append(TokAtom(source[start:i]))
    return tokens


@dataclass(frozen=True)
class SStr:
    value: str


@dataclass(frozen=True)
class SAtom:
    value: str


@dataclass(frozen=True)
class SList:
    items: Tuple[SExpr, ...]


SExpr = Union[SStr, SAtom, SList]


def _parse_sexpr(tokens: List[Token]) -> SExpr:
    if not tokens:
        raise TypeInferenceError("SYNTAX_ERROR", "Empty input")

    pos = 0
    n = len(tokens)

    def parse_one() -> SExpr:
        nonlocal pos
        if pos >= n:
            raise TypeInferenceError("SYNTAX_ERROR", "Unexpected end of input")
        tok = tokens[pos]
        if isinstance(tok, TokLParen):
            pos += 1
            items: List[SExpr] = []
            while pos < n and not isinstance(tokens[pos], TokRParen):
                items.append(parse_one())
            if pos >= n:
                raise TypeInferenceError("SYNTAX_ERROR", "Unmatched '('")
            pos += 1  # consume ')'
            return SList(tuple(items))
        if isinstance(tok, TokRParen):
            raise TypeInferenceError("SYNTAX_ERROR", "Unexpected ')'")
        if isinstance(tok, TokStr):
            pos += 1
            return SStr(tok.value)
        pos += 1
        return SAtom(tok.value)

    expr = parse_one()
    if pos != n:
        raise TypeInferenceError("SYNTAX_ERROR", "Unexpected trailing tokens")
    return expr


# ============================================================================
# AST
# ============================================================================

@dataclass(frozen=True)
class EInt:
    value: int


@dataclass(frozen=True)
class EBool:
    value: bool


@dataclass(frozen=True)
class EStr:
    value: str


@dataclass(frozen=True)
class EVar:
    name: str


@dataclass(frozen=True)
class EFun:
    param: str
    body: Expr


@dataclass(frozen=True)
class EApp:
    fn: Expr
    arg: Expr


@dataclass(frozen=True)
class ELet:
    name: str
    val: Expr
    body: Expr


@dataclass(frozen=True)
class ELetRec:
    name: str
    val: Expr
    body: Expr


@dataclass(frozen=True)
class EIf:
    cond: Expr
    then_branch: Expr
    else_branch: Expr


@dataclass(frozen=True)
class MatchBranch:
    adt: str  # "Option" or "List"
    ctor: str  # "none", "some", "nil", "cons"
    vars: Tuple[str, ...]
    body: Expr


@dataclass(frozen=True)
class EMatch:
    scrutinee: Expr
    adt: str  # "Option" or "List"
    branches: Tuple[MatchBranch, ...]


Expr = Union[EInt, EBool, EStr, EVar, EFun, EApp, ELet, ELetRec, EIf, EMatch]

_SPECIAL_FORMS = frozenset({"fun", "app", "let", "letrec", "if", "match"})
_RESERVED_BINDERS = _SPECIAL_FORMS | frozenset({"true", "false"})


def _is_int_literal(s: str) -> bool:
    if not s:
        return False
    if s[0] == "-":
        return len(s) > 1 and s[1:].isdigit()
    return s.isdigit()


def _parse_binder(node: SExpr) -> str:
    if not isinstance(node, SAtom):
        raise TypeInferenceError("SYNTAX_ERROR", "Expected identifier")
    name = node.value
    if name in _RESERVED_BINDERS or _is_int_literal(name):
        raise TypeInferenceError("SYNTAX_ERROR", f"Invalid identifier: {name}")
    return name


def _parse_pattern(node: SExpr) -> Tuple[str, str, Tuple[str, ...]]:
    if isinstance(node, SAtom):
        if node.value == "none":
            return ("Option", "none", ())
        if node.value == "nil":
            return ("List", "nil", ())
        raise TypeInferenceError("SYNTAX_ERROR", f"Invalid match pattern: {node.value}")
    if isinstance(node, SList) and len(node.items) > 0 and isinstance(node.items[0], SAtom):
        ctor = node.items[0].value
        if ctor == "some":
            if len(node.items) != 2:
                raise TypeInferenceError("SYNTAX_ERROR", "Pattern 'some' expects 1 variable")
            x = _parse_binder(node.items[1])
            return ("Option", "some", (x,))
        if ctor == "cons":
            if len(node.items) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "Pattern 'cons' expects 2 variables")
            h = _parse_binder(node.items[1])
            t = _parse_binder(node.items[2])
            if h == t:
                raise TypeInferenceError("SYNTAX_ERROR", f"Duplicate pattern variable: {h}")
            return ("List", "cons", (h, t))
    raise TypeInferenceError("SYNTAX_ERROR", "Invalid match pattern")


def _build_ast(node: SExpr) -> Expr:
    if isinstance(node, SStr):
        return EStr(node.value)
    if isinstance(node, SAtom):
        val = node.value
        if val == "true":
            return EBool(True)
        if val == "false":
            return EBool(False)
        if _is_int_literal(val):
            return EInt(int(val))
        if val in _SPECIAL_FORMS:
            raise TypeInferenceError("SYNTAX_ERROR", f"Unexpected special form keyword: {val}")
        return EVar(val)

    items = node.items
    if not items:
        raise TypeInferenceError("SYNTAX_ERROR", "Empty application '()'")

    head = items[0]
    if isinstance(head, SAtom) and head.value in _SPECIAL_FORMS:
        kw = head.value
        if kw == "fun":
            if len(items) != 3 or not isinstance(items[1], SList) or len(items[1].items) == 0:
                raise TypeInferenceError("SYNTAX_ERROR", "Malformed 'fun' expression")
            params: List[str] = []
            seen: set[str] = set()
            for p_node in items[1].items:
                p = _parse_binder(p_node)
                if p in seen:
                    raise TypeInferenceError("SYNTAX_ERROR", f"Duplicate parameter name: {p}")
                seen.add(p)
                params.append(p)
            body = _build_ast(items[2])
            res: Expr = body
            for p in reversed(params):
                res = EFun(p, res)
            return res

        if kw == "app":
            if len(items) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "'app' expects exactly 2 arguments")
            return EApp(_build_ast(items[1]), _build_ast(items[2]))

        if kw in ("let", "letrec"):
            if len(items) != 3 or not isinstance(items[1], SList) or len(items[1].items) != 2:
                raise TypeInferenceError("SYNTAX_ERROR", f"Malformed '{kw}' expression")
            name = _parse_binder(items[1].items[0])
            val_expr = _build_ast(items[1].items[1])
            body_expr = _build_ast(items[2])
            if kw == "let":
                return ELet(name, val_expr, body_expr)
            return ELetRec(name, val_expr, body_expr)

        if kw == "if":
            if len(items) != 4:
                raise TypeInferenceError("SYNTAX_ERROR", "'if' expects 3 subexpressions")
            return EIf(_build_ast(items[1]), _build_ast(items[2]), _build_ast(items[3]))

        if kw == "match":
            if len(items) < 3:
                raise TypeInferenceError("SYNTAX_ERROR", "'match' expects a scrutinee and at least 1 branch")
            scrutinee = _build_ast(items[1])
            branches: List[MatchBranch] = []
            seen_ctors: set[str] = set()
            adts: set[str] = set()
            for br_node in items[2:]:
                if not isinstance(br_node, SList) or len(br_node.items) != 2:
                    raise TypeInferenceError("SYNTAX_ERROR", "Malformed 'match' branch")
                adt, ctor, pvars = _parse_pattern(br_node.items[0])
                if ctor in seen_ctors:
                    raise TypeInferenceError("SYNTAX_ERROR", f"Duplicate match branch for '{ctor}'")
                seen_ctors.add(ctor)
                adts.add(adt)
                br_body = _build_ast(br_node.items[1])
                branches.append(MatchBranch(adt, ctor, pvars, br_body))
            if len(adts) > 1:
                raise TypeInferenceError("UNIFICATION_MISMATCH", "Mixed Option and List patterns in match")
            adt_name = next(iter(adts))
            required = {"none", "some"} if adt_name == "Option" else {"nil", "cons"}
            if seen_ctors != required:
                raise TypeInferenceError("NON_EXHAUSTIVE_MATCH", f"Non-exhaustive match for {adt_name}")
            return EMatch(scrutinee, adt_name, tuple(branches))

    # Multi-argument function application sugar: (f a1 a2 ...)
    if len(items) < 2:
        raise TypeInferenceError("SYNTAX_ERROR", "Application requires at least 1 argument")
    acc = _build_ast(items[0])
    for arg_node in items[1:]:
        acc = EApp(acc, _build_ast(arg_node))
    return acc


# ============================================================================
# Types, Schemes, Substitutions & Unification
# ============================================================================

@dataclass(frozen=True)
class TVar:
    id: int


@dataclass(frozen=True)
class TCon:
    name: str


@dataclass(frozen=True)
class TFun:
    param: Type
    ret: Type


@dataclass(frozen=True)
class TApp:
    name: str
    args: Tuple[Type, ...]


Type = Union[TVar, TCon, TFun, TApp]
Subst = Dict[int, Type]


@dataclass(frozen=True)
class Scheme:
    vars: FrozenSet[int]
    type: Type


TypeEnv = Dict[str, Scheme]


def _ftv_type(t: Type) -> FrozenSet[int]:
    if isinstance(t, TVar):
        return frozenset({t.id})
    if isinstance(t, TCon):
        return frozenset()
    if isinstance(t, TFun):
        return _ftv_type(t.param) | _ftv_type(t.ret)
    result: set[int] = set()
    for a in t.args:
        result.update(_ftv_type(a))
    return frozenset(result)


def _ftv_scheme(s: Scheme) -> FrozenSet[int]:
    return _ftv_type(s.type) - s.vars


def _ftv_env(env: TypeEnv) -> FrozenSet[int]:
    result: set[int] = set()
    for scheme in env.values():
        result.update(_ftv_scheme(scheme))
    return frozenset(result)


def _apply_type(s: Subst, t: Type) -> Type:
    if not s:
        return t
    if isinstance(t, TVar):
        return s.get(t.id, t)
    if isinstance(t, TCon):
        return t
    if isinstance(t, TFun):
        return TFun(_apply_type(s, t.param), _apply_type(s, t.ret))
    return TApp(t.name, tuple(_apply_type(s, a) for a in t.args))


def _apply_scheme(s: Subst, scheme: Scheme) -> Scheme:
    if not s:
        return scheme
    filtered = {k: v for k, v in s.items() if k not in scheme.vars}
    return Scheme(scheme.vars, _apply_type(filtered, scheme.type))


def _apply_env(s: Subst, env: TypeEnv) -> TypeEnv:
    if not s:
        return env
    return {k: _apply_scheme(s, v) for k, v in env.items()}


def _compose(s2: Subst, s1: Subst) -> Subst:
    if not s1:
        return s2
    if not s2:
        return s1
    res = dict(s2)
    for k, v in s1.items():
        res[k] = _apply_type(s2, v)
    return res


def _unify(t1: Type, t2: Type) -> Subst:
    if t1 == t2:
        return {}
    if isinstance(t1, TVar):
        if t1.id in _ftv_type(t2):
            raise TypeInferenceError("OCCURS_CHECK", "Infinite type detected")
        return {t1.id: t2}
    if isinstance(t2, TVar):
        if t2.id in _ftv_type(t1):
            raise TypeInferenceError("OCCURS_CHECK", "Infinite type detected")
        return {t2.id: t1}
    if isinstance(t1, TFun) and isinstance(t2, TFun):
        s1 = _unify(t1.param, t2.param)
        s2 = _unify(_apply_type(s1, t1.ret), _apply_type(s1, t2.ret))
        return _compose(s2, s1)
    if isinstance(t1, TApp) and isinstance(t2, TApp) and t1.name == t2.name and len(t1.args) == len(t2.args):
        s: Subst = {}
        for a1, a2 in zip(t1.args, t2.args):
            si = _unify(_apply_type(s, a1), _apply_type(s, a2))
            s = _compose(si, s)
        return s
    raise TypeInferenceError("UNIFICATION_MISMATCH", f"Cannot unify {t1} with {t2}")


# ============================================================================
# Algorithm W
# ============================================================================

class _Inferer:
    def __init__(self) -> None:
        self._counter = 0

    def fresh(self) -> TVar:
        v = TVar(self._counter)
        self._counter += 1
        return v

    def instantiate(self, scheme: Scheme) -> Type:
        if not scheme.vars:
            return scheme.type
        subst: Subst = {v: self.fresh() for v in scheme.vars}
        return _apply_type(subst, scheme.type)

    def generalize(self, env: TypeEnv, t: Type) -> Scheme:
        qvars = _ftv_type(t) - _ftv_env(env)
        return Scheme(qvars, t)

    def w(self, env: TypeEnv, expr: Expr) -> Tuple[Subst, Type]:
        if isinstance(expr, EInt):
            return {}, TCon("Int")
        if isinstance(expr, EBool):
            return {}, TCon("Bool")
        if isinstance(expr, EStr):
            return {}, TCon("Str")
        if isinstance(expr, EVar):
            scheme = env.get(expr.name)
            if scheme is None:
                raise TypeInferenceError("UNBOUND_VAR", f"Unbound variable: {expr.name}")
            return {}, self.instantiate(scheme)
        if isinstance(expr, EFun):
            tv = self.fresh()
            env1 = dict(env)
            env1[expr.param] = Scheme(frozenset(), tv)
            s1, t1 = self.w(env1, expr.body)
            return s1, TFun(_apply_type(s1, tv), t1)
        if isinstance(expr, EApp):
            s1, t1 = self.w(env, expr.fn)
            s2, t2 = self.w(_apply_env(s1, env), expr.arg)
            tv = self.fresh()
            s3 = _unify(_apply_type(s2, t1), TFun(t2, tv))
            s_final = _compose(s3, _compose(s2, s1))
            return s_final, _apply_type(s3, tv)
        if isinstance(expr, ELet):
            s1, t1 = self.w(env, expr.val)
            env1 = _apply_env(s1, env)
            scheme = self.generalize(env1, t1)
            env2 = dict(env1)
            env2[expr.name] = scheme
            s2, t2 = self.w(env2, expr.body)
            return _compose(s2, s1), t2
        if isinstance(expr, ELetRec):
            tv = self.fresh()
            env1 = dict(env)
            env1[expr.name] = Scheme(frozenset(), tv)
            s1, t1 = self.w(env1, expr.val)
            s2 = _unify(_apply_type(s1, tv), t1)
            s12 = _compose(s2, s1)
            t_bound = _apply_type(s12, t1)
            env2 = _apply_env(s12, env)
            scheme = self.generalize(env2, t_bound)
            env3 = dict(env2)
            env3[expr.name] = scheme
            s3, t2 = self.w(env3, expr.body)
            return _compose(s3, s12), t2
        if isinstance(expr, EIf):
            s1, t_cond = self.w(env, expr.cond)
            s2 = _unify(t_cond, TCon("Bool"))
            s12 = _compose(s2, s1)
            s3, t_then = self.w(_apply_env(s12, env), expr.then_branch)
            s123 = _compose(s3, s12)
            s4, t_else = self.w(_apply_env(s123, env), expr.else_branch)
            s1234 = _compose(s4, s123)
            s5 = _unify(_apply_type(s4, t_then), t_else)
            return _compose(s5, s1234), _apply_type(s5, t_else)
        if isinstance(expr, EMatch):
            s, t_scrut = self.w(env, expr.scrutinee)
            elem_tv = self.fresh()
            expected_scrut = TApp(expr.adt, (elem_tv,))
            s_u = _unify(t_scrut, expected_scrut)
            s = _compose(s_u, s)
            res_tv = self.fresh()
            for br in expr.branches:
                env_cur = _apply_env(s, env)
                elem_cur = _apply_type(s, elem_tv)
                env_b = dict(env_cur)
                if br.ctor == "some":
                    env_b[br.vars[0]] = Scheme(frozenset(), elem_cur)
                elif br.ctor == "cons":
                    env_b[br.vars[0]] = Scheme(frozenset(), elem_cur)
                    env_b[br.vars[1]] = Scheme(frozenset(), TApp("List", (elem_cur,)))
                s_b, t_b = self.w(env_b, br.body)
                s = _compose(s_b, s)
                s_u2 = _unify(_apply_type(s, res_tv), t_b)
                s = _compose(s_u2, s)
            return s, _apply_type(s, res_tv)
        raise TypeInferenceError("SYNTAX_ERROR", "Unsupported expression")


def _default_env() -> TypeEnv:
    t_int = TCon("Int")
    t_bool = TCon("Bool")
    a = TVar(-1)
    b = TVar(-2)
    int_binop = Scheme(frozenset(), TFun(t_int, TFun(t_int, t_int)))
    return {
        "+": int_binop,
        "-": int_binop,
        "*": int_binop,
        "==": Scheme(frozenset({-1}), TFun(a, TFun(a, t_bool))),
        "<": Scheme(frozenset(), TFun(t_int, TFun(t_int, t_bool))),
        "not": Scheme(frozenset(), TFun(t_bool, t_bool)),
        "pair": Scheme(frozenset({-1, -2}), TFun(a, TFun(b, TApp("Pair", (a, b))))),
        "fst": Scheme(frozenset({-1, -2}), TFun(TApp("Pair", (a, b)), a)),
        "snd": Scheme(frozenset({-1, -2}), TFun(TApp("Pair", (a, b)), b)),
        "nil": Scheme(frozenset({-1}), TApp("List", (a,))),
        "cons": Scheme(frozenset({-1}), TFun(a, TFun(TApp("List", (a,)), TApp("List", (a,))))),
        "none": Scheme(frozenset({-1}), TApp("Option", (a,))),
        "some": Scheme(frozenset({-1}), TFun(a, TApp("Option", (a,)))),
    }


# ============================================================================
# Canonical Alpha-Normalization & Formatting
# ============================================================================

def _format_type(t: Type) -> str:
    mapping: Dict[int, str] = {}
    ordered_names: List[str] = []

    def var_name(vid: int) -> str:
        name = mapping.get(vid)
        if name is None:
            idx = len(ordered_names)
            name = chr(ord("a") + idx) if idx < 26 else f"t{idx - 26}"
            mapping[vid] = name
            ordered_names.append(name)
        return name

    def fmt(node: Type) -> str:
        if isinstance(node, TVar):
            return var_name(node.id)
        if isinstance(node, TCon):
            return node.name
        if isinstance(node, TFun):
            left = fmt(node.param)
            right = fmt(node.ret)
            if isinstance(node.param, TFun):
                return f"({left}) -> {right}"
            return f"{left} -> {right}"
        args_str = ", ".join(fmt(a) for a in node.args)
        return f"{node.name}[{args_str}]"

    body = fmt(t)
    if ordered_names:
        return f"forall {' '.join(ordered_names)}. {body}"
    return body


# ============================================================================
# Public Entry Point
# ============================================================================

def infer(source: str) -> str:
    tokens = _tokenize(source)
    sexpr = _parse_sexpr(tokens)
    ast = _build_ast(sexpr)
    inferer = _Inferer()
    subst, ty = inferer.w(_default_env(), ast)
    final_ty = _apply_type(subst, ty)
    return _format_type(final_ty)
