from __future__ import annotations
from collections import deque


def _get_succs(term: list) -> list[str]:
    op = term[0]
    if op == "jmp":
        return [term[1]]
    if op == "br":
        return [term[2], term[3]]
    if op == "ret":
        return []
    raise ValueError(f"Unknown terminator: {term}")


def _reachable_blocks(cfg: dict) -> list[str]:
    entry = cfg["entry"]
    blocks = cfg["blocks"]
    visited: set[str] = set()
    order: list[str] = []
    queue = deque([entry])
    visited.add(entry)
    while queue:
        b = queue.popleft()
        order.append(b)
        for s in _get_succs(blocks[b]["term"]):
            if s not in visited:
                visited.add(s)
                queue.append(s)
    return order


def _compute_preds(cfg: dict, reachable: list[str]) -> dict[str, set[str]]:
    reach_set = set(reachable)
    preds: dict[str, set[str]] = {b: set() for b in reachable}
    blocks = cfg["blocks"]
    for b in reachable:
        for s in _get_succs(blocks[b]["term"]):
            if s in reach_set:
                preds[s].add(b)
    return preds


def _rpo(cfg: dict, reachable: list[str]) -> list[str]:
    reach_set = set(reachable)
    visited: set[str] = set()
    postorder: list[str] = []
    blocks = cfg["blocks"]

    def dfs(u: str) -> None:
        visited.add(u)
        for v in _get_succs(blocks[u]["term"]):
            if v in reach_set and v not in visited:
                dfs(v)
        postorder.append(u)

    dfs(cfg["entry"])
    postorder.reverse()
    return postorder


def compute_dominators(cfg: dict) -> dict[str, set[str]]:
    reachable = _reachable_blocks(cfg)
    entry = cfg["entry"]
    preds = _compute_preds(cfg, reachable)
    rpo_order = _rpo(cfg, reachable)

    all_nodes = set(reachable)
    dom: dict[str, set[str]] = {
        b: ({entry} if b == entry else set(all_nodes)) for b in reachable
    }

    changed = True
    while changed:
        changed = False
        for b in rpo_order:
            if b == entry:
                continue
            p_list = preds[b]
            if not p_list:
                new_dom = {b}
            else:
                it = iter(p_list)
                inter = set(dom[next(it)])
                for p in it:
                    inter &= dom[p]
                new_dom = {b} | inter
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
        strict_doms = dset - {b}
        idom[b] = max(strict_doms, key=lambda d: len(dom[d]))
    return idom


def compute_dominance_frontiers(cfg: dict) -> dict[str, set[str]]:
    reachable = _reachable_blocks(cfg)
    preds = _compute_preds(cfg, reachable)
    dom = compute_dominators(cfg)
    df: dict[str, set[str]] = {b: set() for b in reachable}

    for y in reachable:
        strict_dom_y = dom[y] - {y}
        for p in preds[y]:
            for b in dom[p]:
                if b not in strict_dom_y:
                    df[b].add(y)

    return df


def _copy_instr(instr: list) -> list:
    if instr[0] == "phi":
        return ["phi", instr[1], dict(instr[2])]
    return list(instr)


def to_ssa(cfg: dict) -> dict:
    reachable = _reachable_blocks(cfg)
    reach_set = set(reachable)
    old_entry = cfg["entry"]
    params = list(cfg.get("params", []))

    new_blocks: dict[str, dict] = {}
    for b in reachable:
        blk = cfg["blocks"][b]
        new_blocks[b] = {
            "instrs": [_copy_instr(ins) for ins in blk["instrs"]],
            "term": list(blk["term"]),
        }

    # If entry has any incoming edge from reachable blocks, insert a pre-entry block
    has_entry_pred = any(
        old_entry in _get_succs(new_blocks[b]["term"]) for b in reachable
    )
    if has_entry_pred:
        pre_entry = "__entry__"
        idx = 0
        while pre_entry in new_blocks:
            pre_entry = f"__entry_{idx}__"
            idx += 1
        new_blocks[pre_entry] = {
            "instrs": [],
            "term": ["jmp", old_entry],
        }
        entry = pre_entry
        reachable = [entry] + reachable
        reach_set.add(entry)
    else:
        entry = old_entry

    new_cfg = {
        "entry": entry,
        "params": params,
        "blocks": new_blocks,
    }

    preds = _compute_preds(new_cfg, reachable)
    succs = {b: list(dict.fromkeys(_get_succs(new_blocks[b]["term"]))) for b in reachable}
    idom = compute_idom(new_cfg)
    df = compute_dominance_frontiers(new_cfg)

    dom_children: dict[str, list[str]] = {b: [] for b in reachable}
    for b, parent in idom.items():
        if parent is not None:
            dom_children[parent].append(b)

    # Liveness analysis for Pruned SSA
    use_map: dict[str, set[str]] = {b: set() for b in reachable}
    def_map: dict[str, set[str]] = {b: set() for b in reachable}
    var_defs: dict[str, set[str]] = {p: {entry} for p in params}

    for b in reachable:
        u = use_map[b]
        d = def_map[b]
        for ins in new_blocks[b]["instrs"]:
            op = ins[0]
            if op == "const":
                dst = ins[1]
                d.add(dst)
                var_defs.setdefault(dst, set()).add(b)
            elif op == "copy":
                dst, src = ins[1], ins[2]
                if src not in d:
                    u.add(src)
                d.add(dst)
                var_defs.setdefault(dst, set()).add(b)
            elif op == "binop":
                dst, _, a, bv = ins[1], ins[2], ins[3], ins[4]
                if a not in d:
                    u.add(a)
                if bv not in d:
                    u.add(bv)
                d.add(dst)
                var_defs.setdefault(dst, set()).add(b)
            elif op == "phi":
                dst, inc = ins[1], ins[2]
                for v in inc.values():
                    if v not in d:
                        u.add(v)
                d.add(dst)
                var_defs.setdefault(dst, set()).add(b)
        term = new_blocks[b]["term"]
        if term[0] in ("br", "ret"):
            v = term[1]
            if v not in d:
                u.add(v)

    live_in: dict[str, set[str]] = {b: set() for b in reachable}
    live_out: dict[str, set[str]] = {b: set() for b in reachable}
    changed = True
    while changed:
        changed = False
        for b in reversed(reachable):
            out_s: set[str] = set()
            for s in succs[b]:
                out_s |= live_in[s]
            in_s = use_map[b] | (out_s - def_map[b])
            if out_s != live_out[b] or in_s != live_in[b]:
                live_out[b] = out_s
                live_in[b] = in_s
                changed = True

    # Insert phi nodes at iterated dominance frontiers where variable is live_in
    phis: dict[str, list[list]] = {b: [] for b in reachable}
    for v, def_blocks in var_defs.items():
        worklist = list(def_blocks)
        ever_on_worklist = set(def_blocks)
        has_phi: set[str] = set()
        while worklist:
            x = worklist.pop()
            for y in df[x]:
                if y not in has_phi:
                    if v in live_in[y]:
                        phis[y].append(["phi", v, {p: v for p in preds[y]}])
                        has_phi.add(y)
                        if y not in ever_on_worklist:
                            ever_on_worklist.add(y)
                            worklist.append(y)

    for b in reachable:
        if phis[b]:
            new_blocks[b]["instrs"] = phis[b] + new_blocks[b]["instrs"]

    # Variable renaming along dominator tree
    reserved = set(params)
    counter = 0

    def fresh_name() -> str:
        nonlocal counter
        while True:
            name = f"v_{counter}"
            counter += 1
            if name not in reserved:
                reserved.add(name)
                return name

    stacks: dict[str, list[str]] = {p: [p] for p in params}

    def rename(b: str) -> None:
        pushed: list[str] = []
        instrs = new_blocks[b]["instrs"]
        for ins in instrs:
            op = ins[0]
            if op == "phi":
                orig = ins[1]
                new_v = fresh_name()
                ins[1] = new_v
                stacks.setdefault(orig, []).append(new_v)
                pushed.append(orig)
            else:
                if op == "copy":
                    ins[2] = stacks[ins[2]][-1]
                elif op == "binop":
                    ins[3] = stacks[ins[3]][-1]
                    ins[4] = stacks[ins[4]][-1]
                orig = ins[1]
                new_v = fresh_name()
                ins[1] = new_v
                stacks.setdefault(orig, []).append(new_v)
                pushed.append(orig)

        term = new_blocks[b]["term"]
        if term[0] in ("br", "ret"):
            term[1] = stacks[term[1]][-1]

        for s in succs[b]:
            for ins in new_blocks[s]["instrs"]:
                if ins[0] != "phi":
                    break
                orig_in = ins[2][b]
                ins[2][b] = stacks[orig_in][-1]

        for child in dom_children[b]:
            rename(child)

        for orig in pushed:
            stacks[orig].pop()

    rename(entry)
    return new_cfg


_TOP = ("TOP",)
_BOT = ("BOT",)


def _meet(a: tuple, b: tuple) -> tuple:
    if a is _TOP or a == _TOP:
        return b
    if b is _TOP or b == _TOP:
        return a
    if a == _BOT or b == _BOT:
        return _BOT
    if a == b:
        return a
    return _BOT


def _eval_binop(op: str, a_val: tuple, b_val: tuple) -> tuple:
    if a_val == _TOP or b_val == _TOP:
        return _TOP
    if a_val == _BOT or b_val == _BOT:
        return _BOT
    a = a_val[1]
    b = b_val[1]
    if op == "add":
        return ("CONST", a + b)
    if op == "sub":
        return ("CONST", a - b)
    if op == "mul":
        return ("CONST", a * b)
    if op == "div":
        if b == 0:
            return _BOT
        return ("CONST", a // b)
    if op == "mod":
        if b == 0:
            return _BOT
        return ("CONST", a % b)
    if op == "eq":
        return ("CONST", 1 if a == b else 0)
    if op == "lt":
        return ("CONST", 1 if a < b else 0)
    if op == "gt":
        return ("CONST", 1 if a > b else 0)
    if op == "and":
        return ("CONST", 1 if (a != 0 and b != 0) else 0)
    if op == "or":
        return ("CONST", 1 if (a != 0 or b != 0) else 0)
    raise ValueError(f"Unknown binop: {op}")


def optimize_ssa(ssa_cfg: dict) -> dict:
    entry = ssa_cfg["entry"]
    params = list(ssa_cfg.get("params", []))
    blocks = {
        b: {
            "instrs": [_copy_instr(ins) for ins in blk["instrs"]],
            "term": list(blk["term"]),
        }
        for b, blk in ssa_cfg["blocks"].items()
    }

    # Build def-use chains
    uses: dict[str, list[tuple[str, int | str]]] = {}
    val: dict[str, tuple] = {p: _BOT for p in params}

    for b, blk in blocks.items():
        for idx, ins in enumerate(blk["instrs"]):
            op = ins[0]
            val.setdefault(ins[1], _TOP)
            if op == "copy":
                uses.setdefault(ins[2], []).append((b, idx))
            elif op == "binop":
                uses.setdefault(ins[3], []).append((b, idx))
                uses.setdefault(ins[4], []).append((b, idx))
            elif op == "phi":
                for v in ins[2].values():
                    uses.setdefault(v, []).append((b, idx))
        term = blk["term"]
        if term[0] == "br":
            uses.setdefault(term[1], []).append((b, "term"))

    exec_blocks: set[str] = set()
    exec_edges: set[tuple[str | None, str]] = set()
    cfg_worklist: deque[tuple[str | None, str]] = deque([(None, entry)])
    ssa_worklist: deque[tuple[str, int | str]] = deque()

    def eval_instr(b: str, idx: int) -> None:
        ins = blocks[b]["instrs"][idx]
        op = ins[0]
        dst = ins[1]
        old_v = val[dst]
        if op == "const":
            new_v = ("CONST", ins[2])
        elif op == "copy":
            new_v = val.get(ins[2], _TOP)
        elif op == "binop":
            new_v = _eval_binop(ins[2], val.get(ins[3], _TOP), val.get(ins[4], _TOP))
        elif op == "phi":
            new_v = _TOP
            for pred, var in ins[2].items():
                if (pred, b) in exec_edges:
                    new_v = _meet(new_v, val.get(var, _TOP))
        else:
            new_v = _BOT

        if new_v != old_v:
            val[dst] = new_v
            for u in uses.get(dst, ()):
                ssa_worklist.append(u)

    def eval_term(b: str) -> None:
        term = blocks[b]["term"]
        op = term[0]
        if op == "jmp":
            edge = (b, term[1])
            if edge not in exec_edges:
                cfg_worklist.append(edge)
        elif op == "br":
            c = val.get(term[1], _TOP)
            if c == _TOP:
                return
            if c == _BOT:
                for target in (term[2], term[3]):
                    edge = (b, target)
                    if edge not in exec_edges:
                        cfg_worklist.append(edge)
            else:
                target = term[2] if c[1] != 0 else term[3]
                edge = (b, target)
                if edge not in exec_edges:
                    cfg_worklist.append(edge)

    while cfg_worklist or ssa_worklist:
        while cfg_worklist:
            edge = cfg_worklist.popleft()
            if edge in exec_edges:
                continue
            exec_edges.add(edge)
            b = edge[1]
            first_visit = b not in exec_blocks
            exec_blocks.add(b)
            instrs = blocks[b]["instrs"]
            for idx, ins in enumerate(instrs):
                if ins[0] == "phi" or first_visit:
                    eval_instr(b, idx)
            if first_visit:
                eval_term(b)

        while ssa_worklist:
            b, item = ssa_worklist.popleft()
            if b not in exec_blocks:
                continue
            if item == "term":
                eval_term(b)
            else:
                eval_instr(b, item)

    # Rewrite CFG based on SCCP results
    opt_blocks: dict[str, dict] = {}
    for b in exec_blocks:
        blk = blocks[b]
        term = list(blk["term"])
        if term[0] == "br":
            c = val.get(term[1], _TOP)
            if c != _BOT and c != _TOP:
                target = term[2] if c[1] != 0 else term[3]
                term = ["jmp", target]

        new_phis: list[list] = []
        new_others: list[list] = []
        for ins in blk["instrs"]:
            dst = ins[1]
            v = val.get(dst, _TOP)
            if v != _BOT and v != _TOP:
                new_others.append(["const", dst, v[1]])
            elif ins[0] == "phi":
                filtered = {
                    p: var for p, var in ins[2].items() if (p, b) in exec_edges
                }
                if len(filtered) == 1:
                    new_others.append(["copy", dst, next(iter(filtered.values()))])
                else:
                    new_phis.append(["phi", dst, filtered])
            else:
                new_others.append(ins)

        opt_blocks[b] = {
            "instrs": new_phis + new_others,
            "term": term,
        }

    # Dead Code Elimination (Mark-and-Sweep)
    def_loc: dict[str, tuple[str, int]] = {}
    for b, blk in opt_blocks.items():
        for idx, ins in enumerate(blk["instrs"]):
            def_loc[ins[1]] = (b, idx)

    live_instrs: set[tuple[str, int]] = set()
    dce_worklist: deque[str] = deque()

    for b, blk in opt_blocks.items():
        term = blk["term"]
        if term[0] in ("br", "ret"):
            dce_worklist.append(term[1])

    while dce_worklist:
        var = dce_worklist.popleft()
        loc = def_loc.get(var)
        if loc is None or loc in live_instrs:
            continue
        live_instrs.add(loc)
        ins = opt_blocks[loc[0]]["instrs"][loc[1]]
        op = ins[0]
        if op == "copy":
            dce_worklist.append(ins[2])
        elif op == "binop":
            dce_worklist.append(ins[3])
            dce_worklist.append(ins[4])
        elif op == "phi":
            for v in ins[2].values():
                dce_worklist.append(v)

    for b, blk in opt_blocks.items():
        blk["instrs"] = [
            ins for idx, ins in enumerate(blk["instrs"]) if (b, idx) in live_instrs
        ]

    return {
        "entry": entry,
        "params": params,
        "blocks": opt_blocks,
    }


def interpret(cfg: dict, env: dict[str, int], max_steps: int = 10000) -> int:
    local_env: dict[str, int] = dict(env)
    blocks = cfg["blocks"]
    curr = cfg["entry"]
    prev: str | None = None
    steps = 0

    def step() -> None:
        nonlocal steps
        steps += 1
        if steps > max_steps:
            raise RuntimeError(f"Execution exceeded max_steps ({max_steps})")

    while True:
        blk = blocks[curr]
        instrs = blk["instrs"]

        # Parallel phi evaluation
        idx = 0
        n = len(instrs)
        if n > 0 and instrs[0][0] == "phi":
            phi_updates: dict[str, int] = {}
            while idx < n and instrs[idx][0] == "phi":
                step()
                ins = instrs[idx]
                phi_updates[ins[1]] = local_env[ins[2][prev]]
                idx += 1
            local_env.update(phi_updates)

        # Sequential non-phi instructions
        while idx < n:
            step()
            ins = instrs[idx]
            op = ins[0]
            if op == "const":
                local_env[ins[1]] = ins[2]
            elif op == "copy":
                local_env[ins[1]] = local_env[ins[2]]
            elif op == "binop":
                bop = ins[2]
                a = local_env[ins[3]]
                b = local_env[ins[4]]
                if bop == "add":
                    res = a + b
                elif bop == "sub":
                    res = a - b
                elif bop == "mul":
                    res = a * b
                elif bop == "div":
                    res = a // b
                elif bop == "mod":
                    res = a % b
                elif bop == "eq":
                    res = 1 if a == b else 0
                elif bop == "lt":
                    res = 1 if a < b else 0
                elif bop == "gt":
                    res = 1 if a > b else 0
                elif bop == "and":
                    res = 1 if (a != 0 and b != 0) else 0
                elif bop == "or":
                    res = 1 if (a != 0 or b != 0) else 0
                else:
                    raise ValueError(f"Unknown binop: {bop}")
                local_env[ins[1]] = res
            else:
                raise ValueError(f"Unknown instruction: {ins}")
            idx += 1

        # Terminator
        step()
        term = blk["term"]
        top = term[0]
        if top == "jmp":
            prev = curr
            curr = term[1]
        elif top == "br":
            prev = curr
            curr = term[2] if local_env[term[1]] != 0 else term[3]
        elif top == "ret":
            return int(local_env[term[1]])
        else:
            raise ValueError(f"Unknown terminator: {term}")
