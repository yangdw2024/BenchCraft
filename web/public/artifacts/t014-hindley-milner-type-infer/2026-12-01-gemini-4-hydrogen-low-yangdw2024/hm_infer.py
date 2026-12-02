from __future__ import annotations

from dataclasses import dataclass
from typing import Union


class TypeInferenceError(Exception):
    code: str

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


# ---------------------------------------------------------------------------
# Lexer & S-Expression Parser
# ---------------------------------------------------------------------------

KEYWORDS = frozenset({"fun", "app", "let", "letrec", "if", "match"})


@dataclass(frozen=True)
class TokLParen:
    pass


@dataclass(frozen=True)
class TokRParen:
    pass


@dataclass(frozen=True)
class TokInt:
    value: int


@dataclass(frozen=True)
class TokBool:
    value: bool


@dataclass(frozen=True)
class TokStr:
    value: str


@dataclass(frozen=True)
class TokSym:
    name: str


Token = Union[TokLParen, TokRParen, TokInt, TokBool, TokStr, TokSym]


def tokenize(source: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    n = len(source)

    while i < n:
        ch = source[i]

        if ch in " \t\r\n":
            i += 1
            continue

        if ch == ";":
            while i < n and source[i] != "\n":
                i += 1
            continue

        if ch == "(":
            tokens.append(TokLParen())
            i += 1
            continue

        if ch == ")":
            tokens.append(TokRParen())
            i += 1
            continue

        if ch == '"':
            i += 1
            chars: list[str] = []
            closed = False
            while i < n:
                c = source[i]
                if c == '"':
                    closed = True
                    i += 1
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
                        raise TypeInferenceError("SYNTAX_ERROR", f"Invalid escape: \\{esc}")
                    i += 1
                else:
                    chars.append(c)
                    i += 1
            if not closed:
                raise TypeInferenceError("SYNTAX_ERROR", "Unterminated string literal")
            tokens.append(TokStr("".join(chars)))
            continue

        start = i
        while i < n and source[i] not in ' \t\r\n();"':
            i += 1
        word = source[start:i]

        if word == "true":
            tokens.append(TokBool(True))
        elif word == "false":
            tokens.append(TokBool(False))
        elif _is_int_literal(word):
            tokens.append(TokInt(int(word)))
        else:
            tokens.append(TokSym(word))

    return tokens


def _is_int_literal(word: str) -> bool:
    if not word:
        return False
    if word[0] == "-":
        return len(word) > 1 and word[1:].isdigit()
    return word.isdigit()


SExpr = Union[TokInt, TokBool, TokStr, TokSym, list["SExpr"]]


def parse_sexpr(tokens: list[Token]) -> SExpr:
    if not tokens:
        raise TypeInferenceError("SYNTAX_ERROR", "Empty input")

    pos = 0

    def parse_one() -> SExpr:
        nonlocal pos
        if pos >= len(tokens):
            raise TypeInferenceError("SYNTAX_ERROR", "Unexpected end of input")
        tok = tokens[pos]
        if isinstance(tok, TokLParen):
            pos += 1
            items: list[SExpr] = []
            while pos < len(tokens) and not isinstance(tokens[pos], TokRParen):
                items.append(parse_one())
            if pos >= len(tokens):
                raise TypeInferenceError("SYNTAX_ERROR", "Unclosed '('")
            pos += 1  # consume ')'
            return items
        if isinstance(tok, TokRParen):
            raise TypeInferenceError("SYNTAX_ERROR", "Unexpected ')'")
        pos += 1
        return tok

    expr = parse_one()
    if pos != len(tokens):
        raise TypeInferenceError("SYNTAX_ERROR", "Trailing tokens after expression")
    return expr


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LitInt:
    value: int


@dataclass(frozen=True)
class LitBool:
    value: bool


@dataclass(frozen=True)
class LitStr:
    value: str


@dataclass(frozen=True)
class Var:
    name: str


@dataclass(frozen=True)
class Fun:
    param: str
    body: Expr


@dataclass(frozen=True)
class App:
    fn: Expr
    arg: Expr


@dataclass(frozen=True)
class Let:
    name: str
    val: Expr
    body: Expr


@dataclass(frozen=True)
class LetRec:
    name: str
    val: Expr
    body: Expr


@dataclass(frozen=True)
class If:
    cond: Expr
    then_branch: Expr
    else_branch: Expr


@dataclass(frozen=True)
class PatternNone:
    pass


@dataclass(frozen=True)
class PatternSome:
    var: str


@dataclass(frozen=True)
class PatternNil:
    pass


@dataclass(frozen=True)
class PatternCons:
    head: str
    tail: str


Pattern = Union[PatternNone, PatternSome, PatternNil, PatternCons]


@dataclass(frozen=True)
class MatchBranch:
    pattern: Pattern
    body: Expr


@dataclass(frozen=True)
class Match:
    scrutinee: Expr
    branches: list[MatchBranch]


Expr = Union[LitInt, LitBool, LitStr, Var, Fun, App, Let, LetRec, If, Match]


def _expect_sym(node: SExpr, context: str) -> str:
    if isinstance(node, TokSym):
        return node.name
    raise TypeInferenceError("SYNTAX_ERROR", f"Expected identifier in {context}")


def build_ast(node: SExpr) -> Expr:
    if isinstance(node, TokInt):
        return LitInt(node.value)
    if isinstance(node, TokBool):
        return LitBool(node.value)
    if isinstance(node, TokStr):
        return LitStr(node.value)
    if isinstance(node, TokSym):
        if node.name in KEYWORDS:
            raise TypeInferenceError("SYNTAX_ERROR", f"Unexpected keyword '{node.name}'")
        return Var(node.name)

    if not node:
        raise TypeInferenceError("SYNTAX_ERROR", "Empty application '()'")

    head = node[0]
    if isinstance(head, TokSym):
        kw = head.name

        if kw == "fun":
            if len(node) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "fun expects (fun (params...) body)")
            params_node = node[1]
            if not isinstance(params_node, list) or len(params_node) == 0:
                raise TypeInferenceError("SYNTAX_ERROR", "fun requires at least one parameter")
            params: list[str] = []
            seen: set[str] = set()
            for p in params_node:
                pname = _expect_sym(p, "fun parameter")
                if pname in seen:
                    raise TypeInferenceError("SYNTAX_ERROR", f"Duplicate parameter '{pname}'")
                seen.add(pname)
                params.append(pname)
            body = build_ast(node[2])
            res: Expr = body
            for p in reversed(params):
                res = Fun(p, res)
            return res

        if kw == "app":
            if len(node) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "app expects (app fn arg)")
            return App(build_ast(node[1]), build_ast(node[2]))

        if kw == "let":
            if len(node) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "let expects (let (x e1) e2)")
            binding = node[1]
            if not isinstance(binding, list) or len(binding) != 2:
                raise TypeInferenceError("SYNTAX_ERROR", "let binding must be (x e1)")
            name = _expect_sym(binding[0], "let binding")
            return Let(name, build_ast(binding[1]), build_ast(node[2]))

        if kw == "letrec":
            if len(node) != 3:
                raise TypeInferenceError("SYNTAX_ERROR", "letrec expects (letrec (f e1) e2)")
            binding = node[1]
            if not isinstance(binding, list) or len(binding) != 2:
                raise TypeInferenceError("SYNTAX_ERROR", "letrec binding must be (f e1)")
            name = _expect_sym(binding[0], "letrec binding")
            return LetRec(name, build_ast(binding[1]), build_ast(node[2]))

        if kw == "if":
            if len(node) != 4:
                raise TypeInferenceError("SYNTAX_ERROR", "if expects (if cond then else)")
            return If(build_ast(node[1]), build_ast(node[2]), build_ast(node[3]))

        if kw == "match":
            if len(node) < 3:
                raise TypeInferenceError("SYNTAX_ERROR", "match expects (match expr branch ...)")
            scrutinee = build_ast(node[1])
            branches: list[MatchBranch] = []
            for br in node[2:]:
                if not isinstance(br, list) or len(br) != 2:
                    raise TypeInferenceError("SYNTAX_ERROR", "match branch must be (pattern body)")
                pat = _parse_pattern(br[0])
                branches.append(MatchBranch(pat, build_ast(br[1])))
            return Match(scrutinee, branches)

    if len(node) < 2:
        raise TypeInferenceError("SYNTAX_ERROR", "Application requires at least one argument")

    fn_expr = build_ast(head)
    for arg_node in node[1:]:
        fn_expr = App(fn_expr, build_ast(arg_node))
    return fn_expr


def _parse_pattern(node: SExpr) -> Pattern:
    if isinstance(node, TokSym):
        if node.name == "none":
            return PatternNone()
        if node.name == "nil":
            return PatternNil()
        raise TypeInferenceError("SYNTAX_ERROR", f"Invalid pattern '{node.name}'")

    if isinstance(node, list) and len(node) >= 1 and isinstance(node[0], TokSym):
        ctor = node[0].name
        if ctor == "some" and len(node) == 2:
            return PatternSome(_expect_sym(node[1], "some pattern"))
        if ctor == "cons" and len(node) == 3:
            h = _expect_sym(node[1], "cons head")
            t = _expect_sym(node[2], "cons tail")
            if h == t:
                raise TypeInferenceError("SYNTAX_ERROR", "cons pattern variables must be distinct")
            return PatternCons(h, t)

    raise TypeInferenceError("SYNTAX_ERROR", "Invalid match pattern")


# ---------------------------------------------------------------------------
# Types, Schemes, Substitutions & Algorithm W
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TVar:
    id: int


@dataclass(frozen=True)
class TCon:
    name: str
    args: tuple[Type, ...] = ()


@dataclass(frozen=True)
class TFun:
    arg: Type
    ret: Type


Type = Union[TVar, TCon, TFun]

T_INT = TCon("Int")
T_BOOL = TCon("Bool")
T_STR = TCon("Str")


@dataclass(frozen=True)
class Scheme:
    vars: frozenset[int]
    type: Type


Subst = dict[int, Type]
Env = dict[str, Scheme]


class TypeGen:
    def __init__(self) -> None:
        self._next = 0

    def fresh(self) -> TVar:
        v = TVar(self._next)
        self._next += 1
        return v


def apply_subst(s: Subst, t: Type) -> Type:
    if isinstance(t, TVar):
        return s.get(t.id, t)
    if isinstance(t, TFun):
        return TFun(apply_subst(s, t.arg), apply_subst(s, t.ret))
    if isinstance(t, TCon):
        if not t.args:
            return t
        return TCon(t.name, tuple(apply_subst(s, a) for a in t.args))
    return t


def apply_scheme(s: Subst, sc: Scheme) -> Scheme:
    if not sc.vars:
        return Scheme(sc.vars, apply_subst(s, sc.type))
    filtered = {k: v for k, v in s.items() if k not in sc.vars}
    return Scheme(sc.vars, apply_subst(filtered, sc.type))


def apply_env(s: Subst, env: Env) -> Env:
    return {k: apply_scheme(s, v) for k, v in env.items()}


def compose_subst(s1: Subst, s2: Subst) -> Subst:
    res = {k: apply_subst(s1, v) for k, v in s2.items()}
    res.update(s1)
    return res


def ftv_type(t: Type) -> set[int]:
    if isinstance(t, TVar):
        return {t.id}
    if isinstance(t, TFun):
        return ftv_type(t.arg) | ftv_type(t.ret)
    if isinstance(t, TCon):
        res: set[int] = set()
        for a in t.args:
            res |= ftv_type(a)
        return res
    return set()


def ftv_scheme(sc: Scheme) -> set[int]:
    return ftv_type(sc.type) - sc.vars


def ftv_env(env: Env) -> set[int]:
    res: set[int] = set()
    for sc in env.values():
        res |= ftv_scheme(sc)
    return res


def unify(t1: Type, t2: Type) -> Subst:
    if t1 == t2:
        return {}
    if isinstance(t1, TVar):
        if t1.id in ftv_type(t2):
            raise TypeInferenceError("OCCURS_CHECK", "Infinite type detected")
        return {t1.id: t2}
    if isinstance(t2, TVar):
        if t2.id in ftv_type(t1):
            raise TypeInferenceError("OCCURS_CHECK", "Infinite type detected")
        return {t2.id: t1}
    if isinstance(t1, TFun) and isinstance(t2, TFun):
        s1 = unify(t1.arg, t2.arg)
        s2 = unify(apply_subst(s1, t1.ret), apply_subst(s1, t2.ret))
        return compose_subst(s2, s1)
    if isinstance(t1, TCon) and isinstance(t2, TCon):
        if t1.name != t2.name or len(t1.args) != len(t2.args):
            raise TypeInferenceError("UNIFICATION_MISMATCH", f"Cannot unify {t1.name} with {t2.name}")
        s: Subst = {}
        for a1, a2 in zip(t1.args, t2.args):
            s1 = unify(apply_subst(s, a1), apply_subst(s, a2))
            s = compose_subst(s1, s)
        return s
    raise TypeInferenceError("UNIFICATION_MISMATCH", "Type mismatch")


def generalize(env: Env, t: Type) -> Scheme:
    vars_ = frozenset(ftv_type(t) - ftv_env(env))
    return Scheme(vars_, t)


def instantiate(gen: TypeGen, sc: Scheme) -> Type:
    if not sc.vars:
        return sc.type
    s: Subst = {v: gen.fresh() for v in sc.vars}
    return apply_subst(s, sc.type)


def infer_expr(gen: TypeGen, env: Env, expr: Expr) -> tuple[Subst, Type]:
    if isinstance(expr, LitInt):
        return {}, T_INT
    if isinstance(expr, LitBool):
        return {}, T_BOOL
    if isinstance(expr, LitStr):
        return {}, T_STR

    if isinstance(expr, Var):
        if expr.name not in env:
            raise TypeInferenceError("UNBOUND_VAR", f"Unbound variable '{expr.name}'")
        return {}, instantiate(gen, env[expr.name])

    if isinstance(expr, Fun):
        tv = gen.fresh()
        env1 = dict(env)
        env1[expr.param] = Scheme(frozenset(), tv)
        s1, t_body = infer_expr(gen, env1, expr.body)
        return s1, TFun(apply_subst(s1, tv), t_body)

    if isinstance(expr, App):
        tv = gen.fresh()
        s1, t_fn = infer_expr(gen, env, expr.fn)
        s2, t_arg = infer_expr(gen, apply_env(s1, env), expr.arg)
        s3 = unify(apply_subst(s2, t_fn), TFun(t_arg, tv))
        s = compose_subst(s3, compose_subst(s2, s1))
        return s, apply_subst(s3, tv)

    if isinstance(expr, Let):
        s1, t1 = infer_expr(gen, env, expr.val)
        env1 = apply_env(s1, env)
        sc = generalize(env1, t1)
        env2 = dict(env1)
        env2[expr.name] = sc
        s2, t2 = infer_expr(gen, env2, expr.body)
        return compose_subst(s2, s1), t2

    if isinstance(expr, LetRec):
        tv = gen.fresh()
        env1 = dict(env)
        env1[expr.name] = Scheme(frozenset(), tv)
        s1, t1 = infer_expr(gen, env1, expr.val)
        s2 = unify(apply_subst(s1, tv), t1)
        s = compose_subst(s2, s1)
        t_f = apply_subst(s, tv)
        env_applied = apply_env(s, env)
        sc = generalize(env_applied, t_f)
        env2 = dict(env_applied)
        env2[expr.name] = sc
        s3, t2 = infer_expr(gen, env2, expr.body)
        return compose_subst(s3, s), t2

    if isinstance(expr, If):
        s1, t_cond = infer_expr(gen, env, expr.cond)
        s2 = unify(t_cond, T_BOOL)
        s12 = compose_subst(s2, s1)
        s3, t_then = infer_expr(gen, apply_env(s12, env), expr.then_branch)
        s123 = compose_subst(s3, s12)
        s4, t_else = infer_expr(gen, apply_env(s123, env), expr.else_branch)
        s1234 = compose_subst(s4, s123)
        s5 = unify(apply_subst(s4, t_then), t_else)
        return compose_subst(s5, s1234), apply_subst(s5, t_else)

    if isinstance(expr, Match):
        return _infer_match(gen, env, expr)

    raise AssertionError(f"Unhandled expr: {expr}")


def _infer_match(gen: TypeGen, env: Env, expr: Match) -> tuple[Subst, Type]:
    option_ctors: set[str] = set()
    list_ctors: set[str] = set()

    for br in expr.branches:
        pat = br.pattern
        if isinstance(pat, PatternNone):
            if "none" in option_ctors:
                raise TypeInferenceError("SYNTAX_ERROR", "Duplicate 'none' branch")
            option_ctors.add("none")
        elif isinstance(pat, PatternSome):
            if "some" in option_ctors:
                raise TypeInferenceError("SYNTAX_ERROR", "Duplicate 'some' branch")
            option_ctors.add("some")
        elif isinstance(pat, PatternNil):
            if "nil" in list_ctors:
                raise TypeInferenceError("SYNTAX_ERROR", "Duplicate 'nil' branch")
            list_ctors.add("nil")
        elif isinstance(pat, PatternCons):
            if "cons" in list_ctors:
                raise TypeInferenceError("SYNTAX_ERROR", "Duplicate 'cons' branch")
            list_ctors.add("cons")

    if option_ctors and list_ctors:
        raise TypeInferenceError("UNIFICATION_MISMATCH", "Cannot mix Option and List patterns in match")

    if option_ctors:
        if option_ctors != {"none", "some"}:
            raise TypeInferenceError("NON_EXHAUSTIVE_MATCH", "Non-exhaustive Option match")
        elem_tv = gen.fresh()
        expected_scrutinee = TCon("Option", (elem_tv,))
    else:
        if list_ctors != {"nil", "cons"}:
            raise TypeInferenceError("NON_EXHAUSTIVE_MATCH", "Non-exhaustive List match")
        elem_tv = gen.fresh()
        expected_scrutinee = TCon("List", (elem_tv,))

    s, t_scrut = infer_expr(gen, env, expr.scrutinee)
    s_scrut = unify(t_scrut, apply_subst(s, expected_scrutinee))
    s = compose_subst(s_scrut, s)

    ret_tv = gen.fresh()
    for br in expr.branches:
        pat = br.pattern
        env_br = apply_env(s, env)
        elem_t = apply_subst(s, elem_tv)
        if isinstance(pat, PatternSome):
            env_br = dict(env_br)
            env_br[pat.var] = Scheme(frozenset(), elem_t)
        elif isinstance(pat, PatternCons):
            env_br = dict(env_br)
            env_br[pat.head] = Scheme(frozenset(), elem_t)
            env_br[pat.tail] = Scheme(frozenset(), TCon("List", (elem_t,)))

        s_br, t_br = infer_expr(gen, env_br, br.body)
        s = compose_subst(s_br, s)
        s_ret = unify(apply_subst(s, ret_tv), t_br)
        s = compose_subst(s_ret, s)

    return s, apply_subst(s, ret_tv)


# ---------------------------------------------------------------------------
# Builtins & Canonical Formatting
# ---------------------------------------------------------------------------

def default_env() -> Env:
    a = TVar(-1)
    b = TVar(-2)
    fa = frozenset({-1})
    fab = frozenset({-1, -2})
    return {
        "+": Scheme(frozenset(), TFun(T_INT, TFun(T_INT, T_INT))),
        "-": Scheme(frozenset(), TFun(T_INT, TFun(T_INT, T_INT))),
        "*": Scheme(frozenset(), TFun(T_INT, TFun(T_INT, T_INT))),
        "==": Scheme(fa, TFun(a, TFun(a, T_BOOL))),
        "<": Scheme(frozenset(), TFun(T_INT, TFun(T_INT, T_BOOL))),
        "not": Scheme(frozenset(), TFun(T_BOOL, T_BOOL)),
        "pair": Scheme(fab, TFun(a, TFun(b, TCon("Pair", (a, b))))),
        "fst": Scheme(fab, TFun(TCon("Pair", (a, b)), a)),
        "snd": Scheme(fab, TFun(TCon("Pair", (a, b)), b)),
        "nil": Scheme(fa, TCon("List", (a,))),
        "cons": Scheme(fa, TFun(a, TFun(TCon("List", (a,)), TCon("List", (a,))))),
        "none": Scheme(fa, TCon("Option", (a,))),
        "some": Scheme(fa, TFun(a, TCon("Option", (a,)))),
    }


def _var_name(idx: int) -> str:
    if idx < 26:
        return chr(ord("a") + idx)
    return f"t{idx - 26}"


def format_type(t: Type) -> str:
    mapping: dict[int, str] = {}
    ordered_names: list[str] = []

    def collect(ty: Type) -> None:
        if isinstance(ty, TVar):
            if ty.id not in mapping:
                name = _var_name(len(ordered_names))
                mapping[ty.id] = name
                ordered_names.append(name)
        elif isinstance(ty, TFun):
            collect(ty.arg)
            collect(ty.ret)
        elif isinstance(ty, TCon):
            for arg in ty.args:
                collect(arg)

    collect(t)

    def fmt(ty: Type) -> str:
        if isinstance(ty, TVar):
            return mapping[ty.id]
        if isinstance(ty, TCon):
            if not ty.args:
                return ty.name
            return f"{ty.name}[{', '.join(fmt(a) for a in ty.args)}]"
        if isinstance(ty, TFun):
            left = f"({fmt(ty.arg)})" if isinstance(ty.arg, TFun) else fmt(ty.arg)
            return f"{left} -> {fmt(ty.ret)}"
        raise AssertionError(f"Unknown type: {ty}")

    body = fmt(t)
    if ordered_names:
        return f"forall {' '.join(ordered_names)}. {body}"
    return body


def infer(source: str) -> str:
    tokens = tokenize(source)
    sexpr = parse_sexpr(tokens)
    ast = build_ast(sexpr)
    gen = TypeGen()
    s, t = infer_expr(gen, default_env(), ast)
    return format_type(apply_subst(s, t))
