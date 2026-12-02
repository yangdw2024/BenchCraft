import ast
import inspect
import itertools
import random
import sys
from pathlib import Path

import pytest

import diff_smt
from diff_smt import DiffSMTSolver


def _lit_true(lit: int, bmodel: dict[int, bool]) -> bool:
    v = abs(lit)
    return bmodel[v] if lit > 0 else (not bmodel[v])


def _verify_model(
    clauses: list[tuple[list[int], str | None]],
    bindings: list[tuple[int, str, str, int]],
    bmodel: dict[int, bool],
    imodel: dict[str, int],
) -> None:
    assert isinstance(bmodel, dict)
    assert isinstance(imodel, dict)
    for lits, _ in clauses:
        assert any(_lit_true(l, bmodel) for l in lits), f"Clause {lits} violated by {bmodel}"
    for lit, u, v, bound in bindings:
        assert u in imodel and v in imodel
        assert isinstance(imodel[u], int) and not isinstance(imodel[u], bool)
        assert isinstance(imodel[v], int) and not isinstance(imodel[v], bool)
        if _lit_true(lit, bmodel):
            assert imodel[u] - imodel[v] <= bound, (
                f"Active constraint {u} - {v} <= {bound} (lit={lit}) violated: {imodel[u]} - {imodel[v]}"
            )


def _verify_unsat_core(
    clauses: list[tuple[list[int], str | None]],
    bindings: list[tuple[int, str, str, int]],
    core: set[str],
) -> None:
    all_tags = {t for _, t in clauses if t is not None}
    assert core.issubset(all_tags), f"Core contains unknown tags: {core - all_tags}"
    sub = DiffSMTSolver()
    for lits, tag in clauses:
        if tag is None or tag in core:
            sub.add_clause(lits, tag=tag)
    for lit, u, v, bound in bindings:
        sub.bind_diff(lit, u, v, bound)
    st, _, _ = sub.check()
    assert st == "UNSAT", f"UNSAT core {core} is NOT unsatisfiable!"


def test_01_empty_formula_and_empty_clause():
    s = DiffSMTSolver()
    st, bm, im = s.check()
    assert st == "SAT"
    assert bm == {} and im == {}
    assert s.unsat_core() == set()

    s.add_clause([], tag="empty_c")
    st2, bm2, im2 = s.check()
    assert st2 == "UNSAT"
    assert bm2 is None and im2 is None
    assert s.unsat_core() == {"empty_c"}


def test_02_pure_sat_unit_propagation_chain():
    s = DiffSMTSolver()
    clauses = [
        ([1], "c1"),
        ([-1, 2], "c2"),
        ([-2, 3], "c3"),
        ([-3, 4], "c4"),
        ([-4, -5], "c5"),
    ]
    for lits, t in clauses:
        s.add_clause(lits, tag=t)
    st, bm, im = s.check()
    assert st == "SAT"
    assert bm is not None and im is not None
    _verify_model(clauses, [], bm, im)
    assert bm[1] is True and bm[4] is True and bm[5] is False


def test_03_pure_sat_3sat_satisfiable():
    s = DiffSMTSolver()
    clauses = [
        ([1, 2, 3], None),
        ([-1, 2, -3], None),
        ([1, -2, 4], None),
        ([-2, -3, -4], None),
        ([2, 3, -4], None),
        ([-1, -4, 5], None),
        ([3, -5, 1], None),
    ]
    for lits, t in clauses:
        s.add_clause(lits, tag=t)
    st, bm, im = s.check()
    assert st == "SAT"
    assert bm is not None and im is not None
    _verify_model(clauses, [], bm, im)


def test_04_pure_sat_pigeonhole_php43_unsat():
    """PHP(4, 3): 4 pigeons into 3 holes -> 12 vars, 22 clauses, UNSAT."""
    s = DiffSMTSolver()
    # var(p, h) = p * 3 + h + 1 for p in 0..3, h in 0..2
    def var(p: int, h: int) -> int:
        return p * 3 + h + 1

    for p in range(4):
        s.add_clause([var(p, h) for h in range(3)], tag=f"pigeon_{p}")
    for h in range(3):
        for p1 in range(4):
            for p2 in range(p1 + 1, 4):
                s.add_clause([-var(p1, h), -var(p2, h)], tag=f"hole_{h}_{p1}_{p2}")

    st, bm, im = s.check()
    assert st == "UNSAT"
    assert bm is None and im is None


def test_05_pure_diff_logic_feasible_chain():
    s = DiffSMTSolver()
    clauses = [([1], None), ([2], None), ([3], None)]
    bindings = [
        (1, "x0", "x1", -2),
        (2, "x1", "x2", -3),
        (3, "x2", "x0", 10),
    ]
    for lits, t in clauses:
        s.add_clause(lits, tag=t)
    for b in bindings:
        s.bind_diff(*b)
    st, bm, im = s.check()
    assert st == "SAT"
    assert bm is not None and im is not None
    _verify_model(clauses, bindings, bm, im)


def test_06_pure_diff_logic_negative_cycle_unsat():
    s = DiffSMTSolver()
    s.add_clause([1], tag="e1")
    s.add_clause([2], tag="e2")
    s.add_clause([3], tag="e3")
    s.bind_diff(1, "a", "b", 3)
    s.bind_diff(2, "b", "c", 2)
    s.bind_diff(3, "c", "a", -6)  # 3 + 2 - 6 = -1 < 0
    st, bm, im = s.check()
    assert st == "UNSAT"
    assert bm is None and im is None


def test_07_pure_diff_logic_zero_weight_cycle_sat():
    s = DiffSMTSolver()
    clauses = [([1], None), ([2], None), ([3], None)]
    bindings = [
        (1, "a", "b", 3),
        (2, "b", "c", 2),
        (3, "c", "a", -5),  # 3 + 2 - 5 == 0 -> SAT!
    ]
    for lits, t in clauses:
        s.add_clause(lits, tag=t)
    for b in bindings:
        s.bind_diff(*b)
    st, bm, im = s.check()
    assert st == "SAT"
    assert bm is not None and im is not None
    _verify_model(clauses, bindings, bm, im)
    assert im["a"] - im["b"] == 3
    assert im["b"] - im["c"] == 2
    assert im["c"] - im["a"] == -5


def test_08_self_loop_positive_and_negative_bounds():
    s = DiffSMTSolver()
    clauses = [([1, 2], None), ([3], None)]
    bindings = [
        (1, "x", "x", -1),  # Impossible if 1 is True -> forces 2 to be True
        (3, "y", "y", 0),   # Always feasible
    ]
    for lits, t in clauses:
        s.add_clause(lits, tag=t)
    for b in bindings:
        s.bind_diff(*b)
    st, bm, im = s.check()
    assert st == "SAT"
    assert bm is not None and im is not None
    assert bm[1] is False and bm[2] is True
    _verify_model(clauses, bindings, bm, im)


def test_09_coupled_boolean_theory_backtracking():
    """Pure SAT easily picks var 1=True, var 2=True, which causes a theory cycle; must backtrack to 3=True."""
    s = DiffSMTSolver()
    clauses = [
        ([1, 3], None),
        ([2, 3], None),
        ([-1, -2, 4], None),
        ([-4, 5], None),
        ([-3, 6], None),
    ]
    bindings = [
        (1, "x", "y", -5),
        (2, "y", "x", 4),   # With 1 & 2 both True: -5 + 4 = -1 < 0!
        (5, "x", "z", 0),
        (6, "x", "y", 10),
    ]
    for lits, t in clauses:
        s.add_clause(lits, tag=t)
    for b in bindings:
        s.bind_diff(*b)
    st, bm, im = s.check()
    assert st == "SAT"
    assert bm is not None and im is not None
    assert not (bm[1] and bm[2])
    _verify_model(clauses, bindings, bm, im)


def test_10_coupled_boolean_theory_global_unsat():
    """Either (1 & 2) or (3 & 4) must hold, and BOTH branches have negative cycles."""
    s = DiffSMTSolver()
    s.add_clause([1, 3], tag="choose_a")
    s.add_clause([1, 4], tag="choose_b")
    s.add_clause([2, 3], tag="choose_c")
    s.add_clause([2, 4], tag="choose_d")
    s.bind_diff(1, "x", "y", -1)
    s.bind_diff(2, "y", "x", 0)
    s.bind_diff(3, "p", "q", -2)
    s.bind_diff(4, "q", "p", 1)

    st, bm, im = s.check()
    assert st == "UNSAT"
    assert bm is None and im is None


def test_11_positive_and_negative_literal_opposite_inequalities():
    """+1 binds x - y <= -1 (x < y); -1 binds y - x <= 0 (y <= x). Force y - x <= -5 => must choose -1."""
    s = DiffSMTSolver()
    clauses = [([2], None)]
    bindings = [
        (1, "x", "y", -1),   # x < y
        (-1, "y", "x", 0),   # y <= x
        (2, "y", "x", -5),   # y <= x - 5 (incompatible with +1!)
    ]
    for lits, t in clauses:
        s.add_clause(lits, tag=t)
    for b in bindings:
        s.bind_diff(*b)
    st, bm, im = s.check()
    assert st == "SAT"
    assert bm is not None and im is not None
    assert bm[1] is False
    _verify_model(clauses, bindings, bm, im)


def test_12_multiple_diff_constraints_per_single_literal():
    s = DiffSMTSolver()
    clauses = [([1, 2], None)]
    bindings = [
        # Literal 1 carries two constraints that together form a negative cycle!
        (1, "a", "b", 1),
        (1, "b", "a", -2),
        # Literal 2 carries two compatible constraints
        (2, "a", "b", 5),
        (2, "b", "a", -5),
    ]
    for lits, t in clauses:
        s.add_clause(lits, tag=t)
    for b in bindings:
        s.bind_diff(*b)
    st, bm, im = s.check()
    assert st == "SAT"
    assert bm is not None and im is not None
    assert bm[1] is False and bm[2] is True
    _verify_model(clauses, bindings, bm, im)


def test_13_push_pop_single_level_and_empty_pop_error():
    s = DiffSMTSolver()
    with pytest.raises(IndexError):
        s.pop()

    s.add_clause([1], tag="base1")
    s.bind_diff(1, "x", "y", 3)
    assert s.check()[0] == "SAT"

    s.push()
    s.add_clause([2], tag="tmp2")
    s.bind_diff(2, "y", "x", -4)
    assert s.check()[0] == "UNSAT"

    s.pop()
    st, bm, im = s.check()
    assert st == "SAT"
    assert bm is not None and im is not None
    assert im["x"] - im["y"] <= 3

    with pytest.raises(IndexError):
        s.pop()


def test_14_push_pop_multi_level_nested_backtracking():
    s = DiffSMTSolver()
    s.add_clause([1], tag="L0")
    s.bind_diff(1, "a", "b", 5)

    s.push()
    s.add_clause([2], tag="L1")
    s.bind_diff(2, "b", "c", 5)
    assert s.check()[0] == "SAT"

    s.push()
    s.add_clause([3], tag="L2_conflict")
    s.bind_diff(3, "c", "a", -11)  # 5 + 5 - 11 = -1 -> UNSAT
    assert s.check()[0] == "UNSAT"

    s.pop()
    # Back at L1: adding c - a <= -10 (zero cycle) must be SAT
    s.push()
    s.add_clause([4], tag="L2_zero")
    s.bind_diff(4, "c", "a", -10)
    st, bm, im = s.check()
    assert st == "SAT"
    assert im is not None and im["a"] - im["c"] == 10

    s.pop()
    s.pop()
    # Back at L0: only a - b <= 5 exists
    st0, bm0, im0 = s.check()
    assert st0 == "SAT"
    assert bm0 is not None and im0 is not None
    assert set(im0.keys()) == {"a", "b"}


def test_15_unsat_core_pure_boolean_validity_and_minimality():
    s = DiffSMTSolver()
    clauses = [
        ([1], "core_a"),
        ([-1, 2], "core_b"),
        ([-2], "core_c"),
        ([10, 11], "irrelevant_1"),
        ([-11, 12], "irrelevant_2"),
        ([20, 21, 22], "irrelevant_3"),
    ]
    for lits, t in clauses:
        s.add_clause(lits, tag=t)
    st, _, _ = s.check()
    assert st == "UNSAT"
    core = s.unsat_core()
    _verify_unsat_core(clauses, [], core)
    assert core == {"core_a", "core_b", "core_c"}


def test_16_unsat_core_theory_induced_validity_and_minimality():
    s = DiffSMTSolver()
    clauses = [
        ([1], "edge_xy"),
        ([2], "edge_yz"),
        ([3], "edge_zx"),
        ([4, 5], "noise_1"),
        ([-5, 6], "noise_2"),
        ([7], "noise_3"),
    ]
    bindings = [
        (1, "x", "y", 2),
        (2, "y", "z", 2),
        (3, "z", "x", -5),
        (7, "u", "v", 100),
    ]
    for lits, t in clauses:
        s.add_clause(lits, tag=t)
    for b in bindings:
        s.bind_diff(*b)

    st, _, _ = s.check()
    assert st == "UNSAT"
    core = s.unsat_core()
    _verify_unsat_core(clauses, bindings, core)
    assert {"noise_1", "noise_2", "noise_3"}.isdisjoint(core)
    assert core == {"edge_xy", "edge_yz", "edge_zx"}


def test_17_unsat_core_empty_on_sat_and_after_pop():
    s = DiffSMTSolver()
    s.add_clause([1], tag="a")
    s.push()
    s.add_clause([-1], tag="b")
    assert s.check()[0] == "UNSAT"
    assert s.unsat_core() == {"a", "b"}
    s.pop()
    assert s.unsat_core() == set()
    assert s.check()[0] == "SAT"
    assert s.unsat_core() == set()


def _build_job_shop(durations: list[int], makespan: int) -> tuple[DiffSMTSolver, list, list]:
    """Encode 5-task single-machine non-overlapping scheduling within [0, makespan]."""
    s = DiffSMTSolver()
    clauses: list[tuple[list[int], str | None]] = []
    bindings: list[tuple[int, str, str, int]] = []
    n = len(durations)
    next_var = 1

    # Release >= 0 (z - t_i <= 0) and finish <= makespan (t_i - z <= makespan - d_i)
    for i, d in enumerate(durations):
        v_rel = next_var
        next_var += 1
        clauses.append(([v_rel], f"release_{i}"))
        bindings.append((v_rel, "z", f"t{i}", 0))

        v_due = next_var
        next_var += 1
        clauses.append(([v_due], f"deadline_{i}"))
        bindings.append((v_due, f"t{i}", "z", makespan - d))

    # Pairwise no-overlap: (t_i - t_j <= -d_i) OR (t_j - t_i <= -d_j)
    for i in range(n):
        for j in range(i + 1, n):
            v_ord = next_var
            next_var += 1
            # +v_ord => i before j; -v_ord => j before i (tautologically one of them holds!)
            bindings.append((v_ord, f"t{i}", f"t{j}", -durations[i]))
            bindings.append((-v_ord, f"t{j}", f"t{i}", -durations[j]))

    for lits, t in clauses:
        s.add_clause(lits, tag=t)
    for b in bindings:
        s.bind_diff(*b)
    return s, clauses, bindings


def test_18_disjunctive_job_shop_scheduling_5_tasks_sat():
    durations = [3, 4, 2, 5, 3]  # sum == 17
    s, clauses, bindings = _build_job_shop(durations, makespan=17)
    st, bm, im = s.check()
    assert st == "SAT"
    assert bm is not None and im is not None
    _verify_model(clauses, bindings, bm, im)

    # Verify actual non-overlapping intervals relative to reference origin z
    z = im["z"]
    intervals = sorted((im[f"t{i}"] - z, im[f"t{i}"] - z + durations[i]) for i in range(5))
    assert intervals[0][0] >= 0
    assert intervals[-1][1] <= 17
    for k in range(4):
        assert intervals[k][1] <= intervals[k + 1][0]


def test_19_disjunctive_job_shop_scheduling_5_tasks_unsat_tight_makespan():
    durations = [3, 4, 2, 5, 3]  # sum == 17, makespan == 16 is impossible!
    s, clauses, bindings = _build_job_shop(durations, makespan=16)
    st, bm, im = s.check()
    assert st == "UNSAT"
    assert bm is None and im is None
    core = s.unsat_core()
    _verify_unsat_core(clauses, bindings, core)


def test_20_input_validation_errors():
    s = DiffSMTSolver()
    with pytest.raises(ValueError):
        s.add_clause([0])
    with pytest.raises(ValueError):
        s.add_clause([True])  # type: ignore[list-item]
    with pytest.raises(ValueError):
        s.bind_diff(0, "x", "y", 1)
    with pytest.raises(ValueError):
        s.bind_diff(1, "", "y", 1)
    with pytest.raises(ValueError):
        s.bind_diff(1, "x", "y", True)  # type: ignore[arg-type]


def _oracle_is_sat(
    num_bvars: int,
    clauses: list[tuple[list[int], str | None]],
    bindings: list[tuple[int, str, str, int]],
) -> bool:
    """Exact brute-force Boolean + Bellman-Ford oracle for small random instances."""
    for bits in itertools.product((False, True), repeat=num_bvars):
        bmodel = {i + 1: bits[i] for i in range(num_bvars)}
        if not all(any(_lit_true(l, bmodel) for l in lits) for lits, _ in clauses):
            continue
        # Bellman-Ford on active edges
        edges = []
        nodes: set[str] = set()
        self_fail = False
        for lit, u, v, bound in bindings:
            if _lit_true(lit, bmodel):
                if u == v and bound < 0:
                    self_fail = True
                    break
                edges.append((v, u, bound))
                nodes.add(u)
                nodes.add(v)
        if self_fail:
            continue
        dist = {x: 0 for x in nodes}
        neg_cycle = False
        for step in range(len(nodes)):
            changed = False
            for src, dst, w in edges:
                if dist[src] + w < dist[dst]:
                    dist[dst] = dist[src] + w
                    changed = True
            if not changed:
                break
            if step == len(nodes) - 1:
                neg_cycle = True
        if not neg_cycle:
            return True
    return False


def test_21_randomized_100_instance_differential_fuzz():
    rng = random.Random(20261202)
    ivars = ["x0", "x1", "x2", "x3"]

    sat_count = 0
    unsat_count = 0
    for inst in range(100):
        num_bvars = 5
        s = DiffSMTSolver()
        clauses: list[tuple[list[int], str | None]] = []
        bindings: list[tuple[int, str, str, int]] = []

        n_clauses = rng.randint(4, 10)
        for ci in range(n_clauses):
            k = rng.choice([1, 2, 2, 3])
            chosen = rng.sample(range(1, num_bvars + 1), k)
            lits = [v if rng.random() < 0.5 else -v for v in chosen]
            tag = f"c{ci}" if rng.random() < 0.8 else None
            clauses.append((lits, tag))
            s.add_clause(lits, tag=tag)

        n_bind = rng.randint(3, 8)
        for _ in range(n_bind):
            lit = rng.randint(1, num_bvars) * rng.choice([-1, 1])
            u, v = rng.sample(ivars, 2)
            bound = rng.randint(-4, 4)
            bindings.append((lit, u, v, bound))
            s.bind_diff(lit, u, v, bound)

        st, bm, im = s.check()
        expected_sat = _oracle_is_sat(num_bvars, clauses, bindings)
        assert (st == "SAT") == expected_sat, f"Verdict mismatch on instance {inst}"

        if st == "SAT":
            sat_count += 1
            assert bm is not None and im is not None
            _verify_model(clauses, bindings, bm, im)
        else:
            unsat_count += 1
            assert bm is None and im is None
            core = s.unsat_core()
            _verify_unsat_core(clauses, bindings, core)

    assert sat_count > 10 and unsat_count > 10


def test_22_zero_third_party_imports():
    src_path = Path(inspect.getsourcefile(diff_smt) or "")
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
