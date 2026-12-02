import ast
import inspect
import sys
from pathlib import Path

import pytest

import hm_infer
from hm_infer import TypeInferenceError, infer


def _assert_err(source: str, expected_code: str) -> None:
    with pytest.raises(TypeInferenceError) as exc_info:
        infer(source)
    assert exc_info.value.code == expected_code


def test_01_literals_and_comments():
    assert infer("42") == "Int"
    assert infer("-3") == "Int"
    assert infer("true") == "Bool"
    assert infer("false") == "Bool"
    assert infer('"hello\\nworld"') == "Str"
    assert infer("; leading comment\n  123  ; trailing comment\n") == "Int"


def test_02_builtin_env_signatures():
    assert infer("+") == "Int -> Int -> Int"
    assert infer("-") == "Int -> Int -> Int"
    assert infer("*") == "Int -> Int -> Int"
    assert infer("<") == "Int -> Int -> Bool"
    assert infer("not") == "Bool -> Bool"
    assert infer("==") == "forall a. a -> a -> Bool"
    assert infer("pair") == "forall a b. a -> b -> Pair[a, b]"
    assert infer("fst") == "forall a b. Pair[a, b] -> a"
    assert infer("snd") == "forall a b. Pair[a, b] -> b"
    assert infer("nil") == "forall a. List[a]"
    assert infer("cons") == "forall a. a -> List[a] -> List[a]"
    assert infer("none") == "forall a. Option[a]"
    assert infer("some") == "forall a. a -> Option[a]"


def test_03_explicit_app_and_multi_arg_sugar():
    assert infer("(app (app + 1) 2)") == "Int"
    assert infer("(+ 1 2)") == "Int"
    assert infer("(- 10 3)") == "Int"
    assert infer("(pair 1 \"ok\")") == "Pair[Int, Str]"
    assert infer("(fst (pair true 42))") == "Bool"
    assert infer("(snd (pair true 42))") == "Int"
    assert infer("(cons 1 (cons 2 nil))") == "List[Int]"


def test_04_combinators_id_const_compose_s():
    # Identity
    assert infer("(fun (x) x)") == "forall a. a -> a"
    # Const (K combinator)
    assert infer("(fun (x) (fun (y) x))") == "forall a b. a -> b -> a"
    # Compose: (b -> c) -> (a -> b) -> a -> c  => α-normalized: (a -> b) -> (c -> a) -> c -> b
    assert infer("(fun (f) (fun (g) (fun (x) (f (g x)))))") == (
        "forall a b c. (a -> b) -> (c -> a) -> c -> b"
    )
    # S combinator: (a -> b -> c) -> (a -> b) -> a -> c
    assert infer("(fun (x) (fun (y) (fun (z) ((x z) (y z)))))") == (
        "forall a b c. (a -> b -> c) -> (a -> b) -> a -> c"
    )


def test_05_let_polymorphism():
    src = "(let (id (fun (x) x)) (pair (id 1) (id true)))"
    assert infer(src) == "Pair[Int, Bool]"

    src2 = """
    (let (empty nil)
      (pair (cons 1 empty) (cons "a" empty)))
    """
    assert infer(src2) == "Pair[List[Int], List[Str]]"


def test_06_lambda_param_not_generalized():
    # Classic HM restriction: lambda-bound f is monomorphic
    _assert_err("(fun (f) (pair (f 1) (f true)))", "UNIFICATION_MISMATCH")


def test_07_ftv_env_prevents_unsound_generalization():
    # x is free in env when generalizing y, so y cannot be generalized to forall a. a
    src = "(fun (x) (let (y x) (pair (+ y 1) (not y))))"
    _assert_err(src, "UNIFICATION_MISMATCH")


def test_08_occurs_check_infinite_types():
    _assert_err("(fun (x) (x x))", "OCCURS_CHECK")
    _assert_err("(fun (f) (fun (x) (f (x x))))", "OCCURS_CHECK")
    _assert_err("(fun (x) (cons x x))", "OCCURS_CHECK")


def test_09_if_expression_and_mismatches():
    assert infer("(if true 1 2)") == "Int"
    assert infer("(fun (b) (fun (x) (if b (some x) none)))") == (
        "forall a. Bool -> a -> Option[a]"
    )
    _assert_err("(if 1 2 3)", "UNIFICATION_MISMATCH")
    _assert_err('(if true 1 "no")', "UNIFICATION_MISMATCH")


def test_10_letrec_factorial():
    src = """
    (letrec (fact (fun (n)
                    (if (== n 0)
                        1
                        (* n (fact (- n 1))))))
      fact)
    """
    assert infer(src) == "Int -> Int"


def test_11_letrec_polymorphic_length():
    src = """
    (letrec (length (fun (xs)
                      (match xs
                        (nil 0)
                        ((cons h t) (+ 1 (length t))))))
      (pair (length (cons 1 nil)) (length (cons "hi" nil))))
    """
    assert infer(src) == "Pair[Int, Int]"

    src_fn = """
    (letrec (length (fun (xs)
                      (match xs
                        ((cons h t) (+ 1 (length t)))
                        (nil 0))))
      length)
    """
    assert infer(src_fn) == "forall a. List[a] -> Int"


def test_12_letrec_polymorphic_map():
    src = """
    (letrec (map (fun (f)
                   (fun (xs)
                     (match xs
                       (nil nil)
                       ((cons h t) (cons (f h) (map f t)))))))
      map)
    """
    assert infer(src) == "forall a b. (a -> b) -> List[a] -> List[b]"


def test_13_letrec_polymorphic_foldl():
    src = """
    (letrec (foldl (fun (f)
                     (fun (acc)
                       (fun (xs)
                         (match xs
                           (nil acc)
                           ((cons h t) (foldl f (f acc h) t)))))))
      foldl)
    """
    assert infer(src) == "forall a b. (a -> b -> a) -> a -> List[b] -> a"


def test_14_option_match_both_orders():
    src1 = """
    (fun (f)
      (fun (opt)
        (match opt
          ((some x) (some (f x)))
          (none none))))
    """
    assert infer(src1) == "forall a b. (a -> b) -> Option[a] -> Option[b]"

    src2 = """
    (fun (d)
      (fun (opt)
        (match opt
          (none d)
          ((some x) x))))
    """
    assert infer(src2) == "forall a. a -> Option[a] -> a"


def test_15_list_match_head_option():
    src = """
    (fun (xs)
      (match xs
        ((cons h t) (some h))
        (nil none)))
    """
    assert infer(src) == "forall a. List[a] -> Option[a]"


def test_16_non_exhaustive_match_errors():
    _assert_err("(fun (o) (match o ((some x) x)))", "NON_EXHAUSTIVE_MATCH")
    _assert_err("(fun (o) (match o (none 0)))", "NON_EXHAUSTIVE_MATCH")
    _assert_err("(fun (xs) (match xs ((cons h t) h)))", "NON_EXHAUSTIVE_MATCH")
    _assert_err("(fun (xs) (match xs (nil 0)))", "NON_EXHAUSTIVE_MATCH")


def test_17_match_type_mismatch_errors():
    # Mixing Option and List patterns
    _assert_err(
        "(fun (x) (match x ((some a) 1) (nil 2)))",
        "UNIFICATION_MISMATCH",
    )
    # Scrutinee is Int, matched as Option
    _assert_err(
        "(match 42 ((some x) x) (none 0))",
        "UNIFICATION_MISMATCH",
    )
    # Branch bodies disagree (Int vs Bool)
    _assert_err(
        "(fun (o) (match o ((some x) 1) (none true)))",
        "UNIFICATION_MISMATCH",
    )


def test_18_shadow_scoping():
    # Inner let shadows outer x with a different type
    src = '(let (x 1) (let (x true) (not x)))'
    assert infer(src) == "Bool"

    # Match binder shadows outer variable
    src2 = """
    (let (x "outer")
      (match (some 10)
        ((some x) (+ x 1))
        (none 0)))
    """
    assert infer(src2) == "Int"

    # Lambda param shadows outer builtin
    src3 = "(fun (+) (not +))"
    assert infer(src3) == "Bool -> Bool"


def test_19_unbound_variable_errors():
    _assert_err("unknown_var", "UNBOUND_VAR")
    _assert_err("(fun (x) y)", "UNBOUND_VAR")
    _assert_err("(pair (let (z 1) z) z)", "UNBOUND_VAR")


def test_20_syntax_errors():
    bad_inputs = [
        "",
        "   ; only comment",
        "(+ 1 2",
        ")",
        "1 2",
        "()",
        "(fun () 1)",
        "(fun (x x) x)",
        "(app + 1 2)",
        "(let (x 1))",
        "(if true 1)",
        "(match none)",
        "(match none (none 1) (none 2))",
        "(match nil ((cons h h) 1) (nil 0))",
        '"unterminated string',
    ]
    for src in bad_inputs:
        _assert_err(src, "SYNTAX_ERROR")


def test_21_canonical_alpha_normalization_and_parens():
    # Flip: (a -> b -> c) -> b -> a -> c
    assert infer("(fun (f) (fun (x) (fun (y) (f y x))))") == (
        "forall a b c. (a -> b -> c) -> b -> a -> c"
    )
    # Twice: (a -> a) -> a -> a
    assert infer("(fun (f) (fun (x) (f (f x))))") == "forall a. (a -> a) -> a -> a"
    # Left-nested arrow needs nested parens: ((a -> b) -> c) -> ...
    assert infer("(fun (h) (h (fun (x) x)))") == "forall a b. ((a -> a) -> b) -> b"
    # Monomorphic function has NO forall prefix
    assert infer("(fun (x) (+ x 1))") == "Int -> Int"


def test_22_zero_third_party_imports():
    src_path = Path(inspect.getsourcefile(hm_infer) or "")
    assert src_path.exists()
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    stdlib = sys.stdlib_module_names
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
    third_party = imported - stdlib - {"__future__"}
    assert third_party == set(), f"Disallowed third-party imports: {sorted(third_party)}"
