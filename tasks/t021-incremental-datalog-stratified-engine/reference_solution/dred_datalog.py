"""Zero-dependency Stratified Datalog Engine with DRed (Delete & Rederive) incremental maintenance."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterator

Term = str | int
Fact = tuple[Term, ...]
Literal = tuple[bool, str, tuple[Term, ...]]


class StratificationError(ValueError):
    """Raised when the rule dependency graph contains a cycle through negation or aggregation."""


def _is_var(term: Any) -> bool:
    return isinstance(term, str) and len(term) >= 2 and term.startswith("?")


def _is_valid_term(term: Any) -> bool:
    if isinstance(term, bool):
        return False
    return isinstance(term, (str, int))


@dataclass(frozen=True)
class _Rule:
    head_pred: str
    head_args: tuple[Term, ...]
    pos_body: tuple[tuple[str, tuple[Term, ...]], ...]
    neg_body: tuple[tuple[str, tuple[Term, ...]], ...]


@dataclass(frozen=True)
class _AggRule:
    head_pred: str
    group_vars: tuple[str, ...]
    agg_op: str
    agg_var: str
    pos_body: tuple[tuple[str, tuple[Term, ...]], ...]
    neg_body: tuple[tuple[str, tuple[Term, ...]], ...]
    body_vars: tuple[str, ...]


class _IndexedRelation:
    """In-memory set of tuples with per-(arity, column) hash indices for fast joins."""

    def __init__(self) -> None:
        self.tuples: set[Fact] = set()
        self._idx: dict[tuple[int, int], dict[Term, set[Fact]]] = defaultdict(lambda: defaultdict(set))

    def __contains__(self, fact: Fact) -> bool:
        return fact in self.tuples

    def __len__(self) -> int:
        return len(self.tuples)

    def add(self, fact: Fact) -> bool:
        if fact in self.tuples:
            return False
        self.tuples.add(fact)
        arity = len(fact)
        for col, val in enumerate(fact):
            self._idx[(arity, col)][val].add(fact)
        return True

    def remove(self, fact: Fact) -> bool:
        if fact not in self.tuples:
            return False
        self.tuples.remove(fact)
        arity = len(fact)
        for col, val in enumerate(fact):
            bucket = self._idx[(arity, col)].get(val)
            if bucket is not None:
                bucket.discard(fact)
                if not bucket:
                    del self._idx[(arity, col)][val]
        return True

    def candidates(self, args: tuple[Term, ...], env: dict[str, Term]) -> set[Fact] | list[Fact]:
        arity = len(args)
        smallest: set[Fact] | None = None
        for col, term in enumerate(args):
            if _is_var(term):
                if term in env:
                    val = env[term]
                else:
                    continue
            else:
                val = term
            bucket = self._idx[(arity, col)].get(val)
            if not bucket:
                return ()
            if smallest is None or len(bucket) < len(smallest):
                smallest = bucket
        if smallest is not None:
            return smallest
        return [t for t in self.tuples if len(t) == arity]


def _match_tuple(
    args: tuple[Term, ...],
    fact: Fact,
    env: dict[str, Term],
) -> dict[str, Term] | None:
    if len(args) != len(fact):
        return None
    new_env: dict[str, Term] | None = None
    for term, val in zip(args, fact):
        if _is_var(term):
            bound = new_env[term] if (new_env is not None and term in new_env) else env.get(term)
            if bound is not None:
                if bound != val:
                    return None
            else:
                if new_env is None:
                    new_env = dict(env)
                new_env[term] = val
        else:
            if term != val:
                return None
    return new_env if new_env is not None else env


class DatalogEngine:
    """Stratified Datalog engine with semi-naive evaluation, aggregation, and DRed deletion."""

    _VALID_AGGS = frozenset({"count", "sum", "min", "max"})

    def __init__(self) -> None:
        self._rules: list[_Rule] = []
        self._agg_rules: list[_AggRule] = []
        self._edb: dict[str, set[Fact]] = defaultdict(set)
        self._rel: dict[str, _IndexedRelation] = defaultdict(_IndexedRelation)
        self._agg_cache: list[set[Fact]] = []
        self._strata: dict[str, int] = {}
        self._dirty_rules: bool = True

    def _collect_all_preds(self) -> set[str]:
        preds: set[str] = set(self._edb.keys())
        for r in self._rules:
            preds.add(r.head_pred)
            for p, _ in r.pos_body:
                preds.add(p)
            for p, _ in r.neg_body:
                preds.add(p)
        for ar in self._agg_rules:
            preds.add(ar.head_pred)
            for p, _ in ar.pos_body:
                preds.add(p)
            for p, _ in ar.neg_body:
                preds.add(p)
        return preds

    def add_rule(
        self,
        head: tuple[str, tuple[Term, ...]],
        body: list[Literal],
    ) -> None:
        if not isinstance(head, tuple) or len(head) != 2:
            raise ValueError("head must be a (predicate, args) tuple")
        head_pred, head_args = head
        if not isinstance(head_pred, str) or not head_pred:
            raise ValueError("head predicate must be a non-empty string")
        head_args = tuple(head_args)
        for t in head_args:
            if not _is_valid_term(t):
                raise ValueError(f"Invalid term in head: {t!r}")

        pos_body: list[tuple[str, tuple[Term, ...]]] = []
        neg_body: list[tuple[str, tuple[Term, ...]]] = []
        pos_vars: set[str] = set()
        neg_vars: set[str] = set()

        for lit in body:
            if not isinstance(lit, tuple) or len(lit) != 3:
                raise ValueError(f"Body literal must be (is_positive, pred, args), got {lit!r}")
            is_pos, pred, args = lit
            if not isinstance(is_pos, bool) or not isinstance(pred, str) or not pred:
                raise ValueError(f"Invalid body literal: {lit!r}")
            args_t = tuple(args)
            for t in args_t:
                if not _is_valid_term(t):
                    raise ValueError(f"Invalid term in body literal: {t!r}")
            if is_pos:
                pos_body.append((pred, args_t))
                for t in args_t:
                    if _is_var(t):
                        pos_vars.add(t)  # type: ignore[arg-type]
            else:
                neg_body.append((pred, args_t))
                for t in args_t:
                    if _is_var(t):
                        neg_vars.add(t)  # type: ignore[arg-type]

        head_vars = {t for t in head_args if _is_var(t)}
        unsafe_head = head_vars - pos_vars
        if unsafe_head:
            raise ValueError(f"Range-restriction violation: head variables {sorted(unsafe_head)} not in positive body")
        unsafe_neg = neg_vars - pos_vars
        if unsafe_neg:
            raise ValueError(
                f"Range-restriction violation: negated variables {sorted(unsafe_neg)} not in positive body"
            )

        self._rules.append(_Rule(head_pred, head_args, tuple(pos_body), tuple(neg_body)))
        self._dirty_rules = True

    def add_agg_rule(
        self,
        head_pred: str,
        group_vars: tuple[str, ...],
        agg_op: str,
        agg_var: str,
        body: list[Literal],
    ) -> None:
        if not isinstance(head_pred, str) or not head_pred:
            raise ValueError("head_pred must be a non-empty string")
        if agg_op not in self._VALID_AGGS:
            raise ValueError(f"Unsupported aggregation operator: {agg_op!r}")
        group_vars = tuple(group_vars)
        for gv in group_vars:
            if not _is_var(gv):
                raise ValueError(f"group_vars must contain variable names starting with '?', got {gv!r}")
        if not _is_var(agg_var):
            raise ValueError(f"agg_var must be a variable name starting with '?', got {agg_var!r}")

        pos_body: list[tuple[str, tuple[Term, ...]]] = []
        neg_body: list[tuple[str, tuple[Term, ...]]] = []
        pos_vars: set[str] = set()
        neg_vars: set[str] = set()

        for lit in body:
            if not isinstance(lit, tuple) or len(lit) != 3:
                raise ValueError(f"Body literal must be (is_positive, pred, args), got {lit!r}")
            is_pos, pred, args = lit
            if not isinstance(is_pos, bool) or not isinstance(pred, str) or not pred:
                raise ValueError(f"Invalid body literal: {lit!r}")
            args_t = tuple(args)
            for t in args_t:
                if not _is_valid_term(t):
                    raise ValueError(f"Invalid term in body literal: {t!r}")
            if is_pos:
                pos_body.append((pred, args_t))
                for t in args_t:
                    if _is_var(t):
                        pos_vars.add(t)  # type: ignore[arg-type]
            else:
                neg_body.append((pred, args_t))
                for t in args_t:
                    if _is_var(t):
                        neg_vars.add(t)  # type: ignore[arg-type]

        required = set(group_vars) | {agg_var} | neg_vars
        unsafe = required - pos_vars
        if unsafe:
            raise ValueError(f"Range-restriction violation in aggregation rule: {sorted(unsafe)} not in positive body")

        body_vars = tuple(sorted(pos_vars))
        self._agg_rules.append(
            _AggRule(head_pred, group_vars, agg_op, agg_var, tuple(pos_body), tuple(neg_body), body_vars)
        )
        self._agg_cache.append(set())
        self._dirty_rules = True

    def validate_stratification(self) -> dict[str, int]:
        preds = self._collect_all_preds()
        if not preds:
            self._strata = {}
            return {}

        edges: list[tuple[str, str, int]] = []
        for r in self._rules:
            for p, _ in r.pos_body:
                edges.append((p, r.head_pred, 0))
            for p, _ in r.neg_body:
                edges.append((p, r.head_pred, 1))
        for ar in self._agg_rules:
            for p, _ in ar.pos_body:
                edges.append((p, ar.head_pred, 1))
            for p, _ in ar.neg_body:
                edges.append((p, ar.head_pred, 1))

        stratum: dict[str, int] = {p: 0 for p in preds}
        n = len(preds)
        for _ in range(n):
            changed = False
            for src, dst, weight in edges:
                cand = stratum[src] + weight
                if cand > stratum[dst]:
                    stratum[dst] = cand
                    changed = True
            if not changed:
                break
        else:
            # One extra pass detects any cycle containing at least one weight-1 edge.
            for src, dst, weight in edges:
                if stratum[src] + weight > stratum[dst]:
                    raise StratificationError(
                        f"Unstratifiable negative/aggregation dependency cycle involving {src!r} -> {dst!r}"
                    )

        self._strata = stratum
        return dict(stratum)

    def _ensure_materialized(self) -> None:
        if self._dirty_rules:
            self.validate_stratification()
            self._rebuild_all()
            self._dirty_rules = False

    def _join_pos(
        self,
        pos_lits: tuple[tuple[str, tuple[Term, ...]], ...],
        idx: int,
        env: dict[str, Term],
        rel_map: dict[str, _IndexedRelation],
    ) -> Iterator[dict[str, Term]]:
        if idx == len(pos_lits):
            yield env
            return
        pred, args = pos_lits[idx]
        rel = rel_map.get(pred)
        if rel is None or len(rel) == 0:
            return
        for fact in rel.candidates(args, env):
            nxt = _match_tuple(args, fact, env)
            if nxt is not None:
                yield from self._join_pos(pos_lits, idx + 1, nxt, rel_map)

    def _neg_holds(
        self,
        neg_lits: tuple[tuple[str, tuple[Term, ...]], ...],
        env: dict[str, Term],
    ) -> bool:
        for pred, args in neg_lits:
            ground = tuple(env[t] if _is_var(t) else t for t in args)
            if ground in self._rel[pred]:
                return False
        return True

    def _eval_rule_full(self, rule: _Rule) -> set[Fact]:
        out: set[Fact] = set()
        if not rule.pos_body:
            if self._neg_holds(rule.neg_body, {}):
                out.add(rule.head_args)
            return out
        for env in self._join_pos(rule.pos_body, 0, {}, self._rel):
            if self._neg_holds(rule.neg_body, env):
                out.add(tuple(env[t] if _is_var(t) else t for t in rule.head_args))
        return out

    def _eval_rule_with_delta(
        self,
        rule: _Rule,
        delta_pos_idx: int,
        delta_facts: set[Fact],
        rel_map: dict[str, _IndexedRelation],
        check_neg: bool = True,
    ) -> set[Fact]:
        out: set[Fact] = set()
        _, delta_args = rule.pos_body[delta_pos_idx]
        rest = rule.pos_body[:delta_pos_idx] + rule.pos_body[delta_pos_idx + 1 :]
        for fact in delta_facts:
            env0 = _match_tuple(delta_args, fact, {})
            if env0 is None:
                continue
            for env in self._join_pos(rest, 0, env0, rel_map):
                if not check_neg or self._neg_holds(rule.neg_body, env):
                    out.add(tuple(env[t] if _is_var(t) else t for t in rule.head_args))
        return out

    def _eval_rule_with_neg_delta(
        self,
        rule: _Rule,
        neg_idx: int,
        delta_facts: set[Fact],
        rel_map: dict[str, _IndexedRelation],
        check_neg: bool,
    ) -> set[Fact]:
        out: set[Fact] = set()
        _, neg_args = rule.neg_body[neg_idx]
        for fact in delta_facts:
            env0 = _match_tuple(neg_args, fact, {})
            if env0 is None:
                continue
            for env in self._join_pos(rule.pos_body, 0, env0, rel_map):
                if not check_neg or self._neg_holds(rule.neg_body, env):
                    out.add(tuple(env[t] if _is_var(t) else t for t in rule.head_args))
        return out

    def _can_derive_fact(self, rule: _Rule, target: Fact) -> bool:
        env0 = _match_tuple(rule.head_args, target, {})
        if env0 is None:
            return False
        for env in self._join_pos(rule.pos_body, 0, env0, self._rel):
            if self._neg_holds(rule.neg_body, env):
                return True
        return False

    def _eval_agg_rule(self, ar: _AggRule) -> set[Fact]:
        seen_envs: set[tuple[Term, ...]] = set()
        groups: dict[tuple[Term, ...], list[Any]] = defaultdict(list)
        for env in self._join_pos(ar.pos_body, 0, {}, self._rel):
            if not self._neg_holds(ar.neg_body, env):
                continue
            key_all = tuple(env[v] for v in ar.body_vars)
            if key_all in seen_envs:
                continue
            seen_envs.add(key_all)
            gkey = tuple(env[v] for v in ar.group_vars)
            groups[gkey].append(env[ar.agg_var])

        out: set[Fact] = set()
        for gkey, vals in groups.items():
            if not vals:
                continue
            if ar.agg_op == "count":
                res: Any = len(vals)
            elif ar.agg_op == "sum":
                res = sum(vals)
            elif ar.agg_op == "min":
                res = min(vals)
            else:
                res = max(vals)
            out.add((*gkey, res))
        return out

    def _rebuild_all(self) -> None:
        self._rel = defaultdict(_IndexedRelation)
        self._agg_cache = [set() for _ in self._agg_rules]

        # Seed EDB facts
        for pred, facts in self._edb.items():
            rel = self._rel[pred]
            for f in facts:
                rel.add(f)

        max_s = max(self._strata.values(), default=-1)
        rules_by_s: dict[int, list[_Rule]] = defaultdict(list)
        for r in self._rules:
            rules_by_s[self._strata[r.head_pred]].append(r)

        aggs_by_s: dict[int, list[int]] = defaultdict(list)
        for idx, ar in enumerate(self._agg_rules):
            aggs_by_s[self._strata[ar.head_pred]].append(idx)

        for s in range(max_s + 1):
            for idx in aggs_by_s.get(s, ()):
                ar = self._agg_rules[idx]
                res = self._eval_agg_rule(ar)
                self._agg_cache[idx] = res
                rel = self._rel[ar.head_pred]
                for f in res:
                    rel.add(f)

            s_rules = rules_by_s.get(s, ())
            if not s_rules:
                continue

            # Initial full pass for stratum s, then semi-naive fixpoint
            frontier: dict[str, set[Fact]] = defaultdict(set)
            for r in s_rules:
                for f in self._eval_rule_full(r):
                    if self._rel[r.head_pred].add(f):
                        frontier[r.head_pred].add(f)

            while frontier:
                next_frontier: dict[str, set[Fact]] = defaultdict(set)
                for r in s_rules:
                    for j, (bpred, _) in enumerate(r.pos_body):
                        df = frontier.get(bpred)
                        if not df:
                            continue
                        for f in self._eval_rule_with_delta(r, j, df, self._rel, check_neg=True):
                            if self._rel[r.head_pred].add(f):
                                next_frontier[r.head_pred].add(f)
                frontier = next_frontier

    def insert_fact(self, pred: str, args: tuple[Term, ...]) -> None:
        if not isinstance(pred, str) or not pred:
            raise ValueError("pred must be a non-empty string")
        fact = tuple(args)
        for t in fact:
            if not _is_valid_term(t) or _is_var(t):
                raise ValueError(f"Ground fact cannot contain variable or invalid term: {t!r}")

        self._ensure_materialized()
        if pred not in self._strata:
            self._strata[pred] = 0

        if fact in self._edb[pred]:
            return
        self._edb[pred].add(fact)
        if fact in self._rel[pred]:
            return

        self._rel[pred].add(fact)
        self._propagate(
            start_stratum=self._strata[pred],
            initial_added={pred: {fact}},
            initial_removed={},
        )

    def delete_fact(self, pred: str, args: tuple[Term, ...]) -> None:
        if not isinstance(pred, str) or not pred:
            raise ValueError("pred must be a non-empty string")
        fact = tuple(args)
        if pred not in self._edb or fact not in self._edb[pred]:
            self._ensure_materialized()
            return

        self._ensure_materialized()
        self._edb[pred].remove(fact)
        self._propagate(
            start_stratum=self._strata[pred],
            initial_added={},
            initial_removed={pred: {fact}},
        )

    def _propagate(
        self,
        start_stratum: int,
        initial_added: dict[str, set[Fact]],
        initial_removed: dict[str, set[Fact]],
    ) -> None:
        max_s = max(self._strata.values(), default=-1)
        rules_by_s: dict[int, list[_Rule]] = defaultdict(list)
        for r in self._rules:
            rules_by_s[self._strata[r.head_pred]].append(r)

        aggs_by_s: dict[int, list[int]] = defaultdict(list)
        for idx, ar in enumerate(self._agg_rules):
            aggs_by_s[self._strata[ar.head_pred]].append(idx)

        net_added: dict[str, set[Fact]] = defaultdict(set)
        net_removed: dict[str, set[Fact]] = defaultdict(set)

        # Track an overlay of old relations for accurate over-deletion when multiple facts vanish.
        old_extra: dict[str, set[Fact]] = defaultdict(set)

        def _make_old_rel_view() -> dict[str, _IndexedRelation]:
            if not old_extra:
                return self._rel
            view: dict[str, _IndexedRelation] = dict(self._rel)
            for p, extra in old_extra.items():
                if not extra:
                    continue
                combined = _IndexedRelation()
                for f in self._rel[p].tuples:
                    combined.add(f)
                for f in extra:
                    combined.add(f)
                view[p] = combined
            return view

        for s in range(start_stratum, max_s + 1):
            s_rules = rules_by_s.get(s, ())
            s_aggs = aggs_by_s.get(s, ())

            over_deleted: dict[str, set[Fact]] = defaultdict(set)
            del_frontier: dict[str, set[Fact]] = defaultdict(set)
            add_seed: dict[str, set[Fact]] = defaultdict(set)

            # Seed initial_removed / initial_added at start_stratum
            if s == start_stratum:
                for p, facts in initial_removed.items():
                    for f in facts:
                        if self._rel[p].remove(f):
                            over_deleted[p].add(f)
                            del_frontier[p].add(f)
                            old_extra[p].add(f)
                for p, facts in initial_added.items():
                    for f in facts:
                        add_seed[p].add(f)

            # 1. Recompute affected aggregation rules in stratum s
            for idx in s_aggs:
                ar = self._agg_rules[idx]
                body_preds = {p for p, _ in ar.pos_body} | {p for p, _ in ar.neg_body}
                if any(net_added.get(bp) or net_removed.get(bp) for bp in body_preds):
                    old_res = self._agg_cache[idx]
                    new_res = self._eval_agg_rule(ar)
                    self._agg_cache[idx] = new_res
                    for f in old_res - new_res:
                        if self._rel[ar.head_pred].remove(f):
                            over_deleted[ar.head_pred].add(f)
                            del_frontier[ar.head_pred].add(f)
                            old_extra[ar.head_pred].add(f)
                    for f in new_res - old_res:
                        add_seed[ar.head_pred].add(f)

            # 2. Seed over-deletion from lower-stratum changes into stratum s normal rules
            if s_rules and (net_removed or net_added):
                old_view = _make_old_rel_view()
                for r in s_rules:
                    for j, (bpred, _) in enumerate(r.pos_body):
                        if self._strata[bpred] < s and net_removed.get(bpred):
                            for f in self._eval_rule_with_delta(r, j, net_removed[bpred], old_view, check_neg=False):
                                if self._rel[r.head_pred].remove(f):
                                    over_deleted[r.head_pred].add(f)
                                    del_frontier[r.head_pred].add(f)
                                    old_extra[r.head_pred].add(f)
                    for j, (bpred, _) in enumerate(r.neg_body):
                        if self._strata[bpred] < s and net_added.get(bpred):
                            for f in self._eval_rule_with_neg_delta(r, j, net_added[bpred], old_view, check_neg=False):
                                if self._rel[r.head_pred].remove(f):
                                    over_deleted[r.head_pred].add(f)
                                    del_frontier[r.head_pred].add(f)
                                    old_extra[r.head_pred].add(f)

            # 3. Propagate over-deletion within stratum s
            while del_frontier and s_rules:
                old_view = _make_old_rel_view()
                next_del: dict[str, set[Fact]] = defaultdict(set)
                for r in s_rules:
                    for j, (bpred, _) in enumerate(r.pos_body):
                        df = del_frontier.get(bpred)
                        if not df:
                            continue
                        for f in self._eval_rule_with_delta(r, j, df, old_view, check_neg=False):
                            if self._rel[r.head_pred].remove(f):
                                over_deleted[r.head_pred].add(f)
                                next_del[r.head_pred].add(f)
                                old_extra[r.head_pred].add(f)
                del_frontier = next_del

            # 4. Phase 2a: Rederivation of over-deleted facts from surviving facts / EDB / agg cache
            add_frontier: dict[str, set[Fact]] = defaultdict(set)
            newly_present: dict[str, set[Fact]] = defaultdict(set)

            # Index agg support per head_pred in stratum s
            agg_support: dict[str, set[Fact]] = defaultdict(set)
            for idx in s_aggs:
                agg_support[self._agg_rules[idx].head_pred].update(self._agg_cache[idx])

            rules_by_head: dict[str, list[_Rule]] = defaultdict(list)
            for r in s_rules:
                rules_by_head[r.head_pred].append(r)

            for p, del_set in over_deleted.items():
                edb_p = self._edb.get(p, set())
                agg_p = agg_support.get(p, set())
                head_rules = rules_by_head.get(p, ())
                for f in del_set:
                    if f in edb_p or f in agg_p or any(self._can_derive_fact(r, f) for r in head_rules):
                        if self._rel[p].add(f):
                            add_frontier[p].add(f)
                            newly_present[p].add(f)

            # 5. Phase 2b: Apply add_seed (agg_added / initial_added) and lower-stratum additions / negated deletions
            for p, facts in add_seed.items():
                for f in facts:
                    if s == start_stratum and p in initial_added and f in initial_added[p]:
                        add_frontier[p].add(f)
                        newly_present[p].add(f)
                    elif self._rel[p].add(f):
                        add_frontier[p].add(f)
                        newly_present[p].add(f)

            if s_rules and (net_added or net_removed):
                for r in s_rules:
                    for j, (bpred, _) in enumerate(r.pos_body):
                        if self._strata[bpred] < s and net_added.get(bpred):
                            for f in self._eval_rule_with_delta(r, j, net_added[bpred], self._rel, check_neg=True):
                                if self._rel[r.head_pred].add(f):
                                    add_frontier[r.head_pred].add(f)
                                    newly_present[r.head_pred].add(f)
                    for j, (bpred, _) in enumerate(r.neg_body):
                        if self._strata[bpred] < s and net_removed.get(bpred):
                            for f in self._eval_rule_with_neg_delta(
                                r, j, net_removed[bpred], self._rel, check_neg=True
                            ):
                                if self._rel[r.head_pred].add(f):
                                    add_frontier[r.head_pred].add(f)
                                    newly_present[r.head_pred].add(f)

            # 6. Phase 2c: Semi-naive fixpoint within stratum s
            while add_frontier and s_rules:
                next_add: dict[str, set[Fact]] = defaultdict(set)
                for r in s_rules:
                    for j, (bpred, _) in enumerate(r.pos_body):
                        df = add_frontier.get(bpred)
                        if not df:
                            continue
                        for f in self._eval_rule_with_delta(r, j, df, self._rel, check_neg=True):
                            if self._rel[r.head_pred].add(f):
                                next_add[r.head_pred].add(f)
                                newly_present[r.head_pred].add(f)
                add_frontier = next_add

            # 7. Compute exact net deltas for stratum s to feed higher strata
            touched_preds = set(over_deleted.keys()) | set(newly_present.keys())
            for p in touched_preds:
                od = over_deleted.get(p, set())
                np_set = newly_present.get(p, set())
                added_p = np_set - od
                removed_p = od - np_set
                if added_p:
                    net_added[p].update(added_p)
                if removed_p:
                    net_removed[p].update(removed_p)
                # Keep old_extra clean: only retain truly removed facts for higher strata
                if p in old_extra:
                    old_extra[p] = set(removed_p)
                    if not old_extra[p]:
                        del old_extra[p]

    def query(self, pred: str) -> set[Fact]:
        self._ensure_materialized()
        rel = self._rel.get(pred)
        return set(rel.tuples) if rel is not None else set()
