from __future__ import annotations
import re
from typing import List, Dict, Set, Tuple, Any, Optional

class TypeInferenceError(Exception):
    code: str
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message)
        self.code = code

# --- AST & Types ---

class Type:
    def ftv(self) -> Set[str]:
        raise NotImplementedError

    def apply(self, subst: Dict[str, Type]) -> Type:
        raise NotImplementedError

    def to_string(self) -> str:
        raise NotImplementedError

class TVar(Type):
    def __init__(self, name: str):
        self.name = name

    def ftv(self) -> Set[str]:
        return {self.name}

    def apply(self, subst: Dict[str, Type]) -> Type:
        return subst.get(self.name, self)

    def to_string(self) -> str:
        return self.name

    def __eq__(self, other):
        return isinstance(other, TVar) and self.name == other.name

    def __hash__(self):
        return hash(("TVar", self.name))

class TCon(Type):
    def __init__(self, name: str, args: List[Type] = None):
        self.name = name
        self.args = args or []

    def ftv(self) -> Set[str]:
        res = set()
        for arg in self.args:
            res.update(arg.ftv())
        return res

    def apply(self, subst: Dict[str, Type]) -> Type:
        return TCon(self.name, [arg.apply(subst) for arg in self.args])

    def to_string(self) -> str:
        if not self.args:
            return self.name
        return f"{self.name}[{', '.join(arg.to_string() for arg in self.args)}]"

    def __eq__(self, other):
        return isinstance(other, TCon) and self.name == other.name and self.args == other.args

    def __hash__(self):
        return hash(("TCon", self.name, tuple(self.args)))

class TArrow(Type):
    def __init__(self, from_t: Type, to_t: Type):
        self.from_t = from_t
        self.to_t = to_t

    def ftv(self) -> Set[str]:
        return self.from_t.ftv().union(self.to_t.ftv())

    def apply(self, subst: Dict[str, Type]) -> Type:
        return TArrow(self.from_t.apply(subst), self.to_t.apply(subst))

    def to_string(self) -> str:
        # Right associative. Left needs parens if it's an arrow itself.
        if isinstance(self.from_t, TArrow):
            left_str = f"({self.from_t.to_string()})"
        else:
            left_str = self.from_t.to_string()
        return f"{left_str} -> {self.to_t.to_string()}"

    def __eq__(self, other):
        return isinstance(other, TArrow) and self.from_t == other.from_t and self.to_t == other.to_t

    def __hash__(self):
        return hash(("TArrow", self.from_t, self.to_t))

class Scheme:
    def __init__(self, vars: List[str], type: Type):
        self.vars = vars
        self.type = type

    def ftv(self) -> Set[str]:
        return self.type.ftv() - set(self.vars)

    def apply(self, subst: Dict[str, Type]) -> Scheme:
        subst_filtered = {k: v for k, v in subst.items() if k not in self.vars}
        return Scheme(self.vars, self.type.apply(subst_filtered))

class TypeEnv:
    def __init__(self, env: Dict[str, Scheme] = None, parent: TypeEnv = None):
        self.env = env or {}
        self.parent = parent

    def lookup(self, name: str) -> Optional[Scheme]:
        if name in self.env:
            return self.env[name]
        if self.parent:
            return self.parent.lookup(name)
        return None

    def extend(self, name: str, scheme: Scheme) -> TypeEnv:
        new_env = TypeEnv(self.env.copy(), self.parent)
        new_env.env[name] = scheme
        return new_env

    def ftv(self) -> Set[str]:
        res = set()
        for scheme in self.env.values():
            res.update(scheme.ftv())
        if self.parent:
            res.update(self.parent.ftv())
        return res

    def apply(self, subst: Dict[str, Type]) -> TypeEnv:
        new_env = {k: v.apply(subst) for k, v in self.env.items()}
        res = TypeEnv(new_env, self.parent.apply(subst) if self.parent else None)
        return res

# --- Lexer & Parser ---

class SExpr:
    pass

class SAtom(SExpr):
    def __init__(self, val: str):
        self.val = val
    def __repr__(self):
        return self.val

class SList(SExpr):
    def __init__(self, items: List[SExpr]):
        self.items = items
    def __repr__(self):
        return f"({' '.join(map(str, self.items))})"

def tokenize(source: str) -> List[str]:
    # Strip comments
    lines = []
    for line in source.split('\n'):
        comment_idx = line.find(';')
        if comment_idx != -1:
            line = line[:comment_idx]
        lines.append(line)
    clean_source = '\n'.join(lines)

    token_pattern = re.compile(r'"(?:\\.|[^"\\])*"|[()\']|[^\s()]+')
    tokens = token_pattern.findall(clean_source)
    return tokens

def parse(source: str) -> SExpr:
    tokens = tokenize(source)
    if not tokens:
        raise TypeInferenceError("SYNTAX_ERROR", "Empty source code")
    
    idx = 0
    def parse_expr() -> SExpr:
        nonlocal idx
        if idx >= len(tokens):
            raise TypeInferenceError("SYNTAX_ERROR", "Unexpected EOF")
        tok = tokens[idx]
        idx += 1
        if tok == '(':
            items = []
            while idx < len(tokens) and tokens[idx] != ')':
                items.append(parse_expr())
            if idx >= len(tokens) or tokens[idx] != ')':
                raise TypeInferenceError("SYNTAX_ERROR", "Unmatched parenthesis")
            idx += 1 # skip ')'
            return SList(items)
        elif tok == ')':
            raise TypeInferenceError("SYNTAX_ERROR", "Unexpected closing parenthesis")
        else:
            return SAtom(tok)

    expr = parse_expr()
    if idx < len(tokens):
        raise TypeInferenceError("SYNTAX_ERROR", "Extra tokens after expression")
    return expr

# --- Unification & Inference ---

_fresh_counter = 0
def fresh_tvar(prefix: str = "t") -> TVar:
    global _fresh_counter
    _fresh_counter += 1
    return TVar(f"{prefix}{_fresh_counter}")

def unify(t1: Type, t2: Type) -> Dict[str, Type]:
    t1 = t1.apply({})
    t2 = t2.apply({})
    if isinstance(t1, TVar):
        return var_bind(t1.name, t2)
    if isinstance(t1, TCon) and isinstance(t2, TCon):
        if t1.name != t2.name or len(t1.args) != len(t2.args):
            raise TypeInferenceError("UNIFICATION_MISMATCH", f"Cannot unify {t1.to_string()} and {t2.to_string()}")
        subst = {}
        for a1, a2 in zip(t1.args, t2.args):
            s = unify(a1.apply(subst), a2.apply(subst))
            subst = compose_subst(s, subst)
        return subst
    if isinstance(t1, TArrow) and isinstance(t2, TArrow):
        s1 = unify(t1.from_t, t2.from_t)
        s2 = unify(t1.to_t.apply(s1), t2.to_t.apply(s1))
        return compose_subst(s2, s1)
    raise TypeInferenceError("UNIFICATION_MISMATCH", f"Cannot unify {t1.to_string()} and {t2.to_string()}")

def var_bind(name: str, t: Type) -> Dict[str, Type]:
    if isinstance(t, TVar) and t.name == name:
        return {}
    if name in t.ftv():
        raise TypeInferenceError("OCCURS_CHECK", f"Occurs check failed: {name} in {t.to_string()}")
    return {name: t}

def compose_subst(s1: Dict[str, Type], s2: Dict[str, Type]) -> Dict[str, Type]:
    res = {k: v.apply(s1) for k, v in s2.items()}
    for k, v in s1.items():
        if k not in res:
            res[k] = v
    return res

def instantiate(scheme: Scheme) -> Type:
    subst = {v: fresh_tvar("a") for v in scheme.vars}
    return scheme.type.apply(subst)

def generalize(env: TypeEnv, t: Type) -> Scheme:
    vars = list(t.ftv() - env.ftv())
    return Scheme(vars, t)

# --- AST Evaluation / Inference ---

def infer_expr(expr: SExpr, env: TypeEnv) -> Tuple[Dict[str, Type], Type]:
    if isinstance(expr, SAtom):
        val = expr.val
        # Check literals
        if val == "true" or val == "false":
            return {}, TCon("Bool")
        if val.startswith('"') and val.endswith('"') and len(val) >= 2:
            return {}, TCon("Str")
        # Int literal
        try:
            if val.startswith('-'):
                int(val[1:])
            else:
                int(val)
            return {}, TCon("Int")
        except ValueError:
            pass

        # Variable lookup
        scheme = env.lookup(val)
        if scheme is None:
            raise TypeInferenceError("UNBOUND_VAR", f"Unbound variable: {val}")
        return {}, instantiate(scheme)

    elif isinstance(expr, SList):
        items = expr.items
        if not items:
            raise TypeInferenceError("SYNTAX_ERROR", "Empty application/form")

        head = items[0]
        if isinstance(head, SAtom):
            op = head.val
            if op == "fun":
                if len(items) != 3:
                    raise TypeInferenceError("SYNTAX_ERROR", "Malformed 'fun'")
                params_expr = items[1]
                body_expr = items[2]
                if not isinstance(params_expr, SList) or not params_expr.items:
                    raise TypeInferenceError("SYNTAX_ERROR", "Invalid fun parameters")
                
                param_names = []
                for p in params_expr.items:
                    if not isinstance(p, SAtom):
                        raise TypeInferenceError("SYNTAX_ERROR", "Parameter must be identifier")
                    param_names.append(p.val)
                if len(set(param_names)) != len(param_names):
                    raise TypeInferenceError("SYNTAX_ERROR", "Duplicate parameter names")

                # Multi-param sugar: (fun (x y) body) -> (fun (x) (fun (y) body))
                # Build right-nested funs
                curr_body = body_expr
                for p_name in reversed(param_names[1:]):
                    curr_body = SList([SAtom("fun"), SList([SAtom(p_name)]), curr_body])
                
                actual_param = param_names[0]
                arg_type = fresh_tvar()
                new_env = env.extend(actual_param, Scheme([], arg_type))
                s1, t1 = infer_expr(curr_body, new_env)
                return s1, TArrow(arg_type.apply(s1), t1)

            elif op == "app":
                if len(items) != 3:
                    raise TypeInferenceError("SYNTAX_ERROR", "Malformed 'app'")
                s1, t1 = infer_expr(items[1], env)
                s2, t2 = infer_expr(items[2], env.apply(s1))
                tv = fresh_tvar()
                s3 = unify(t1.apply(s2), TArrow(t2, tv))
                subst = compose_subst(s3, compose_subst(s2, s1))
                return subst, tv.apply(subst)

            elif op == "let":
                if len(items) != 3:
                    raise TypeInferenceError("SYNTAX_ERROR", "Malformed 'let'")
                binding = items[1]
                if not isinstance(binding, SList) or len(binding) != 2 or not isinstance(binding[0], SAtom):
                    raise TypeInferenceError("SYNTAX_ERROR", "Invalid let binding")
                x = binding[0].val
                e1 = binding[1]
                e2 = items[2]

                s1, t1 = infer_expr(e1, env)
                env_s1 = env.apply(s1)
                scheme = generalize(env_s1, t1)
                new_env = env_s1.extend(x, scheme)
                s2, t2 = infer_expr(e2, new_env)
                return compose_subst(s2, s1), t2

            elif op == "letrec":
                if len(items) != 3:
                    raise TypeInferenceError("SYNTAX_ERROR", "Malformed 'letrec'")
                binding = items[1]
                if not isinstance(binding, SList) or len(binding) != 2 or not isinstance(binding[0], SAtom):
                    raise TypeInferenceError("SYNTAX_ERROR", "Invalid letrec binding")
                f = binding[0].val
                e1 = binding[1]
                e2 = items[2]

                tv = fresh_tvar()
                new_env = env.extend(f, Scheme([], tv))
                s1, t1 = infer_expr(e1, new_env)
                s2 = unify(tv.apply(s1), t1)
                subst1 = compose_subst(s2, s1)
                
                env_s1 = env.apply(subst1)
                scheme = generalize(env_s1, t1.apply(s2))
                new_env2 = env_s1.extend(f, scheme)
                s3, t2 = infer_expr(e2, new_env2)
                return compose_subst(s3, subst1), t2

            elif op == "if":
                if len(items) != 4:
                    raise TypeInferenceError("SYNTAX_ERROR", "Malformed 'if'")
                s1, t1 = infer_expr(items[1], env)
                s2 = unify(t1, TCon("Bool"))
                subst1 = compose_subst(s2, s1)
                
                s3, t2 = infer_expr(items[2], env.apply(subst1))
                subst2 = compose_subst(s3, subst1)
                
                s4, t3 = infer_expr(items[3], env.apply(subst2))
                subst3 = compose_subst(s4, subst2)
                
                s5 = unify(t2.apply(subst3), t3)
                subst4 = compose_subst(s5, subst3)
                return subst4, t3.apply(subst4)

            elif op == "match":
                if len(items) < 2:
                    raise TypeInferenceError("SYNTAX_ERROR", "Malformed 'match'")
                target_expr = items[1]
                branches = items[2:]
                if not branches:
                    raise TypeInferenceError("SYNTAX_ERROR", "Match must have branches")

                s_target, t_target = infer_expr(target_expr, env)
                
                # Parse branches and determine ADT type family
                parsed_branches = []
                constructors_seen = set()
                adt_type = None # "Option" or "List"

                for branch in branches:
                    if not isinstance(branch, SList) or len(branch) != 2:
                        raise TypeInferenceError("SYNTAX_ERROR", "Malformed match branch")
                    pat = branch[0]
                    body = branch[1]
                    
                    if isinstance(pat, SAtom):
                        c_name = pat.val
                        if c_name == "none":
                            if adt_type and adt_type != "Option":
                                raise TypeInferenceError("UNIFICATION_MISMATCH", "Mixed ADT patterns in match")
                            adt_type = "Option"
                            if c_name in constructors_seen:
                                raise TypeInferenceError("SYNTAX_ERROR", "Duplicate constructor pattern")
                            constructors_seen.add(c_name)
                            parsed_branches.append((c_name, [], body))
                        elif c_name == "nil":
                            if adt_type and adt_type != "List":
                                raise TypeInferenceError("UNIFICATION_MISMATCH", "Mixed ADT patterns in match")
                            adt_type = "List"
                            if c_name in constructors_seen:
                                raise TypeInferenceError("SYNTAX_ERROR", "Duplicate constructor pattern")
                            constructors_seen.add(c_name)
                            parsed_branches.append((c_name, [], body))
                        else:
                            raise TypeInferenceError("SYNTAX_ERROR", f"Invalid pattern {c_name}")
                    elif isinstance(pat, SList):
                        if not pat.items or not isinstance(pat.items[0], SAtom):
                            raise TypeInferenceError("SYNTAX_ERROR", "Invalid pattern structure")
                        c_name = pat.items[0].val
                        if c_name == "some":
                            if len(pat.items) != 2 or not isinstance(pat.items[1], SAtom):
                                raise TypeInferenceError("SYNTAX_ERROR", "Invalid 'some' pattern")
                            if adt_type and adt_type != "Option":
                                raise TypeInferenceError("UNIFICATION_MISMATCH", "Mixed ADT patterns in match")
                            adt_type = "Option"
                            if c_name in constructors_seen:
                                raise TypeInferenceError("SYNTAX_ERROR", "Duplicate constructor pattern")
                            constructors_seen.add(c_name)
                            parsed_branches.append((c_name, [pat.items[1].val], body))
                        elif c_name == "cons":
                            if len(pat.items) != 3 or not isinstance(pat.items[1], SAtom) or not isinstance(pat.items[2], SAtom):
                                raise TypeInferenceError("SYNTAX_ERROR", "Invalid 'cons' pattern")
                            h_var = pat.items[1].val
                            t_var = pat.items[2].val
                            if h_var == t_var:
                                raise TypeInferenceError("SYNTAX_ERROR", "Cons pattern variables must be distinct")
                            if adt_type and adt_type != "List":
                                raise TypeInferenceError("UNIFICATION_MISMATCH", "Mixed ADT patterns in match")
                            adt_type = "List"
                            if c_name in constructors_seen:
                                raise TypeInferenceError("SYNTAX_ERROR", "Duplicate constructor pattern")
                            constructors_seen.add(c_name)
                            parsed_branches.append((c_name, [h_var, t_var], body))
                        else:
                            raise TypeInferenceError("SYNTAX_ERROR", f"Invalid pattern {c_name}")
                    else:
                        raise TypeInferenceError("SYNTAX_ERROR", "Invalid pattern")

                # Exhaustiveness check
                if adt_type == "Option":
                    if "none" not in constructors_seen or "some" not in constructors_seen:
                        raise TypeInferenceError("NON_EXHAUSTIVE_MATCH", "Non-exhaustive match for Option")
                elif adt_type == "List":
                    if "nil" not in constructors_seen or "cons" not in constructors_seen:
                        raise TypeInferenceError("NON_EXHAUSTIVE_MATCH", "Non-exhaustive match for List")
                else:
                    raise TypeInferenceError("SYNTAX_ERROR", "Unknown match type")

                # Unify target type with Option[a] or List[a]
                a_tv = fresh_tvar()
                expected_target_type = TCon(adt_type, [a_tv])
                current_subst = compose_subst(unify(t_target, expected_target_type), s_target)

                # Type check branches
                result_tv = fresh_tvar()
                current_env = env.apply(current_subst)

                for c_name, p_vars, body in parsed_branches:
                    branch_env = current_env
                    if c_name == "none" or c_name == "nil":
                        pass
                    elif c_name == "some":
                        # p_vars is [x], type is a_tv
                        branch_env = branch_env.extend(p_vars[0], Scheme([], a_tv.apply(current_subst)))
                    elif c_name == "cons":
                        # p_vars is [h, t], types are a_tv and List[a_tv]
                        h_type = a_tv.apply(current_subst)
                        t_type = TCon("List", [a_tv]).apply(current_subst)
                        branch_env = branch_env.extend(p_vars[0], Scheme([], h_type))
                        branch_env = branch_env.extend(p_vars[1], Scheme([], t_type))

                    s_body, t_body = infer_expr(body, branch_env)
                    current_subst = compose_subst(s_body, current_subst)
                    s_unify = unify(t_body.apply(current_subst), result_tv.apply(current_subst))
                    current_subst = compose_subst(s_unify, current_subst)

                return current_subst, result_tv.apply(current_subst)

        # General Application syntax sugar: (f a1 a2 ...) -> (((f a1) a2) ...)
        # Check if head is a normal expression (not special form)
        special_forms = {"fun", "app", "let", "letrec", "if", "match"}
        is_special = isinstance(head, SAtom) and head.val in special_forms

        if not is_special and len(items) >= 2:
            # Desugar to left-nested app calls
            curr = SList([SAtom("app"), items[0], items[1]])
            for item in items[2:]:
                curr = SList([SAtom("app"), curr, item])
            return infer_expr(curr, env)

        raise TypeInferenceError("SYNTAX_ERROR", "Invalid expression form")

    raise TypeInferenceError("SYNTAX_ERROR", "Invalid expression")

# --- Normalization ---

def normalize_type(t: Type) -> str:
    ftvs = list(t.ftv())
    # Order ftvs by first appearance in type string / traversal
    # A simple way: do an in-order walk of the type tree to collect TVars uniquely.
    ordered_vars = []
    def collect(tp: Type):
        if isinstance(tp, TVar):
            if tp.name not in ordered_vars:
                ordered_vars.append(tp.name)
        elif isinstance(tp, TCon):
            for arg in tp.args:
                collect(arg)
        elif isinstance(tp, TArrow):
            collect(tp.from_t)
            collect(tp.to_t)
    collect(t)

    # Build substitution mapping to a, b, c, ...
    subst = {}
    for i, v in enumerate(ordered_vars):
        if i < 26:
            new_name = chr(ord('a') + i)
        else:
            new_name = f"t{i - 26}"
        subst[v] = TVar(new_name)

    normalized_t = t.apply(subst)
    type_str = normalized_t.to_string()

    if ordered_vars:
        # Generate forall prefix using the new names
        new_ordered_names = [subst[v].name for v in ordered_vars]
        # Ensure alphabetical / unique sorted order for forall, or keep appearance order?
        # Specification says: "按从左到右...首次出现顺序将所有自由类型变量依次重命名"
        # So keep ordered_vars order.
        return f"forall {', '.join(new_ordered_names)}. {type_str}"
    else:
        return type_str

# --- Initial Environment ---

def get_initial_env() -> TypeEnv:
    # Builtins:
    # +, -, *: Int -> Int -> Int
    # ==: forall a. a -> a -> Bool
    # <: Int -> Int -> Bool
    # not: Bool -> Bool
    # pair: forall a b. a -> b -> Pair[a, b]
    # fst: forall a b. Pair[a, b] -> a
    # snd: forall a b. Pair[a, b] -> b
    # nil: forall a. List[a]
    # cons: forall a. a -> List[a] -> List[a]
    # none: forall a. Option[a]
    # some: forall a. a -> Option[a]

    int_t = TCon("Int")
    bool_t = TCon("Bool")
    bin_op_t = TArrow(int_t, TArrow(int_t, int_t))
    cmp_op_t = TArrow(int_t, TArrow(int_t, bool_t))

    a = TVar("a")
    b = TVar("b")

    eq_t = TArrow(a, TArrow(a, bool_t))
    pair_t = TArrow(a, TArrow(b, TCon("Pair", [a, b])))
    fst_t = TArrow(TCon("Pair", [a, b]), a)
    snd_t = TArrow(TCon("Pair", [a, b]), b)
    nil_t = TCon("List", [a])
    cons_t = TArrow(a, TArrow(TCon("List", [a]), TCon("List", [a])))
    none_t = TCon("Option", [a])
    some_t = TArrow(a, TCon("Option", [a]))

    env = TypeEnv()
    env = env.extend("+", Scheme([], bin_op_t))
    env = env.extend("-", Scheme([], bin_op_t))
    env = env.extend("*", Scheme([], bin_op_t))
    env = env.extend("==", Scheme(["a"], eq_t))
    env = env.extend("<", Scheme([], cmp_op_t))
    env = env.extend("not", Scheme([], TArrow(bool_t, bool_t)))
    env = env.extend("pair", Scheme(["a", "b"], pair_t))
    env = env.extend("fst", Scheme(["a", "b"], fst_t))
    env = env.extend("snd", Scheme(["a", "b"], snd_t))
    env = env.extend("nil", Scheme(["a"], nil_t))
    env = env.extend("cons", Scheme(["a"], cons_t))
    env = env.extend("none", Scheme(["a"], none_t))
    env = env.extend("some", Scheme(["a"], some_t))
    return env

# --- Main API ---

def infer(source: str) -> str:
    global _fresh_counter
    _fresh_counter = 0

    expr = parse(source)
    env = get_initial_env()
    subst, t = infer_expr(expr, env)
    final_type = t.apply(subst)
    return normalize_type(final_type)
