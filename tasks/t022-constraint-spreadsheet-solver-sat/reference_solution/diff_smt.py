"""Zero-dependency Incremental DPLL(T) SMT Solver for Boolean CNF + Integer Difference Logic."""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any


def _validate_lit(lit: Any) -> int:
    if isinstance(lit, bool) or not isinstance(lit, int) or lit == 0:
        raise ValueError(f"Literal must be a nonzero int, got {lit!r}")
    return lit


@dataclass
class _Clause:
    lits: list[int]
    deps: frozenset[str]


class _CDCLDiffSolver:
    """Internal CDCL + SPFA Difference Logic DPLL(T) solver with proof-tracked UNSAT core."""

    def __init__(
        self,
        clauses: list[tuple[list[int], str | None]],
        bindings: list[tuple[int, str, str, int]],
    ) -> None:
        self.clauses: list[_Clause] = []
        self.watches: dict[int, list[int]] = defaultdict(list)
        self.val: dict[int, bool] = {}
        self.level: dict[int, int] = {}
        self.reason: dict[int, int | None] = {}
        self.trail: list[int] = []
        self.trail_lim: list[int] = []
        self.qhead: int = 0
        self.activity: dict[int, float] = defaultdict(float)
        self.act_inc: float = 1.0

        self.bool_vars: set[int] = set()
        self.int_vars: set[str] = set()
        self.bindings_by_lit: dict[int, list[tuple[str, str, int]]] = defaultdict(list)

        self.unsat_core_tags: set[str] = set()
        self._init_conflict: int | None = None

        for lit, u, v, bound in bindings:
            self.bool_vars.add(abs(lit))
            self.int_vars.add(u)
            self.int_vars.add(v)
            self.bindings_by_lit[lit].append((u, v, bound))

        for raw_lits, tag in clauses:
            deps = frozenset({tag}) if tag is not None else frozenset()
            seen_set: set[int] = set()
            tautology = False
            dedup: list[int] = []
            for l in raw_lits:
                self.bool_vars.add(abs(l))
                if -l in seen_set:
                    tautology = True
                    break
                if l not in seen_set:
                    seen_set.add(l)
                    dedup.append(l)
            if tautology:
                continue

            cid = len(self.clauses)
            self.clauses.append(_Clause(dedup, deps))
            if self._init_conflict is not None:
                continue
            if len(dedup) == 0:
                self._init_conflict = cid
            elif len(dedup) == 1:
                lit0 = dedup[0]
                lv = self._lit_val(lit0)
                if lv is False:
                    self._init_conflict = cid
                elif lv is None:
                    self._enqueue(lit0, cid)
            else:
                self.watches[dedup[0]].append(cid)
                self.watches[dedup[1]].append(cid)

    def _lit_val(self, lit: int) -> bool | None:
        v = abs(lit)
        if v not in self.val:
            return None
        return self.val[v] if lit > 0 else not self.val[v]

    def _current_level(self) -> int:
        return len(self.trail_lim)

    def _enqueue(self, lit: int, reason_cid: int | None) -> None:
        v = abs(lit)
        self.val[v] = lit > 0
        self.level[v] = self._current_level()
        self.reason[v] = reason_cid
        self.trail.append(lit)

    def _backtrack(self, target_level: int) -> None:
        if self._current_level() <= target_level:
            return
        lim = self.trail_lim[target_level]
        while len(self.trail) > lim:
            lit = self.trail.pop()
            v = abs(lit)
            del self.val[v]
            del self.level[v]
            del self.reason[v]
        del self.trail_lim[target_level:]
        self.qhead = len(self.trail)

    def _propagate(self) -> int | None:
        while self.qhead < len(self.trail):
            p = self.trail[self.qhead]
            self.qhead += 1
            false_lit = -p
            wlist = self.watches.get(false_lit)
            if not wlist:
                continue
            i = 0
            while i < len(wlist):
                cid = wlist[i]
                lits = self.clauses[cid].lits
                if lits[0] == false_lit:
                    lits[0], lits[1] = lits[1], lits[0]
                if self._lit_val(lits[0]) is True:
                    i += 1
                    continue
                found = False
                for k in range(2, len(lits)):
                    if self._lit_val(lits[k]) is not False:
                        lits[1], lits[k] = lits[k], lits[1]
                        self.watches[lits[1]].append(cid)
                        wlist[i] = wlist[-1]
                        wlist.pop()
                        found = True
                        break
                if found:
                    continue
                i += 1
                if self._lit_val(lits[0]) is False:
                    return cid
                if self._lit_val(lits[0]) is None:
                    self._enqueue(lits[0], cid)
        return None

    def _collect_level0_deps(self, start_vars: list[int], out: set[str]) -> None:
        visited: set[int] = set()
        stack = list(start_vars)
        while stack:
            v = stack.pop()
            if v in visited:
                continue
            visited.add(v)
            rcid = self.reason.get(v)
            if rcid is not None:
                cl = self.clauses[rcid]
                out |= cl.deps
                for l in cl.lits:
                    lv = abs(l)
                    if lv not in visited and self.level.get(lv, 0) == 0:
                        stack.append(lv)

    def _extract_level0_core(self, conflict_cid: int) -> set[str]:
        cl = self.clauses[conflict_cid]
        core = set(cl.deps)
        self._collect_level0_deps([abs(l) for l in cl.lits], core)
        return core

    def _bump_var(self, v: int) -> None:
        self.activity[v] += self.act_inc
        if self.activity[v] > 1e100:
            for k in self.activity:
                self.activity[k] *= 1e-100
            self.act_inc *= 1e-100

    def _analyze_conflict(self, conflict_cid: int) -> tuple[list[int], frozenset[str], int]:
        cur_lvl = self._current_level()
        learnt: list[int] = [0]
        core_deps: set[str] = set()
        seen: set[int] = set()
        lvl0_vars: list[int] = []
        counter = 0
        p: int | None = None
        cid: int | None = conflict_cid
        idx = len(self.trail) - 1

        while True:
            assert cid is not None
            cl = self.clauses[cid]
            core_deps |= cl.deps
            p_var = abs(p) if p is not None else -1
            for q in cl.lits:
                qv = abs(q)
                if qv == p_var or qv in seen:
                    continue
                seen.add(qv)
                self._bump_var(qv)
                qlvl = self.level[qv]
                if qlvl == cur_lvl:
                    counter += 1
                elif qlvl > 0:
                    learnt.append(q)
                else:
                    lvl0_vars.append(qv)

            while abs(self.trail[idx]) not in seen:
                idx -= 1
            p = self.trail[idx]
            idx -= 1
            cid = self.reason[abs(p)]
            counter -= 1
            if counter == 0:
                break

        learnt[0] = -p
        self._bump_var(abs(p))
        self.act_inc *= 1.05

        if lvl0_vars:
            self._collect_level0_deps(lvl0_vars, core_deps)

        if len(learnt) == 1:
            bt_level = 0
        else:
            best_i = 1
            best_lvl = self.level[abs(learnt[1])]
            for i in range(2, len(learnt)):
                lv = self.level[abs(learnt[i])]
                if lv > best_lvl:
                    best_lvl = lv
                    best_i = i
            learnt[1], learnt[best_i] = learnt[best_i], learnt[1]
            bt_level = best_lvl

        return learnt, frozenset(core_deps), bt_level

    def _check_theory(self) -> tuple[bool, dict[str, int] | None, list[int] | None]:
        """SPFA on active difference constraints (u - v <= c <=> edge v -> u of weight c)."""
        adj: dict[str, list[tuple[str, int, int]]] = defaultdict(list)
        active_nodes: set[str] = set()

        for lit, constraints in self.bindings_by_lit.items():
            if self._lit_val(lit) is not True:
                continue
            for u, v, bound in constraints:
                if u == v:
                    if bound < 0:
                        return False, None, [-lit]
                    active_nodes.add(u)
                    continue
                adj[v].append((u, bound, lit))
                active_nodes.add(u)
                active_nodes.add(v)

        if not active_nodes:
            return True, {v: 0 for v in self.int_vars}, None

        n_nodes = len(active_nodes)
        dist: dict[str, int] = {x: 0 for x in active_nodes}
        parent_node: dict[str, str | None] = {x: None for x in active_nodes}
        parent_lit: dict[str, int | None] = {x: None for x in active_nodes}
        path_len: dict[str, int] = {x: 0 for x in active_nodes}
        in_q: set[str] = set(active_nodes)
        q: deque[str] = deque(active_nodes)

        while q:
            v = q.popleft()
            in_q.discard(v)
            dv = dist[v]
            plv = path_len[v]
            for u, bound, lit in adj.get(v, ()):
                cand = dv + bound
                if cand < dist[u]:
                    dist[u] = cand
                    parent_node[u] = v
                    parent_lit[u] = lit
                    path_len[u] = plv + 1
                    if path_len[u] >= n_nodes:
                        # Follow parent pointers to find the cycle guaranteed by pigeonhole principle
                        seen_pos: dict[str, int] = {}
                        chain: list[str] = []
                        cur: str | None = u
                        while cur is not None and cur not in seen_pos:
                            seen_pos[cur] = len(chain)
                            chain.append(cur)
                            cur = parent_node[cur]
                        assert cur is not None
                        cycle_nodes = chain[seen_pos[cur]:]
                        cycle_lits: set[int] = set()
                        for node in cycle_nodes:
                            plit = parent_lit[node]
                            assert plit is not None
                            cycle_lits.add(plit)
                        lemma = [-l for l in sorted(cycle_lits)]
                        return False, None, lemma
                    if u not in in_q:
                        q.append(u)
                        in_q.add(u)

        model = {x: dist.get(x, 0) for x in self.int_vars}
        return True, model, None

    def _pick_decision_var(self) -> int | None:
        best_v: int | None = None
        best_act = -1.0
        for v in self.bool_vars:
            if v not in self.val:
                act = self.activity[v]
                if best_v is None or act > best_act or (act == best_act and v < best_v):
                    best_v = v
                    best_act = act
        return best_v

    def _add_learnt_and_enqueue(self, lits: list[int], deps: frozenset[str]) -> None:
        cid = len(self.clauses)
        self.clauses.append(_Clause(lits, deps))
        if len(lits) >= 2:
            self.watches[lits[0]].append(cid)
            self.watches[lits[1]].append(cid)
        self._enqueue(lits[0], cid)

    def solve(self) -> tuple[str, dict[int, bool] | None, dict[str, int] | None]:
        if self._init_conflict is not None:
            self.unsat_core_tags = self._extract_level0_core(self._init_conflict)
            return ("UNSAT", None, None)

        while True:
            conflict_cid = self._propagate()
            if conflict_cid is None:
                ok, int_model, lemma = self._check_theory()
                if not ok:
                    assert lemma is not None
                    # Register theory lemma (pure theory tautology -> empty clause deps)
                    t_cid = len(self.clauses)
                    self.clauses.append(_Clause(lemma, frozenset()))
                    if len(lemma) >= 2:
                        self.watches[lemma[0]].append(t_cid)
                        self.watches[lemma[1]].append(t_cid)
                    max_lvl = max((self.level[abs(l)] for l in lemma), default=0)
                    if max_lvl < self._current_level():
                        self._backtrack(max_lvl)
                    conflict_cid = t_cid
                else:
                    dec_var = self._pick_decision_var()
                    if dec_var is None:
                        bool_model = {v: self.val[v] for v in sorted(self.bool_vars)}
                        assert int_model is not None
                        return ("SAT", bool_model, int_model)
                    self.trail_lim.append(len(self.trail))
                    self._enqueue(dec_var, None)
                    continue

            # Handle conflict (Boolean or Theory)
            if self._current_level() == 0:
                self.unsat_core_tags = self._extract_level0_core(conflict_cid)
                return ("UNSAT", None, None)

            learnt, deps, bt_level = self._analyze_conflict(conflict_cid)
            self._backtrack(bt_level)
            self._add_learnt_and_enqueue(learnt, deps)


class DiffSMTSolver:
    """Incremental DPLL(T) SMT Solver for Boolean CNF + Integer Difference Logic (u - v <= c)."""

    def __init__(self) -> None:
        self._clauses: list[tuple[list[int], str | None]] = []
        self._bindings: list[tuple[int, str, str, int]] = []
        self._stack: list[tuple[int, int]] = []
        self._last_status: str | None = None
        self._last_core: set[str] = set()

    def add_clause(self, lits: list[int], tag: str | None = None) -> None:
        if tag is not None and not isinstance(tag, str):
            raise ValueError(f"tag must be str or None, got {tag!r}")
        validated = [_validate_lit(l) for l in lits]
        self._clauses.append((validated, tag))
        self._last_status = None
        self._last_core = set()

    def bind_diff(self, lit: int, u: str, v: str, bound: int) -> None:
        vlit = _validate_lit(lit)
        if not isinstance(u, str) or not u or not isinstance(v, str) or not v:
            raise ValueError("Difference variable names u and v must be non-empty strings")
        if isinstance(bound, bool) or not isinstance(bound, int):
            raise ValueError(f"bound must be an int, got {bound!r}")
        self._bindings.append((vlit, u, v, bound))
        self._last_status = None
        self._last_core = set()

    def push(self) -> None:
        self._stack.append((len(self._clauses), len(self._bindings)))

    def pop(self) -> None:
        if not self._stack:
            raise IndexError("pop from empty solver stack")
        cl_len, bd_len = self._stack.pop()
        del self._clauses[cl_len:]
        del self._bindings[bd_len:]
        self._last_status = None
        self._last_core = set()

    def check(self) -> tuple[str, dict[int, bool] | None, dict[str, int] | None]:
        engine = _CDCLDiffSolver(self._clauses, self._bindings)
        status, bool_model, int_model = engine.solve()
        self._last_status = status
        self._last_core = set(engine.unsat_core_tags) if status == "UNSAT" else set()
        return (status, bool_model, int_model)

    def unsat_core(self) -> set[str]:
        if self._last_status != "UNSAT":
            return set()
        return set(self._last_core)
