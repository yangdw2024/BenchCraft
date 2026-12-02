from __future__ import annotations

from collections import deque


def _validate_lit(lit: object) -> int:
    if isinstance(lit, bool) or not isinstance(lit, int) or lit == 0:
        raise ValueError(f"Invalid literal: {lit!r} (must be a non-zero int)")
    return lit


def _validate_int(val: object, name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"Invalid {name}: {val!r} (must be an int)")
    return val


def _validate_var_name(name: object, param: str) -> str:
    if not isinstance(name, str) or not name:
        raise ValueError(f"Invalid {param}: {name!r} (must be a non-empty str)")
    return name


class _CDCLTSolver:
    """Internal CDCL + Integer Difference Logic DPLL(T) engine with assumption-based UNSAT cores."""

    def __init__(
        self,
        clauses: list[tuple[list[int], str | None]],
        bindings: list[tuple[int, str, str, int]],
    ) -> None:
        self.ok: bool = True

        # Collect all external boolean variables, integer variables, and tags
        ext_bool_vars: set[int] = set()
        tags_set: set[str] = set()
        for lits, tag in clauses:
            for lit in lits:
                ext_bool_vars.add(abs(lit))
            if tag is not None:
                tags_set.add(tag)

        int_var_set: set[str] = set()
        for lit, u, v, _ in bindings:
            ext_bool_vars.add(abs(lit))
            int_var_set.add(u)
            int_var_set.add(v)

        # Map external boolean variables to internal 1..n
        self.int_to_ext: list[int] = [0] + sorted(ext_bool_vars)
        self.ext_to_int: dict[int, int] = {
            ext: idx for idx, ext in enumerate(self.int_to_ext) if idx > 0
        }
        self.num_orig_vars: int = len(self.int_to_ext) - 1

        # Map tags to selector variables
        sorted_tags = sorted(tags_set)
        self.tag_to_var: dict[str, int] = {}
        self.var_to_tag: dict[int, str] = {}
        self.assumptions: list[int] = []
        next_var = self.num_orig_vars + 1
        for tag in sorted_tags:
            self.tag_to_var[tag] = next_var
            self.var_to_tag[next_var] = tag
            self.assumptions.append(next_var)
            next_var += 1

        self.num_vars: int = next_var - 1

        # Map integer variables to 0..m-1
        self.id_to_int_var: list[str] = sorted(int_var_set)
        self.int_var_to_id: dict[str, int] = {
            name: idx for idx, name in enumerate(self.id_to_int_var)
        }
        self.num_int_vars: int = len(self.id_to_int_var)

        # CDCL state
        n = self.num_vars
        self.assigns: list[int] = [0] * (n + 1)  # 0: unassigned, 1: True, -1: False
        self.level: list[int] = [0] * (n + 1)
        self.reason: list[int] = [-1] * (n + 1)
        self.saved_phase: list[int] = [1] * (n + 1)
        self.activity: list[float] = [0.0] * (n + 1)
        self.var_inc: float = 1.0
        self.var_decay: float = 0.95

        self.trail: list[int] = []
        self.trail_lim: list[int] = []
        self.qhead: int = 0

        self.clauses: list[list[int]] = []
        self.watches: list[list[int]] = [[] for _ in range(2 * n + 2)]

        # Theory bindings: internal_lit -> list of (u_id, v_id, bound)
        # Constraint: u - v <= bound  <=>  edge v -> u with weight bound
        self.diff_by_lit: dict[int, list[tuple[int, int, int]]] = {}
        self.has_diff_bindings: bool = False
        self._last_t_trail_len: int = 0

        # Register theory bindings
        for lit, u, v, bound in bindings:
            ilit = self._to_internal_lit(lit)
            u_id = self.int_var_to_id[u]
            v_id = self.int_var_to_id[v]
            if u_id == v_id:
                if bound < 0:
                    # Self-loop u - u <= bound < 0 is unsatisfiable in theory
                    self._add_clause([-ilit])
                # If bound >= 0, tautology; variables are already registered
            else:
                self.diff_by_lit.setdefault(ilit, []).append((u_id, v_id, bound))
                self.has_diff_bindings = True

        # Register clauses (with selector literal if tagged)
        for lits, tag in clauses:
            internal_lits = [self._to_internal_lit(lit) for lit in lits]
            if tag is not None:
                internal_lits.append(-self.tag_to_var[tag])
            self._add_clause(internal_lits)

    def _to_internal_lit(self, ext_lit: int) -> int:
        v = self.ext_to_int[abs(ext_lit)]
        return v if ext_lit > 0 else -v

    @staticmethod
    def _lit_idx(lit: int) -> int:
        return (lit << 1) if lit > 0 else ((-lit) << 1) | 1

    def _lit_value(self, lit: int) -> int:
        val = self.assigns[abs(lit)]
        return val if lit > 0 else -val

    def _decision_level(self) -> int:
        return len(self.trail_lim)

    def _enqueue(self, lit: int, reason_idx: int) -> bool:
        v = abs(lit)
        val = 1 if lit > 0 else -1
        cur = self.assigns[v]
        if cur != 0:
            return cur == val
        self.assigns[v] = val
        self.saved_phase[v] = val
        self.level[v] = self._decision_level()
        self.reason[v] = reason_idx
        self.trail.append(lit)
        return True

    def _add_clause(self, lits: list[int]) -> None:
        if not self.ok:
            return
        # Deduplicate and check tautology
        unique: list[int] = []
        seen: set[int] = set()
        for lit in lits:
            if -lit in seen:
                return  # Tautology
            if lit not in seen:
                seen.add(lit)
                unique.append(lit)

        if not unique:
            self.ok = False
            return
        if len(unique) == 1:
            if not self._enqueue(unique[0], -1):
                self.ok = False
            return

        c_idx = len(self.clauses)
        self.clauses.append(unique)
        self.watches[self._lit_idx(unique[0])].append(c_idx)
        self.watches[self._lit_idx(unique[1])].append(c_idx)

    def _bump_var(self, v: int) -> None:
        self.activity[v] += self.var_inc
        if self.activity[v] > 1e100:
            for i in range(1, self.num_vars + 1):
                self.activity[i] *= 1e-100
            self.var_inc *= 1e-100

    def _decay_vars(self) -> None:
        self.var_inc /= self.var_decay

    def _backtrack(self, target_level: int) -> None:
        if self._decision_level() <= target_level:
            return
        lim = self.trail_lim[target_level]
        for i in range(len(self.trail) - 1, lim - 1, -1):
            v = abs(self.trail[i])
            self.assigns[v] = 0
            self.reason[v] = -1
        del self.trail[lim:]
        del self.trail_lim[target_level:]
        self.qhead = len(self.trail)
        if self._last_t_trail_len > len(self.trail):
            self._last_t_trail_len = len(self.trail)

    def _propagate(self) -> int:
        assigns = self.assigns
        clauses = self.clauses
        watches = self.watches
        trail = self.trail

        while self.qhead < len(trail):
            p = trail[self.qhead]
            self.qhead += 1
            false_lit = -p
            ws = watches[self._lit_idx(false_lit)]
            i = 0
            j = 0
            n_ws = len(ws)
            while i < n_ws:
                c_idx = ws[i]
                i += 1
                c = clauses[c_idx]
                if c[0] == false_lit:
                    c[0], c[1] = c[1], c[0]
                first = c[0]
                fv = assigns[abs(first)]
                if (first > 0 and fv == 1) or (first < 0 and fv == -1):
                    ws[j] = c_idx
                    j += 1
                    continue

                found_replacement = False
                for k in range(2, len(c)):
                    lit_k = c[k]
                    kv = assigns[abs(lit_k)]
                    if kv == 0 or (lit_k > 0 and kv == 1) or (lit_k < 0 and kv == -1):
                        c[1], c[k] = c[k], c[1]
                        watches[self._lit_idx(c[1])].append(c_idx)
                        found_replacement = True
                        break

                if found_replacement:
                    continue

                ws[j] = c_idx
                j += 1
                if fv != 0:
                    # Conflict: first is False
                    while i < n_ws:
                        ws[j] = ws[i]
                        j += 1
                        i += 1
                    del ws[j:]
                    self.qhead = len(trail)
                    return c_idx
                else:
                    self._enqueue(first, c_idx)
            del ws[j:]
        return -1

    def _analyze(self, confl_clause: list[int]) -> tuple[list[int], int]:
        dl = self._decision_level()
        learnt: list[int] = [0]
        seen = bytearray(self.num_vars + 1)
        path_c = 0
        p = 0
        index = len(self.trail) - 1
        cur_clause = confl_clause

        while True:
            for q in cur_clause:
                if q == p:
                    continue
                v = abs(q)
                if not seen[v] and self.level[v] > 0:
                    seen[v] = 1
                    self._bump_var(v)
                    if self.level[v] >= dl:
                        path_c += 1
                    else:
                        learnt.append(q)

            while not seen[abs(self.trail[index])]:
                index -= 1
            p = self.trail[index]
            index -= 1
            seen[abs(p)] = 0
            path_c -= 1
            if path_c <= 0:
                break
            cur_clause = self.clauses[self.reason[abs(p)]]

        learnt[0] = -p

        if len(learnt) == 1:
            bt_level = 0
        else:
            max_i = 1
            max_lvl = self.level[abs(learnt[1])]
            for k in range(2, len(learnt)):
                lvl = self.level[abs(learnt[k])]
                if lvl > max_lvl:
                    max_lvl = lvl
                    max_i = k
            learnt[1], learnt[max_i] = learnt[max_i], learnt[1]
            bt_level = max_lvl

        return learnt, bt_level

    def _analyze_final(self, p: int) -> set[str]:
        core_lits = [p]
        if self._decision_level() > 0:
            seen = bytearray(self.num_vars + 1)
            seen[abs(p)] = 1
            start_idx = self.trail_lim[0]
            for i in range(len(self.trail) - 1, start_idx - 1, -1):
                lit = self.trail[i]
                x = abs(lit)
                if seen[x]:
                    r_idx = self.reason[x]
                    if r_idx == -1:
                        core_lits.append(-lit)
                    else:
                        for q in self.clauses[r_idx]:
                            qx = abs(q)
                            if qx != x and self.level[qx] > 0:
                                seen[qx] = 1
                    seen[x] = 0

        core_tags: set[str] = set()
        for lit in core_lits:
            v = abs(lit)
            if v in self.var_to_tag:
                core_tags.add(self.var_to_tag[v])
        return core_tags

    def _check_theory(self) -> tuple[bool, list[int] | None, list[int] | None]:
        """Run SPFA on active difference constraints.

        Returns:
            (True, dist, None) if satisfiable,
            (False, None, cycle_lits) if a negative cycle is found.
        """
        m = self.num_int_vars
        if m == 0:
            return True, [], None

        adj: list[list[tuple[int, int, int]]] = [[] for _ in range(m)]
        has_edges = False
        diff_by_lit = self.diff_by_lit
        for lit in self.trail:
            edges = diff_by_lit.get(lit)
            if edges:
                has_edges = True
                for u_id, v_id, bound in edges:
                    # u - v <= bound  <=>  edge v -> u with weight bound
                    adj[v_id].append((u_id, bound, lit))

        if not has_edges:
            return True, [0] * m, None

        dist = [0] * m
        in_queue = [True] * m
        queue: deque[int] = deque(range(m))
        parent_node = [-1] * m
        parent_lit = [0] * m

        while queue:
            v = queue.popleft()
            in_queue[v] = False
            dv = dist[v]
            for u, w, lit in adj[v]:
                nd = dv + w
                if nd < dist[u]:
                    # Check if u is an ancestor of v in the parent_node forest
                    cycle_lits = [lit]
                    x = v
                    while x != -1:
                        if x == u:
                            return False, None, list(set(cycle_lits))
                        cycle_lits.append(parent_lit[x])
                        x = parent_node[x]

                    dist[u] = nd
                    parent_node[u] = v
                    parent_lit[u] = lit
                    if not in_queue[u]:
                        in_queue[u] = True
                        queue.append(u)

        return True, dist, None

    def _pick_branch_var(self) -> int:
        best_v = 0
        best_act = -1.0
        assigns = self.assigns
        activity = self.activity
        for v in range(1, self.num_vars + 1):
            if assigns[v] == 0 and activity[v] > best_act:
                best_act = activity[v]
                best_v = v
        return best_v

    def _add_learnt_and_enqueue(self, learnt: list[int], bt_level: int) -> None:
        self._backtrack(bt_level)
        if len(learnt) == 1:
            self._enqueue(learnt[0], -1)
        else:
            c_idx = len(self.clauses)
            self.clauses.append(learnt)
            self.watches[self._lit_idx(learnt[0])].append(c_idx)
            self.watches[self._lit_idx(learnt[1])].append(c_idx)
            self._enqueue(learnt[0], c_idx)
        self._decay_vars()

    def solve(self) -> tuple[str, dict[int, bool] | None, dict[str, int] | None, set[str]]:
        if not self.ok:
            return "UNSAT", None, None, set()

        while True:
            confl_idx = self._propagate()
            if confl_idx != -1:
                if self._decision_level() == 0:
                    return "UNSAT", None, None, set()
                learnt, bt_level = self._analyze(self.clauses[confl_idx])
                self._add_learnt_and_enqueue(learnt, bt_level)
                continue

            # Online theory check if new diff-bound literals were assigned
            if self.has_diff_bindings and self._last_t_trail_len < len(self.trail):
                needs_check = False
                for i in range(self._last_t_trail_len, len(self.trail)):
                    if self.trail[i] in self.diff_by_lit:
                        needs_check = True
                        break
                self._last_t_trail_len = len(self.trail)
                if needs_check:
                    t_sat, _, cycle_lits = self._check_theory()
                    if not t_sat:
                        assert cycle_lits is not None
                        t_lemma = [-lit for lit in cycle_lits]
                        max_lvl = max(self.level[abs(lit)] for lit in t_lemma)
                        if max_lvl == 0:
                            return "UNSAT", None, None, set()
                        if max_lvl < self._decision_level():
                            self._backtrack(max_lvl)
                        learnt, bt_level = self._analyze(t_lemma)
                        self._add_learnt_and_enqueue(learnt, bt_level)
                        continue

            # Decision: first satisfy assumptions
            dl = self._decision_level()
            if dl < len(self.assumptions):
                p = self.assumptions[dl]
                val = self._lit_value(p)
                if val == 1:
                    self.trail_lim.append(len(self.trail))
                    continue
                if val == -1:
                    core = self._analyze_final(-p)
                    return "UNSAT", None, None, core
                self.trail_lim.append(len(self.trail))
                self._enqueue(p, -1)
                continue

            # Pick next unassigned variable
            v = self._pick_branch_var()
            if v == 0:
                # Full boolean assignment found; compute final integer model
                t_sat, dist, cycle_lits = self._check_theory()
                if not t_sat:
                    assert cycle_lits is not None
                    t_lemma = [-lit for lit in cycle_lits]
                    max_lvl = max(self.level[abs(lit)] for lit in t_lemma)
                    if max_lvl == 0:
                        return "UNSAT", None, None, set()
                    if max_lvl < self._decision_level():
                        self._backtrack(max_lvl)
                    learnt, bt_level = self._analyze(t_lemma)
                    self._add_learnt_and_enqueue(learnt, bt_level)
                    continue

                bool_model: dict[int, bool] = {
                    self.int_to_ext[i]: (self.assigns[i] == 1)
                    for i in range(1, self.num_orig_vars + 1)
                }
                assert dist is not None
                int_model: dict[str, int] = {
                    self.id_to_int_var[i]: dist[i]
                    for i in range(self.num_int_vars)
                }
                return "SAT", bool_model, int_model, set()

            self.trail_lim.append(len(self.trail))
            lit = v if self.saved_phase[v] == 1 else -v
            self._enqueue(lit, -1)


class DiffSMTSolver:
    """Incremental DPLL(T) SMT solver for CNF + Integer Difference Logic (u - v <= c)."""

    def __init__(self) -> None:
        self._clauses: list[tuple[list[int], str | None]] = []
        self._bindings: list[tuple[int, str, str, int]] = []
        self._stack: list[tuple[int, int]] = []
        self._last_unsat_core: set[str] = set()

    def add_clause(self, lits: list[int], tag: str | None = None) -> None:
        validated = [_validate_lit(lit) for lit in lits]
        if tag is not None and not isinstance(tag, str):
            raise ValueError(f"Invalid tag: {tag!r} (must be str or None)")
        self._clauses.append((validated, tag))
        self._last_unsat_core = set()

    def bind_diff(self, lit: int, u: str, v: str, bound: int) -> None:
        v_lit = _validate_lit(lit)
        v_u = _validate_var_name(u, "u")
        v_v = _validate_var_name(v, "v")
        v_bound = _validate_int(bound, "bound")
        self._bindings.append((v_lit, v_u, v_v, v_bound))
        self._last_unsat_core = set()

    def push(self) -> None:
        self._stack.append((len(self._clauses), len(self._bindings)))

    def pop(self) -> None:
        if not self._stack:
            raise IndexError("pop from empty stack")
        c_len, b_len = self._stack.pop()
        del self._clauses[c_len:]
        del self._bindings[b_len:]
        self._last_unsat_core = set()

    def check(self) -> tuple[str, dict[int, bool] | None, dict[str, int] | None]:
        engine = _CDCLTSolver(self._clauses, self._bindings)
        status, bool_model, int_model, core = engine.solve()
        if status == "UNSAT":
            self._last_unsat_core = core
        else:
            self._last_unsat_core = set()
        return status, bool_model, int_model

    def unsat_core(self) -> set[str]:
        return set(self._last_unsat_core)
