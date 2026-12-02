import ast
import inspect
import random
import sys
from pathlib import Path

import pytest

import dred_datalog
from dred_datalog import DatalogEngine, StratificationError


def test_01_base_facts_insert_delete_idempotent():
    eng = DatalogEngine()
    assert eng.query("node") == set()

    eng.insert_fact("node", ("a",))
    eng.insert_fact("node", ("a",))
    eng.insert_fact("node", ("b",))
    assert eng.query("node") == {("a",), ("b",)}

    # Returned set must be a copy
    res = eng.query("node")
    res.add(("mutated",))
    assert eng.query("node") == {("a",), ("b",)}

    eng.delete_fact("node", ("nonexistent",))
    eng.delete_fact("node", ("a",))
    eng.delete_fact("node", ("a",))
    assert eng.query("node") == {("b",)}


def test_02_simple_projection_selection_and_joins():
    eng = DatalogEngine()
    eng.add_rule(("grandparent", ("?x", "?z")), [(True, "parent", ("?x", "?y")), (True, "parent", ("?y", "?z"))])
    eng.add_rule(("has_grandchild", ("?x",)), [(True, "grandparent", ("?x", "?z"))])

    eng.insert_fact("parent", ("alice", "bob"))
    eng.insert_fact("parent", ("bob", "carol"))
    eng.insert_fact("parent", ("bob", "dave"))

    assert eng.query("grandparent") == {("alice", "carol"), ("alice", "dave")}
    assert eng.query("has_grandchild") == {("alice",)}

    eng.delete_fact("parent", ("bob", "carol"))
    assert eng.query("grandparent") == {("alice", "dave")}
    assert eng.query("has_grandchild") == {("alice",)}

    eng.delete_fact("parent", ("bob", "dave"))
    assert eng.query("grandparent") == set()
    assert eng.query("has_grandchild") == set()


def test_03_transitive_closure_dag():
    eng = DatalogEngine()
    eng.add_rule(("reach", ("?x", "?y")), [(True, "edge", ("?x", "?y"))])
    eng.add_rule(("reach", ("?x", "?z")), [(True, "reach", ("?x", "?y")), (True, "edge", ("?y", "?z"))])

    for u, v in [(1, 2), (2, 3), (3, 4), (2, 5)]:
        eng.insert_fact("edge", (u, v))

    assert eng.query("reach") == {
        (1, 2), (1, 3), (1, 4), (1, 5),
        (2, 3), (2, 4), (2, 5),
        (3, 4),
    }

    eng.delete_fact("edge", (2, 3))
    assert eng.query("reach") == {(1, 2), (1, 5), (2, 5), (3, 4)}


def test_04_transitive_closure_cyclic_graph():
    eng = DatalogEngine()
    eng.add_rule(("reach", ("?x", "?y")), [(True, "edge", ("?x", "?y"))])
    eng.add_rule(("reach", ("?x", "?z")), [(True, "reach", ("?x", "?y")), (True, "edge", ("?y", "?z"))])

    for u, v in [("a", "b"), ("b", "c"), ("c", "a")]:
        eng.insert_fact("edge", (u, v))

    expected = {(u, v) for u in ("a", "b", "c") for v in ("a", "b", "c")}
    assert eng.query("reach") == expected

    # Breaking the cycle leaves a -> b -> c
    eng.delete_fact("edge", ("c", "a"))
    assert eng.query("reach") == {("a", "b"), ("b", "c"), ("a", "c")}


def test_05_dred_diamond_alternative_derivation_preservation():
    eng = DatalogEngine()
    eng.add_rule(("reach", ("?x",)), [(True, "start", ("?x",))])
    eng.add_rule(("reach", ("?y",)), [(True, "reach", ("?x",)), (True, "edge", ("?x", "?y"))])

    eng.insert_fact("start", ("s",))
    for u, v in [("s", "a"), ("s", "b"), ("a", "t"), ("b", "t")]:
        eng.insert_fact("edge", (u, v))

    assert eng.query("reach") == {("s",), ("a",), ("b",), ("t",)}

    # Delete left branch: t still reachable via s -> b -> t
    eng.delete_fact("edge", ("s", "a"))
    assert eng.query("reach") == {("s",), ("b",), ("t",)}

    # Delete right branch: t must now disappear
    eng.delete_fact("edge", ("b", "t"))
    assert eng.query("reach") == {("s",), ("b",)}


def test_06_dred_cyclic_triangle_alternative_path_vs_cut():
    eng = DatalogEngine()
    eng.add_rule(("reach", ("?x",)), [(True, "seed", ("?x",))])
    eng.add_rule(("reach", ("?y",)), [(True, "reach", ("?x",)), (True, "edge", ("?x", "?y"))])

    eng.insert_fact("seed", ("a",))
    # Triangle a -> b -> c -> a plus chord a -> c
    for u, v in [("a", "b"), ("b", "c"), ("c", "a"), ("a", "c")]:
        eng.insert_fact("edge", (u, v))

    assert eng.query("reach") == {("a",), ("b",), ("c",)}

    # Remove a -> b: c stays reachable via a -> c, b vanishes
    eng.delete_fact("edge", ("a", "b"))
    assert eng.query("reach") == {("a",), ("c",)}

    # Remove a -> c: c must vanish too
    eng.delete_fact("edge", ("a", "c"))
    assert eng.query("reach") == {("a",)}


def test_07_dred_isolated_cycle_ghost_elimination():
    """Classic DRed benchmark: deleting the bridge into a cycle must NOT leave self-supporting ghosts."""
    eng = DatalogEngine()
    eng.add_rule(("reach", ("?x",)), [(True, "seed", ("?x",))])
    eng.add_rule(("reach", ("?y",)), [(True, "reach", ("?x",)), (True, "edge", ("?x", "?y"))])

    eng.insert_fact("seed", (0,))
    # Bridge 0 -> 1 into a 3-cycle 1 -> 2 -> 3 -> 1 with tail 3 -> 4
    for u, v in [(0, 1), (1, 2), (2, 3), (3, 1), (3, 4)]:
        eng.insert_fact("edge", (u, v))

    assert eng.query("reach") == {(0,), (1,), (2,), (3,), (4,)}

    # Cut bridge 0 -> 1: 1, 2, 3, 4 must ALL disappear despite cycle 1 <-> 2 <-> 3
    eng.delete_fact("edge", (0, 1))
    assert eng.query("reach") == {(0,)}


def test_08_dred_edb_and_idb_same_predicate():
    eng = DatalogEngine()
    eng.add_rule(("ok", ("?x",)), [(True, "backup", ("?x",))])

    eng.insert_fact("ok", ("k1",))
    eng.insert_fact("backup", ("k1",))
    assert eng.query("ok") == {("k1",)}

    # Delete EDB fact ok("k1"): still derived via backup("k1")
    eng.delete_fact("ok", ("k1",))
    assert eng.query("ok") == {("k1",)}

    # Delete backup("k1"): now ok("k1") vanishes
    eng.delete_fact("backup", ("k1",))
    assert eng.query("ok") == set()


def test_09_stratified_negation_dynamic_flip_on_insert_and_delete():
    eng = DatalogEngine()
    eng.add_rule(("reach", ("?x",)), [(True, "seed", ("?x",))])
    eng.add_rule(("reach", ("?y",)), [(True, "reach", ("?x",)), (True, "edge", ("?x", "?y"))])
    eng.add_rule(("unreachable", ("?x",)), [(True, "node", ("?x",)), (False, "reach", ("?x",))])

    for n in ("a", "b", "c", "d"):
        eng.insert_fact("node", (n,))
    eng.insert_fact("seed", ("a",))
    assert eng.query("unreachable") == {("b",), ("c",), ("d",)}

    # Inserting edges makes nodes reachable -> removes them from unreachable
    eng.insert_fact("edge", ("a", "b"))
    eng.insert_fact("edge", ("b", "c"))
    assert eng.query("unreachable") == {("d",)}

    # Deleting edge flips unreachable back to True!
    eng.delete_fact("edge", ("a", "b"))
    assert eng.query("unreachable") == {("b",), ("c",), ("d",)}


def test_10_stratification_stratum_map_values():
    eng = DatalogEngine()
    eng.add_rule(("reach", ("?x", "?y")), [(True, "edge", ("?x", "?y"))])
    eng.add_rule(("reach", ("?x", "?z")), [(True, "reach", ("?x", "?y")), (True, "edge", ("?y", "?z"))])
    eng.add_rule(("missing", ("?x", "?y")), [(True, "node", ("?x",)), (True, "node", ("?y",)), (False, "reach", ("?x", "?y"))])
    eng.add_agg_rule("miss_cnt", ("?x",), "count", "?y", [(True, "missing", ("?x", "?y"))])

    strata = eng.validate_stratification()
    assert strata["edge"] == 0
    assert strata["reach"] == 0
    assert strata["node"] == 0
    assert strata["missing"] == 1
    assert strata["miss_cnt"] == 2


def test_11_unstratifiable_direct_negative_self_cycle():
    eng = DatalogEngine()
    eng.add_rule(("p", ("?x",)), [(True, "q", ("?x",)), (False, "p", ("?x",))])
    with pytest.raises(StratificationError):
        eng.validate_stratification()
    with pytest.raises(StratificationError):
        eng.insert_fact("q", (1,))


def test_12_unstratifiable_indirect_3node_negative_cycle():
    eng = DatalogEngine()
    eng.add_rule(("a", ("?x",)), [(True, "b", ("?x",))])
    eng.add_rule(("b", ("?x",)), [(True, "c", ("?x",))])
    eng.add_rule(("c", ("?x",)), [(True, "dom", ("?x",)), (False, "a", ("?x",))])
    with pytest.raises(StratificationError):
        eng.validate_stratification()


def test_13_unstratifiable_aggregation_cycle():
    eng = DatalogEngine()
    eng.add_agg_rule("cnt", ("?x",), "count", "?y", [(True, "rel", ("?x", "?y"))])
    eng.add_rule(("rel", ("?x", "?c")), [(True, "cnt", ("?x", "?c"))])
    with pytest.raises(StratificationError):
        eng.validate_stratification()


def test_14_range_restriction_validation_errors():
    eng = DatalogEngine()
    # Unbound head variable
    with pytest.raises(ValueError):
        eng.add_rule(("p", ("?x", "?y")), [(True, "q", ("?x",))])
    # Unbound negated variable
    with pytest.raises(ValueError):
        eng.add_rule(("p", ("?x",)), [(True, "q", ("?x",)), (False, "r", ("?x", "?z"))])
    # Invalid agg operator
    with pytest.raises(ValueError):
        eng.add_agg_rule("s", ("?k",), "avg", "?v", [(True, "item", ("?k", "?v"))])
    # Unbound agg_var
    with pytest.raises(ValueError):
        eng.add_agg_rule("s", ("?k",), "sum", "?missing", [(True, "item", ("?k", "?v"))])
    # Unbound group_var
    with pytest.raises(ValueError):
        eng.add_agg_rule("s", ("?missing",), "count", "?v", [(True, "item", ("?k", "?v"))])


def test_15_aggregation_count_and_sum_grouped_insert_delete():
    eng = DatalogEngine()
    # Distinct tx_ids with identical amounts must BOTH be counted and summed!
    eng.add_agg_rule("dept_cnt", ("?dept",), "count", "?amt", [(True, "sale", ("?dept", "?tx", "?amt"))])
    eng.add_agg_rule("dept_sum", ("?dept",), "sum", "?amt", [(True, "sale", ("?dept", "?tx", "?amt"))])

    eng.insert_fact("sale", ("eng", "t1", 10))
    eng.insert_fact("sale", ("eng", "t2", 10))
    eng.insert_fact("sale", ("ops", "t3", 25))

    assert eng.query("dept_cnt") == {("eng", 2), ("ops", 1)}
    assert eng.query("dept_sum") == {("eng", 20), ("ops", 25)}

    eng.delete_fact("sale", ("eng", "t1", 10))
    assert eng.query("dept_cnt") == {("eng", 1), ("ops", 1)}
    assert eng.query("dept_sum") == {("eng", 10), ("ops", 25)}

    eng.delete_fact("sale", ("ops", "t3", 25))
    # Empty group ops must disappear completely
    assert eng.query("dept_cnt") == {("eng", 1)}
    assert eng.query("dept_sum") == {("eng", 10)}


def test_16_aggregation_min_and_max_grouped_insert_delete():
    eng = DatalogEngine()
    eng.add_agg_rule("lo", ("?g",), "min", "?v", [(True, "obs", ("?g", "?v"))])
    eng.add_agg_rule("hi", ("?g",), "max", "?v", [(True, "obs", ("?g", "?v"))])

    for v in (5, 2, 9, 4):
        eng.insert_fact("obs", ("A", v))
    assert eng.query("lo") == {("A", 2)}
    assert eng.query("hi") == {("A", 9)}

    # Delete current min and max -> updates to 4 and 5
    eng.delete_fact("obs", ("A", 2))
    eng.delete_fact("obs", ("A", 9))
    assert eng.query("lo") == {("A", 4)}
    assert eng.query("hi") == {("A", 5)}


def test_17_aggregation_global_empty_group_vars():
    eng = DatalogEngine()
    eng.add_agg_rule("total_edges", (), "count", "?y", [(True, "edge", ("?x", "?y"))])
    assert eng.query("total_edges") == set()

    eng.insert_fact("edge", (1, 2))
    eng.insert_fact("edge", (2, 3))
    assert eng.query("total_edges") == {(2,)}

    eng.delete_fact("edge", (1, 2))
    eng.delete_fact("edge", (2, 3))
    assert eng.query("total_edges") == set()


def test_18_multi_stratum_cascading_four_strata():
    """Stratum 0: reach -> Stratum 1: unreach (neg) -> Stratum 2: unreach_cnt (agg) -> Stratum 3: all_ok (neg)."""
    eng = DatalogEngine()
    eng.add_rule(("reach", ("?x",)), [(True, "seed", ("?x",))])
    eng.add_rule(("reach", ("?y",)), [(True, "reach", ("?x",)), (True, "edge", ("?x", "?y"))])
    eng.add_rule(("unreach", ("?x",)), [(True, "node", ("?x",)), (False, "reach", ("?x",))])
    eng.add_agg_rule("unreach_cnt", (), "count", "?x", [(True, "unreach", ("?x",))])
    eng.add_rule(("has_unreach", ("yes",)), [(True, "unreach_cnt", ("?c",))])
    eng.add_rule(("all_ok", ("yes",)), [(True, "check", ("go",)), (False, "has_unreach", ("yes",))])

    strata = eng.validate_stratification()
    assert strata["reach"] == 0
    assert strata["unreach"] == 1
    assert strata["unreach_cnt"] == 2
    assert strata["all_ok"] == 3

    eng.insert_fact("check", ("go",))
    for n in ("a", "b", "c"):
        eng.insert_fact("node", (n,))
    eng.insert_fact("seed", ("a",))
    assert eng.query("unreach_cnt") == {(2,)}
    assert eng.query("all_ok") == set()

    eng.insert_fact("edge", ("a", "b"))
    eng.insert_fact("edge", ("b", "c"))
    assert eng.query("unreach_cnt") == set()
    assert eng.query("all_ok") == {("yes",)}

    # Breaking one edge cascades through all 4 strata!
    eng.delete_fact("edge", ("b", "c"))
    assert eng.query("unreach_cnt") == {(1,)}
    assert eng.query("all_ok") == set()


def test_19_repeated_variables_and_constants_in_body_and_head():
    eng = DatalogEngine()
    eng.add_rule(("self_loop", ("?x",)), [(True, "edge", ("?x", "?x"))])
    eng.add_rule(("from_root", ("?y",)), [(True, "edge", ("root", "?y"))])
    eng.add_rule(("const_fact", ("ok", 1)), [])

    eng.insert_fact("edge", ("root", "root"))
    eng.insert_fact("edge", ("root", "x"))
    eng.insert_fact("edge", ("x", "y"))

    assert eng.query("self_loop") == {("root",)}
    assert eng.query("from_root") == {("root",), ("x",)}
    assert eng.query("const_fact") == {("ok", 1)}

    eng.delete_fact("edge", ("root", "root"))
    assert eng.query("self_loop") == set()
    assert eng.query("from_root") == {("x",)}


def test_20_rules_added_after_facts_and_mutually_recursive_predicates():
    eng = DatalogEngine()
    for u, v in [(0, 1), (1, 2), (2, 3), (3, 0)]:
        eng.insert_fact("edge", (u, v))
    eng.insert_fact("start", (0,))

    # Add mutually recursive even/odd reachability rules AFTER facts exist
    eng.add_rule(("even", ("?x",)), [(True, "start", ("?x",))])
    eng.add_rule(("odd", ("?y",)), [(True, "even", ("?x",)), (True, "edge", ("?x", "?y"))])
    eng.add_rule(("even", ("?y",)), [(True, "odd", ("?x",)), (True, "edge", ("?x", "?y"))])

    assert eng.query("even") == {(0,), (2,)}
    assert eng.query("odd") == {(1,), (3,)}

    eng.delete_fact("edge", (1, 2))
    assert eng.query("even") == {(0,)}
    assert eng.query("odd") == {(1,)}


def _build_fuzz_engine() -> DatalogEngine:
    eng = DatalogEngine()
    # Stratum 0: reachability + weighted path endpoints
    eng.add_rule(("reach", ("?x",)), [(True, "seed", ("?x",))])
    eng.add_rule(("reach", ("?y",)), [(True, "reach", ("?x",)), (True, "edge", ("?x", "?y"))])
    # Stratum 1: unreachable + blocked edges
    eng.add_rule(("unreach", ("?x",)), [(True, "node", ("?x",)), (False, "reach", ("?x",))])
    eng.add_rule(("active_edge", ("?x", "?y")), [(True, "edge", ("?x", "?y")), (True, "reach", ("?x",)), (False, "blocked", ("?y",))])
    # Stratum 2: aggregations on stratum 0 & 1
    eng.add_agg_rule("out_deg", ("?x",), "count", "?y", [(True, "active_edge", ("?x", "?y"))])
    eng.add_agg_rule("unreach_total", (), "count", "?x", [(True, "unreach", ("?x",))])
    eng.add_agg_rule("sum_val", ("?x",), "sum", "?v", [(True, "val", ("?x", "?v")), (True, "reach", ("?x",))])
    eng.add_agg_rule("max_val", ("?x",), "max", "?v", [(True, "val", ("?x", "?v")), (True, "reach", ("?x",))])
    # Stratum 2 -> 3: negation over aggregation (range-restricted via has_out projection)
    eng.add_rule(("has_out", ("?x",)), [(True, "out_deg", ("?x", "?d"))])
    eng.add_rule(("leaf_active", ("?x",)), [(True, "reach", ("?x",)), (False, "has_out", ("?x",))])
    return eng


def test_21_randomized_200_step_differential_fuzz():
    rng = random.Random(20261201)
    nodes = [f"n{i}" for i in range(6)]
    inc = _build_fuzz_engine()

    # Track ground truth EDB
    edb: dict[str, set[tuple]] = {
        "node": set(),
        "seed": set(),
        "edge": set(),
        "blocked": set(),
        "val": set(),
    }

    for n in nodes:
        inc.insert_fact("node", (n,))
        edb["node"].add((n,))

    watched_preds = ("reach", "unreach", "active_edge", "out_deg", "unreach_total", "sum_val", "max_val", "leaf_active")

    for step in range(200):
        choice = rng.random()
        if choice < 0.45:
            pred = "edge"
            fact = (rng.choice(nodes), rng.choice(nodes))
        elif choice < 0.62:
            pred = "seed"
            fact = (rng.choice(nodes),)
        elif choice < 0.78:
            pred = "blocked"
            fact = (rng.choice(nodes),)
        else:
            pred = "val"
            fact = (rng.choice(nodes), rng.randint(1, 5))

        if fact in edb[pred] and rng.random() < 0.65:
            inc.delete_fact(pred, fact)
            edb[pred].remove(fact)
        else:
            inc.insert_fact(pred, fact)
            edb[pred].add(fact)

        # Fresh from-scratch recomputation oracle
        fresh = _build_fuzz_engine()
        for p, facts in edb.items():
            for f in facts:
                fresh.insert_fact(p, f)

        for wp in watched_preds:
            assert inc.query(wp) == fresh.query(wp), f"Mismatch at step {step} for predicate {wp!r}"


def test_22_zero_third_party_imports():
    src_path = Path(inspect.getsourcefile(dred_datalog) or "")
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
