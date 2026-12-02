from __future__ import annotations

from collections import defaultdict
from typing import Any


class StratificationError(ValueError):
    """Raised when the rule dependency graph contains a cycle through negation or aggregation."""


def _is_var(term: Any) -> bool:
    return isinstance(term, str) and len(term) >= 2 and term.startswith("?")


def _unify_tuple(
    pattern: tuple[str | int, ...],
    fact: tuple[str | int, ...],
    env: dict[str, str | int],
) -> dict[str, str | int] | None:
    if len(pattern) != len(fact):
        return None
    new_env: dict[str, str | int] | None = None
    for p_term, f_val in zip(pattern, fact):
        if _is_var(p_term):
            if p_term in env:
                if env[p_term] != f_val:
                    return None
            elif new_env is not None and p_term in new_env:
                if new_env[p_term] != f_val:
                    return None
            else:
                if new_env is None:
                    new_env = dict(env)
                new_env[p_term] = f_val
        else:
            if p_term != f_val:
                return None
    return new_env if new_env is not None else env


def _eval_body(
    pos_lits: list[tuple[str, tuple[str | int, ...]]],
    neg_lits: list[tuple[str, tuple[str | int, ...]]],
    facts: dict[str, set[tuple[str | int, ...]]],
    seed_idx: int | None = None,
    seed_facts: set[tuple[str | int, ...]] | None = None,
) -> list[dict[str, str | int]]:
    if not pos_lits:
        # No positive literals: only valid if no variables exist
        for pred, args in neg_lits:
            if args in facts.get(pred, ()):
                return []
        return [{}]

    # Order positive literals: if seed_idx is given, put it first
    order = list(range(len(pos_lits)))
    if seed_idx is not None:
        order.remove(seed_idx)
        order.insert(0, seed_idx)

    envs: list[dict[str, str | int]] = [{}]
    for pos_i in order:
        pred, pattern = pos_lits[pos_i]
        rel = seed_facts if (pos_i == seed_idx and seed_facts is not None) else facts.get(pred, set())
        if not rel:
            return []
        next_envs: list[dict[str, str | int]] = []
        for env in envs:
            for fact in rel:
                merged = _unify_tuple(pattern, fact, env)
                if merged is not None:
                    next_envs.append(merged)
        envs = next_envs
        if not envs:
            return []

    if neg_lits:
        filtered: list[dict[str, str | int]] = []
        for env in envs:
            ok = True
            for pred, pattern in neg_lits:
                ground = tuple(env[t] if _is_var(t) else t for t in pattern)
                if ground in facts.get(pred, ()):
                    ok = False
                    break
            if ok:
                filtered.append(env)
        return filtered

    return envs


class _NormalRule:
    __slots__ = ("head_pred", "head_args", "pos_lits", "neg_lits", "all_preds")

    def __init__(
        self,
        head_pred: str,
        head_args: tuple[str | int, ...],
        pos_lits: list[tuple[str, tuple[str | int, ...]]],
        neg_lits: list[tuple[str, tuple[str | int, ...]]],
    ) -> None:
        self.head_pred = head_pred
        self.head_args = head_args
        self.pos_lits = pos_lits
        self.neg_lits = neg_lits
        self.all_preds = {p for p, _ in pos_lits} | {p for p, _ in neg_lits}


class _AggRule:
    __slots__ = (
        "head_pred",
        "group_vars",
        "agg_op",
        "agg_var",
        "pos_lits",
        "neg_lits",
        "all_preds",
        "body_vars",
    )

    def __init__(
        self,
        head_pred: str,
        group_vars: tuple[str, ...],
        agg_op: str,
        agg_var: str,
        pos_lits: list[tuple[str, tuple[str | int, ...]]],
        neg_lits: list[tuple[str, tuple[str | int, ...]]],
    ) -> None:
        self.head_pred = head_pred
        self.group_vars = group_vars
        self.agg_op = agg_op
        self.agg_var = agg_var
        self.pos_lits = pos_lits
        self.neg_lits = neg_lits
        self.all_preds = {p for p, _ in pos_lits} | {p for p, _ in neg_lits}
        bvars: set[str] = set()
        for _, args in pos_lits:
            for t in args:
                if _is_var(t):
                    bvars.add(t)  # type: ignore[arg-type]
        for _, args in neg_lits:
            for t in args:
                if _is_var(t):
                    bvars.add(t)  # type: ignore[arg-type]
        self.body_vars = sorted(bvars)


class DatalogEngine:
    def __init__(self) -> None:
        self._normal_rules: list[_NormalRule] = []
        self._agg_rules: list[_AggRule] = []
        self._edb: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
        self._idb: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
        self._facts: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
        self._agg_outputs: dict[int, set[tuple[str | int, ...]]] = {}
        self._predicates: set[str] = set()
        self._strata: dict[str, int] | None = None
        self._dirty_rules: bool = False

    def add_rule(
        self,
        head: tuple[str, tuple[str | int, ...]],
        body: list[tuple[bool, str, tuple[str | int, ...]]],
    ) -> None:
        head_pred, head_args = head
        pos_lits: list[tuple[str, tuple[str | int, ...]]] = []
        neg_lits: list[tuple[str, tuple[str | int, ...]]] = []
        pos_vars: set[str] = set()
        neg_vars: set[str] = set()

        for is_pos, pred, args in body:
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

        head_vars = {t for t in head_args if _is_var(t)}
        if not head_vars.issubset(pos_vars) or not neg_vars.issubset(pos_vars):
            raise ValueError("Rule is not range-restricted")

        rule = _NormalRule(head_pred, head_args, pos_lits, neg_lits)
        self._normal_rules.append(rule)
        self._predicates.add(head_pred)
        self._predicates.update(rule.all_preds)
        self._strata = None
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
            raise ValueError(f"Unsupported aggregation operator: {agg_op}")
        if not all(_is_var(v) for v in group_vars) or not _is_var(agg_var):
            raise ValueError("group_vars and agg_var must be variables")

        pos_lits: list[tuple[str, tuple[str | int, ...]]] = []
        neg_lits: list[tuple[str, tuple[str | int, ...]]] = []
        pos_vars: set[str] = set()
        neg_vars: set[str] = set()

        for is_pos, pred, args in body:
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

        if (
            not set(group_vars).issubset(pos_vars)
            or agg_var not in pos_vars
            or not neg_vars.issubset(pos_vars)
        ):
            raise ValueError("Aggregation rule is not range-restricted")

        rule = _AggRule(head_pred, group_vars, agg_op, agg_var, pos_lits, neg_lits)
        self._agg_rules.append(rule)
        self._predicates.add(head_pred)
        self._predicates.update(rule.all_preds)
        self._strata = None
        self._dirty_rules = True

    def validate_stratification(self) -> dict[str, int]:
        if self._strata is not None:
            return dict(self._strata)

        preds = sorted(self._predicates)
        if not preds:
            self._strata = {}
            return {}

        edges: list[tuple[str, str, int]] = []
        for r in self._normal_rules:
            for p, _ in r.pos_lits:
                edges.append((p, r.head_pred, 0))
            for p, _ in r.neg_lits:
                edges.append((p, r.head_pred, 1))
        for r in self._agg_rules:
            for p in r.all_preds:
                edges.append((p, r.head_pred, 1))

        stratum: dict[str, int] = {p: 0 for p in preds}
        n = len(preds)
        for i in range(n):
            changed = False
            for u, v, w in edges:
                if stratum[u] + w > stratum[v]:
                    stratum[v] = stratum[u] + w
                    changed = True
            if not changed:
                break
            if i == n - 1:
                raise StratificationError(
                    "Rule dependency graph contains a cycle through negation or aggregation"
                )

        self._strata = stratum
        return dict(stratum)

    def _ensure_ready(self) -> dict[str, int]:
        strata = self.validate_stratification()
        if self._dirty_rules:
            self._rebuild_all(strata)
            self._dirty_rules = False
        return strata

    def _eval_agg_rule(self, rule: _AggRule) -> set[tuple[str | int, ...]]:
        envs = _eval_body(rule.pos_lits, rule.neg_lits, self._facts)
        if not envs:
            return set()

        # Deduplicate assignments over all body variables
        seen_envs: dict[tuple[str | int, ...], dict[str, str | int]] = {}
        for env in envs:
            key = tuple(env[v] for v in rule.body_vars)
            if key not in seen_envs:
                seen_envs[key] = env

        groups: dict[tuple[str | int, ...], list[Any]] = defaultdict(list)
        for env in seen_envs.values():
            gkey = tuple(env[v] for v in rule.group_vars)
            groups[gkey].append(env[rule.agg_var])

        out: set[tuple[str | int, ...]] = set()
        op = rule.agg_op
        for gkey, vals in groups.items():
            if op == "count":
                res: Any = len(vals)
            elif op == "sum":
                res = sum(vals)
            elif op == "min":
                res = min(vals)
            else:  # max
                res = max(vals)
            out.add((*gkey, res))
        return out

    def _rebuild_all(self, strata: dict[str, int]) -> None:
        self._idb.clear()
        self._facts.clear()
        self._agg_outputs.clear()
        for p, s in self._edb.items():
            self._facts[p] = set(s)

        if not strata:
            return
        max_s = max(strata.values())

        rules_by_s: dict[int, list[_NormalRule]] = defaultdict(list)
        for r in self._normal_rules:
            rules_by_s[strata[r.head_pred]].append(r)

        aggs_by_s: dict[int, list[tuple[int, _AggRule]]] = defaultdict(list)
        for idx, r in enumerate(self._agg_rules):
            aggs_by_s[strata[r.head_pred]].append((idx, r))

        for s in range(max_s + 1):
            for idx, ar in aggs_by_s.get(s, ()):
                out = self._eval_agg_rule(ar)
                self._agg_outputs[idx] = out
                if out:
                    self._idb[ar.head_pred].update(out)
                    self._facts[ar.head_pred].update(out)

            s_rules = rules_by_s.get(s, [])
            if not s_rules:
                continue

            # Initial evaluation of stratum s
            delta: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
            for r in s_rules:
                envs = _eval_body(r.pos_lits, r.neg_lits, self._facts)
                for env in envs:
                    t = tuple(env[x] if _is_var(x) else x for x in r.head_args)
                    if t not in self._facts[r.head_pred]:
                        self._facts[r.head_pred].add(t)
                        self._idb[r.head_pred].add(t)
                        delta[r.head_pred].add(t)
                    elif t not in self._idb[r.head_pred]:
                        self._idb[r.head_pred].add(t)

            # Semi-naive fixpoint within stratum s
            while any(delta.values()):
                next_delta: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
                for r in s_rules:
                    for idx, (pred, _) in enumerate(r.pos_lits):
                        d_set = delta.get(pred)
                        if not d_set:
                            continue
                        envs = _eval_body(
                            r.pos_lits, r.neg_lits, self._facts, seed_idx=idx, seed_facts=d_set
                        )
                        for env in envs:
                            t = tuple(env[x] if _is_var(x) else x for x in r.head_args)
                            if t not in self._facts[r.head_pred]:
                                self._facts[r.head_pred].add(t)
                                self._idb[r.head_pred].add(t)
                                next_delta[r.head_pred].add(t)
                            elif t not in self._idb[r.head_pred]:
                                self._idb[r.head_pred].add(t)
                delta = next_delta

    def insert_fact(self, pred: str, args: tuple[str | int, ...]) -> None:
        self._predicates.add(pred)
        if self._strata is not None and pred not in self._strata:
            self._strata[pred] = 0
        strata = self._ensure_ready()

        if args in self._edb[pred]:
            return
        self._edb[pred].add(args)
        if args in self._facts[pred]:
            return

        self._facts[pred].add(args)
        delta_add: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
        delta_del: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
        delta_add[pred].add(args)

        self._propagate(strata, strata[pred], delta_add, delta_del)

    def delete_fact(self, pred: str, args: tuple[str | int, ...]) -> None:
        self._predicates.add(pred)
        if self._strata is not None and pred not in self._strata:
            self._strata[pred] = 0
        strata = self._ensure_ready()

        if args not in self._edb[pred]:
            return
        self._edb[pred].remove(args)
        if args in self._idb[pred]:
            # Still derivable by rules
            return

        self._facts[pred].discard(args)
        delta_add: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
        delta_del: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
        delta_del[pred].add(args)

        self._propagate(strata, strata[pred], delta_add, delta_del)

    def _propagate(
        self,
        strata: dict[str, int],
        start_s: int,
        delta_add: dict[str, set[tuple[str | int, ...]]],
        delta_del: dict[str, set[tuple[str | int, ...]]],
    ) -> None:
        max_s = max(strata.values(), default=0)

        rules_by_s: dict[int, list[_NormalRule]] = defaultdict(list)
        for r in self._normal_rules:
            rules_by_s[strata[r.head_pred]].append(r)

        aggs_by_s: dict[int, list[tuple[int, _AggRule]]] = defaultdict(list)
        for idx, r in enumerate(self._agg_rules):
            aggs_by_s[strata[r.head_pred]].append((idx, r))

        for s in range(start_s, max_s + 1):
            # 1. Re-evaluate affected aggregation rules in stratum s
            agg_changed_preds: set[str] = set()
            for idx, ar in aggs_by_s.get(s, ()):
                if any(delta_add.get(p) or delta_del.get(p) for p in ar.all_preds):
                    old_out = self._agg_outputs.get(idx, set())
                    new_out = self._eval_agg_rule(ar)
                    if old_out != new_out:
                        self._agg_outputs[idx] = new_out
                        added = new_out - old_out
                        removed = old_out - new_out
                        for t in added:
                            if t not in self._facts[ar.head_pred]:
                                self._facts[ar.head_pred].add(t)
                                delta_add[ar.head_pred].add(t)
                            self._idb[ar.head_pred].add(t)
                        for t in removed:
                            agg_changed_preds.add(ar.head_pred)
                            delta_del[ar.head_pred].add(t)

            # Remove agg-deleted tuples from _idb/_facts if not supported by other agg rules
            # (Normal rules in stratum s will be handled by DRed below)
            for hp in agg_changed_preds:
                still_agg = set()
                for idx, ar in aggs_by_s.get(s, ()):
                    if ar.head_pred == hp:
                        still_agg.update(self._agg_outputs.get(idx, set()))
                to_rem = [t for t in delta_del[hp] if t not in still_agg]
                for t in to_rem:
                    self._idb[hp].discard(t)
                    if t not in self._edb[hp]:
                        self._facts[hp].discard(t)

            s_rules = rules_by_s.get(s, [])
            if not s_rules:
                continue

            # Check if any deletion or negative-literal addition affects stratum s
            has_del = False
            for r in s_rules:
                if any(delta_del.get(p) for p, _ in r.pos_lits):
                    has_del = True
                    break
                if any(delta_add.get(p) for p, _ in r.neg_lits):
                    has_del = True
                    break

            if has_del:
                self._dred_stratum(s_rules, aggs_by_s.get(s, []), delta_add, delta_del)
            else:
                self._semi_naive_stratum(s_rules, delta_add)

    def _semi_naive_stratum(
        self,
        s_rules: list[_NormalRule],
        delta_add: dict[str, set[tuple[str | int, ...]]],
    ) -> None:
        # Seed from delta_add (both lower strata and same stratum)
        cur_delta: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
        for r in s_rules:
            # Positive literals with delta_add
            for idx, (pred, _) in enumerate(r.pos_lits):
                d_set = delta_add.get(pred)
                if not d_set:
                    continue
                envs = _eval_body(
                    r.pos_lits, r.neg_lits, self._facts, seed_idx=idx, seed_facts=d_set
                )
                for env in envs:
                    t = tuple(env[x] if _is_var(x) else x for x in r.head_args)
                    if t not in self._facts[r.head_pred]:
                        self._facts[r.head_pred].add(t)
                        self._idb[r.head_pred].add(t)
                        cur_delta[r.head_pred].add(t)
                        delta_add[r.head_pred].add(t)
                    elif t not in self._idb[r.head_pred]:
                        self._idb[r.head_pred].add(t)

            # Negative literals where delta_del made `not pred` true?
            # Note: if delta_del is non-empty, has_del would be True?
            # Wait: what if delta_del only had a pred in a NEGATIVE literal?
            # In _propagate, has_del only checked pos_lits for delta_del and neg_lits for delta_add!
            # So if a lower-stratum pred was deleted and appears in neg_lits, we MUST evaluate it here too!

        while any(cur_delta.values()):
            next_delta: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
            for r in s_rules:
                for idx, (pred, _) in enumerate(r.pos_lits):
                    d_set = cur_delta.get(pred)
                    if not d_set:
                        continue
                    envs = _eval_body(
                        r.pos_lits, r.neg_lits, self._facts, seed_idx=idx, seed_facts=d_set
                    )
                    for env in envs:
                        t = tuple(env[x] if _is_var(x) else x for x in r.head_args)
                        if t not in self._facts[r.head_pred]:
                            self._facts[r.head_pred].add(t)
                            self._idb[r.head_pred].add(t)
                            next_delta[r.head_pred].add(t)
                            delta_add[r.head_pred].add(t)
                        elif t not in self._idb[r.head_pred]:
                            self._idb[r.head_pred].add(t)
            cur_delta = next_delta

    def _dred_stratum(
        self,
        s_rules: list[_NormalRule],
        s_aggs: list[tuple[int, _AggRule]],
        delta_add: dict[str, set[tuple[str | int, ...]]],
        delta_del: dict[str, set[tuple[str | int, ...]]],
    ) -> None:
        # Step 1: Over-deletion
        over_del: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
        work_del: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)

        # Initial over-deletion from delta_del on pos_lits and delta_add on neg_lits
        for r in s_rules:
            for idx, (pred, _) in enumerate(r.pos_lits):
                d_set = delta_del.get(pred)
                if not d_set:
                    continue
                # Temporarily include d_set in facts for matching
                orig_rel = self._facts[pred]
                temp_facts = dict(self._facts)
                temp_facts[pred] = orig_rel | d_set
                envs = _eval_body(
                    r.pos_lits, r.neg_lits, temp_facts, seed_idx=idx, seed_facts=d_set
                )
                for env in envs:
                    t = tuple(env[x] if _is_var(x) else x for x in r.head_args)
                    if t in self._idb[r.head_pred] and t not in over_del[r.head_pred]:
                        over_del[r.head_pred].add(t)
                        work_del[r.head_pred].add(t)

            for pred, pattern in r.neg_lits:
                d_set = delta_add.get(pred)
                if not d_set:
                    continue
                # Facts that were derived when `not pred(pattern)` was true (i.e. before d_set was added)
                # Temporarily remove d_set from facts[pred] to find what was previously derived
                temp_facts = dict(self._facts)
                temp_facts[pred] = self._facts[pred] - d_set
                envs = _eval_body(r.pos_lits, r.neg_lits, temp_facts)
                for env in envs:
                    ground = tuple(env[x] if _is_var(x) else x for x in pattern)
                    if ground in d_set:
                        t = tuple(env[x] if _is_var(x) else x for x in r.head_args)
                        if t in self._idb[r.head_pred] and t not in over_del[r.head_pred]:
                            over_del[r.head_pred].add(t)
                            work_del[r.head_pred].add(t)

        # Propagate over-deletion within stratum s
        while any(work_del.values()):
            next_work: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
            for r in s_rules:
                for idx, (pred, _) in enumerate(r.pos_lits):
                    w_set = work_del.get(pred)
                    if not w_set:
                        continue
                    envs = _eval_body(
                        r.pos_lits, r.neg_lits, self._facts, seed_idx=idx, seed_facts=w_set
                    )
                    for env in envs:
                        t = tuple(env[x] if _is_var(x) else x for x in r.head_args)
                        if t in self._idb[r.head_pred] and t not in over_del[r.head_pred]:
                            over_del[r.head_pred].add(t)
                            next_work[r.head_pred].add(t)
            work_del = next_work

        # Apply over-deletion to _idb and _facts
        for hp, od_set in over_del.items():
            self._idb[hp].difference_update(od_set)
            for t in od_set:
                if t not in self._edb[hp]:
                    self._facts[hp].discard(t)

        # Step 2: Rederivation
        re_derived: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)

        # Re-add agg outputs in stratum s
        for idx, ar in s_aggs:
            for t in self._agg_outputs.get(idx, ()):
                if t in over_del.get(ar.head_pred, ()):
                    self._idb[ar.head_pred].add(t)
                    if t not in self._facts[ar.head_pred]:
                        self._facts[ar.head_pred].add(t)
                    re_derived[ar.head_pred].add(t)

        # 1-step rederivation from surviving facts
        for r in s_rules:
            od_set = over_del.get(r.head_pred)
            if not od_set:
                continue
            envs = _eval_body(r.pos_lits, r.neg_lits, self._facts)
            for env in envs:
                t = tuple(env[x] if _is_var(x) else x for x in r.head_args)
                if t in od_set:
                    self._idb[r.head_pred].add(t)
                    if t not in self._facts[r.head_pred]:
                        self._facts[r.head_pred].add(t)
                    re_derived[r.head_pred].add(t)

        # Semi-naive rederivation fixpoint + any delta_add
        combined_add: dict[str, set[tuple[str | int, ...]]] = defaultdict(set)
        for p, s in delta_add.items():
            combined_add[p].update(s)
        for p, s in re_derived.items():
            combined_add[p].update(s)

        self._semi_naive_stratum(s_rules, combined_add)

        # Record net deletions for higher strata
        for hp, od_set in over_del.items():
            for t in od_set:
                if t not in self._facts[hp]:
                    delta_del[hp].add(t)

        # Record net additions for higher strata
        for p, s in combined_add.items():
            for t in s:
                if t in self._facts[p] and t not in over_del.get(p, ()):
                    delta_add[p].add(t)

    def query(self, pred: str) -> set[tuple[str | int, ...]]:
        self._ensure_ready()
        return set(self._facts.get(pred, set()))
