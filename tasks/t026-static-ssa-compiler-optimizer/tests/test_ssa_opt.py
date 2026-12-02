import ast
import copy
import inspect
import sys
from pathlib import Path

import pytest

import ssa_opt
from ssa_opt import (
    compute_dominance_frontiers,
    compute_dominators,
    compute_idom,
    interpret,
    optimize_ssa,
    to_ssa,
)


def _cfg_succs(term):
    if term[0] == "jmp":
        return [term[1]]
    if term[0] == "br":
        return [term[2]] if term[2] == term[3] else [term[2], term[3]]
    return []


def _verify_ssa_invariants(cfg: dict) -> None:
    """Strictly verify all 5 formal SSA invariants on a CFG."""
    entry = cfg["entry"]
    blocks = cfg["blocks"]
    params = cfg.get("params", [])
    assert entry in blocks

    # 1. Reachability: zero unreachable blocks
    dom = compute_dominators(cfg)
    assert set(dom.keys()) == set(blocks.keys()), "Unreachable blocks must be removed in SSA"

    # Build predecessor sets
    preds: dict[str, set[str]] = {b: set() for b in blocks}
    for b, blk in blocks.items():
        for s in _cfg_succs(blk["term"]):
            assert s in blocks, f"Dangling successor {s!r} from {b!r}"
            preds[s].add(b)

    # 2. All phis at start of block, and 3. Single Static Assignment
    def_loc: dict[str, tuple[str, int]] = {}
    for p in params:
        assert p not in def_loc, f"Duplicate param {p!r}"
        def_loc[p] = (entry, -1)

    for b, blk in blocks.items():
        seen_non_phi = False
        for idx, ins in enumerate(blk["instrs"]):
            op = ins[0]
            if op == "phi":
                assert not seen_non_phi, f"Phi appears after non-phi in block {b!r}"
            else:
                seen_non_phi = True
            dst = ins[1]
            assert dst not in def_loc, f"SSA violation: variable {dst!r} defined more than once"
            def_loc[dst] = (b, idx)

    # 4. Phi incoming integrity & predecessor dominance
    # 5. Non-phi and terminator use dominance
    for b, blk in blocks.items():
        for idx, ins in enumerate(blk["instrs"]):
            op = ins[0]
            if op == "phi":
                incoming = ins[2]
                assert set(incoming.keys()) == preds[b], (
                    f"Phi {ins[1]!r} in {b!r} incoming keys {set(incoming.keys())} != preds {preds[b]}"
                )
                for pred_bb, var in incoming.items():
                    assert var in def_loc, f"Undefined variable {var!r} in phi {ins[1]!r}"
                    def_bb, _ = def_loc[var]
                    assert def_bb in dom[pred_bb], (
                        f"Phi operand {var!r} (defined in {def_bb!r}) does not dominate pred {pred_bb!r}"
                    )
            else:
                uses = []
                if op == "copy":
                    uses = [ins[2]]
                elif op == "binop":
                    uses = [ins[3], ins[4]]
                for u in uses:
                    assert u in def_loc, f"Undefined variable {u!r} in block {b!r}"
                    def_bb, def_idx = def_loc[u]
                    if def_bb == b:
                        assert def_idx < idx, f"Use of {u!r} before def in block {b!r}"
                    else:
                        assert def_bb in dom[b], (
                            f"Def of {u!r} in {def_bb!r} does not dominate use in {b!r}"
                        )

        term = blk["term"]
        term_uses = [term[1]] if term[0] in ("br", "ret") else []
        for u in term_uses:
            assert u in def_loc, f"Undefined terminator variable {u!r} in block {b!r}"
            def_bb, _ = def_loc[u]
            assert def_bb in dom[b], (
                f"Def of terminator var {u!r} in {def_bb!r} does not dominate {b!r}"
            )


def _count_ops(cfg: dict, op_name: str) -> int:
    return sum(
        1
        for blk in cfg["blocks"].values()
        for ins in blk["instrs"]
        if ins[0] == op_name
    )


# ---------------------------------------------------------------------------
# Benchmark CFG Builders
# ---------------------------------------------------------------------------

def _diamond_cfg() -> dict:
    return {
        "entry": "B0",
        "params": ["c", "x"],
        "blocks": {
            "B0": {
                "instrs": [["const", "k1", 10], ["const", "k2", 20]],
                "term": ["br", "c", "B1", "B2"],
            },
            "B1": {
                "instrs": [["binop", "r", "add", "x", "k1"]],
                "term": ["jmp", "B3"],
            },
            "B2": {
                "instrs": [["binop", "r", "sub", "x", "k2"]],
                "term": ["jmp", "B3"],
            },
            "B3": {
                "instrs": [],
                "term": ["ret", "r"],
            },
        },
    }


def _factorial_cfg() -> dict:
    return {
        "entry": "entry",
        "params": ["n"],
        "blocks": {
            "entry": {
                "instrs": [["const", "res", 1], ["const", "one", 1]],
                "term": ["jmp", "header"],
            },
            "header": {
                "instrs": [["binop", "cond", "gt", "n", "one"]],
                "term": ["br", "cond", "body", "exit"],
            },
            "body": {
                "instrs": [
                    ["binop", "res", "mul", "res", "n"],
                    ["binop", "n", "sub", "n", "one"],
                ],
                "term": ["jmp", "header"],
            },
            "exit": {
                "instrs": [],
                "term": ["ret", "res"],
            },
        },
    }


def _gcd_cfg() -> dict:
    return {
        "entry": "entry",
        "params": ["a", "b"],
        "blocks": {
            "entry": {
                "instrs": [["const", "zero", 0]],
                "term": ["jmp", "loop"],
            },
            "loop": {
                "instrs": [["binop", "cond", "gt", "b", "zero"]],
                "term": ["br", "cond", "body", "done"],
            },
            "body": {
                "instrs": [
                    ["binop", "t", "mod", "a", "b"],
                    ["copy", "a", "b"],
                    ["copy", "b", "t"],
                ],
                "term": ["jmp", "loop"],
            },
            "done": {
                "instrs": [],
                "term": ["ret", "a"],
            },
        },
    }


def _fibonacci_cfg() -> dict:
    return {
        "entry": "entry",
        "params": ["n"],
        "blocks": {
            "entry": {
                "instrs": [
                    ["const", "a", 0],
                    ["const", "b", 1],
                    ["const", "i", 0],
                    ["const", "one", 1],
                ],
                "term": ["jmp", "hdr"],
            },
            "hdr": {
                "instrs": [["binop", "cond", "lt", "i", "n"]],
                "term": ["br", "cond", "body", "exit"],
            },
            "body": {
                "instrs": [
                    ["binop", "nxt", "add", "a", "b"],
                    ["copy", "a", "b"],
                    ["copy", "b", "nxt"],
                    ["binop", "i", "add", "i", "one"],
                ],
                "term": ["jmp", "hdr"],
            },
            "exit": {
                "instrs": [],
                "term": ["ret", "a"],
            },
        },
    }


def _nested_loop_cond_cfg() -> dict:
    # Computes sum_{i=0}^{n-1} sum_{j=0}^{m-1} (i*j if (i+j) % 2 == 0 else -(i+j))
    return {
        "entry": "entry",
        "params": ["n", "m"],
        "blocks": {
            "entry": {
                "instrs": [
                    ["const", "zero", 0],
                    ["const", "one", 1],
                    ["const", "two", 2],
                    ["const", "acc", 0],
                    ["const", "i", 0],
                ],
                "term": ["jmp", "outer_hdr"],
            },
            "outer_hdr": {
                "instrs": [["binop", "oc", "lt", "i", "n"]],
                "term": ["br", "oc", "outer_body", "done"],
            },
            "outer_body": {
                "instrs": [["const", "j", 0]],
                "term": ["jmp", "inner_hdr"],
            },
            "inner_hdr": {
                "instrs": [["binop", "ic", "lt", "j", "m"]],
                "term": ["br", "ic", "inner_body", "outer_latch"],
            },
            "inner_body": {
                "instrs": [
                    ["binop", "s", "add", "i", "j"],
                    ["binop", "rem", "mod", "s", "two"],
                    ["binop", "is_even", "eq", "rem", "zero"],
                ],
                "term": ["br", "is_even", "even_arm", "odd_arm"],
            },
            "even_arm": {
                "instrs": [
                    ["binop", "prod", "mul", "i", "j"],
                    ["binop", "acc", "add", "acc", "prod"],
                ],
                "term": ["jmp", "inner_latch"],
            },
            "odd_arm": {
                "instrs": [
                    ["binop", "acc", "sub", "acc", "s"],
                ],
                "term": ["jmp", "inner_latch"],
            },
            "inner_latch": {
                "instrs": [["binop", "j", "add", "j", "one"]],
                "term": ["jmp", "inner_hdr"],
            },
            "outer_latch": {
                "instrs": [["binop", "i", "add", "i", "one"]],
                "term": ["jmp", "outer_hdr"],
            },
            "done": {
                "instrs": [],
                "term": ["ret", "acc"],
            },
        },
    }


def _irreducible_cfg() -> dict:
    # Two-entry loop: entry -> {A, B}; A <-> B; both can exit to E
    return {
        "entry": "entry",
        "params": ["flag", "k"],
        "blocks": {
            "entry": {
                "instrs": [
                    ["const", "one", 1],
                    ["const", "zero", 0],
                    ["const", "acc", 0],
                ],
                "term": ["br", "flag", "A", "B"],
            },
            "A": {
                "instrs": [
                    ["binop", "acc", "add", "acc", "one"],
                    ["binop", "k", "sub", "k", "one"],
                    ["binop", "ca", "gt", "k", "zero"],
                ],
                "term": ["br", "ca", "B", "E"],
            },
            "B": {
                "instrs": [
                    ["const", "two", 2],
                    ["binop", "acc", "add", "acc", "two"],
                    ["binop", "k", "sub", "k", "one"],
                    ["binop", "cb", "gt", "k", "zero"],
                ],
                "term": ["br", "cb", "A", "E"],
            },
            "E": {
                "instrs": [],
                "term": ["ret", "acc"],
            },
        },
    }


# ---------------------------------------------------------------------------
# 22 Rigorous Tests
# ---------------------------------------------------------------------------

def test_01_dominators_and_idom_linear_and_diamond():
    cfg = _diamond_cfg()
    dom = compute_dominators(cfg)
    assert dom == {
        "B0": {"B0"},
        "B1": {"B0", "B1"},
        "B2": {"B0", "B2"},
        "B3": {"B0", "B3"},
    }
    idom = compute_idom(cfg)
    assert idom == {"B0": None, "B1": "B0", "B2": "B0", "B3": "B0"}
    df = compute_dominance_frontiers(cfg)
    assert df == {"B0": set(), "B1": {"B3"}, "B2": {"B3"}, "B3": set()}


def test_02_dominators_and_df_while_loop():
    cfg = _factorial_cfg()
    dom = compute_dominators(cfg)
    assert dom == {
        "entry": {"entry"},
        "header": {"entry", "header"},
        "body": {"entry", "header", "body"},
        "exit": {"entry", "header", "exit"},
    }
    assert compute_idom(cfg) == {
        "entry": None,
        "header": "entry",
        "body": "header",
        "exit": "header",
    }
    df = compute_dominance_frontiers(cfg)
    assert df == {
        "entry": set(),
        "header": {"header"},
        "body": {"header"},
        "exit": set(),
    }


def test_03_dominators_and_df_nested_loops():
    cfg = _nested_loop_cond_cfg()
    idom = compute_idom(cfg)
    assert idom["entry"] is None
    assert idom["outer_hdr"] == "entry"
    assert idom["outer_body"] == "outer_hdr"
    assert idom["inner_hdr"] == "outer_body"
    assert idom["inner_body"] == "inner_hdr"
    assert idom["even_arm"] == "inner_body"
    assert idom["odd_arm"] == "inner_body"
    assert idom["inner_latch"] == "inner_body"
    assert idom["outer_latch"] == "inner_hdr"
    assert idom["done"] == "outer_hdr"

    df = compute_dominance_frontiers(cfg)
    assert df["even_arm"] == {"inner_latch"}
    assert df["odd_arm"] == {"inner_latch"}
    assert df["inner_latch"] == {"inner_hdr"}
    assert df["inner_hdr"] == {"inner_hdr", "outer_hdr"}
    assert df["outer_latch"] == {"outer_hdr"}
    assert df["outer_hdr"] == {"outer_hdr"}


def test_04_dominators_and_df_irreducible_cfg():
    cfg = _irreducible_cfg()
    dom = compute_dominators(cfg)
    assert dom == {
        "entry": {"entry"},
        "A": {"entry", "A"},
        "B": {"entry", "B"},
        "E": {"entry", "E"},
    }
    assert compute_idom(cfg) == {"entry": None, "A": "entry", "B": "entry", "E": "entry"}
    df = compute_dominance_frontiers(cfg)
    assert df == {
        "entry": set(),
        "A": {"B", "E"},
        "B": {"A", "E"},
        "E": set(),
    }


def test_05_dominators_ignore_unreachable_and_entry_self_loop():
    # Entry self-loop + unreachable island
    cfg = {
        "entry": "B0",
        "params": ["n"],
        "blocks": {
            "B0": {
                "instrs": [
                    ["const", "one", 1],
                    ["const", "zero", 0],
                    ["binop", "n", "sub", "n", "one"],
                    ["binop", "c", "gt", "n", "zero"],
                ],
                "term": ["br", "c", "B0", "B1"],
            },
            "B1": {"instrs": [], "term": ["ret", "n"]},
            "DEAD1": {"instrs": [], "term": ["jmp", "DEAD2"]},
            "DEAD2": {"instrs": [], "term": ["jmp", "DEAD1"]},
        },
    }
    dom = compute_dominators(cfg)
    assert set(dom.keys()) == {"B0", "B1"}
    assert dom == {"B0": {"B0"}, "B1": {"B0", "B1"}}
    assert compute_idom(cfg) == {"B0": None, "B1": "B0"}
    df = compute_dominance_frontiers(cfg)
    assert df == {"B0": {"B0"}, "B1": set()}


def test_06_interpreter_all_binops_and_semantics():
    ops_and_expected = [
        ("add", 7, 3, 10),
        ("sub", 7, 3, 4),
        ("mul", -4, 5, -20),
        ("div", -7, 2, -4),
        ("mod", -7, 2, 1),
        ("eq", 5, 5, 1),
        ("eq", 5, 6, 0),
        ("lt", 2, 5, 1),
        ("lt", 5, 2, 0),
        ("gt", 5, 2, 1),
        ("gt", 2, 5, 0),
        ("and", 3, -1, 1),
        ("and", 3, 0, 0),
        ("or", 0, -5, 1),
        ("or", 0, 0, 0),
    ]
    for op, a, b, expected in ops_and_expected:
        cfg = {
            "entry": "B0",
            "params": ["a", "b"],
            "blocks": {
                "B0": {
                    "instrs": [["binop", "r", op, "a", "b"]],
                    "term": ["ret", "r"],
                }
            },
        }
        env = {"a": a, "b": b}
        assert interpret(cfg, env) == expected
        assert env == {"a": a, "b": b}  # env not mutated

    # Division by zero raises ZeroDivisionError
    div0 = {
        "entry": "B0",
        "params": ["a", "b"],
        "blocks": {"B0": {"instrs": [["binop", "r", "div", "a", "b"]], "term": ["ret", "r"]}},
    }
    with pytest.raises(ZeroDivisionError):
        interpret(div0, {"a": 10, "b": 0})

    # Infinite loop hits max_steps -> RuntimeError
    inf = {
        "entry": "B0",
        "params": [],
        "blocks": {"B0": {"instrs": [["const", "x", 1]], "term": ["jmp", "B0"]}},
    }
    with pytest.raises(RuntimeError):
        interpret(inf, {}, max_steps=50)


def test_07_interpreter_parallel_phi_swap_semantics():
    # Direct SSA loop performing simultaneous swap: (a, b) <- (b, a) for `steps` iterations
    ssa_swap = {
        "entry": "entry",
        "params": ["a0", "b0", "steps"],
        "blocks": {
            "entry": {
                "instrs": [["const", "zero", 0], ["const", "one", 1]],
                "term": ["jmp", "loop"],
            },
            "loop": {
                "instrs": [
                    ["phi", "a", {"entry": "a0", "body": "b"}],
                    ["phi", "b", {"entry": "b0", "body": "a"}],
                    ["phi", "k", {"entry": "steps", "body": "k_next"}],
                    ["binop", "cond", "gt", "k", "zero"],
                ],
                "term": ["br", "cond", "body", "exit"],
            },
            "body": {
                "instrs": [["binop", "k_next", "sub", "k", "one"]],
                "term": ["jmp", "loop"],
            },
            "exit": {
                "instrs": [
                    ["const", "ten", 10],
                    ["binop", "a_scaled", "mul", "a", "ten"],
                    ["binop", "packed", "add", "a_scaled", "b"],
                ],
                "term": ["ret", "packed"],
            },
        },
    }
    _verify_ssa_invariants(ssa_swap)
    # 0 swaps -> (3, 7) => 37; 1 swap -> (7, 3) => 73; 2 swaps -> 37; 5 swaps -> 73
    assert interpret(ssa_swap, {"a0": 3, "b0": 7, "steps": 0}) == 37
    assert interpret(ssa_swap, {"a0": 3, "b0": 7, "steps": 1}) == 73
    assert interpret(ssa_swap, {"a0": 3, "b0": 7, "steps": 2}) == 37
    assert interpret(ssa_swap, {"a0": 3, "b0": 7, "steps": 5}) == 73


def test_08_to_ssa_diamond_minimal_phi():
    cfg = _diamond_cfg()
    ssa = to_ssa(cfg)
    _verify_ssa_invariants(ssa)

    # Minimal phi check: only B3 should have a phi, and exactly 1 phi
    assert _count_ops({"blocks": {"B0": ssa["blocks"]["B0"]}}, "phi") == 0
    assert _count_ops({"blocks": {"B1": ssa["blocks"]["B1"]}}, "phi") == 0
    assert _count_ops({"blocks": {"B2": ssa["blocks"]["B2"]}}, "phi") == 0
    b3_phis = [ins for ins in ssa["blocks"]["B3"]["instrs"] if ins[0] == "phi"]
    assert len(b3_phis) == 1

    for c in (0, 1):
        for x in (-5, 0, 17):
            assert interpret(ssa, {"c": c, "x": x}) == interpret(cfg, {"c": c, "x": x})


def test_09_to_ssa_factorial_loop():
    cfg = _factorial_cfg()
    ssa = to_ssa(cfg)
    _verify_ssa_invariants(ssa)

    # Phis only in loop header
    for b, blk in ssa["blocks"].items():
        phis = [ins for ins in blk["instrs"] if ins[0] == "phi"]
        if b == "header":
            assert len(phis) == 2
        else:
            assert len(phis) == 0

    for n, expected in [(0, 1), (1, 1), (2, 2), (5, 120), (7, 5040)]:
        assert interpret(cfg, {"n": n}) == expected
        assert interpret(ssa, {"n": n}) == expected


def test_10_to_ssa_gcd_loop():
    cfg = _gcd_cfg()
    ssa = to_ssa(cfg)
    _verify_ssa_invariants(ssa)

    for a, b, expected in [(48, 18, 6), (1071, 462, 21), (17, 13, 1), (0, 5, 5), (9, 0, 9)]:
        assert interpret(cfg, {"a": a, "b": b}) == expected
        assert interpret(ssa, {"a": a, "b": b}) == expected


def test_11_to_ssa_fibonacci_parallel_update():
    cfg = _fibonacci_cfg()
    ssa = to_ssa(cfg)
    _verify_ssa_invariants(ssa)

    fib_expected = [(0, 0), (1, 1), (2, 1), (3, 2), (5, 5), (10, 55), (14, 377)]
    for n, expected in fib_expected:
        assert interpret(cfg, {"n": n}) == expected
        assert interpret(ssa, {"n": n}) == expected


def test_12_to_ssa_nested_conditionals_and_loops():
    cfg = _nested_loop_cond_cfg()
    ssa = to_ssa(cfg)
    _verify_ssa_invariants(ssa)

    for n, m in [(0, 0), (1, 4), (4, 1), (4, 5), (6, 6)]:
        assert interpret(ssa, {"n": n, "m": m}) == interpret(cfg, {"n": n, "m": m})


def test_13_to_ssa_irreducible_cfg_and_entry_self_loop():
    # 1. Irreducible two-entry loop
    irr = _irreducible_cfg()
    ssa_irr = to_ssa(irr)
    _verify_ssa_invariants(ssa_irr)
    for flag in (0, 1):
        for k in (1, 2, 3, 6):
            assert interpret(ssa_irr, {"flag": flag, "k": k}) == interpret(
                irr, {"flag": flag, "k": k}
            )

    # 2. Entry self-loop CFG
    self_loop = {
        "entry": "B0",
        "params": ["n"],
        "blocks": {
            "B0": {
                "instrs": [
                    ["const", "one", 1],
                    ["const", "zero", 0],
                    ["binop", "n", "sub", "n", "one"],
                    ["binop", "c", "gt", "n", "zero"],
                ],
                "term": ["br", "c", "B0", "B1"],
            },
            "B1": {"instrs": [], "term": ["ret", "n"]},
        },
    }
    ssa_sl = to_ssa(self_loop)
    _verify_ssa_invariants(ssa_sl)
    for n in (1, 2, 5):
        assert interpret(ssa_sl, {"n": n}) == interpret(self_loop, {"n": n}) == 0


def test_14_to_ssa_prunes_unreachable_and_does_not_mutate_input():
    cfg = {
        "entry": "B0",
        "params": ["c", "x"],
        "blocks": {
            "B0": {"instrs": [["const", "r", 0]], "term": ["br", "c", "B1", "B2"]},
            "B1": {
                "instrs": [
                    ["const", "local_only", 99],
                    ["binop", "r", "add", "x", "local_only"],
                ],
                "term": ["jmp", "B3"],
            },
            "B2": {"instrs": [["copy", "r", "x"]], "term": ["jmp", "B3"]},
            "B3": {"instrs": [], "term": ["ret", "r"]},
            "UNREACH": {
                "instrs": [["const", "r", 777]],
                "term": ["jmp", "B3"],
            },
        },
    }
    snapshot = copy.deepcopy(cfg)
    ssa = to_ssa(cfg)
    assert cfg == snapshot, "to_ssa must not mutate input CFG"
    assert "UNREACH" not in ssa["blocks"]
    _verify_ssa_invariants(ssa)
    # Only `r` needs a phi in B3; branch-local `local_only` must NOT create a bogus phi
    assert len([ins for ins in ssa["blocks"]["B3"]["instrs"] if ins[0] == "phi"]) == 1
    assert interpret(ssa, {"c": 1, "x": 5}) == 104
    assert interpret(ssa, {"c": 0, "x": 5}) == 5


def test_15_sccp_constant_expression_chain_folding():
    cfg = {
        "entry": "B0",
        "params": [],
        "blocks": {
            "B0": {
                "instrs": [
                    ["const", "a", 6],
                    ["const", "b", 7],
                    ["binop", "c", "mul", "a", "b"],
                    ["copy", "d", "c"],
                    ["const", "e", 8],
                    ["binop", "f", "add", "d", "e"],
                ],
                "term": ["ret", "f"],
            }
        },
    }
    ssa = to_ssa(cfg)
    opt = optimize_ssa(ssa)
    _verify_ssa_invariants(opt)
    assert interpret(opt, {}) == 50
    assert _count_ops(opt, "binop") == 0
    assert _count_ops(opt, "copy") == 0


def test_16_sccp_constant_branch_folding_and_block_elimination():
    cfg = {
        "entry": "B0",
        "params": [],
        "blocks": {
            "B0": {
                "instrs": [
                    ["const", "a", 10],
                    ["const", "b", 3],
                    ["binop", "cond", "gt", "a", "b"],
                ],
                "term": ["br", "cond", "LIVE", "DEAD"],
            },
            "LIVE": {
                "instrs": [["const", "k", 4], ["binop", "res", "mul", "a", "k"]],
                "term": ["jmp", "JOIN"],
            },
            "DEAD": {
                "instrs": [["const", "res", 999]],
                "term": ["jmp", "JOIN"],
            },
            "JOIN": {
                "instrs": [["const", "two", 2], ["binop", "out", "add", "res", "two"]],
                "term": ["ret", "out"],
            },
        },
    }
    ssa = to_ssa(cfg)
    opt = optimize_ssa(ssa)
    _verify_ssa_invariants(opt)
    assert interpret(opt, {}) == 42
    assert "DEAD" not in opt["blocks"]
    assert opt["blocks"]["B0"]["term"] == ["jmp", "LIVE"]
    assert _count_ops(opt, "binop") == 0
    assert _count_ops(opt, "phi") == 0


def test_17_sccp_phi_constant_through_dead_arm_with_param():
    # Crucial Wegman-Zadeck SCCP test:
    # DEAD arm sets res = x + 1 (BOTTOM/overdefined), LIVE arm sets res = 42.
    # Because condition (1 == 0) is constant False, DEAD arm is unexecutable,
    # so SCCP MUST ignore DEAD arm's overdefined input in JOIN's phi and fold JOIN to 42!
    cfg = {
        "entry": "B0",
        "params": ["x"],
        "blocks": {
            "B0": {
                "instrs": [
                    ["const", "one", 1],
                    ["const", "zero", 0],
                    ["binop", "cond", "eq", "one", "zero"],
                ],
                "term": ["br", "cond", "DEAD", "LIVE"],
            },
            "DEAD": {
                "instrs": [["binop", "res", "add", "x", "one"]],
                "term": ["jmp", "JOIN"],
            },
            "LIVE": {
                "instrs": [["const", "res", 42]],
                "term": ["jmp", "JOIN"],
            },
            "JOIN": {
                "instrs": [["const", "ten", 10], ["binop", "final", "add", "res", "ten"]],
                "term": ["ret", "final"],
            },
        },
    }
    ssa = to_ssa(cfg)
    opt = optimize_ssa(ssa)
    _verify_ssa_invariants(opt)
    assert "DEAD" not in opt["blocks"]
    assert _count_ops(opt, "phi") == 0
    assert _count_ops(opt, "binop") == 0
    for x in (-100, 0, 777):
        assert interpret(opt, {"x": x}) == 52


def test_18_sccp_constant_loop_and_overdefined_loop():
    # (a) Zero-trip constant loop folds away loop body completely
    zero_trip = {
        "entry": "entry",
        "params": ["x"],
        "blocks": {
            "entry": {
                "instrs": [["const", "i", 5], ["const", "lim", 5], ["const", "acc", 7]],
                "term": ["jmp", "hdr"],
            },
            "hdr": {
                "instrs": [["binop", "c", "lt", "i", "lim"]],
                "term": ["br", "c", "body", "exit"],
            },
            "body": {
                "instrs": [
                    ["binop", "acc", "add", "acc", "x"],
                    ["const", "one", 1],
                    ["binop", "i", "add", "i", "one"],
                ],
                "term": ["jmp", "hdr"],
            },
            "exit": {"instrs": [], "term": ["ret", "acc"]},
        },
    }
    opt_zt = optimize_ssa(to_ssa(zero_trip))
    _verify_ssa_invariants(opt_zt)
    assert "body" not in opt_zt["blocks"]
    assert _count_ops(opt_zt, "phi") == 0
    assert interpret(opt_zt, {"x": 999}) == 7

    # (b) Runtime-bounded loop with loop-invariant constant expression inside
    rt_loop = {
        "entry": "entry",
        "params": ["n"],
        "blocks": {
            "entry": {
                "instrs": [
                    ["const", "s", 0],
                    ["const", "i", 0],
                    ["const", "a", 3],
                    ["const", "b", 4],
                ],
                "term": ["jmp", "hdr"],
            },
            "hdr": {
                "instrs": [["binop", "c", "lt", "i", "n"]],
                "term": ["br", "c", "body", "exit"],
            },
            "body": {
                "instrs": [
                    ["binop", "step", "mul", "a", "b"],  # invariant 12!
                    ["binop", "s", "add", "s", "step"],
                    ["const", "one", 1],
                    ["binop", "i", "add", "i", "one"],
                ],
                "term": ["jmp", "hdr"],
            },
            "exit": {"instrs": [], "term": ["ret", "s"]},
        },
    }
    ssa_rt = to_ssa(rt_loop)
    opt_rt = optimize_ssa(ssa_rt)
    _verify_ssa_invariants(opt_rt)
    assert _count_ops(opt_rt, "binop") < _count_ops(ssa_rt, "binop")
    for n in (0, 1, 5, 10):
        assert interpret(opt_rt, {"n": n}) == 12 * n


def test_19_sccp_div_by_zero_in_dead_branch_safe():
    cfg = {
        "entry": "B0",
        "params": [],
        "blocks": {
            "B0": {
                "instrs": [["const", "zero", 0], ["const", "one", 1]],
                "term": ["br", "zero", "DEAD_DIV0", "SAFE"],
            },
            "DEAD_DIV0": {
                "instrs": [
                    ["binop", "bad", "div", "one", "zero"],
                    ["binop", "bad2", "mod", "one", "zero"],
                ],
                "term": ["ret", "bad"],
            },
            "SAFE": {
                "instrs": [["const", "ok", 123]],
                "term": ["ret", "ok"],
            },
        },
    }
    opt = optimize_ssa(to_ssa(cfg))
    _verify_ssa_invariants(opt)
    assert "DEAD_DIV0" not in opt["blocks"]
    assert interpret(opt, {}) == 123

    # Live div by zero must also NOT crash optimize_ssa, only interpret
    live_div0 = {
        "entry": "B0",
        "params": [],
        "blocks": {
            "B0": {
                "instrs": [
                    ["const", "a", 5],
                    ["const", "z", 0],
                    ["binop", "r", "div", "a", "z"],
                ],
                "term": ["ret", "r"],
            }
        },
    }
    opt_live = optimize_ssa(to_ssa(live_div0))
    _verify_ssa_invariants(opt_live)
    with pytest.raises(ZeroDivisionError):
        interpret(opt_live, {})


def test_20_dce_removes_dead_instructions_and_dead_phis():
    # Loop maintains BOTH live_sum and dead_sum (dead_sum forms a cyclic phi+add never returned!)
    cfg = {
        "entry": "entry",
        "params": ["n"],
        "blocks": {
            "entry": {
                "instrs": [
                    ["const", "i", 0],
                    ["const", "one", 1],
                    ["const", "live_sum", 0],
                    ["const", "dead_sum", 100],
                    ["const", "unused_k", 999],
                    ["binop", "unused_tmp", "mul", "n", "unused_k"],
                ],
                "term": ["jmp", "hdr"],
            },
            "hdr": {
                "instrs": [["binop", "cond", "lt", "i", "n"]],
                "term": ["br", "cond", "body", "exit"],
            },
            "body": {
                "instrs": [
                    ["binop", "live_sum", "add", "live_sum", "i"],
                    ["binop", "dead_sum", "add", "dead_sum", "n"],
                    ["binop", "i", "add", "i", "one"],
                ],
                "term": ["jmp", "hdr"],
            },
            "exit": {"instrs": [], "term": ["ret", "live_sum"]},
        },
    }
    ssa = to_ssa(cfg)
    assert _count_ops(ssa, "phi") == 3  # i, live_sum, dead_sum
    opt = optimize_ssa(ssa)
    _verify_ssa_invariants(opt)

    # dead_sum's cyclic phi and its add MUST be eliminated by mark-and-sweep DCE
    assert _count_ops(opt, "phi") == 2
    assert _count_ops(opt, "binop") == 3  # cond, live_sum+i, i+1
    for n in (0, 1, 5, 10):
        assert interpret(opt, {"n": n}) == n * (n - 1) // 2


def test_21_full_pipeline_end_to_end_differential():
    suite = [
        (_diamond_cfg(), [{"c": 0, "x": 10}, {"c": 1, "x": -3}]),
        (_factorial_cfg(), [{"n": 0}, {"n": 1}, {"n": 6}]),
        (_gcd_cfg(), [{"a": 84, "b": 36}, {"a": 101, "b": 10}, {"a": 0, "b": 7}]),
        (_fibonacci_cfg(), [{"n": 0}, {"n": 1}, {"n": 8}, {"n": 12}]),
        (_nested_loop_cond_cfg(), [{"n": 0, "m": 3}, {"n": 3, "m": 4}, {"n": 5, "m": 5}]),
        (_irreducible_cfg(), [{"flag": 0, "k": 5}, {"flag": 1, "k": 5}, {"flag": 1, "k": 1}]),
    ]

    for cfg, inputs in suite:
        cfg_copy = copy.deepcopy(cfg)
        ssa = to_ssa(cfg)
        assert cfg == cfg_copy, "to_ssa mutated input"
        _verify_ssa_invariants(ssa)

        ssa_copy = copy.deepcopy(ssa)
        opt = optimize_ssa(ssa)
        assert ssa == ssa_copy, "optimize_ssa mutated input"
        _verify_ssa_invariants(opt)

        for env in inputs:
            r_orig = interpret(cfg, env)
            r_ssa = interpret(ssa, env)
            r_opt = interpret(opt, env)
            assert r_orig == r_ssa == r_opt


def test_22_zero_third_party_imports():
    src_path = Path(inspect.getsourcefile(ssa_opt) or "")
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
