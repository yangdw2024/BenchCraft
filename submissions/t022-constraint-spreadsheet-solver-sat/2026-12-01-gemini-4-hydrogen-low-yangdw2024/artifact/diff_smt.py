from __future__ import annotations
from collections import deque
import heapq


def _is_valid_int(x: object) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


class DiffSMTSolver:
    def __init__(self) -> None:
        self._clauses: list[tuple[tuple[int, ...], str | None]] = []
        self._bindings: list[tuple[int, str, str, int]] = []
        self._stack: list[tuple[int, int]] = []
        self._last_status: str | None = None
        self._last_unsat_core: set[str] = set()

    def add_clause(self, lits: list[int], tag: str | None = None) -> None:
        for lit in lits:
            if not _is_valid_int(lit) or lit == 0:
                raise ValueError(f"Invalid literal in clause: {lit!r}")
        if tag is not None and not isinstance(tag, str):
            raise ValueError(f"Invalid tag: {tag!r}")
        self._clauses.append((tuple(lits), tag))
        self._last_status = None
        self._last_unsat_core = set()

    def bind_diff(self, lit: int, u: str, v: str, bound: int) -> None:
        if not _is_valid_int(lit) or lit == 0:
            raise ValueError(f"Invalid literal in bind_diff: {lit!r}")
        if not isinstance(u, str) or not u:
            raise ValueError(f"Invalid variable name u: {u!r}")
        if not isinstance(v, str) or not v:
            raise ValueError(f"Invalid variable name v: {v!r}")
        if not _is_valid_int(bound):
            raise ValueError(f"Invalid bound: {bound!r}")
        self._bindings.append((lit, u, v, bound))
        self._last_status = None
        self._last_unsat_core = set()

    def push(self) -> None:
        self._stack.append((len(self._clauses), len(self._bindings)))

    def pop(self) -> None:
        if not self._stack:
            raise IndexError("pop from empty stack")
        c_len, b_len = self._stack.pop()
        del self._clauses[c_len:]
        del self._bindings[b_len:]
        self._last_status = None
        self._last_unsat_core = set()

    def unsat_core(self) -> set[str]:
        if self._last_status == "UNSAT":
            return set(self._last_unsat_core)
        return set()

    def check(self) -> tuple[str, dict[int, bool] | None, dict[str, int] | None]:
        # 1. Collect all boolean variables and integer variables
        bool_vars_set: set[int] = set()
        int_vars_set: set[str] = set()
        for lits, _ in self._clauses:
            for lit in lits:
                bool_vars_set.add(abs(lit))
        for lit, u, v, _ in self._bindings:
            bool_vars_set.add(abs(lit))
            int_vars_set.add(u)
            int_vars_set.add(v)

        if not bool_vars_set and not int_vars_set:
            self._last_status = "SAT"
            self._last_unsat_core = set()
            return ("SAT", {}, {})

        # Map external bool vars to internal 1..N
        ext_vars = sorted(bool_vars_set)
        var_to_idx = {v: i + 1 for i, v in enumerate(ext_vars)}
        num_vars = len(ext_vars)

        def to_int_lit(lit: int) -> int:
            idx = var_to_idx[abs(lit)]
            return idx if lit > 0 else -idx

        # Check for immediate empty clause
        for cid, (lits, tag) in enumerate(self._clauses):
            if len(lits) == 0:
                self._last_status = "UNSAT"
                self._last_unsat_core = {tag} if tag is not None else set()
                return ("UNSAT", None, None)

        # Group bindings by internal literal
        lit_bindings: dict[int, list[tuple[str, str, int]]] = {}
        for lit, u, v, bound in self._bindings:
            ilit = to_int_lit(lit)
            lit_bindings.setdefault(ilit, []).append((u, v, bound))

        # CDCL Solver state
        # value[v]: None (unassigned), True, False
        value: list[bool | None] = [None] * (num_vars + 1)
        level: list[int] = [0] * (num_vars + 1)
        reason: list[int | None] = [None] * (num_vars + 1)
        trail: list[int] = []
        trail_lim: list[int] = []
        qhead = 0

        # Clauses: list of list[int], deps: list[frozenset[int]]
        clauses: list[list[int]] = []
        clause_deps: list[frozenset[int]] = []
        clause_tags: list[str | None] = []
        watches: dict[int, list[int]] = {}
        for v in range(1, num_vars + 1):
            watches[v] = []
            watches[-v] = []

        # VSIDS activity
        activity: list[float] = [0.0] * (num_vars + 1)
        var_inc = 1.0
        heap: list[tuple[float, int]] = [(-0.0, v) for v in range(1, num_vars + 1)]
        heapq.heapify(heap)
        phase: list[bool] = [False] * (num_vars + 1)

        def lit_val(lit: int) -> bool | None:
            v = value[abs(lit)]
            if v is None:
                return None
            return v if lit > 0 else not v

        def enqueue(lit: int, confl_cid: int | None) -> None:
            v = abs(lit)
            val = lit > 0
            value[v] = val
            phase[v] = val
            level[v] = len(trail_lim)
            reason[v] = confl_cid
            trail.append(lit)

        def backtrack(target_level: int) -> None:
            nonlocal qhead
            if len(trail_lim) <= target_level:
                return
            lim = trail_lim[target_level]
            while len(trail) > lim:
                lit = trail.pop()
                v = abs(lit)
                value[v] = None
                reason[v] = None
                heapq.heappush(heap, (-activity[v], v))
            del trail_lim[target_level:]
            qhead = lim

        def bump_var(v: int) -> None:
            activity[v] += var_inc
            if activity[v] > 1e100:
                for i in range(1, num_vars + 1):
                    activity[i] *= 1e-100
                nonlocal_rescale()

        def nonlocal_rescale() -> None:
            nonlocal var_inc, heap
            var_inc *= 1e-100
            heap = [(-activity[v], v) for v in range(1, num_vars + 1) if value[v] is None]
            heapq.heapify(heap)

        def add_internal_clause(lits: list[int], deps: frozenset[int], tag: str | None = None) -> int | None:
            # Remove duplicates and check tautology
            seen_lits: set[int] = set()
            clean: list[int] = []
            for l in lits:
                if -l in seen_lits:
                    return None  # tautology
                if l not in seen_lits:
                    seen_lits.add(l)
                    clean.append(l)

            cid = len(clauses)
            clauses.append(clean)
            clause_deps.append(deps)
            clause_tags.append(tag)
            if len(clean) >= 2:
                watches[-clean[0]].append(cid)
                watches[-clean[1]].append(cid)
            return cid

        # Initialize original clauses
        for orig_cid, (orig_lits, tag) in enumerate(self._clauses):
            ilits = [to_int_lit(l) for l in orig_lits]
            cid = add_internal_clause(ilits, frozenset((orig_cid,)), tag)
            if cid is None:
                continue
            c = clauses[cid]
            if len(c) == 1:
                lit = c[0]
                cur = lit_val(lit)
                if cur is False:
                    # Immediate level-0 conflict
                    deps = set(clause_deps[cid])
                    rcid = reason[abs(lit)]
                    if rcid is not None:
                        deps.update(clause_deps[rcid])
                    self._last_status = "UNSAT"
                    self._last_unsat_core = {
                        self._clauses[i][1] for i in deps if self._clauses[i][1] is not None
                    }
                    return ("UNSAT", None, None)
                elif cur is None:
                    enqueue(lit, cid)

        def propagate() -> int | None:
            nonlocal qhead
            while qhead < len(trail):
                p = trail[qhead]
                qhead += 1
                w_list = watches[p]
                i = 0
                while i < len(w_list):
                    cid = w_list[i]
                    c = clauses[cid]
                    # Make sure c[1] == -p
                    if c[0] == -p:
                        c[0], c[1] = c[1], c[0]
                    if lit_val(c[0]) is True:
                        i += 1
                        continue
                    # Look for a new watch
                    found = False
                    for j in range(2, len(c)):
                        if lit_val(c[j]) is not False:
                            c[1], c[j] = c[j], c[1]
                            watches[-c[1]].append(cid)
                            w_list[i] = w_list[-1]
                            w_list.pop()
                            found = True
                            break
                    if found:
                        continue
                    # No new watch found
                    if lit_val(c[0]) is False:
                        return cid
                    else:
                        enqueue(c[0], cid)
                        i += 1
            return None

        def analyze(confl_cid: int) -> tuple[list[int], int, frozenset[int]] | None:
            nonlocal var_inc
            cur_level = len(trail_lim)
            if cur_level == 0:
                # Level 0 conflict -> UNSAT, collect all deps along level 0 reasons
                deps: set[int] = set(clause_deps[confl_cid])
                seen_vars: set[int] = {abs(l) for l in clauses[confl_cid]}
                for lit in reversed(trail):
                    v = abs(lit)
                    if v in seen_vars:
                        rcid = reason[v]
                        if rcid is not None:
                            deps.update(clause_deps[rcid])
                            for rl in clauses[rcid]:
                                seen_vars.add(abs(rl))
                self._last_status = "UNSAT"
                self._last_unsat_core = {
                    self._clauses[i][1] for i in deps if self._clauses[i][1] is not None
                }
                return None

            learnt: list[int] = [0]  # placeholder for 1-UIP
            seen: list[bool] = [False] * (num_vars + 1)
            deps_set: set[int] = set()
            counter = 0
            p: int | None = None
            idx = len(trail) - 1

            c_lits = clauses[confl_cid]
            deps_set.update(clause_deps[confl_cid])

            while True:
                for q in c_lits:
                    qv = abs(q)
                    if p is not None and qv == abs(p):
                        continue
                    if not seen[qv]:
                        seen[qv] = True
                        bump_var(qv)
                        if level[qv] == cur_level:
                            counter += 1
                        elif level[qv] > 0:
                            learnt.append(q)

                # Find next literal on trail
                while not seen[abs(trail[idx])]:
                    idx -= 1
                p = trail[idx]
                idx -= 1
                pv = abs(p)
                seen[pv] = False
                counter -= 1
                if counter == 0:
                    break
                rcid = reason[pv]
                assert rcid is not None
                c_lits = clauses[rcid]
                deps_set.update(clause_deps[rcid])

            learnt[0] = -p
            var_inc *= 1.05

            # Find backjump level and put second-highest level literal at index 1
            if len(learnt) == 1:
                bj_level = 0
            else:
                max_i = 1
                max_lvl = level[abs(learnt[1])]
                for i in range(2, len(learnt)):
                    lvl = level[abs(learnt[i])]
                    if lvl > max_lvl:
                        max_lvl = lvl
                        max_i = i
                learnt[1], learnt[max_i] = learnt[max_i], learnt[1]
                bj_level = max_lvl

            return learnt, bj_level, frozenset(deps_set)

        def check_theory() -> tuple[bool, dict[str, int] | None, list[int] | None]:
            if not int_vars_set:
                return True, {}, None

            # Collect active edges: u - v <= bound  ==>  v -> u with weight bound
            adj: dict[str, list[tuple[str, int, int]]] = {u: [] for u in int_vars_set}
            for ilit, edges in lit_bindings.items():
                if lit_val(ilit) is True:
                    for u, v, bound in edges:
                        if u == v:
                            if bound < 0:
                                return False, None, [-ilit]
                        else:
                            adj[v].append((u, bound, ilit))

            dist: dict[str, int] = {u: 0 for u in int_vars_set}
            pred_node: dict[str, str | None] = {u: None for u in int_vars_set}
            pred_lit: dict[str, int] = {}
            in_queue: dict[str, bool] = {u: True for u in int_vars_set}
            cnt: dict[str, int] = {u: 0 for u in int_vars_set}
            queue: deque[str] = deque(int_vars_set)
            n_nodes = len(int_vars_set)

            while queue:
                v = queue.popleft()
                in_queue[v] = False
                dv = dist[v]
                for u, w, ilit in adj[v]:
                    nd = dv + w
                    if nd < dist[u]:
                        dist[u] = nd
                        pred_node[u] = v
                        pred_lit[u] = ilit
                        cnt[u] += 1
                        if cnt[u] >= n_nodes:
                            # Negative cycle detected! Trace back n_nodes steps to enter cycle
                            curr = u
                            for _ in range(n_nodes):
                                p = pred_node[curr]
                                assert p is not None
                                curr = p
                            cycle_lits: list[int] = []
                            seen_lits: set[int] = set()
                            start = curr
                            while True:
                                l = pred_lit[curr]
                                if -l not in seen_lits:
                                    seen_lits.add(-l)
                                    cycle_lits.append(-l)
                                p = pred_node[curr]
                                assert p is not None
                                curr = p
                                if curr == start:
                                    break
                            return False, None, cycle_lits
                        if not in_queue[u]:
                            queue.append(u)
                            in_queue[u] = True

            return True, dist, None

        # Main DPLL(T) loop
        while True:
            confl = propagate()
            if confl is not None:
                res = analyze(confl)
                if res is None:
                    return ("UNSAT", None, None)
                learnt, bj_level, deps = res
                backtrack(bj_level)
                cid = add_internal_clause(learnt, deps)
                assert cid is not None
                enqueue(learnt[0], cid)
                continue

            # Pick next unassigned variable
            next_var = 0
            while heap:
                _, v = heapq.heappop(heap)
                if value[v] is None:
                    next_var = v
                    break

            if next_var == 0:
                # Full boolean assignment found; check difference logic theory
                sat_t, int_model, blocking = check_theory()
                if sat_t:
                    bool_model = {
                        ext_vars[i - 1]: bool(value[i]) for i in range(1, num_vars + 1)
                    }
                    self._last_status = "SAT"
                    self._last_unsat_core = set()
                    return ("SAT", bool_model, int_model)

                # Theory conflict: add blocking clause and resolve
                assert blocking is not None
                max_lvl = max((level[abs(l)] for l in blocking), default=0)
                if max_lvl < len(trail_lim):
                    backtrack(max_lvl)
                cid = add_internal_clause(blocking, frozenset())
                if cid is None:
                    # Should never happen for a valid negative cycle
                    continue
                if len(clauses[cid]) == 1 and len(trail_lim) == 0:
                    # Unit blocking clause at level 0
                    res = analyze(cid)
                    assert res is None
                    return ("UNSAT", None, None)
                res = analyze(cid)
                if res is None:
                    return ("UNSAT", None, None)
                learnt, bj_level, deps = res
                backtrack(bj_level)
                lcid = add_internal_clause(learnt, deps)
                assert lcid is not None
                enqueue(learnt[0], lcid)
            else:
                # Make a decision
                trail_lim.append(len(trail))
                dec_lit = next_var if phase[next_var] else -next_var
                enqueue(dec_lit, None)
