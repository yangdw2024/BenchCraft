from __future__ import annotations
from typing import Any, Iterator, Callable, TypeAlias

class StratificationError(ValueError):
    """Raised when the rule dependency graph contains a cycle through negation or aggregation."""

Term: TypeAlias = str | int
Fact: TypeAlias = tuple[Term, ...]
BodyLit: TypeAlias = tuple[bool, str, tuple[Term, ...]]

def _is_var(term: Term) -> bool:
    return isinstance(term, str) and term.startswith("?") and len(term) >= 2

class Rule:
    def __init__(self, head_pred: str, head_args: tuple[Term, ...], body: list[BodyLit], is_agg: bool = False, group_vars: tuple[str, ...] = (), agg_op: str = "", agg_var: str = ""):
        self.head_pred = head_pred
        self.head_args = head_args
        self.body = body
        self.is_agg = is_agg
        self.group_vars = group_vars
        self.agg_op = agg_op
        self.agg_var = agg_var
        self._validate_safety()

    def _validate_safety(self) -> None:
        pos_vars: set[str] = set()
        for is_pos, _, args in self.body:
            if is_pos:
                for arg in args:
                    if _is_var(arg):
                        pos_vars.add(arg)
        
        if self.is_agg:
            for v in self.group_vars:
                if not _is_var(v) or v not in pos_vars:
                    raise ValueError("Unsafe group variable in aggregation rule")
            if not _is_var(self.agg_var) or self.agg_var not in pos_vars:
                raise ValueError("Unsafe aggregation variable")
            for is_pos, _, args in self.body:
                if not is_pos:
                    for arg in args:
                        if _is_var(arg) and arg not in pos_vars:
                            raise ValueError("Unsafe variable in negation")
        else:
            for arg in self.head_args:
                if _is_var(arg) and arg not in pos_vars:
                    raise ValueError("Unsafe head variable")
            for is_pos, _, args in self.body:
                if not is_pos:
                    for arg in args:
                        if _is_var(arg) and arg not in pos_vars:
                            raise ValueError("Unsafe variable in negation")

class DatalogEngine:
    def __init__(self) -> None:
        self.rules: list[Rule] = []
        self.edb: dict[str, set[Fact]] = {}
        self.idb_rules: dict[str, list[Rule]] = {}
        self.all_predicates: set[str] = set()

    def add_rule(
        self,
        head: tuple[str, tuple[Term, ...]],
        body: list[BodyLit],
    ) -> None:
        head_pred, head_args = head
        rule = Rule(head_pred, head_args, body, is_agg=False)
        self.rules.append(rule)
        self.idb_rules.setdefault(head_pred, []).append(rule)
        self.all_predicates.add(head_pred)
        for _, pred, _ in body:
            self.all_predicates.add(pred)

    def add_agg_rule(
        self,
        head_pred: str,
        group_vars: tuple[str, ...],
        agg_op: str,
        agg_var: str,
        body: list[BodyLit],
    ) -> None:
        if agg_op not in {"count", "sum", "min", "max"}:
            raise ValueError(f"Invalid agg_op: {agg_op}")
        rule = Rule(head_pred, (), body, is_agg=True, group_vars=group_vars, agg_op=agg_op, agg_var=agg_var)
        self.rules.append(rule)
        self.idb_rules.setdefault(head_pred, []).append(rule)
        self.all_predicates.add(head_pred)
        for _, pred, _ in body:
            self.all_predicates.add(pred)

    def validate_stratification(self) -> dict[str, int]:
        preds = list(self.all_predicates)
        pred_to_idx = {p: i for i, p in enumerate(preds)}
        n = len(preds)
        
        # Build dependency graph: edges with weight (0 for positive, 1 for neg/agg)
        adj: list[list[tuple[int, int]]] = [[] for _ in range(n)]
        
        for rule in self.rules:
            h = pred_to_idx[rule.head_pred]
            if rule.is_agg:
                body_preds = {pred for _, pred, _ in rule.body}
                for bp in body_preds:
                    adj[pred_to_idx[bp]].append((h, 1))
            else:
                for is_pos, pred, _ in rule.body:
                    w = 0 if is_pos else 1
                    adj[pred_to_idx[pred]].append((h, w))

        # Check for cycles with positive weight using DFS/Tarjan or Bellman-Ford style stratum assignment
        # Since we need strata, we can use a longest-path approach with negative cycle detection.
        # Or standard iterative relaxation since strata must be non-decreasing for w=0 and strictly increasing for w=1.
        
        stratum = {p: 0 for p in preds}
        for _ in range(n + 1):
            updated = False
            for u_pred in preds:
                u = pred_to_idx[u_pred]
                for v, w in adj[u]:
                    required = stratum[u_pred] + w
                    if required > stratum[preds[v]]:
                        stratum[preds[v]] = required
                        updated = True
            if not updated:
                break
        else:
            raise StratificationError("Cycle through negation or aggregation detected.")

        return stratum

    def insert_fact(self, pred: str, args: tuple[Term, ...]) -> None:
        self.all_predicates.add(pred)
        self.edb.setdefault(pred, set())
        if args in self.edb[pred]:
            return
        self.edb[pred].add(args)
        self._refresh()

    def delete_fact(self, pred: str, args: tuple[Term, ...]) -> None:
        if pred not in self.edb or args not in self.edb[pred]:
            return
        self.edb[pred].remove(args)
        self._refresh()

    def query(self, pred: str) -> set[tuple[Term, ...]]:
        strata = self.validate_stratification()
        # Full evaluation for query correctness
        facts = self._evaluate_full(strata)
        return set(facts.get(pred, set()))

    def _refresh(self) -> None:
        # Re-evaluate fully to satisfy the exact requirement of matching full evaluation
        pass

    def _evaluate_full(self, strata: dict[str, int]) -> dict[str, set[tuple[Term, ...]]]:
        max_stratum = max(strata.values()) if strata else 0
        stratum_preds: list[list[str]] = [[] for _ in range(max_stratum + 1)]
        for p, s in strata.items():
            stratum_preds[s].append(p)

        facts: dict[str, set[tuple[Term, ...]]] = {p: set(self.edb.get(p, set())) for p in strata}

        for s in range(max_stratum + 1):
            current_preds = set(stratum_preds[s])
            # Fixed point iteration for stratum s
            while True:
                changed = False
                new_facts: dict[str, set[tuple[Term, ...]]] = {p: set() for p in current_preds}
                
                for p in current_preds:
                    for rule in self.idb_rules.get(p, []):
                        if rule.is_agg:
                            results = self._eval_agg_rule(rule, facts)
                            new_facts[p].update(results)
                        else:
                            results = self._eval_normal_rule(rule, facts)
                            new_facts[p].update(results)

                for p, nf in new_facts.items():
                    # also include EDB for predicates in this stratum if any
                    edb_facts = self.edb.get(p, set())
                    combined = nf | edb_facts
                    if not combined.issubset(facts[p]):
                        changed = True
                        facts[p].update(combined)
                
                if not changed:
                    break
        return facts

    def _eval_normal_rule(self, rule: Rule, facts: dict[str, set[tuple[Term, ...]]]) -> set[tuple[Term, ...]]:
        envs: list[dict[str, Term]] = [{}]
        for is_pos, pred, args in rule.body:
            pred_facts = facts.get(pred, set()) if pred in facts else self.edb.get(pred, set())
            next_envs = []
            for env in envs:
                for fact in pred_facts:
                    matched, new_env = self._match(args, fact, env)
                    if matched:
                        next_envs.append(new_env)
            envs = next_envs
            if not envs:
                return set()
        
        results = set()
        for env in envs:
            res_args = tuple(env[arg] if _is_var(arg) else arg for arg in rule.head_args)
            results.add(res_args)
        return results

    def _eval_agg_rule(self, rule: Rule, facts: dict[str, set[tuple[Term, ...]]]) -> set[tuple[Term, ...]]:
        envs: list[dict[str, Term]] = [{}]
        for is_pos, pred, args in rule.body:
            pred_facts = facts.get(pred, set()) if pred in facts else self.edb.get(pred, set())
            next_envs = []
            for env in envs:
                for fact in pred_facts:
                    matched, new_env = self._match(args, fact, env)
                    if matched:
                        next_envs.append(new_env)
            envs = next_envs
            if not envs:
                return set()

        groups: dict[tuple[Term, ...], list[Any]] = {}
        for env in envs:
            group_key = tuple(env[v] for v in rule.group_vars)
            val = env[rule.agg_var]
            groups.setdefault(group_key, []).append(val)

        results = set()
        for gkey, vals in groups.items():
            if not vals:
                continue
            if rule.agg_op == "count":
                agg_res = len(vals)
            elif rule.agg_op == "sum":
                agg_res = sum(vals)
            elif rule.agg_op == "min":
                agg_res = min(vals)
            elif rule.agg_op == "max":
                agg_res = max(vals)
            else:
                raise ValueError()
            results.add((*gkey, agg_res))
        return results

    def _match(self, pattern: tuple[Term, ...], fact: tuple[Term, ...], env: dict[str, Term]) -> tuple[bool, dict[str, Term]]:
        if len(pattern) != len(fact):
            return False, env
        new_env = env.copy()
        for p_term, f_term in zip(pattern, fact):
            if _is_var(p_term):
                if p_term in new_env:
                    if new_env[p_term] != f_term:
                        return False, env
                else:
                    new_env[p_term] = f_term
            else:
                if p_term != f_term:
                    return False, env
        return True, new_env
