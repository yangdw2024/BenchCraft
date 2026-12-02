from __future__ import annotations

from collections import deque
from typing import Any


def _get_term_succs(term: list[Any]) -> list[str]:
    kind = term[0]
    if kind == "jmp":
        return [term[1]]
    if kind == "br":
        if term[2] == term[3]:
            return [term[2]]
        return [term[2], term[3]]
    if kind == "ret":
        return []
    raise ValueError(f"Unknown terminator: {kind}")


def _reachable_rpo(cfg: dict) -> list[str]:
    blocks = cfg["blocks"]
    entry = cfg["entry"]
    visited: set[str] = set()
    postorder: list[str] = []

    def dfs(b: str) -> None:
        visited.add(b)
        for s in _get_term_succs(blocks[b]["term"]):
            if s not in visited:
                dfs(s)
        postorder.append(b)

    dfs(entry)
    postorder.reverse()
    return postorder


def _build_graph(
    cfg: dict, reachable: list[str]
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    blocks = cfg["blocks"]
    reach_set = set(reachable)
    succs: dict[str, list[str]] = {b: [] for b in reachable}
    preds: dict[str, list[str]] = {b: [] for b in reachable}
    for b in reachable:
        for s in _get_term_succs(blocks[b]["term"]):
            if s in reach_set:
                succs[b].append(s)
                preds[s].append(b)
    return preds, succs


def _exec_binop(op: str, a: int, b: int) -> int:
    if op == "add":
        return a + b
    if op == "sub":
        return a - b
    if op == "mul":
        return a * b
    if op == "div":
        return a // b
    if op == "mod":
        return a % b
    if op == "eq":
        return 1 if a == b else 0
    if op == "lt":
        return 1 if a < b else 0
    if op == "gt":
        return 1 if a > b else 0
    if op == "and":
        return 1 if (a != 0 and b != 0) else 0
    if op == "or":
        return 1 if (a != 0 or b != 0) else 0
    raise ValueError(f"Unknown binop: {op}")


def compute_dominators(cfg: dict) -> dict[str, set[str]]:
    reachable = _reachable_rpo(cfg)
    entry = cfg["entry"]
    preds, _ = _build_graph(cfg, reachable)

    all_nodes = set(reachable)
    dom: dict[str, set[str]] = {
        b: ({entry} if b == entry else set(all_nodes)) for b in reachable
    }

    changed = True
    while changed:
        changed = False
        for b in reachable:
            if b == entry:
                continue
            p_list = preds[b]
            new_dom = set.intersection(*(dom[p] for p in p_list))
            new_dom.add(b)
            if new_dom != dom[b]:
                dom[b] = new_dom
                changed = True

    return dom


def compute_idom(cfg: dict) -> dict[str, str | None]:
    dom = compute_dominators(cfg)
    entry = cfg["entry"]
    idom: dict[str, str | None] = {entry: None}
    for b, dset in dom.items():
        if b == entry:
            continue
        target_len = len(dset) - 1
        for d in dset:
            if d != b and len(dom[d]) == target_len:
                idom[b] = d
                break
    return idom


def compute_dominance_frontiers(cfg: dict) -> dict[str, set[str]]:
    reachable = _reachable_rpo(cfg)
    preds, _ = _build_graph(cfg, reachable)
    dom = compute_dominators(cfg)

    df: dict[str, set[str]] = {b: set() for b in reachable}
    for y in reachable:
        sdom_y = dom[y] - {y}
        for p in preds[y]:
            for b in dom[p]:
                if b not in sdom_y:
                    df[b].add(y)
    return df


def to_ssa(cfg: dict) -> dict:
    # 1. Extract reachable blocks into a fresh copy
    reachable = _reachable_rpo(cfg)
    entry = cfg["entry"]
    params = list(cfg["params"])
    blocks: dict[str, dict[str, Any]] = {}
    for b in reachable:
        blk = cfg["blocks"][b]
        new_instrs = []
        for instr in blk["instrs"]:
            if instr[0] == "phi":
                new_instrs.append(["phi", instr[1], dict(instr[2])])
            else:
                new_instrs.append(list(instr))
        blocks[b] = {
            "instrs": new_instrs,
            "term": list(blk["term"]),
        }

    work_cfg = {"entry": entry, "params": params, "blocks": blocks}
    preds, succs = _build_graph(work_cfg, reachable)

    # 2. If entry has incoming edges from reachable blocks, insert a pre-entry block
    if preds[entry]:
        pre_entry = "__entry"
        idx = 0
        while pre_entry in blocks:
            pre_entry = f"__entry_{idx}"
            idx += 1
        blocks[pre_entry] = {
            "instrs": [],
            "term": ["jmp", entry],
        }
        entry = pre_entry
        work_cfg["entry"] = entry
        reachable = _reachable_rpo(work_cfg)
        preds, succs = _build_graph(work_cfg, reachable)

    # 3. Compute dominance info
    idom = compute_idom(work_cfg)
    df = compute_dominance_frontiers(work_cfg)

    # 4. Liveness analysis for pruned minimal SSA
    use_map: dict[str, set[str]] = {b: set() for b in reachable}
    def_map: dict[str, set[str]] = {b: set() for b in reachable}
    def_blocks: dict[str, set[str]] = {}
    all_vars_order: list[str] = []
    all_vars_set: set[str] = set()

    def register_var(v: str, b: str) -> None:
        if v not in all_vars_set:
            all_vars_set.add(v)
            all_vars_order.append(v)
        def_blocks.setdefault(v, set()).add(b)

    for p in params:
        register_var(p, entry)
        def_map[entry].add(p)

    for b in reachable:
        b_use = use_map[b]
        b_def = def_map[b]
        for instr in blocks[b]["instrs"]:
            kind = instr[0]
            if kind == "const":
                dst = instr[1]
                b_def.add(dst)
                register_var(dst, b)
            elif kind == "copy":
                dst, src = instr[1], instr[2]
                if src not in b_def:
                    b_use.add(src)
                b_def.add(dst)
                register_var(dst, b)
            elif kind == "binop":
                dst, _, op_a, op_b = instr[1], instr[2], instr[3], instr[4]
                if op_a not in b_def:
                    b_use.add(op_a)
                if op_b not in b_def:
                    b_use.add(op_b)
                b_def.add(dst)
                register_var(dst, b)
            elif kind == "phi":
                dst = instr[1]
                b_def.add(dst)
                register_var(dst, b)
        term = blocks[b]["term"]
        if term[0] == "br":
            if term[1] not in b_def:
                b_use.add(term[1])
        elif term[0] == "ret":
            if term[1] not in b_def:
                b_use.add(term[1])

    live_in: dict[str, set[str]] = {b: set() for b in reachable}
    live_out: dict[str, set[str]] = {b: set() for b in reachable}
    changed = True
    while changed:
        changed = False
        for b in reversed(reachable):
            new_out: set[str] = set()
            for s in succs[b]:
                new_out |= live_in[s]
            new_in = use_map[b] | (new_out - def_map[b])
            if new_out != live_out[b] or new_in != live_in[b]:
                live_out[b] = new_out
                live_in[b] = new_in
                changed = True

    # 5. Insert minimal pruned phi nodes
    phi_vars: dict[str, list[str]] = {b: [] for b in reachable}
    for v in all_vars_order:
        has_phi: set[str] = set()
        ever_queued: set[str] = set(def_blocks[v])
        queue: deque[str] = deque(def_blocks[v])
        while queue:
            d = queue.popleft()
            for y in df[d]:
                if y not in has_phi and v in live_in[y]:
                    has_phi.add(y)
                    phi_vars[y].append(v)
                    if y not in ever_queued:
                        ever_queued.add(y)
                        queue.append(y)

    # 6. Dominator tree children
    dom_children: dict[str, list[str]] = {b: [] for b in reachable}
    for b in reachable:
        parent = idom[b]
        if parent is not None:
            dom_children[parent].append(b)

    # 7. Rename variables along dominator tree preorder
    used_names: set[str] = set(params)
    counters: dict[str, int] = {}
    stacks: dict[str, list[str]] = {}

    for p in params:
        stacks.setdefault(p, []).append(p)

    def fresh_name(base: str) -> str:
        c = counters.get(base, 0)
        while True:
            cand = f"{base}_{c}"
            c += 1
            if cand not in used_names:
                counters[base] = c
                used_names.add(cand)
                return cand

    phi_dsts: dict[tuple[str, str], str] = {}
    phi_incoming: dict[tuple[str, str], dict[str, str]] = {
        (b, v): {} for b in reachable for v in phi_vars[b]
    }
    renamed_non_phis: dict[str, list[list[Any]]] = {b: [] for b in reachable}
    renamed_terms: dict[str, list[Any]] = {}

    def rename(b: str) -> None:
        pushed: list[str] = []

        for v in phi_vars[b]:
            new_dst = fresh_name(v)
            stacks.setdefault(v, []).append(new_dst)
            pushed.append(v)
            phi_dsts[(b, v)] = new_dst

        new_instrs: list[list[Any]] = []
        for instr in blocks[b]["instrs"]:
            kind = instr[0]
            if kind == "const":
                dst = instr[1]
                new_dst = fresh_name(dst)
                stacks.setdefault(dst, []).append(new_dst)
                pushed.append(dst)
                new_instrs.append(["const", new_dst, instr[2]])
            elif kind == "copy":
                dst, src = instr[1], instr[2]
                new_src = stacks[src][-1]
                new_dst = fresh_name(dst)
                stacks.setdefault(dst, []).append(new_dst)
                pushed.append(dst)
                new_instrs.append(["copy", new_dst, new_src])
            elif kind == "binop":
                dst, op, op_a, op_b = instr[1], instr[2], instr[3], instr[4]
                new_a = stacks[op_a][-1]
                new_b = stacks[op_b][-1]
                new_dst = fresh_name(dst)
                stacks.setdefault(dst, []).append(new_dst)
                pushed.append(dst)
                new_instrs.append(["binop", new_dst, op, new_a, new_b])
            elif kind == "phi":
                # If input already contained phis, treat as def
                dst = instr[1]
                new_dst = fresh_name(dst)
                stacks.setdefault(dst, []).append(new_dst)
                pushed.append(dst)
        renamed_non_phis[b] = new_instrs

        term = blocks[b]["term"]
        if term[0] == "jmp":
            renamed_terms[b] = ["jmp", term[1]]
        elif term[0] == "br":
            renamed_terms[b] = ["br", stacks[term[1]][-1], term[2], term[3]]
        elif term[0] == "ret":
            renamed_terms[b] = ["ret", stacks[term[1]][-1]]

        for s in succs[b]:
            for v in phi_vars[s]:
                phi_incoming[(s, v)][b] = stacks[v][-1]

        for child in dom_children[b]:
            rename(child)

        for v in pushed:
            stacks[v].pop()

    rename(entry)

    # 8. Assemble final SSA CFG
    out_blocks: dict[str, dict[str, Any]] = {}
    for b in reachable:
        b_phis = [
            ["phi", phi_dsts[(b, v)], dict(phi_incoming[(b, v)])]
            for v in phi_vars[b]
        ]
        out_blocks[b] = {
            "instrs": b_phis + renamed_non_phis[b],
            "term": renamed_terms[b],
        }

    return {
        "entry": entry,
        "params": params,
        "blocks": out_blocks,
    }


def optimize_ssa(ssa_cfg: dict) -> dict:
    entry = ssa_cfg["entry"]
    params = list(ssa_cfg["params"])
    reachable = _reachable_rpo(ssa_cfg)
    blocks = ssa_cfg["blocks"]

    TOP = ("TOP",)
    BOT = ("BOT",)

    val: dict[str, tuple[Any, ...]] = {}
    ssa_uses: dict[str, list[tuple[str, int]]] = {}

    def add_use(var: str, loc: tuple[str, int]) -> None:
        ssa_uses.setdefault(var, []).append(loc)

    for p in params:
        val[p] = BOT

    for b in reachable:
        for idx, instr in enumerate(blocks[b]["instrs"]):
            kind = instr[0]
            dst = instr[1]
            val[dst] = TOP
            if kind == "copy":
                add_use(instr[2], (b, idx))
            elif kind == "binop":
                add_use(instr[3], (b, idx))
                add_use(instr[4], (b, idx))
            elif kind == "phi":
                for var in instr[2].values():
                    add_use(var, (b, idx))
        term = blocks[b]["term"]
        if term[0] == "br":
            add_use(term[1], (b, -1))
        elif term[0] == "ret":
            add_use(term[1], (b, -1))

    def meet(v1: tuple[Any, ...], v2: tuple[Any, ...]) -> tuple[Any, ...]:
        if v1 == TOP:
            return v2
        if v2 == TOP:
            return v1
        if v1 == BOT or v2 == BOT:
            return BOT
        if v1[1] == v2[1]:
            return v1
        return BOT

    def eval_binop_lattice(
        op: str, a_val: tuple[Any, ...], b_val: tuple[Any, ...]
    ) -> tuple[Any, ...]:
        if a_val == BOT or b_val == BOT:
            return BOT
        if a_val == TOP or b_val == TOP:
            return TOP
        a, b = a_val[1], b_val[1]
        if op in ("div", "mod") and b == 0:
            return BOT
        return ("CONST", _exec_binop(op, a, b))

    cfg_worklist: deque[tuple[str | None, str]] = deque([(None, entry)])
    ssa_worklist: deque[tuple[str, int]] = deque()
    exec_edges: set[tuple[str | None, str]] = {(None, entry)}
    exec_blocks: set[str] = set()

    def add_edge(u: str, v: str) -> None:
        edge = (u, v)
        if edge not in exec_edges:
            exec_edges.add(edge)
            cfg_worklist.append(edge)

    def update_val(dst: str, new_val: tuple[Any, ...]) -> None:
        if new_val != val[dst]:
            val[dst] = new_val
            for use_loc in ssa_uses.get(dst, ()):
                ssa_worklist.append(use_loc)

    def visit_phi(b: str, idx: int) -> None:
        instr = blocks[b]["instrs"][idx]
        dst = instr[1]
        incoming = instr[2]
        res = TOP
        for pred, var in incoming.items():
            if (pred, b) in exec_edges:
                res = meet(res, val.get(var, TOP))
        update_val(dst, res)

    def visit_instr(b: str, idx: int) -> None:
        instr = blocks[b]["instrs"][idx]
        kind = instr[0]
        if kind == "phi":
            visit_phi(b, idx)
            return
        dst = instr[1]
        if kind == "const":
            update_val(dst, ("CONST", instr[2]))
        elif kind == "copy":
            update_val(dst, val.get(instr[2], TOP))
        elif kind == "binop":
            res = eval_binop_lattice(
                instr[2], val.get(instr[3], TOP), val.get(instr[4], TOP)
            )
            update_val(dst, res)

    def visit_term(b: str) -> None:
        term = blocks[b]["term"]
        kind = term[0]
        if kind == "jmp":
            add_edge(b, term[1])
        elif kind == "br":
            cval = val.get(term[1], TOP)
            if cval == TOP:
                return
            if cval == BOT:
                add_edge(b, term[2])
                add_edge(b, term[3])
            else:
                target = term[2] if cval[1] != 0 else term[3]
                add_edge(b, target)

    # Wegman-Zadeck SCCP fixed-point loop
    while cfg_worklist or ssa_worklist:
        while cfg_worklist:
            _, v = cfg_worklist.popleft()
            first_visit = v not in exec_blocks
            exec_blocks.add(v)
            instrs = blocks[v]["instrs"]
            if first_visit:
                for idx in range(len(instrs)):
                    visit_instr(v, idx)
                visit_term(v)
            else:
                for idx, instr in enumerate(instrs):
                    if instr[0] != "phi":
                        break
                    visit_phi(v, idx)
        while ssa_worklist:
            b, idx = ssa_worklist.popleft()
            if b not in exec_blocks:
                continue
            if idx == -1:
                visit_term(b)
            else:
                visit_instr(b, idx)

    # Rewrite CFG after SCCP
    new_blocks: dict[str, dict[str, Any]] = {}
    for b in reachable:
        if b not in exec_blocks:
            continue
        new_phis: list[list[Any]] = []
        new_non_phis: list[list[Any]] = []
        for instr in blocks[b]["instrs"]:
            kind = instr[0]
            dst = instr[1]
            dval = val.get(dst, TOP)
            if dval[0] == "CONST":
                new_non_phis.append(["const", dst, dval[1]])
            elif kind == "phi":
                new_inc = {
                    p: var
                    for p, var in instr[2].items()
                    if (p, b) in exec_edges
                }
                if len(new_inc) == 1:
                    only_var = next(iter(new_inc.values()))
                    new_non_phis.append(["copy", dst, only_var])
                else:
                    new_phis.append(["phi", dst, new_inc])
            else:
                new_non_phis.append(list(instr))

        term = blocks[b]["term"]
        if term[0] == "br":
            cval = val.get(term[1], TOP)
            if cval[0] == "CONST":
                target = term[2] if cval[1] != 0 else term[3]
                new_term = ["jmp", target]
            else:
                new_term = list(term)
        else:
            new_term = list(term)

        new_blocks[b] = {
            "instrs": new_phis + new_non_phis,
            "term": new_term,
        }

    # Dead Code Elimination (mark-and-sweep)
    def_loc: dict[str, tuple[str, int]] = {}
    for b, blk in new_blocks.items():
        for idx, instr in enumerate(blk["instrs"]):
            def_loc[instr[1]] = (b, idx)

    live_instrs: set[tuple[str, int]] = set()
    dce_queue: deque[tuple[str, int]] = deque()

    def mark_var(v: str) -> None:
        loc = def_loc.get(v)
        if loc is not None and loc not in live_instrs:
            live_instrs.add(loc)
            dce_queue.append(loc)

    for b, blk in new_blocks.items():
        term = blk["term"]
        if term[0] in ("ret", "br"):
            mark_var(term[1])

    while dce_queue:
        b, idx = dce_queue.popleft()
        instr = new_blocks[b]["instrs"][idx]
        kind = instr[0]
        if kind == "copy":
            mark_var(instr[2])
        elif kind == "binop":
            mark_var(instr[3])
            mark_var(instr[4])
        elif kind == "phi":
            for var in instr[2].values():
                mark_var(var)

    for b, blk in new_blocks.items():
        blk["instrs"] = [
            instr
            for idx, instr in enumerate(blk["instrs"])
            if (b, idx) in live_instrs
        ]

    return {
        "entry": entry,
        "params": params,
        "blocks": new_blocks,
    }


def interpret(cfg: dict, env: dict[str, int], max_steps: int = 10000) -> int:
    state: dict[str, int] = dict(env)
    blocks = cfg["blocks"]
    cur = cfg["entry"]
    prev: str | None = None
    steps = 0

    while True:
        block = blocks[cur]
        instrs = block["instrs"]
        i = 0
        n = len(instrs)

        # Parallel phi evaluation at block entry
        phi_updates: dict[str, int] = {}
        while i < n and instrs[i][0] == "phi":
            steps += 1
            if steps > max_steps:
                raise RuntimeError("Execution exceeded max_steps")
            _, dst, incoming = instrs[i]
            phi_updates[dst] = state[incoming[prev]]
            i += 1
        if phi_updates:
            state.update(phi_updates)

        # Sequential non-phi instructions
        while i < n:
            steps += 1
            if steps > max_steps:
                raise RuntimeError("Execution exceeded max_steps")
            instr = instrs[i]
            kind = instr[0]
            if kind == "const":
                state[instr[1]] = instr[2]
            elif kind == "copy":
                state[instr[1]] = state[instr[2]]
            elif kind == "binop":
                state[instr[1]] = _exec_binop(
                    instr[2], state[instr[3]], state[instr[4]]
                )
            else:
                raise ValueError(f"Unexpected instruction: {kind}")
            i += 1

        # Terminator
        steps += 1
        if steps > max_steps:
            raise RuntimeError("Execution exceeded max_steps")
        term = block["term"]
        tkind = term[0]
        if tkind == "jmp":
            prev = cur
            cur = term[1]
        elif tkind == "br":
            prev = cur
            cur = term[2] if state[term[1]] != 0 else term[3]
        elif tkind == "ret":
            return int(state[term[1]])
        else:
            raise ValueError(f"Unknown terminator: {tkind}")
