from __future__ import annotations
from dataclasses import dataclass, field


def _is_strict_int(x: object) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


@dataclass(slots=True)
class _Clause:
    lits: list[int]
    tags: frozenset[str] = field(default_factory=frozenset)


@dataclass(slots=True)
class _DiffBinding:
    lit: int
    u: str
    v: str
    bound: int


class _CDCLTheoryEngine:
    """Self-contained CDCL + Difference Logic (DPLL(T)) solver with tag-tracked resolution."""

    def __init__(
        self,
        clauses: list[tuple[list[int], str | None]],
        bindings: list[_DiffBinding],
    ) -> None:
        self.bool_vars: set[int] = set()
        self.int_vars: set[str] = set()

        # Map tag strings to bitmask for fast exact resolution tracking
        self.tag_list: list[str] = []
        self.tag_to_bit: dict[str, int] = {}

        def get_tag_mask(tag: str | None) -> int:
            if tag is None:
                return 0
            bit = self.tag_to_bit.get(tag)
            if bit is None:
                bit = 1 << len(self.tag_list)
                self.tag_to_bit[tag] = bit
                self.tag_list.append(tag)
            return bit

        self.raw_clauses: list[tuple[list[int], int]] = []
        for lits, tag in clauses:
            mask = get_tag_mask(tag)
            for l in lits:
                self.bool_vars.add(abs(l))
            self.raw_clauses.append((lits, mask))

        self.bindings = bindings
        self.lit_to_bindings: dict[int, list[tuple[int, int, int]]] = {}
        self.int_var_to_idx: dict[str, int] = {}
        self.idx_to_int_var: list[str] = []

        def get_int_idx(name: str) -> int:
            idx = self.int_var_to_idx.get(name)
            if idx is None:
                idx = len(self.idx_to_int_var)
                self.int_var_to_idx[name] = idx
                self.idx_to_int_var.append(name)
            return idx

        self.self_loop_conflicts: list[int] = []
        for b in bindings:
            self.bool_vars.add(abs(b.lit))
            self.int_vars.add(b.u)
            self.int_vars.add(b.v)
            u_idx = get_int_idx(b.u)
            v_idx = get_int_idx(b.v)
            if u_idx == v_idx:
                if b.bound < 0:
                    # u - u <= bound (< 0) is unsatisfiable, so ~b.lit must hold (theory axiom, mask=0)
                    self.self_loop_conflicts.append(-b.lit)
                # u - u <= bound (>= 0) is tautological, ignore
            else:
                # u - v <= bound  <==>  dist[u] <= dist[v] + bound  <==>  edge v -> u with weight bound
                self.lit_to_bindings.setdefault(b.lit, []).append((v_idx, u_idx, b.bound))

        # Map external positive bool var IDs to dense 1..num_vars
        sorted_bvars = sorted(self.bool_vars)
        self.ext_to_int_var: dict[int, int] = {v: i + 1 for i, v in enumerate(sorted_bvars)}
        self.int_to_ext_var: list[int] = [0] + sorted_bvars
        self.num_vars = len(sorted_bvars)

        # Convert bindings to internal literals
        self.internal_lit_edges: dict[int, list[tuple[int, int, int]]] = {}
        for ext_lit, edges in self.lit_to_bindings.items():
            ilit = self._to_internal_lit(ext_lit)
            self.internal_lit_edges[ilit] = edges

        # CDCL structures
        # Clause storage: list of (lits: list[int], tag_mask: int)
        self.clauses_lits: list[list[int]] = []
        self.clauses_mask: list[int] = []
        # Two-watched literals: lit -> list of clause indices
        self.watches: dict[int, list[int]] = {}
        for v in range(1, self.num_vars + 1):
            self.watches[v] = []
            self.watches[-v] = []

        # Assignment state
        # val[v]: 0 = unassigned, 1 = True, -1 = False
        self.val: list[int] = [0] * (self.num_vars + 1)
        self.level: list[int] = [0] * (self.num_vars + 1)
        # reason[v]: clause_idx >= 0, or -1 for decision, or -2 for root unit (with unit_mask[v])
        self.reason: list[int] = [-1] * (self.num_vars + 1)
        self.unit_mask: list[int] = [0] * (self.num_vars + 1)
        self.trail: list[int] = []
        self.trail_lim: list[int] = []
        self.qhead: int = 0

        # VSIDS activity
        self.activity: list[float] = [0.0] * (self.num_vars + 1)
        self.var_inc: float = 1.0
        self.phase: list[bool] = [False] * (self.num_vars + 1)

        self.unsat: bool = False
        self.unsat_mask: int = 0

        self._init_formula()

    def _to_internal_lit(self, ext_lit: int) -> int:
        v = self.ext_to_int_var[abs(ext_lit)]
        return v if ext_lit > 0 else -v

    def _lit_val(self, lit: int) -> int:
        v = self.val[abs(lit)]
        return v if lit > 0 else -v

    def _enqueue(self, lit: int, reason_cid: int, root_mask: int = 0) -> bool:
        cur = self._lit_val(lit)
        if cur == -1:
            return False
        if cur == 1:
            return True
        v = abs(lit)
        self.val[v] = 1 if lit > 0 else -1
        self.phase[v] = lit > 0
        dl = len(self.trail_lim)
        self.level[v] = dl
        self.reason[v] = reason_cid
        if dl == 0:
            if reason_cid == -2:
                self.unit_mask[v] = root_mask
            elif reason_cid >= 0:
                # Compute full resolution mask from clause + falsified literals at level 0
                m = self.clauses_mask[reason_cid]
                for cl_lit in self.clauses_lits[reason_cid]:
                    if cl_lit != lit:
                        m |= self.unit_mask[abs(cl_lit)]
                self.unit_mask[v] = m
        self.trail.append(lit)
        return True

    def _add_internal_clause(self, lits: list[int], mask: int) -> int | None:
        # Simplify / deduplicate literals (standard tautology & duplicate removal)
        seen: set[int] = set()
        dedup: list[int] = []
        for l in lits:
            if -l in seen:
                return None  # tautology
            if l not in seen:
                seen.add(l)
                dedup.append(l)

        # Bump initial variable activities
        for l in dedup:
            self.activity[abs(l)] += 1.0

        # Filter level-0 assigned literals while accumulating masks
        filtered: list[int] = []
        for l in dedup:
            lv = self._lit_val(l)
            if lv == 1 and self.level[abs(l)] == 0:
                return None  # satisfied at level 0
            if lv == -1 and self.level[abs(l)] == 0:
                mask |= self.unit_mask[abs(l)]
                continue
            filtered.append(l)

        if len(filtered) == 0:
            self.unsat = True
            self.unsat_mask = mask
            return None

        if len(filtered) == 1:
            u = filtered[0]
            if not self._enqueue(u, -2, mask):
                # Conflict with existing level-0 assignment
                self.unsat = True
                self.unsat_mask = mask | self.unit_mask[abs(u)]
                return None
            return None

        cid = len(self.clauses_lits)
        self.clauses_lits.append(filtered)
        self.clauses_mask.append(mask)
        self.watches[filtered[0]].append(cid)
        self.watches[filtered[1]].append(cid)
        return cid

    def _init_formula(self) -> None:
        # First add theory self-loop unit clauses (mask = 0)
        for ext_lit in self.self_loop_conflicts:
            ilit = self._to_internal_lit(ext_lit)
            self._add_internal_clause([ilit], 0)
            if self.unsat:
                return

        for ext_lits, mask in self.raw_clauses:
            ilits = [self._to_internal_lit(x) for x in ext_lits]
            self._add_internal_clause(ilits, mask)
            if self.unsat:
                return
            # Propagate immediately at root level to keep level-0 clean
            conflict = self._propagate()
            if conflict is not None:
                self._resolve_level0_conflict(conflict)
                return

    def _resolve_level0_conflict(self, cid: int) -> None:
        m = self.clauses_mask[cid]
        for l in self.clauses_lits[cid]:
            m |= self.unit_mask[abs(l)]
        self.unsat = True
        self.unsat_mask = m

    def _propagate(self) -> int | None:
        while self.qhead < len(self.trail):
            p = self.trail[self.qhead]
            self.qhead += 1
            false_lit = -p
            wlist = self.watches[false_lit]
            i = 0
            j = 0
            n = len(wlist)
            conflict_cid: int | None = None

            while i < n:
                cid = wlist[i]
                i += 1
                cl = self.clauses_lits[cid]

                # Ensure false_lit is at cl[1]
                if cl[0] == false_lit:
                    cl[0], cl[1] = cl[1], cl[0]

                first = cl[0]
                if self._lit_val(first) == 1:
                    wlist[j] = cid
                    j += 1
                    continue

                # Look for replacement watch
                found_watch = False
                for k in range(2, len(cl)):
                    cand = cl[k]
                    if self._lit_val(cand) != -1:
                        cl[1], cl[k] = cand, false_lit
                        self.watches[cand].append(cid)
                        found_watch = True
                        break

                if found_watch:
                    continue

                # No replacement found; keep watch
                wlist[j] = cid
                j += 1

                if self._lit_val(first) == -1:
                    conflict_cid = cid
                    while i < n:
                        wlist[j] = wlist[i]
                        j += 1
                        i += 1
                    break
                else:
                    self._enqueue(first, cid)

            del wlist[j:]
            if conflict_cid is not None:
                return conflict_cid

        return None

    def _backtrack(self, target_level: int) -> None:
        if len(self.trail_lim) <= target_level:
            return
        lim = self.trail_lim[target_level]
        for idx in range(len(self.trail) - 1, lim - 1, -1):
            v = abs(self.trail[idx])
            self.val[v] = 0
            self.reason[v] = -1
        del self.trail[lim:]
        del self.trail_lim[target_level:]
        self.qhead = len(self.trail)

    def _bump_var(self, v: int) -> None:
        self.activity[v] += self.var_inc
        if self.activity[v] > 1e100:
            for i in range(1, self.num_vars + 1):
                self.activity[i] *= 1e-100
            self.var_inc *= 1e-100

    def _analyze(self, conflict_cid: int) -> tuple[list[int], int, int]:
        dl = len(self.trail_lim)
        seen = [False] * (self.num_vars + 1)
        learnt: list[int] = [0]  # placeholder for asserting lit
        path_c = 0
        mask = self.clauses_mask[conflict_cid]

        cl = self.clauses_lits[conflict_cid]
        idx = len(self.trail) - 1
        p: int = 0

        while True:
            for q in cl:
                if q == p:
                    continue
                v = abs(q)
                if not seen[v]:
                    seen[v] = True
                    self._bump_var(v)
                    lv = self.level[v]
                    if lv == dl:
                        path_c += 1
                    elif lv == 0:
                        mask |= self.unit_mask[v]
                    else:
                        learnt.append(q)

            while not seen[abs(self.trail[idx])]:
                idx -= 1
            p = self.trail[idx]
            idx -= 1
            vp = abs(p)
            seen[vp] = False
            path_c -= 1

            if path_c == 0:
                break

            rcid = self.reason[vp]
            mask |= self.clauses_mask[rcid]
            cl = self.clauses_lits[rcid]

        learnt[0] = -p

        if len(learnt) == 1:
            bt_level = 0
        else:
            max_idx = 1
            max_lvl = self.level[abs(learnt[1])]
            for i in range(2, len(learnt)):
                lvl = self.level[abs(learnt[i])]
                if lvl > max_lvl:
                    max_lvl = lvl
                    max_idx = i
            learnt[1], learnt[max_idx] = learnt[max_idx], learnt[1]
            bt_level = max_lvl

        self.var_inc /= 0.95
        return learnt, bt_level, mask

    def _check_theory(self, check_all: bool = False) -> tuple[bool, list[int] | None, dict[str, int] | None]:
        """
        Bellman-Ford over active difference constraints.
        Constraint: x - y <= c  <==>  dist[x] <= dist[y] + c  (edge y -> x with weight c).
        If negative cycle exists, extracts the exact cycle of active literals -> blocking clause [-l1, -l2, ...].
        If no negative cycle, dist[v] gives an exact integer model!
        """
        num_int = len(self.idx_to_int_var)
        if num_int == 0:
            return True, None, {}

        # Collect active edges: (src, dst, weight, internal_lit)
        adj_edges: list[tuple[int, int, int, int]] = []
        for ilit in self.trail:
            edges = self.internal_lit_edges.get(ilit)
            if edges is not None:
                for src, dst, w in edges:
                    adj_edges.append((src, dst, w, ilit))

        if not adj_edges:
            if check_all:
                return True, None, {name: 0 for name in self.idx_to_int_var}
            return True, None, None

        dist = [0] * num_int
        pred_node = [-1] * num_int
        pred_lit = [0] * num_int

        last_updated = -1
        for iteration in range(num_int):
            last_updated = -1
            for src, dst, w, ilit in adj_edges:
                nd = dist[src] + w
                if nd < dist[dst]:
                    dist[dst] = nd
                    pred_node[dst] = src
                    pred_lit[dst] = ilit
                    last_updated = dst
            if last_updated == -1:
                break

        if last_updated != -1:
            # Negative cycle detected! Trace back num_int steps to enter the cycle
            curr = last_updated
            for _ in range(num_int):
                curr = pred_node[curr]

            cycle_lits_set: set[int] = set()
            conflict_clause: list[int] = []
            node = curr
            while True:
                ilit = pred_lit[node]
                neg_lit = -ilit
                if neg_lit not in cycle_lits_set:
                    cycle_lits_set.add(neg_lit)
                    conflict_clause.append(neg_lit)
                node = pred_node[node]
                if node == curr:
                    break
            return False, conflict_clause, None

        if check_all:
            int_model = {
                self.idx_to_int_var[i]: dist[i]
                for i in range(num_int)
            }
            return True, None, int_model
        return True, None, None

    def _pick_branch_lit(self) -> int | None:
        best_var = 0
        best_act = -1.0
        for v in range(1, self.num_vars + 1):
            if self.val[v] == 0:
                act = self.activity[v]
                if act > best_act:
                    best_act = act
                    best_var = v
        if best_var == 0:
            return None
        return best_var if self.phase[best_var] else -best_var

    def _add_theory_lemma(self, lemma: list[int]) -> int | None:
        """
        Integrates a theory conflict clause (all literals currently falsified, mask = 0)
        into the CDCL state, backtracking to the appropriate level.
        Returns conflict_cid if still conflicting, or None if propagated / unsat.
        """
        # Filter level-0 falsified literals while accumulating their unit_masks
        mask = 0
        active: list[int] = []
        for l in lemma:
            if self.level[abs(l)] == 0:
                # In a conflict clause all literals are currently false (-1)
                mask |= self.unit_mask[abs(l)]
            else:
                active.append(l)

        if len(active) == 0:
            self.unsat = True
            self.unsat_mask = mask
            return None

        # Sort active literals by descending decision level
        active.sort(key=lambda x: self.level[abs(x)], reverse=True)

        if len(active) == 1:
            self._backtrack(0)
            u = active[0]
            if not self._enqueue(u, -2, mask):
                self.unsat = True
                self.unsat_mask = mask | self.unit_mask[abs(u)]
            return None

        max_lvl = self.level[abs(active[0])]
        second_lvl = self.level[abs(active[1])]

        cid = len(self.clauses_lits)
        self.clauses_lits.append(active)
        self.clauses_mask.append(mask)
        self.watches[active[0]].append(cid)
        self.watches[active[1]].append(cid)

        for l in active:
            self._bump_var(abs(l))

        if max_lvl > second_lvl:
            # Asserting clause at second_lvl!
            self._backtrack(second_lvl)
            self._enqueue(active[0], cid)
            return None
        else:
            # Multiple literals share max_lvl: backtrack to max_lvl and treat cid as immediate conflict
            self._backtrack(max_lvl)
            return cid

    def solve(self) -> tuple[str, dict[int, bool] | None, dict[str, int] | None, set[str]]:
        if self.unsat:
            return "UNSAT", None, None, self._decode_mask(self.unsat_mask)

        # Luby restart schedule
        restart_base = 100
        luby_idx = 1
        conflicts_until_restart = restart_base * self._luby(luby_idx)
        conflicts = 0

        pending_conflict: int | None = None

        while True:
            conflict = pending_conflict if pending_conflict is not None else self._propagate()
            pending_conflict = None

            if conflict is not None:
                conflicts += 1
                conflicts_until_restart -= 1
                if len(self.trail_lim) == 0:
                    self._resolve_level0_conflict(conflict)
                    return "UNSAT", None, None, self._decode_mask(self.unsat_mask)

                learnt, bt_level, mask = self._analyze(conflict)
                self._backtrack(bt_level)

                if len(learnt) == 1:
                    u = learnt[0]
                    if not self._enqueue(u, -2, mask):
                        self.unsat = True
                        self.unsat_mask = mask | self.unit_mask[abs(u)]
                        return "UNSAT", None, None, self._decode_mask(self.unsat_mask)
                else:
                    cid = len(self.clauses_lits)
                    self.clauses_lits.append(learnt)
                    self.clauses_mask.append(mask)
                    self.watches[learnt[0]].append(cid)
                    self.watches[learnt[1]].append(cid)
                    self._enqueue(learnt[0], cid)
                continue

            # Eager / Periodic theory check during search if there are theory bindings
            if self.internal_lit_edges and len(self.trail_lim) > 0:
                t_ok, t_lemma, _ = self._check_theory(check_all=False)
                if not t_ok and t_lemma is not None:
                    pending_conflict = self._add_theory_lemma(t_lemma)
                    if self.unsat:
                        return "UNSAT", None, None, self._decode_mask(self.unsat_mask)
                    continue

            if conflicts_until_restart <= 0 and len(self.trail_lim) > 0:
                self._backtrack(0)
                luby_idx += 1
                conflicts_until_restart = restart_base * self._luby(luby_idx)
                continue

            next_lit = self._pick_branch_lit()
            if next_lit is None:
                # Full Boolean assignment reached; check full theory consistency
                t_ok, t_lemma, int_model = self._check_theory(check_all=True)
                if t_ok:
                    bool_model: dict[int, bool] = {}
                    for v in range(1, self.num_vars + 1):
                        ext_v = self.int_to_ext_var[v]
                        bool_model[ext_v] = (self.val[v] == 1)
                    assert int_model is not None
                    return "SAT", bool_model, int_model, set()
                else:
                    assert t_lemma is not None
                    pending_conflict = self._add_theory_lemma(t_lemma)
                    if self.unsat:
                        return "UNSAT", None, None, self._decode_mask(self.unsat_mask)
                    continue

            self.trail_lim.append(len(self.trail))
            self._enqueue(next_lit, -1)

    @staticmethod
    def _luby(i: int) -> int:
        k = 1
        while (1 << k) - 1 < i:
            k += 1
        while (1 << k) - 1 != i:
            k -= 1
            i -= (1 << k) - 1
        return 1 << (k - 1)

    def _decode_mask(self, mask: int) -> set[str]:
        core: set[str] = set()
        idx = 0
        while mask:
            if mask & 1:
                core.add(self.tag_list[idx])
            mask >>= 1
            idx += 1
        return core


class DiffSMTSolver:
    """Zero-dependency incremental DPLL(T) solver for CNF + Integer Difference Logic."""

    def __init__(self) -> None:
        self._clauses: list[tuple[list[int], str | None]] = []
        self._bindings: list[_DiffBinding] = []
        self._stack: list[tuple[int, int]] = []
        self._last_status: str | None = None
        self._last_core: set[str] = set()

    def add_clause(self, lits: list[int], tag: str | None = None) -> None:
        if not isinstance(lits, list):
            raise ValueError("lits must be a list of non-zero integers")
        cleaned: list[int] = []
        for lit in lits:
            if not _is_strict_int(lit) or lit == 0:
                raise ValueError(f"Invalid literal {lit!r}: must be a non-zero int (not bool)")
            cleaned.append(lit)
        if tag is not None and not isinstance(tag, str):
            raise ValueError(f"Invalid tag {tag!r}: must be str or None")

        self._clauses.append((cleaned, tag))
        self._last_status = None
        self._last_core = set()

    def bind_diff(self, lit: int, u: str, v: str, bound: int) -> None:
        if not _is_strict_int(lit) or lit == 0:
            raise ValueError(f"Invalid literal {lit!r}: must be a non-zero int (not bool)")
        if not isinstance(u, str) or len(u) == 0:
            raise ValueError(f"Invalid variable name u={u!r}: must be a non-empty str")
        if not isinstance(v, str) or len(v) == 0:
            raise ValueError(f"Invalid variable name v={v!r}: must be a non-empty str")
        if not _is_strict_int(bound):
            raise ValueError(f"Invalid bound {bound!r}: must be an int (not bool)")

        self._bindings.append(_DiffBinding(lit=lit, u=u, v=v, bound=bound))
        self._last_status = None
        self._last_core = set()

    def push(self) -> None:
        self._stack.append((len(self._clauses), len(self._bindings)))

    def pop(self) -> None:
        if not self._stack:
            raise IndexError("pop from empty solver stack")
        clause_len, binding_len = self._stack.pop()
        del self._clauses[clause_len:]
        del self._bindings[binding_len:]
        self._last_status = None
        self._last_core = set()

    def check(self) -> tuple[str, dict[int, bool] | None, dict[str, int] | None]:
        engine = _CDCLTheoryEngine(self._clauses, self._bindings)
        status, bool_model, int_model, core = engine.solve()
        self._last_status = status
        if status == "UNSAT":
            # Filter out empty string tags if any were passed, as spec requires non-empty tags in active clauses
            active_nonempty_tags = {
                tag for _, tag in self._clauses if tag is not None and len(tag) > 0
            }
            core = core & active_nonempty_tags
            # Optional lightweight core minimization when core is small to make unsat_core extra tight
            if len(core) > 1 and len(core) <= 32:
                core = self._minimize_core(core)
            self._last_core = core
            return "UNSAT", None, None
        else:
            self._last_core = set()
            return "SAT", bool_model, int_model

    def _minimize_core(self, core: set[str]) -> set[str]:
        """Deletion-based + proof-guided core trimming to produce minimal unsat cores."""
        current_core = set(core)
        candidates = sorted(current_core)
        for tag in candidates:
            if tag not in current_core:
                continue
            trial_core = current_core - {tag}
            sub_clauses = [
                (lits, t)
                for lits, t in self._clauses
                if t is None or t == "" or t in trial_core
            ]
            sub_engine = _CDCLTheoryEngine(sub_clauses, self._bindings)
            st, _, _, new_proof_core = sub_engine.solve()
            if st == "UNSAT":
                # Shrink immediately to the new resolution proof's tags!
                current_core = new_proof_core & trial_core
        return current_core

    def unsat_core(self) -> set[str]:
        if self._last_status != "UNSAT":
            return set()
        return set(self._last_core)
