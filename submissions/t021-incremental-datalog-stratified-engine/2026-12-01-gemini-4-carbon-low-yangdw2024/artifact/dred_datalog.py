from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TypeAlias

Term: TypeAlias = str | int
Fact: TypeAlias = tuple[Term, ...]
Literal: TypeAlias = tuple[bool, str, tuple[Term, ...]]


class StratificationError(ValueError):
    """Raised when the rule dependency graph contains a cycle through negation or aggregation."""


def _is_var(term: Term) -> bool:
    return isinstance(term, str) and len(term) >= 2 and term.startswith("?")


def _validate_term(term: Term) -> None:
    if isinstance(term, bool) or not isinstance(term, (str, int)):
        raise ValueError(f"Invalid term {term!r}: must be str or int (excluding bool).")
    if isinstance(term, str) and term.startswith("?") and len(term) < 2:
        raise ValueError(f"Invalid variable {term!r}: variable name after '?' must be non-empty.")


def _validate_fact_args(args: tuple[Term, ...]) -> None:
    if not isinstance(args, tuple):
        raise ValueError("Fact arguments must be a tuple.")
    for t in args:
        if isinstance(t, bool) or not isinstance(t, (str, int)):
            raise ValueError(f"Invalid constant {t!r}: must be str or int (excluding bool).")
        if isinstance(t, str) and t.startswith("?"):
            raise ValueError(f"Fact cannot contain variable {t!r}.")


@dataclass(frozen=True)
class StandardRule:
    head_pred: str
    head_args: tuple[Term, ...]
    pos_lits: tuple[tuple[str, tuple[Term, ...]], ...]
    neg_lits: tuple[tuple[str, tuple[Term, ...]], ...]
    all_vars: tuple[str, ...]


@dataclass(frozen=True)
class AggRule:
    head_pred: str
    group_vars: tuple[str, ...]
    agg_op: str
    agg_var: str
    pos_lits: tuple[tuple[str, tuple[Term, ...]], ...]
    neg_lits: tuple[tuple[str, tuple[Term, ...]], ...]
    all_vars: tuple[str, ...]


Rule: TypeAlias = StandardRule | AggRule


class _FactStore:
    """Indexed store of tuples for a single predicate supporting prefix/column lookups."""

    __slots__ = ("facts", "_col_index")

    def __init__(self) -> None:
        self.facts: set[Fact] = set()
        # Key: (arity, col_idx, val) -> set[Fact]
        self._col_index: dict[tuple[int, int, Term], set[Fact]] = defaultdict(set)

    def copy_from_set(self, s: set[Fact]) -> None:
        self.facts.clear()
        self._col_index.clear()
        for f in s:
            self.add(f)

    def add(self, fact: Fact) -> bool:
        if fact in self.facts:
            return False
        self.facts.add(fact)
        arity = len(fact)
        col_index = self._col_index
        for i, val in enumerate(fact):
            col_index[(arity, i, val)].add(fact)
        return True

    def discard(self, fact: Fact) -> bool:
        if fact not in self.facts:
            return False
        self.facts.remove(fact)
        arity = len(fact)
        col_index = self._col_index
        for i, val in enumerate(fact):
            key = (arity, i, val)
            bucket = col_index.get(key)
            if bucket is not None:
                bucket.discard(fact)
                if not bucket:
                    del col_index[key]
        return True

    def __contains__(self, fact: Fact) -> bool:
        return fact in self.facts

    def __len__(self) -> int:
        return len(self.facts)

    def match(self, args: tuple[Term, ...], env: dict[str, Term]) -> set[Fact] | list[Fact]:
        """Return candidate facts matching bound constants/variables in args."""
        arity = len(args)
        best_bucket: set[Fact] | None = None
        all_bound = True

        for i, term in enumerate(args):
            if _is_var(term):
                if term in env:
                    val = env[term]
                else:
                    all_bound = False
                    continue
            else:
                val = term

            bucket = self._col_index.get((arity, i, val))
            if not bucket:
                return ()  # type: ignore[return-value]
            if best_bucket is None or len(bucket) < len(best_bucket):
                best_bucket = bucket

        if all_bound:
            probe = tuple(env[t] if _is_var(t) else t for t in args)
            return [probe] if probe in self.facts else []

        if best_bucket is not None:
            return best_bucket

        if not self.facts:
            return ()  # type: ignore[return-value]
        return [f for f in self.facts if len(f) == arity]


class DatalogEngine:
    _VALID_AGG_OPS = frozenset({"count", "sum", "min", "max"})

    def __init__(self) -> None:
        self._rules: list[Rule] = []
        self._known_preds: set[str] = set()

        # Stratification & compiled dependency metadata
        self._strata: dict[str, int] | None = None
        self._max_stratum: int = 0
        self._stratum_preds: dict[int, set[str]] = defaultdict(set)
        self._stratum_rules: dict[int, list[Rule]] = defaultdict(list)
        # Body pred -> rules in a given stratum where body pred appears positively / negatively / in agg
        self._pos_dep_rules: dict[tuple[int, str], list[StandardRule]] = defaultdict(list)
        self._neg_dep_rules: dict[tuple[int, str], list[StandardRule]] = defaultdict(list)
        self._agg_rules_by_stratum: dict[int, list[AggRule]] = defaultdict(list)
        self._rules_dirty: bool = False
        self._materialized: bool = True

        # EDB & total materialized facts (EDB union IDB)
        self._edb: dict[str, set[Fact]] = defaultdict(set)
        self._stores: dict[str, _FactStore] = defaultdict(_FactStore)

    def add_rule(
        self,
        head: tuple[str, tuple[Term, ...]],
        body: list[Literal],
    ) -> None:
        if not isinstance(head, tuple) or len(head) != 2:
            raise ValueError("head must be a 2-tuple (pred, args).")
        head_pred, head_args = head
        if not isinstance(head_pred, str) or not head_pred:
            raise ValueError("head predicate must be a non-empty string.")
        if not isinstance(head_args, tuple):
            raise ValueError("head_args must be a tuple.")
        for t in head_args:
            _validate_term(t)

        pos_lits, neg_lits, pos_vars, neg_vars = self._parse_and_validate_body(body)

        head_vars = {t for t in head_args if _is_var(t)}
        unsafe_vars = (head_vars | neg_vars) - pos_vars
        if unsafe_vars:
            raise ValueError(
                f"Range-restriction violated in rule for {head_pred!r}: "
                f"unbound variables {sorted(unsafe_vars)}"
            )

        all_vars = tuple(sorted(pos_vars))
        rule = StandardRule(
            head_pred=head_pred,
            head_args=head_args,
            pos_lits=tuple(pos_lits),
            neg_lits=tuple(neg_lits),
            all_vars=all_vars,
        )
        self._rules.append(rule)
        self._known_preds.add(head_pred)
        for p, _ in pos_lits:
            self._known_preds.add(p)
        for p, _ in neg_lits:
            self._known_preds.add(p)

        self._strata = None
        self._rules_dirty = True
        self._materialized = False

    def add_agg_rule(
        self,
        head_pred: str,
        group_vars: tuple[str, ...],
        agg_op: str,
        agg_var: str,
        body: list[Literal],
    ) -> None:
        if not isinstance(head_pred, str) or not head_pred:
            raise ValueError("head_pred must be a non-empty string.")
        if agg_op not in self._VALID_AGG_OPS:
            raise ValueError(f"Unsupported agg_op {agg_op!r}; must be one of {sorted(self._VALID_AGG_OPS)}.")
        if not isinstance(group_vars, tuple):
            raise ValueError("group_vars must be a tuple of variables.")
        for gv in group_vars:
            if not _is_var(gv):
                raise ValueError(f"Invalid group variable {gv!r}: must start with '?' and have length >= 2.")
        if not _is_var(agg_var):
            raise ValueError(f"Invalid agg_var {agg_var!r}: must start with '?' and have length >= 2.")

        pos_lits, neg_lits, pos_vars, neg_vars = self._parse_and_validate_body(body)

        required_vars = set(group_vars) | {agg_var} | neg_vars
        unsafe_vars = required_vars - pos_vars
        if unsafe_vars:
            raise ValueError(
                f"Range-restriction violated in agg rule for {head_pred!r}: "
                f"unbound variables {sorted(unsafe_vars)}"
            )

        all_vars = tuple(sorted(pos_vars))
        rule = AggRule(
            head_pred=head_pred,
            group_vars=group_vars,
            agg_op=agg_op,
            agg_var=agg_var,
            pos_lits=tuple(pos_lits),
            neg_lits=tuple(neg_lits),
            all_vars=all_vars,
        )
        self._rules.append(rule)
        self._known_preds.add(head_pred)
        for p, _ in pos_lits:
            self._known_preds.add(p)
        for p, _ in neg_lits:
            self._known_preds.add(p)

        self._strata = None
        self._rules_dirty = True
        self._materialized = False

    def _parse_and_validate_body(
        self, body: list[Literal]
    ) -> tuple[
        list[tuple[str, tuple[Term, ...]]],
        list[tuple[str, tuple[Term, ...]]],
        set[str],
        set[str],
    ]:
        if not isinstance(body, list):
            raise ValueError("body must be a list of literals.")
        pos_lits: list[tuple[str, tuple[Term, ...]]] = []
        neg_lits: list[tuple[str, tuple[Term, ...]]] = []
        pos_vars: set[str] = set()
        neg_vars: set[str] = set()

        for lit in body:
            if not isinstance(lit, tuple) or len(lit) != 3:
                raise ValueError("Each body literal must be (is_positive, pred, args).")
            is_pos, pred, args = lit
            if not isinstance(is_pos, bool):
                raise ValueError("Literal polarity is_positive must be a bool.")
            if not isinstance(pred, str) or not pred:
                raise ValueError("Literal predicate must be a non-empty string.")
            if not isinstance(args, tuple):
                raise ValueError("Literal arguments must be a tuple.")
            for t in args:
                _validate_term(t)
            if is_pos:
                pos_lits.append((pred, args))
                for t in args:
                    if _is_var(t):
                        pos_vars.add(t)  # type: ignore[arg-type]
            else:
                neg_lits.append((pred, args))
                for t in args:
                    if _is_var(t):
                        neg_vars.add(t)  # type: ignore[arg-type]

        return pos_lits, neg_lits, pos_vars, neg_vars

    def validate_stratification(self) -> dict[str, int]:
        if self._strata is not None and not self._rules_dirty:
            return dict(self._strata)

        preds = set(self._known_preds)
        # Build weighted dependency graph: edge B -> H with weight 0 (pos) or 1 (neg/agg)
        edges: dict[str, dict[str, int]] = {p: {} for p in preds}

        def add_edge(src: str, dst: str, weight: int) -> None:
            cur = edges[src].get(dst, -1)
            if weight > cur:
                edges[src][dst] = weight

        for rule in self._rules:
            h = rule.head_pred
            if isinstance(rule, StandardRule):
                for b, _ in rule.pos_lits:
                    add_edge(b, h, 0)
                for b, _ in rule.neg_lits:
                    add_edge(b, h, 1)
            else:
                for b, _ in rule.pos_lits:
                    add_edge(b, h, 1)
                for b, _ in rule.neg_lits:
                    add_edge(b, h, 1)

        # Tarjan's Strongly Connected Components algorithm
        index_counter = 0
        indices: dict[str, int] = {}
        lowlink: dict[str, int] = {}
        on_stack: set[str] = set()
        stack: list[str] = []
        sccs: list[list[str]] = []
        pred_to_scc: dict[str, int] = {}

        def strongconnect(node: str) -> None:
            nonlocal index_counter
            indices[node] = index_counter
            lowlink[node] = index_counter
            index_counter += 1
            stack.append(node)
            on_stack.add(node)

            for nxt in edges[node]:
                if nxt not in indices:
                    strongconnect(nxt)
                    if lowlink[nxt] < lowlink[node]:
                        lowlink[node] = lowlink[nxt]
                elif nxt in on_stack:
                    if indices[nxt] < lowlink[node]:
                        lowlink[node] = indices[nxt]

            if lowlink[node] == indices[node]:
                comp: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    pred_to_scc[w] = len(sccs)
                    comp.append(w)
                    if w == node:
                        break
                sccs.append(comp)

        for p in sorted(preds):
            if p not in indices:
                strongconnect(p)

        # Check for any weight-1 edge inside an SCC -> unstratifiable cycle!
        for src, nbrs in edges.items():
            src_scc = pred_to_scc[src]
            for dst, weight in nbrs.items():
                if weight == 1 and pred_to_scc[dst] == src_scc:
                    raise StratificationError(
                        f"Unstratifiable cycle involving predicate {src!r} -> {dst!r}."
                    )

        # Tarjan produces SCCs in reverse topological order:
        # Reverse so upstream SCCs come before downstream SCCs.
        num_sccs = len(sccs)
        scc_stratum = [0] * num_sccs
        for scc_idx in range(num_sccs - 1, -1, -1):
            base_s = scc_stratum[scc_idx]
            for src in sccs[scc_idx]:
                for dst, weight in edges[src].items():
                    dst_scc = pred_to_scc[dst]
                    if dst_scc != scc_idx:
                        cand = base_s + weight
                        if cand > scc_stratum[dst_scc]:
                            scc_stratum[dst_scc] = cand

        strata: dict[str, int] = {p: scc_stratum[pred_to_scc[p]] for p in preds}
        self._compile_strata(strata)
        return dict(strata)

    def _compile_strata(self, strata: dict[str, int]) -> None:
        self._strata = strata
        self._max_stratum = max(strata.values(), default=0)
        self._stratum_preds.clear()
        self._stratum_rules.clear()
        self._pos_dep_rules.clear()
        self._neg_dep_rules.clear()
        self._agg_rules_by_stratum.clear()

        for p, s in strata.items():
            self._stratum_preds[s].add(p)

        for rule in self._rules:
            s = strata[rule.head_pred]
            self._stratum_rules[s].append(rule)
            if isinstance(rule, StandardRule):
                seen_pos: set[str] = set()
                for b, _ in rule.pos_lits:
                    if b not in seen_pos:
                        seen_pos.add(b)
                        self._pos_dep_rules[(s, b)].append(rule)
                seen_neg: set[str] = set()
                for b, _ in rule.neg_lits:
                    if b not in seen_neg:
                        seen_neg.add(b)
                        self._neg_dep_rules[(s, b)].append(rule)
            else:
                self._agg_rules_by_stratum[s].append(rule)

        self._rules_dirty = False

    def _ensure_ready(self) -> None:
        if self._strata is None or self._rules_dirty:
            self.validate_stratification()
        if not self._materialized:
            self._full_recompute()

    def _full_recompute(self) -> None:
        assert self._strata is not None
        self._stores.clear()
        for pred, edb_facts in self._edb.items():
            if edb_facts:
                store = self._stores[pred]
                for f in edb_facts:
                    store.add(f)

        for s in range(self._max_stratum + 1):
            rules = self._stratum_rules.get(s, [])
            if not rules:
                continue

            # Aggregation rules in stratum s depend strictly on lower strata (< s)
            agg_rules = self._agg_rules_by_stratum.get(s, [])
            for arule in agg_rules:
                derived = self._eval_agg_rule(arule, self._stores)
                if derived:
                    store = self._stores[arule.head_pred]
                    for f in derived:
                        store.add(f)

            # Standard rules in stratum s (may be mutually recursive via positive literals)
            std_rules = [r for r in rules if isinstance(r, StandardRule)]
            if std_rules:
                initial_deltas: dict[str, _FactStore] = defaultdict(_FactStore)
                for srule in std_rules:
                    derived = self._eval_std_rule_full(srule, self._stores)
                    head_store = self._stores[srule.head_pred]
                    delta_store = initial_deltas[srule.head_pred]
                    for f in derived:
                        if head_store.add(f):
                            delta_store.add(f)
                # Semi-naive loop for recursive rules in stratum s
                self._seminaive_stratum(s, initial_deltas, self._stores)

        self._materialized = True

    def insert_fact(self, pred: str, args: tuple[Term, ...]) -> None:
        if not isinstance(pred, str) or not pred:
            raise ValueError("Predicate must be a non-empty string.")
        _validate_fact_args(args)

        if pred not in self._known_preds:
            self._known_preds.add(pred)
            if self._strata is not None and not self._rules_dirty:
                self._strata[pred] = 0
                self._stratum_preds[0].add(pred)

        self._ensure_ready()
        assert self._strata is not None

        edb_set = self._edb[pred]
        if args in edb_set:
            return  # Idempotent: already in EDB
        edb_set.add(args)

        # If fact was already derived via IDB, adding to EDB doesn't change extension
        store = self._stores[pred]
        if not store.add(args):
            return

        start_s = self._strata.get(pred, 0)
        net_added_by_pred: dict[str, set[Fact]] = defaultdict(set)
        net_deleted_by_pred: dict[str, set[Fact]] = defaultdict(set)
        net_added_by_pred[pred].add(args)

        self._propagate_from_stratum(start_s, net_added_by_pred, net_deleted_by_pred)

    def delete_fact(self, pred: str, args: tuple[Term, ...]) -> None:
        if not isinstance(pred, str) or not pred:
            raise ValueError("Predicate must be a non-empty string.")
        _validate_fact_args(args)

        if pred not in self._known_preds:
            self._known_preds.add(pred)
            if self._strata is not None and not self._rules_dirty:
                self._strata[pred] = 0
                self._stratum_preds[0].add(pred)

        self._ensure_ready()
        assert self._strata is not None

        edb_set = self._edb.get(pred)
        if not edb_set or args not in edb_set:
            return  # Idempotent: not in EDB
        edb_set.remove(args)

        start_s = self._strata.get(pred, 0)
        net_added_by_pred: dict[str, set[Fact]] = defaultdict(set)
        net_deleted_by_pred: dict[str, set[Fact]] = defaultdict(set)
        # Seed deletion request for pred at start_s
        net_deleted_by_pred[pred].add(args)

        self._propagate_from_stratum(start_s, net_added_by_pred, net_deleted_by_pred)

    def query(self, pred: str) -> set[Fact]:
        if not isinstance(pred, str) or not pred:
            raise ValueError("Predicate must be a non-empty string.")
        self._ensure_ready()
        store = self._stores.get(pred)
        if store is None:
            return set()
        return set(store.facts)

    # -------------------------------------------------------------------------
    # Stratified Incremental Maintenance (Semi-Naive + DRed + Aggregation)
    # -------------------------------------------------------------------------

    def _propagate_from_stratum(
        self,
        start_s: int,
        seed_added: dict[str, set[Fact]],
        seed_deleted: dict[str, set[Fact]],
    ) -> None:
        """
        Propagate insertions and deletions stratum-by-stratum from start_s..max_stratum.
        Maintains exact net changes in `self._stores` so every stratum sees the exact
        updated state of all strictly lower strata, and runs DRed + Semi-Naive inside
        each stratum.
        """
        assert self._strata is not None

        # Track cumulative net changes finalized at lower strata (< s)
        changed_preds: set[str] = set()

        for s in range(start_s, self._max_stratum + 1):
            s_preds = self._stratum_preds.get(s, set())

            # Snapshot before-state for predicates in stratum s that have rules or seeds
            active_in_s = False
            if any(p in seed_added or p in seed_deleted for p in s_preds):
                active_in_s = True
            elif s > start_s and changed_preds:
                # Check if any rule in stratum s depends on any changed predicate from < s
                for cp in changed_preds:
                    if (s, cp) in self._pos_dep_rules or (s, cp) in self._neg_dep_rules:
                        active_in_s = True
                        break
                if not active_in_s and s in self._agg_rules_by_stratum:
                    for arule in self._agg_rules_by_stratum[s]:
                        if any(b in changed_preds for b, _ in arule.pos_lits) or any(
                            b in changed_preds for b, _ in arule.neg_lits
                        ):
                            active_in_s = True
                            break

            if not active_in_s:
                continue

            # Snapshot original extension of all predicates in stratum s so we can
            # compute exact net delta (added / deleted) after DRed + Semi-Naive.
            old_snapshot: dict[str, set[Fact]] = {
                p: set(self._stores[p].facts) if p in self._stores else set()
                for p in s_preds
            }
            # Restore seed_added facts out of old_snapshot if insert_fact already placed them
            for p in s_preds:
                if p in seed_added:
                    old_snapshot[p] -= seed_added[p]

            # -----------------------------------------------------------------
            # Phase 1: Handle Aggregation Rules in Stratum s
            # -----------------------------------------------------------------
            # Because agg rules have weight-1 edges from ALL body predicates,
            # no agg rule head can depend on any predicate in stratum s, nor can
            # two recursive rules share an agg cycle. However, a predicate in s
            # could have EDB facts, multiple agg rules, and/or standard rules!
            agg_rules = self._agg_rules_by_stratum.get(s, [])
            agg_derived_for_pred: dict[str, set[Fact]] = defaultdict(set)
            agg_head_preds: set[str] = set()
            if agg_rules:
                for arule in agg_rules:
                    agg_head_preds.add(arule.head_pred)
                    agg_derived_for_pred[arule.head_pred].update(
                        self._eval_agg_rule(arule, self._stores)
                    )

            # -----------------------------------------------------------------
            # Phase 2: DRed Over-Deletion in Stratum s
            # -----------------------------------------------------------------
            # Collect initial deletion candidates in stratum s:
            # (a) Explicit EDB deletions seeded at stratum s
            # (b) Old agg facts in stratum s that are no longer produced by agg rules
            # (c) Facts in stratum s potentially invalidated by lower-stratum changes:
            #     - lower-stratum positive body predicate lost facts
            #     - lower-stratum negative body predicate gained facts
            over_deleted: dict[str, _FactStore] = defaultdict(_FactStore)

            # (a) Seeded EDB deletions
            for p in s_preds:
                if p in seed_deleted:
                    store = self._stores[p]
                    for f in seed_deleted[p]:
                        if store.discard(f):
                            over_deleted[p].add(f)

            # (b) Aggregation updates: remove stale facts of agg_head_preds first
            # (survivors via EDB, updated agg, or standard rules will be rederived/added)
            for hp in agg_head_preds:
                store = self._stores[hp]
                new_agg_set = agg_derived_for_pred[hp]
                edb_hp = self._edb.get(hp, set())
                to_drop = [
                    f for f in store.facts if f not in new_agg_set and f not in edb_hp
                ]
                for f in to_drop:
                    store.discard(f)
                    over_deleted[hp].add(f)

            # (c) Lower-stratum changes causing deletions in standard rules of stratum s
            for low_p in changed_preds:
                low_del = seed_deleted.get(low_p)
                if low_del:
                    dep_rules = self._pos_dep_rules.get((s, low_p), [])
                    if dep_rules:
                        del_store = _FactStore()
                        del_store.copy_from_set(low_del)
                        # Temporarily evaluate rules using old state of low_p (current U del)
                        old_low_store = _FactStore()
                        old_low_store.copy_from_set(self._stores[low_p].facts | low_del)
                        for srule in dep_rules:
                            cand = self._eval_std_rule_with_pos_delta_for_deletion(
                                srule, low_p, del_store, old_low_store, s_preds, over_deleted
                            )
                            hp = srule.head_pred
                            hstore = self._stores[hp]
                            for f in cand:
                                if hstore.discard(f):
                                    over_deleted[hp].add(f)

                low_add = seed_added.get(low_p)
                if low_add:
                    neg_rules = self._neg_dep_rules.get((s, low_p), [])
                    if neg_rules:
                        add_store = _FactStore()
                        add_store.copy_from_set(low_add)
                        for srule in neg_rules:
                            cand = self._eval_std_rule_with_neg_added_for_deletion(
                                srule, low_p, add_store, s_preds, over_deleted
                            )
                            hp = srule.head_pred
                            hstore = self._stores[hp]
                            for f in cand:
                                if hstore.discard(f):
                                    over_deleted[hp].add(f)

            # Transitively propagate over-deletion within stratum s along positive dependencies
            if over_deleted:
                frontier: dict[str, _FactStore] = defaultdict(_FactStore)
                for p, od_store in over_deleted.items():
                    if len(od_store) > 0:
                        frontier[p].copy_from_set(od_store.facts)

                while frontier:
                    next_frontier: dict[str, _FactStore] = defaultdict(_FactStore)
                    for del_p, delta_del_store in frontier.items():
                        dep_rules = self._pos_dep_rules.get((s, del_p), [])
                        for srule in dep_rules:
                            # Match against surviving U over_deleted for stratum s predicates
                            cand = self._eval_std_rule_overdelete_step(
                                srule, del_p, delta_del_store, s_preds, over_deleted
                            )
                            hp = srule.head_pred
                            hstore = self._stores[hp]
                            for f in cand:
                                if hstore.discard(f):
                                    over_deleted[hp].add(f)
                                    next_frontier[hp].add(f)
                    frontier = next_frontier

            # -----------------------------------------------------------------
            # Phase 3: DRed Rederivation + Incremental Insertion in Stratum s
            # -----------------------------------------------------------------
            # Surviving facts currently in `self._stores` are guaranteed grounded!
            # Seed semi-naive deltas in stratum s from:
            #   1. Seeded EDB insertions in stratum s
            #   2. Newly derived aggregation facts in stratum s
            #   3. Over-deleted facts that are still in EDB or 1-step derivable from surviving facts
            #   4. New derivations triggered by lower-stratum positive additions or negative deletions
            delta_ins: dict[str, _FactStore] = defaultdict(_FactStore)

            # 1. Seeded EDB insertions in s (already added to self._stores in insert_fact)
            for p in s_preds:
                if p in seed_added:
                    for f in seed_added[p]:
                        if f in self._stores[p]:
                            delta_ins[p].add(f)

            # 2. Aggregation facts in s
            for hp, agg_facts in agg_derived_for_pred.items():
                hstore = self._stores[hp]
                for f in agg_facts:
                    if hstore.add(f):
                        delta_ins[hp].add(f)

            # 3. Rederive over-deleted facts from EDB or surviving facts
            if over_deleted:
                # 3a. EDB backup check
                for p, od_store in over_deleted.items():
                    edb_p = self._edb.get(p)
                    if edb_p:
                        hstore = self._stores[p]
                        for f in list(od_store.facts):
                            if f in edb_p:
                                if hstore.add(f):
                                    delta_ins[p].add(f)

                # 3b. One-step rederivation of remaining over-deleted facts using ONLY surviving stores
                std_rules_s = [r for r in self._stratum_rules.get(s, []) if isinstance(r, StandardRule)]
                for srule in std_rules_s:
                    hp = srule.head_pred
                    od_hp = over_deleted.get(hp)
                    if not od_hp or len(od_hp) == 0:
                        continue
                    derived = self._eval_std_rule_full(srule, self._stores)
                    hstore = self._stores[hp]
                    for f in derived:
                        if f in od_hp and hstore.add(f):
                            delta_ins[hp].add(f)

            # 4. New derivations from lower-stratum changes (pos added or neg deleted)
            if s > start_s and changed_preds:
                triggered_std_rules: list[StandardRule] = []
                seen_rule_ids: set[int] = set()
                for low_p in changed_preds:
                    if seed_added.get(low_p):
                        for srule in self._pos_dep_rules.get((s, low_p), []):
                            rid = id(srule)
                            if rid not in seen_rule_ids:
                                seen_rule_ids.add(rid)
                                triggered_std_rules.append(srule)
                    if seed_deleted.get(low_p):
                        for srule in self._neg_dep_rules.get((s, low_p), []):
                            rid = id(srule)
                            if rid not in seen_rule_ids:
                                seen_rule_ids.add(rid)
                                triggered_std_rules.append(srule)

                for srule in triggered_std_rules:
                    # Evaluate using current (updated lower strata + surviving s) stores
                    derived = self._eval_std_rule_triggered_by_lower(
                        srule, seed_added, seed_deleted
                    )
                    hp = srule.head_pred
                    hstore = self._stores[hp]
                    for f in derived:
                        if hstore.add(f):
                            delta_ins[hp].add(f)

            # Run Semi-Naive fixpoint within stratum s to propagate all rederived & newly added facts
            if any(len(ds) > 0 for ds in delta_ins.values()):
                self._seminaive_stratum(s, delta_ins, self._stores)

            # -----------------------------------------------------------------
            # Phase 4: Finalize Net Changes of Stratum s for Downstream Strata
            # -----------------------------------------------------------------
            for p in s_preds:
                before = old_snapshot[p]
                after = self._stores[p].facts if p in self._stores else set()
                net_add = after - before
                net_del = before - after
                if net_add:
                    seed_added[p] = net_add
                    changed_preds.add(p)
                else:
                    seed_added.pop(p, None)

                if net_del:
                    seed_deleted[p] = net_del
                    changed_preds.add(p)
                else:
                    seed_deleted.pop(p, None)

    # -------------------------------------------------------------------------
    # Semi-Naive & Rule Evaluation Kernels
    # -------------------------------------------------------------------------

    def _seminaive_stratum(
        self,
        stratum: int,
        initial_deltas: dict[str, _FactStore],
        stores: dict[str, _FactStore],
    ) -> None:
        """
        Standard semi-naive fixpoint evaluation within a single stratum.
        At entry, `stores` already contains `initial_deltas`.
        """
        current_deltas = {p: ds for p, ds in initial_deltas.items() if len(ds) > 0}
        while current_deltas:
            # Build `prev_stores` = stores \ current_deltas for predicates in current_deltas
            # so multi-occurrence of recursive predicates avoids duplicate work:
            # For literal j using delta, literals < j use `prev_stores`, literals > j use `stores`.
            prev_stores: dict[str, _FactStore] = {}
            for p, ds in current_deltas.items():
                ps = _FactStore()
                ps.copy_from_set(stores[p].facts - ds.facts)
                prev_stores[p] = ps

            next_deltas: dict[str, _FactStore] = defaultdict(_FactStore)

            # Find all standard rules in `stratum` that depend positively on any delta predicate
            candidate_rules: list[StandardRule] = []
            seen_ids: set[int] = set()
            for dp in current_deltas:
                for srule in self._pos_dep_rules.get((stratum, dp), []):
                    rid = id(srule)
                    if rid not in seen_ids:
                        seen_ids.add(rid)
                        candidate_rules.append(srule)

            for srule in candidate_rules:
                pos_lits = srule.pos_lits
                n_pos = len(pos_lits)
                hp = srule.head_pred
                head_store = stores[hp]
                head_next_delta = next_deltas[hp]

                for delta_idx in range(n_pos):
                    lit_pred, _ = pos_lits[delta_idx]
                    d_store = current_deltas.get(lit_pred)
                    if d_store is None or len(d_store) == 0:
                        continue

                    # Construct per-position store list for semi-naive join
                    lit_stores: list[_FactStore] = []
                    empty_join = False
                    for idx, (p_name, _) in enumerate(pos_lits):
                        if idx == delta_idx:
                            st = d_store
                        elif idx < delta_idx and p_name in prev_stores:
                            st = prev_stores[p_name]
                        else:
                            st = stores.get(p_name)  # type: ignore[assignment]
                        if st is None or len(st) == 0:
                            empty_join = True
                            break
                        lit_stores.append(st)

                    if empty_join:
                        continue

                    derived = self._join_and_project_std(srule, lit_stores, stores)
                    for f in derived:
                        if head_store.add(f):
                            head_next_delta.add(f)

            current_deltas = {p: ds for p, ds in next_deltas.items() if len(ds) > 0}

    def _eval_std_rule_full(
        self,
        rule: StandardRule,
        stores: dict[str, _FactStore],
    ) -> set[Fact]:
        if not rule.pos_lits:
            # Safety check guarantees head_args & neg_lits have no variables if pos_lits is empty
            if self._check_neg_lits(rule.neg_lits, {}, stores):
                return {rule.head_args}
            return set()

        lit_stores: list[_FactStore] = []
        for p_name, _ in rule.pos_lits:
            st = stores.get(p_name)
            if st is None or len(st) == 0:
                return set()
            lit_stores.append(st)

        return self._join_and_project_std(rule, lit_stores, stores)

    def _eval_std_rule_triggered_by_lower(
        self,
        rule: StandardRule,
        seed_added: dict[str, set[Fact]],
        seed_deleted: dict[str, set[Fact]],
    ) -> set[Fact]:
        """
        Evaluate a standard rule when lower-stratum predicates had additions or deletions.
        If any negative literal predicate had deletions, we evaluate the rule over current stores.
        Otherwise, only positive literals had additions, so we evaluate semi-naively over delta stores!
        """
        neg_had_del = any(
            b in seed_deleted and len(seed_deleted[b]) > 0 for b, _ in rule.neg_lits
        )
        if neg_had_del or not rule.pos_lits:
            return self._eval_std_rule_full(rule, self._stores)

        results: set[Fact] = set()
        n_pos = len(rule.pos_lits)
        for delta_idx in range(n_pos):
            b_pred, _ = rule.pos_lits[delta_idx]
            added_set = seed_added.get(b_pred)
            if not added_set:
                continue

            d_store = _FactStore()
            d_store.copy_from_set(added_set)

            lit_stores: list[_FactStore] = []
            empty_join = False
            for idx, (p_name, _) in enumerate(rule.pos_lits):
                if idx == delta_idx:
                    st = d_store
                else:
                    st = self._stores.get(p_name)  # type: ignore[assignment]
                if st is None or len(st) == 0:
                    empty_join = True
                    break
                lit_stores.append(st)

            if not empty_join:
                results.update(self._join_and_project_std(rule, lit_stores, self._stores))

        return results

    def _build_pre_delete_store_map(
        self,
        rule: StandardRule,
        s_preds: set[str],
        over_deleted: dict[str, _FactStore],
        extra_override: dict[str, _FactStore] | None = None,
    ) -> list[_FactStore] | None:
        """
        For over-deletion, positive literals in stratum s must match against
        (surviving U over_deleted) so simultaneous deletions of multiple premises
        still find all derived facts to over-delete.
        """
        lit_stores: list[_FactStore] = []
        for p_name, _ in rule.pos_lits:
            if extra_override and p_name in extra_override:
                st = extra_override[p_name]
            elif p_name in s_preds and p_name in over_deleted and len(over_deleted[p_name]) > 0:
                st = _FactStore()
                st.copy_from_set(self._stores[p_name].facts | over_deleted[p_name].facts)
            else:
                st = self._stores.get(p_name)  # type: ignore[assignment]
            if st is None or len(st) == 0:
                return None
            lit_stores.append(st)
        return lit_stores

    def _eval_std_rule_with_pos_delta_for_deletion(
        self,
        rule: StandardRule,
        del_pred: str,
        del_store: _FactStore,
        old_low_store: _FactStore,
        s_preds: set[str],
        over_deleted: dict[str, _FactStore],
    ) -> set[Fact]:
        results: set[Fact] = set()
        n_pos = len(rule.pos_lits)
        base_stores = self._build_pre_delete_store_map(
            rule, s_preds, over_deleted, {del_pred: old_low_store}
        )
        if base_stores is None:
            return results

        for delta_idx in range(n_pos):
            p_name, _ = rule.pos_lits[delta_idx]
            if p_name != del_pred:
                continue
            lit_stores = list(base_stores)
            lit_stores[delta_idx] = del_store
            # Note: during over-deletion we intentionally skip negative literal filtering
            # (or check conservatively) because an old proof had the negative literal false
            # before lower-stratum updates; skipping neg filter only safely subsets head facts
            # that actually exist in `self._stores[head]`.
            results.update(self._join_and_project_std(rule, lit_stores, None))
        return results

    def _eval_std_rule_with_neg_added_for_deletion(
        self,
        rule: StandardRule,
        neg_pred: str,
        neg_added_store: _FactStore,
        s_preds: set[str],
        over_deleted: dict[str, _FactStore],
    ) -> set[Fact]:
        """
        When `neg_pred` gained facts `neg_added_store`, any rule with `not neg_pred(args)`
        whose `args` matches `neg_added_store` and whose positive body matched before deletion
        must have its head fact over-deleted!
        """
        base_stores = self._build_pre_delete_store_map(rule, s_preds, over_deleted)
        if base_stores is None and rule.pos_lits:
            return set()

        results: set[Fact] = set()
        for b_pred, neg_args in rule.neg_lits:
            if b_pred != neg_pred:
                continue
            if not rule.pos_lits:
                # Ground negative literal
                if neg_args in neg_added_store:
                    results.add(rule.head_args)
                continue

            assert base_stores is not None
            # Treat `neg_added_store` as the driving first literal to bind variables in `neg_args`!
            aug_lits = [(neg_pred, neg_args), *rule.pos_lits]
            aug_stores = [neg_added_store, *base_stores]
            results.update(self._join_lits_and_project(aug_lits, aug_stores, rule.head_args, None, ()))
        return results

    def _eval_std_rule_overdelete_step(
        self,
        rule: StandardRule,
        del_pred: str,
        delta_del_store: _FactStore,
        s_preds: set[str],
        over_deleted: dict[str, _FactStore],
    ) -> set[Fact]:
        base_stores = self._build_pre_delete_store_map(rule, s_preds, over_deleted)
        if base_stores is None:
            return set()

        results: set[Fact] = set()
        for delta_idx, (p_name, _) in enumerate(rule.pos_lits):
            if p_name != del_pred:
                continue
            lit_stores = list(base_stores)
            lit_stores[delta_idx] = delta_del_store
            results.update(self._join_and_project_std(rule, lit_stores, None))
        return results

    def _join_and_project_std(
        self,
        rule: StandardRule,
        lit_stores: list[_FactStore],
        neg_check_stores: dict[str, _FactStore] | None,
    ) -> set[Fact]:
        return self._join_lits_and_project(
            rule.pos_lits,
            lit_stores,
            rule.head_args,
            neg_check_stores,
            rule.neg_lits,
        )

    def _join_lits_and_project(
        self,
        pos_lits: tuple[tuple[str, tuple[Term, ...]], ...] | list[tuple[str, tuple[Term, ...]]],
        lit_stores: list[_FactStore],
        head_args: tuple[Term, ...],
        neg_check_stores: dict[str, _FactStore] | None,
        neg_lits: tuple[tuple[str, tuple[Term, ...]], ...],
    ) -> set[Fact]:
        """
        Join positive literals using greedy selectivity ordering, filter by negative literals
        (if `neg_check_stores` is provided), and project onto `head_args`.
        """
        n = len(pos_lits)
        results: set[Fact] = set()
        remaining = list(range(n))
        env: dict[str, Term] = {}

        def backtrack(rem: list[int]) -> None:
            if not rem:
                if neg_check_stores is not None and neg_lits:
                    if not self._check_neg_lits(neg_lits, env, neg_check_stores):
                        return
                head_tuple = tuple(env[t] if _is_var(t) else t for t in head_args)
                results.add(head_tuple)
                return

            # Pick the remaining literal with the smallest candidate set under current `env`
            best_pos = 0
            best_cands: set[Fact] | list[Fact] | None = None
            best_len = 1 << 60

            if len(rem) == 1:
                best_pos = 0
                idx0 = rem[0]
                best_cands = lit_stores[idx0].match(pos_lits[idx0][1], env)
                if not best_cands:
                    return
            else:
                for pos_in_rem, lit_idx in enumerate(rem):
                    cands = lit_stores[lit_idx].match(pos_lits[lit_idx][1], env)
                    clen = len(cands)
                    if clen == 0:
                        return
                    if clen < best_len:
                        best_len = clen
                        best_pos = pos_in_rem
                        best_cands = cands
                        if clen == 1:
                            break

            chosen_idx = rem[best_pos]
            next_rem = rem[:best_pos] + rem[best_pos + 1 :]
            lit_args = pos_lits[chosen_idx][1]
            arity = len(lit_args)

            assert best_cands is not None
            for fact in best_cands:
                if len(fact) != arity:
                    continue
                bound_now: list[str] = []
                matched = True
                for term, val in zip(lit_args, fact):
                    if _is_var(term):
                        if term in env:
                            if env[term] != val:
                                matched = False
                                break
                        else:
                            env[term] = val
                            bound_now.append(term)
                    else:
                        if term != val:
                            matched = False
                            break

                if matched:
                    backtrack(next_rem)

                for v in bound_now:
                    del env[v]

        backtrack(remaining)
        return results

    def _eval_agg_rule(
        self,
        rule: AggRule,
        stores: dict[str, _FactStore],
    ) -> set[Fact]:
        """
        Evaluate a grouped aggregation rule:
        1. Find all distinct body variable assignments `env` (deduplicated across `rule.all_vars`).
        2. Group by `rule.group_vars` and compute `count` / `sum` / `min` / `max` over `rule.agg_var`.
        3. Emit `(*group_key, agg_result)` for each non-empty group.
        """
        if not rule.pos_lits:
            return set()

        lit_stores: list[_FactStore] = []
        for p_name, _ in rule.pos_lits:
            st = stores.get(p_name)
            if st is None or len(st) == 0:
                return set()
            lit_stores.append(st)

        all_vars = rule.all_vars
        distinct_envs: set[tuple[Term, ...]] = set()
        env: dict[str, Term] = {}
        pos_lits = rule.pos_lits
        neg_lits = rule.neg_lits
        remaining = list(range(len(pos_lits)))

        def backtrack(rem: list[int]) -> None:
            if not rem:
                if neg_lits and not self._check_neg_lits(neg_lits, env, stores):
                    return
                distinct_envs.add(tuple(env[v] for v in all_vars))
                return

            best_pos = 0
            best_cands: set[Fact] | list[Fact] | None = None
            best_len = 1 << 60

            if len(rem) == 1:
                idx0 = rem[0]
                best_cands = lit_stores[idx0].match(pos_lits[idx0][1], env)
                if not best_cands:
                    return
            else:
                for pos_in_rem, lit_idx in enumerate(rem):
                    cands = lit_stores[lit_idx].match(pos_lits[lit_idx][1], env)
                    clen = len(cands)
                    if clen == 0:
                        return
                    if clen < best_len:
                        best_len = clen
                        best_pos = pos_in_rem
                        best_cands = cands
                        if clen == 1:
                            break

            chosen_idx = rem[best_pos]
            next_rem = rem[:best_pos] + rem[best_pos + 1 :]
            lit_args = pos_lits[chosen_idx][1]
            arity = len(lit_args)

            assert best_cands is not None
            for fact in best_cands:
                if len(fact) != arity:
                    continue
                bound_now: list[str] = []
                matched = True
                for term, val in zip(lit_args, fact):
                    if _is_var(term):
                        if term in env:
                            if env[term] != val:
                                matched = False
                                break
                        else:
                            env[term] = val
                            bound_now.append(term)
                    else:
                        if term != val:
                            matched = False
                            break

                if matched:
                    backtrack(next_rem)

                for v in bound_now:
                    del env[v]

        backtrack(remaining)

        if not distinct_envs:
            return set()

        var_pos = {v: i for i, v in enumerate(all_vars)}
        group_indices = tuple(var_pos[gv] for gv in rule.group_vars)
        agg_idx = var_pos[rule.agg_var]

        groups: dict[Fact, list[Term]] = defaultdict(list)
        for row in distinct_envs:
            gkey = tuple(row[gi] for gi in group_indices)
            groups[gkey].append(row[agg_idx])

        op = rule.agg_op
        out: set[Fact] = set()
        for gkey, vals in groups.items():
            if op == "count":
                res: Term = len(vals)
            elif op == "sum":
                res = sum(vals)  # type: ignore[arg-type]
            elif op == "min":
                res = min(vals)  # type: ignore[type-var]
            elif op == "max":
                res = max(vals)  # type: ignore[type-var]
            else:
                raise AssertionError(f"Unreachable agg_op: {op}")
            out.add((*gkey, res))

        return out

    @staticmethod
    def _check_neg_lits(
        neg_lits: tuple[tuple[str, tuple[Term, ...]], ...],
        env: dict[str, Term],
        stores: dict[str, _FactStore],
    ) -> bool:
        for pred, args in neg_lits:
            st = stores.get(pred)
            if st is None or len(st) == 0:
                continue
            probe = tuple(env[t] if _is_var(t) else t for t in args)
            if probe in st:
                return False
        return True
