from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

Term = str | int
Fact = tuple[Term, ...]
BodyLiteral = tuple[bool, str, tuple[Term, ...]]


class StratificationError(ValueError):
    """Raised when the rule dependency graph contains a cycle through negation or aggregation."""


def _is_var(term: Any) -> bool:
    return isinstance(term, str) and len(term) >= 2 and term.startswith("?")


def _validate_term(term: Any) -> None:
    if _is_var(term):
        return
    if isinstance(term, bool):
        raise ValueError(f"Boolean is not a valid term: {term!r}")
    if isinstance(term, int):
        return
    if isinstance(term, str) and not term.startswith("?"):
        return
    raise ValueError(f"Invalid term: {term!r}")


@dataclass(frozen=True)
class _Rule:
    head_pred: str
    head_args: tuple[Term, ...]
    pos_lits: tuple[tuple[str, tuple[Term, ...]], ...]
    neg_lits: tuple[tuple[str, tuple[Term, ...]], ...]


@dataclass(frozen=True)
class _AggRule:
    head_pred: str
    group_vars: tuple[str, ...]
    agg_op: str
    agg_var: str
    pos_lits: tuple[tuple[str, tuple[Term, ...]], ...]
    neg_lits: tuple[tuple[str, tuple[Term, ...]], ...]


def _join_positive(
    envs: list[dict[str, Term]],
    args: tuple[Term, ...],
    rel: set[Fact],
) -> list[dict[str, Term]]:
    if not envs or not rel:
        return []
    arity = len(args)
    sample_env = envs[0]
    const_checks: list[tuple[int, Term]] = []
    bound_positions: list[tuple[int, str]] = []
    free_positions: list[tuple[int, str]] = []
    seen_free: dict[str, int] = {}
    same_var_checks: list[tuple[int, int]] = []

    for i, term in enumerate(args):
        if _is_var(term):
            if term in sample_env:
                bound_positions.append((i, term))
            elif term in seen_free:
                same_var_checks.append((seen_free[term], i))
            else:
                seen_free[term] = i
                free_positions.append((i, term))
        else:
            const_checks.append((i, term))

    index: dict[tuple[Term, ...], list[Fact]] = defaultdict(list)
    for tup in rel:
        if len(tup) != arity:
            continue
        ok = True
        for pos, val in const_checks:
            if tup[pos] != val:
                ok = False
                break
        if not ok:
            continue
        for p1, p2 in same_var_checks:
            if tup[p1] != tup[p2]:
                ok = False
                break
        if not ok:
            continue
        key = tuple(tup[pos] for pos, _ in bound_positions)
        index[key].append(tup)

    if not index:
        return []

    out: list[dict[str, Term]] = []
    for env in envs:
        key = tuple(env[var] for _, var in bound_positions)
        matches = index.get(key)
        if not matches:
            continue
        if not free_positions:
            out.append(env)
        else:
            for tup in matches:
                new_env = env.copy()
                for pos, var in free_positions:
                    new_env[var] = tup[pos]
                out.append(new_env)
    return out


def _filter_negative(
    envs: list[dict[str, Term]],
    neg_lits: tuple[tuple[str, tuple[Term, ...]], ...],
    facts: dict[str, set[Fact]],
) -> list[dict[str, Term]]:
    if not envs or not neg_lits:
        return envs
    out: list[dict[str, Term]] = []
    for env in envs:
        ok = True
        for pred, args in neg_lits:
            rel = facts.get(pred)
            if not rel:
                continue
            tup = tuple(env[t] if _is_var(t) else t for t in args)
            if tup in rel:
                ok = False
                break
        if ok:
            out.append(env)
    return out


def _eval_body(
    pos_lits: tuple[tuple[str, tuple[Term, ...]], ...],
    neg_lits: tuple[tuple[str, tuple[Term, ...]], ...],
    facts: dict[str, set[Fact]],
    delta_pos: tuple[int, set[Fact]] | None = None,
    check_neg: bool = True,
    extra_pos: tuple[tuple[Term, ...], set[Fact]] | None = None,
) -> list[dict[str, Term]]:
    envs: list[dict[str, Term]] = [{}]
    for idx, (pred, args) in enumerate(pos_lits):
        if delta_pos is not None and idx == delta_pos[0]:
            rel = delta_pos[1]
        else:
            rel = facts.get(pred, set())
        envs = _join_positive(envs, args, rel)
        if not envs:
            return []
    if extra_pos is not None:
        envs = _join_positive(envs, extra_pos[0], extra_pos[1])
        if not envs:
            return []
    if check_neg and neg_lits:
        envs = _filter_negative(envs, neg_lits, facts)
    return envs


def _project_head(head_args: tuple[Term, ...], envs: list[dict[str, Term]]) -> set[Fact]:
    if not envs:
        return set()
    return {
        tuple(env[t] if _is_var(t) else t for t in head_args)
        for env in envs
    }


class DatalogEngine:
    """Zero-dependency Stratified Datalog engine with Grouped Aggregation and DRed maintenance."""

    def __init__(self) -> None:
        self._rules: list[_Rule] = []
        self._agg_rules: list[_AggRule] = []
        self._edb: dict[str, set[Fact]] = defaultdict(set)
        self._facts: dict[str, set[Fact]] = defaultdict(set)
        self._agg_facts: list[set[Fact]] = []

        self._strata: dict[str, int] = {}
        self._max_stratum: int = 0
        self._stratum_rules: dict[int, list[_Rule]] = defaultdict(list)
        self._stratum_agg_rules: dict[int, list[tuple[int, _AggRule]]] = defaultdict(list)
        self._stratum_preds: dict[int, set[str]] = defaultdict(set)
        self._dirty_rules: bool = True

    def add_rule(
        self,
        head: tuple[str, tuple[str | int, ...]],
        body: list[tuple[bool, str, tuple[str | int, ...]]],
    ) -> None:
        head_pred, head_args = head
        for t in head_args:
            _validate_term(t)

        pos_lits: list[tuple[str, tuple[Term, ...]]] = []
        neg_lits: list[tuple[str, tuple[Term, ...]]] = []
        pos_vars: set[str] = set()
        neg_vars: set[str] = set()

        for is_pos, pred, args in body:
            for t in args:
                _validate_term(t)
                if _is_var(t):
                    if is_pos:
                        pos_vars.add(t)
                    else:
                        neg_vars.add(t)
            if is_pos:
                pos_lits.append((pred, tuple(args)))
            else:
                neg_lits.append((pred, tuple(args)))

        head_vars = {t for t in head_args if _is_var(t)}
        if not (head_vars <= pos_vars) or not (neg_vars <= pos_vars):
            raise ValueError("Rule is not range-restricted")

        self._rules.append(_Rule(head_pred, tuple(head_args), tuple(pos_lits), tuple(neg_lits)))
        self._dirty_rules = True

    def add_agg_rule(
        self,
        head_pred: str,
        group_vars: tuple[str, ...],
        agg_op: str,
        agg_var: str,
        body: list[tuple[bool, str, tuple[str | int, ...]]],
    ) -> None:
        if agg_op not in {"count", "sum", "min", "max"}:
            raise ValueError(f"Unsupported aggregation operator: {agg_op!r}")
        for gv in group_vars:
            if not _is_var(gv):
                raise ValueError(f"Group variable must be a variable: {gv!r}")
        if not _is_var(agg_var):
            raise ValueError(f"Aggregation variable must be a variable: {agg_var!r}")

        pos_lits: list[tuple[str, tuple[Term, ...]]] = []
        neg_lits: list[tuple[str, tuple[Term, ...]]] = []
        pos_vars: set[str] = set()
        neg_vars: set[str] = set()

        for is_pos, pred, args in body:
            for t in args:
                _validate_term(t)
                if _is_var(t):
                    if is_pos:
                        pos_vars.add(t)
                    else:
                        neg_vars.add(t)
            if is_pos:
                pos_lits.append((pred, tuple(args)))
            else:
                neg_lits.append((pred, tuple(args)))

        required_vars = set(group_vars) | {agg_var} | neg_vars
        if not (required_vars <= pos_vars):
            raise ValueError("Aggregation rule is not range-restricted")

        self._agg_rules.append(
            _AggRule(
                head_pred=head_pred,
                group_vars=tuple(group_vars),
                agg_op=agg_op,
                agg_var=agg_var,
                pos_lits=tuple(pos_lits),
                neg_lits=tuple(neg_lits),
            )
        )
        self._dirty_rules = True

    def validate_stratification(self) -> dict[str, int]:
        preds: set[str] = set(self._edb.keys())
        edges: list[tuple[str, str, int]] = []

        for r in self._rules:
            preds.add(r.head_pred)
            for pred, _ in r.pos_lits:
                preds.add(pred)
                edges.append((pred, r.head_pred, 0))
            for pred, _ in r.neg_lits:
                preds.add(pred)
                edges.append((pred, r.head_pred, 1))

        for ar in self._agg_rules:
            preds.add(ar.head_pred)
            for pred, _ in ar.pos_lits:
                preds.add(pred)
                edges.append((pred, ar.head_pred, 1))
            for pred, _ in ar.neg_lits:
                preds.add(pred)
                edges.append((pred, ar.head_pred, 1))

        strata: dict[str, int] = {p: 0 for p in preds}
        n = len(preds)
        if n == 0:
            return strata

        for iteration in range(n):
            changed = False
            for u, v, w in edges:
                if strata[v] < strata[u] + w:
                    strata[v] = strata[u] + w
                    changed = True
            if not changed:
                return strata
            if iteration == n - 1:
                raise StratificationError(
                    "Rule dependency graph contains a cycle through negation or aggregation"
                )

        return strata

    def _ensure_ready(self) -> None:
        if not self._dirty_rules:
            return
        self._strata = self.validate_stratification()
        self._max_stratum = max(self._strata.values(), default=0)
        self._stratum_rules = defaultdict(list)
        self._stratum_agg_rules = defaultdict(list)
        self._stratum_preds = defaultdict(set)

        for p, s in self._strata.items():
            self._stratum_preds[s].add(p)
        for r in self._rules:
            self._stratum_rules[self._strata[r.head_pred]].append(r)
        for idx, ar in enumerate(self._agg_rules):
            self._stratum_agg_rules[self._strata[ar.head_pred]].append((idx, ar))

        self._materialize_all()
        self._dirty_rules = False

    def _eval_agg_rule(self, ar: _AggRule) -> set[Fact]:
        envs = _eval_body(ar.pos_lits, ar.neg_lits, self._facts, check_neg=True)
        if not envs:
            return set()
        groups: dict[tuple[Term, ...], list[Term]] = defaultdict(list)
        for env in envs:
            key = tuple(env[v] for v in ar.group_vars)
            groups[key].append(env[ar.agg_var])

        out: set[Fact] = set()
        op = ar.agg_op
        for key, vals in groups.items():
            if op == "count":
                res: Any = len(vals)
            elif op == "sum":
                res = sum(vals)  # type: ignore[arg-type]
            elif op == "min":
                res = min(vals)  # type: ignore[type-var]
            else:  # "max"
                res = max(vals)  # type: ignore[type-var]
            out.add((*key, res))
        return out

    def _materialize_all(self) -> None:
        self._facts = defaultdict(set)
        self._agg_facts = [set() for _ in self._agg_rules]

        for p, tuples in self._edb.items():
            if tuples:
                self._facts[p] = set(tuples)

        for s in range(self._max_stratum + 1):
            # 1. Evaluate aggregation rules in stratum s
            for idx, ar in self._stratum_agg_rules.get(s, ()):
                agg_out = self._eval_agg_rule(ar)
                self._agg_facts[idx] = agg_out
                if agg_out:
                    self._facts[ar.head_pred] |= agg_out

            # 2. Semi-naive fixpoint for normal rules in stratum s
            rules_s = self._stratum_rules.get(s, ())
            if not rules_s:
                continue

            delta: dict[str, set[Fact]] = defaultdict(set)
            for r in rules_s:
                envs = _eval_body(r.pos_lits, r.neg_lits, self._facts, check_neg=True)
                derived = _project_head(r.head_args, envs)
                new_facts = derived - self._facts[r.head_pred]
                if new_facts:
                    delta[r.head_pred] |= new_facts

            for p, new_facts in delta.items():
                self._facts[p] |= new_facts

            while delta:
                next_delta: dict[str, set[Fact]] = defaultdict(set)
                for r in rules_s:
                    for i, (pred, _) in enumerate(r.pos_lits):
                        if self._strata[pred] == s and pred in delta:
                            envs = _eval_body(
                                r.pos_lits,
                                r.neg_lits,
                                self._facts,
                                delta_pos=(i, delta[pred]),
                                check_neg=True,
                            )
                            derived = _project_head(r.head_args, envs)
                            new_facts = derived - self._facts[r.head_pred]
                            if new_facts:
                                next_delta[r.head_pred] |= new_facts
                for p, new_facts in next_delta.items():
                    self._facts[p] |= new_facts
                delta = next_delta

    def _propagate_changes(
        self,
        start_stratum: int,
        edb_add: dict[str, set[Fact]],
        edb_del: dict[str, set[Fact]],
    ) -> None:
        changed_add: dict[str, set[Fact]] = defaultdict(set)
        changed_del: dict[str, set[Fact]] = defaultdict(set)

        for s in range(start_stratum, self._max_stratum + 1):
            base_add: dict[str, set[Fact]] = defaultdict(set)
            base_del: dict[str, set[Fact]] = defaultdict(set)

            if s == start_stratum:
                for p, ts in edb_add.items():
                    if ts:
                        base_add[p] |= ts
                for p, ts in edb_del.items():
                    if ts:
                        base_del[p] |= ts

            # Step 1: Update aggregation rules in stratum s
            for idx, ar in self._stratum_agg_rules.get(s, ()):
                affected = any(
                    (pred in changed_add or pred in changed_del)
                    for pred, _ in ar.pos_lits + ar.neg_lits
                )
                if not affected:
                    continue
                old_agg = self._agg_facts[idx]
                new_agg = self._eval_agg_rule(ar)
                self._agg_facts[idx] = new_agg
                added = new_agg - old_agg
                deleted = old_agg - new_agg
                if added:
                    base_add[ar.head_pred] |= added
                if deleted:
                    base_del[ar.head_pred] |= deleted

            rules_s = self._stratum_rules.get(s, ())

            # Fast path: if no rules in stratum s, apply base_add / base_del directly
            if not rules_s:
                agg_by_pred: dict[str, set[Fact]] = defaultdict(set)
                for idx, ar in self._stratum_agg_rules.get(s, ()):
                    if self._agg_facts[idx]:
                        agg_by_pred[ar.head_pred] |= self._agg_facts[idx]

                for p in set(base_add.keys()) | set(base_del.keys()):
                    old_set = self._facts[p]
                    new_set = set(self._edb.get(p, ())) | agg_by_pred.get(p, set())
                    net_add = new_set - old_set
                    net_del = old_set - new_set
                    self._facts[p] = new_set
                    if net_add:
                        changed_add[p] = net_add
                    if net_del:
                        changed_del[p] = net_del
                continue

            # Build view of facts where lower-stratum predicates include changed_del (for over-deletion)
            overdel_facts: dict[str, set[Fact]] = dict(self._facts)
            for p, ts in changed_del.items():
                if self._strata[p] < s and ts:
                    overdel_facts[p] = self._facts[p] | ts

            # Step 2: Initial over-deletion seeds D in stratum s
            D: dict[str, set[Fact]] = defaultdict(set)
            for p, ts in base_del.items():
                present = ts & self._facts[p]
                if present:
                    D[p] |= present

            for r in rules_s:
                if not self._facts[r.head_pred]:
                    continue
                for i, (pred, _) in enumerate(r.pos_lits):
                    if self._strata[pred] < s and pred in changed_del:
                        envs = _eval_body(
                            r.pos_lits,
                            r.neg_lits,
                            overdel_facts,
                            delta_pos=(i, changed_del[pred]),
                            check_neg=False,
                        )
                        cand = _project_head(r.head_args, envs) & self._facts[r.head_pred]
                        if cand:
                            D[r.head_pred] |= cand
                for pred, args in r.neg_lits:
                    if self._strata[pred] < s and pred in changed_add:
                        envs = _eval_body(
                            r.pos_lits,
                            r.neg_lits,
                            overdel_facts,
                            check_neg=False,
                            extra_pos=(args, changed_add[pred]),
                        )
                        cand = _project_head(r.head_args, envs) & self._facts[r.head_pred]
                        if cand:
                            D[r.head_pred] |= cand

            # Step 3: Propagate over-deletion within stratum s
            delta_D: dict[str, set[Fact]] = {p: set(ts) for p, ts in D.items() if ts}
            while delta_D:
                next_delta_D: dict[str, set[Fact]] = defaultdict(set)
                for r in rules_s:
                    if not self._facts[r.head_pred]:
                        continue
                    for i, (pred, _) in enumerate(r.pos_lits):
                        if self._strata[pred] == s and pred in delta_D:
                            envs = _eval_body(
                                r.pos_lits,
                                r.neg_lits,
                                overdel_facts,
                                delta_pos=(i, delta_D[pred]),
                                check_neg=False,
                            )
                            cand = _project_head(r.head_args, envs) & self._facts[r.head_pred]
                            new_d = cand - D[r.head_pred]
                            if new_d:
                                D[r.head_pred] |= new_d
                                next_delta_D[r.head_pred] |= new_d
                delta_D = next_delta_D

            # Remove over-deleted facts from self._facts
            for p, ts in D.items():
                if ts:
                    self._facts[p] -= ts

            # Step 4: Rederivation (1-step from surviving facts) + new additions
            R: dict[str, set[Fact]] = defaultdict(set)

            # 4a. Base facts (EDB + agg) in stratum s that are not currently in self._facts
            agg_preds_s: dict[str, set[Fact]] = defaultdict(set)
            for idx, ar in self._stratum_agg_rules.get(s, ()):
                if self._agg_facts[idx]:
                    agg_preds_s[ar.head_pred] |= self._agg_facts[idx]

            candidate_base_preds = (
                set(D.keys()) | set(base_add.keys()) | set(agg_preds_s.keys())
            )
            for p in candidate_base_preds:
                if self._strata.get(p) != s:
                    continue
                base_p = self._edb.get(p, set()) | agg_preds_s.get(p, set())
                missing = base_p - self._facts[p]
                if missing:
                    R[p] |= missing

            # 4b. Normal rules in stratum s: rederive D and derive from lower-stratum changes
            for r in rules_s:
                needs_full_eval = bool(D.get(r.head_pred)) or any(
                    (self._strata[pred] < s and pred in changed_del)
                    for pred, _ in r.neg_lits
                )
                if needs_full_eval:
                    envs = _eval_body(r.pos_lits, r.neg_lits, self._facts, check_neg=True)
                    derived = _project_head(r.head_args, envs)
                    new_facts = derived - self._facts[r.head_pred]
                    if new_facts:
                        R[r.head_pred] |= new_facts
                else:
                    for i, (pred, _) in enumerate(r.pos_lits):
                        if self._strata[pred] < s and pred in changed_add:
                            envs = _eval_body(
                                r.pos_lits,
                                r.neg_lits,
                                self._facts,
                                delta_pos=(i, changed_add[pred]),
                                check_neg=True,
                            )
                            derived = _project_head(r.head_args, envs)
                            new_facts = derived - self._facts[r.head_pred]
                            if new_facts:
                                R[r.head_pred] |= new_facts

            # Step 5: Semi-naive fixpoint within stratum s
            added_total: dict[str, set[Fact]] = defaultdict(set)
            delta: dict[str, set[Fact]] = {}
            for p, ts in R.items():
                if ts:
                    self._facts[p] |= ts
                    added_total[p] |= ts
                    delta[p] = set(ts)

            while delta:
                next_delta: dict[str, set[Fact]] = defaultdict(set)
                for r in rules_s:
                    for i, (pred, _) in enumerate(r.pos_lits):
                        if self._strata[pred] == s and pred in delta:
                            envs = _eval_body(
                                r.pos_lits,
                                r.neg_lits,
                                self._facts,
                                delta_pos=(i, delta[pred]),
                                check_neg=True,
                            )
                            derived = _project_head(r.head_args, envs)
                            new_facts = derived - self._facts[r.head_pred]
                            if new_facts:
                                next_delta[r.head_pred] |= new_facts
                for p, new_facts in next_delta.items():
                    self._facts[p] |= new_facts
                    added_total[p] |= new_facts
                delta = next_delta

            # Step 6: Compute net changes for stratum s
            for p in set(D.keys()) | set(added_total.keys()):
                d_p = D.get(p, set())
                a_p = added_total.get(p, set())
                net_del = d_p - a_p
                net_add = a_p - d_p
                if net_del:
                    changed_del[p] = net_del
                if net_add:
                    changed_add[p] = net_add

    def insert_fact(self, pred: str, args: tuple[str | int, ...]) -> None:
        self._ensure_ready()
        fact = tuple(args)
        if fact in self._edb[pred]:
            return
        self._edb[pred].add(fact)
        if pred not in self._strata:
            self._strata[pred] = 0
            self._stratum_preds[0].add(pred)
            self._facts[pred].add(fact)
            return
        if fact in self._facts[pred]:
            return
        self._propagate_changes(self._strata[pred], {pred: {fact}}, {})

    def delete_fact(self, pred: str, args: tuple[str | int, ...]) -> None:
        self._ensure_ready()
        fact = tuple(args)
        if fact not in self._edb.get(pred, ()):
            return
        self._edb[pred].remove(fact)
        if pred not in self._strata:
            return
        self._propagate_changes(self._strata[pred], {}, {pred: {fact}})

    def query(self, pred: str) -> set[tuple[str | int, ...]]:
        self._ensure_ready()
        return set(self._facts.get(pred, ()))
