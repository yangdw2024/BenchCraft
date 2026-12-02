from __future__ import annotations

from collections import deque
from typing import Any


def _clone_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    new_blocks: dict[str, dict[str, Any]] = {}
    for b, bdata in cfg["blocks"].items():
        new_instrs: list[list[Any]] = []
        for ins in bdata["instrs"]:
            if ins[0] == "phi":
                new_instrs.append(["phi", ins[1], dict(ins[2])])
            else:
                new_instrs.append(list(ins))
        new_blocks[b] = {
            "instrs": new_instrs,
            "term": list(bdata["term"]),
        }
    return {
        "entry": cfg["entry"],
        "params": list(cfg.get("params", [])),
        "blocks": new_blocks,
    }


def _term_succs(term: list[Any]) -> list[str]:
    op = term[0]
    if op == "jmp":
        return [term[1]]
    if op == "br":
        if term[2] == term[3]:
            return [term[2]]
        return [term[2], term[3]]
    if op == "ret":
        return []
    raise ValueError(f"Unknown terminator: {term}")


def _reachable_graph(
    cfg: dict[str, Any],
) -> tuple[list[str], dict[str, list[str]], dict[str, list[str]]]:
    entry = cfg["entry"]
    blocks = cfg["blocks"]

    visited: set[str] = set()
    postorder: list[str] = []

    def dfs(u: str) -> None:
        visited.add(u)
        for v in _term_succs(blocks[u]["term"]):
            if v in blocks and v not in visited:
                dfs(v)
        postorder.append(u)

    if entry in blocks:
        dfs(entry)

    rpo = list(reversed(postorder))
    succs: dict[str, list[str]] = {b: [] for b in rpo}
    preds: dict[str, list[str]] = {b: [] for b in rpo}
    for b in rpo:
        for s in _term_succs(blocks[b]["term"]):
            if s in visited:
                succs[b].append(s)
                preds[s].append(b)
    return rpo, preds, succs


def compute_dominators(cfg: dict) -> dict[str, set[str]]:
    rpo, preds, _ = _reachable_graph(cfg)
    if not rpo:
        return {}
    entry = cfg["entry"]
    all_nodes = set(rpo)
    dom: dict[str, set[str]] = {
        b: ({entry} if b == entry else set(all_nodes)) for b in rpo
    }

    changed = True
    while changed:
        changed = False
        for b in rpo:
            if b == entry:
                continue
            ps = preds[b]
            if ps:
                it = iter(ps)
                new_dom = set(dom[next(it)])
                for p in it:
                    new_dom &= dom[p]
            else:
                new_dom = set()
            new_dom.add(b)
            if new_dom != dom[b]:
                dom[b] = new_dom
                changed = True
    return dom


def compute_idom(cfg: dict) -> dict[str, str | None]:
    dom = compute_dominators(cfg)
    if not dom:
        return {}
    entry = cfg["entry"]
    idom: dict[str, str | None] = {}
    for b, dset in dom.items():
        if b == entry:
            idom[b] = None
            continue
        strict_doms = dset - {b}
        # Unique immediate dominator d in strict_doms has len(dom[d]) == len(strict_doms)
        target_len = len(strict_doms)
        chosen: str | None = None
        for d in strict_doms:
            if len(dom[d]) == target_len:
                chosen = d
                break
        idom[b] = chosen
    return idom


def compute_dominance_frontiers(cfg: dict) -> dict[str, set[str]]:
    rpo, preds, _ = _reachable_graph(cfg)
    dom = compute_dominators(cfg)
    df: dict[str, set[str]] = {b: set() for b in rpo}
    for y in rpo:
        strict_dom_y = dom[y] - {y}
        for p in preds[y]:
            for b in dom[p]:
                if b not in strict_dom_y:
                    df[b].add(y)
    return df


def _prune_unreachable(cfg: dict[str, Any]) -> None:
    rpo, _, _ = _reachable_graph(cfg)
    reachable = set(rpo)
    blocks = cfg["blocks"]
    for b in list(blocks.keys()):
        if b not in reachable:
            del blocks[b]
    for b in rpo:
        for ins in blocks[b]["instrs"]:
            if ins[0] == "phi":
                inc = ins[2]
                for pred in list(inc.keys()):
                    if pred not in reachable:
                        del inc[pred]


def _fresh_block_name(existing: set[str], base: str = "entry_pre") -> str:
    if base not in existing:
        return base
    idx = 0
    while f"{base}_{idx}" in existing:
        idx += 1
    return f"{base}_{idx}"


def _instr_uses_and_def(ins: list[Any]) -> tuple[list[str], str | None]:
    op = ins[0]
    if op == "const":
        return [], ins[1]
    if op == "copy":
        return [ins[2]], ins[1]
    if op == "binop":
        return [ins[3], ins[4]], ins[1]
    if op == "phi":
        return list(ins[2].values()), ins[1]
    raise ValueError(f"Unknown instruction: {ins}")


def _term_uses(term: list[Any]) -> list[str]:
    op = term[0]
    if op == "jmp":
        return []
    if op == "br":
        return [term[1]]
    if op == "ret":
        return [term[1]]
    raise ValueError(f"Unknown terminator: {term}")


def _lower_existing_phis_if_any(
    cfg: dict[str, Any],
    preds: dict[str, list[str]],
) -> tuple[list[str], dict[str, list[str]], dict[str, list[str]]]:
    """If input CFG already contains phi instructions, lower them or handle them directly.
    Instead of destructive lowering, we only need liveness and renaming to understand phis properly!
    """
    return _reachable_graph(cfg)


def _compute_live_in(
    cfg: dict[str, Any],
    rpo: list[str],
    succs: dict[str, list[str]],
) -> dict[str, set[str]]:
    """Compute variable live-in sets at block entry (before phi / normal instructions).
    Correctly handles both non-SSA CFGs and CFGs that already contain phi nodes:
    - A phi in block B defines dst at block entry, and uses incoming[P] at the end of pred P!
    """
    blocks = cfg["blocks"]
    ue_var: dict[str, set[str]] = {b: set() for b in rpo}
    var_kill: dict[str, set[str]] = {b: set() for b in rpo}
    phi_defs: dict[str, set[str]] = {b: set() for b in rpo}
    phi_edge_uses: dict[tuple[str, str], set[str]] = {}

    for b in rpo:
        killed: set[str] = set()
        upward: set[str] = set()
        for ins in blocks[b]["instrs"]:
            if ins[0] == "phi":
                dst = ins[1]
                phi_defs[b].add(dst)
                killed.add(dst)
                for p, v in ins[2].items():
                    phi_edge_uses.setdefault((p, b), set()).add(v)
            else:
                uses, d = _instr_uses_and_def(ins)
                for u in uses:
                    if u not in killed:
                        upward.add(u)
                if d is not None:
                    killed.add(d)
        for u in _term_uses(blocks[b]["term"]):
            if u not in killed:
                upward.add(u)
        ue_var[b] = upward
        var_kill[b] = killed

    live_in: dict[str, set[str]] = {b: set() for b in rpo}
    live_out: dict[str, set[str]] = {b: set() for b in rpo}

    po = list(reversed(rpo))
    changed = True
    while changed:
        changed = False
        for b in po:
            new_out: set[str] = set()
            for s in succs[b]:
                # Live across edge (b -> s): (live_in[s] - phi_defs[s]) | phi_edge_uses[(b, s)]
                new_out |= (live_in[s] - phi_defs[s]) | phi_edge_uses.get((b, s), set())
            new_in = ue_var[b] | (new_out - var_kill[b])
            if new_out != live_out[b] or new_in != live_in[b]:
                live_out[b] = new_out
                live_in[b] = new_in
                changed = True

    return live_in


def to_ssa(cfg: dict) -> dict:
    work = _clone_cfg(cfg)
    _prune_unreachable(work)

    rpo, preds, succs = _reachable_graph(work)
    if not rpo:
        return work

    entry = work["entry"]
    # If entry has incoming edges from reachable blocks, insert a fresh pre-entry block
    if preds[entry]:
        pre_entry = _fresh_block_name(set(work["blocks"].keys()), "entry_pre")
        work["blocks"][pre_entry] = {
            "instrs": [],
            "term": ["jmp", entry],
        }
        work["entry"] = pre_entry
        entry = pre_entry
        rpo, preds, succs = _reachable_graph(work)

    idom = compute_idom(work)
    df = compute_dominance_frontiers(work)
    live_in = _compute_live_in(work, rpo, succs)

    # Collect all variable names (to avoid any name collision) and def blocks per variable
    params: list[str] = list(work.get("params", []))
    all_vars: set[str] = set(params)
    def_blocks: dict[str, set[str]] = {p: {entry} for p in params}

    for b in rpo:
        for ins in work["blocks"][b]["instrs"]:
            uses, d = _instr_uses_and_def(ins)
            all_vars.update(uses)
            if d is not None:
                all_vars.add(d)
                def_blocks.setdefault(d, set()).add(b)
        for u in _term_uses(work["blocks"][b]["term"]):
            all_vars.add(u)

    # Place Pruned Minimal SSA phi nodes: only in DF+(Defs(v)) where v is live_in at block entry
    # Track existing phis if input already had phis for a variable in block b
    inserted_phis: dict[str, list[str]] = {b: [] for b in rpo}
    existing_phi_vars: dict[str, set[str]] = {
        b: {ins[1] for ins in work["blocks"][b]["instrs"] if ins[0] == "phi"}
        for b in rpo
    }

    # Deterministic iteration over variables
    for var in sorted(def_blocks.keys()):
        dblocks = def_blocks[var]
        has_phi: set[str] = set(b for b in rpo if var in existing_phi_vars[b])
        worklist: deque[str] = deque(sorted(dblocks))
        in_worklist: set[str] = set(dblocks)

        while worklist:
            x = worklist.popleft()
            for y in sorted(df[x]):
                if y not in has_phi and var in live_in[y]:
                    has_phi.add(y)
                    inserted_phis[y].append(var)
                    if y not in in_worklist:
                        in_worklist.add(y)
                        worklist.append(y)

    # Prepend newly inserted phis (represented with marker ["_new_phi", orig_var, {}])
    for b in rpo:
        if inserted_phis[b]:
            new_phi_instrs = [["phi", v, {p: v for p in preds[b]}] for v in inserted_phis[b]]
            work["blocks"][b]["instrs"] = new_phi_instrs + work["blocks"][b]["instrs"]

    # Build dominator tree children in RPO order for deterministic preorder traversal
    rpo_index = {b: i for i, b in enumerate(rpo)}
    dom_children: dict[str, list[str]] = {b: [] for b in rpo}
    for b in rpo:
        parent = idom[b]
        if parent is not None:
            dom_children[parent].append(b)
    for b in rpo:
        dom_children[b].sort(key=lambda x: rpo_index[x])

    used_names: set[str] = set(all_vars)
    counters: dict[str, int] = {}

    def fresh_ssa_name(base: str) -> str:
        idx = counters.get(base, 0)
        while True:
            cand = f"{base}_{idx}"
            idx += 1
            if cand not in used_names:
                counters[base] = idx
                used_names.add(cand)
                return cand

    # Stacks of active SSA definitions per original variable
    stacks: dict[str, list[str]] = {v: [] for v in all_vars}
    for p in params:
        stacks[p].append(p)

    # In case an uninitialized variable is referenced along some path (though valid IR defines before use),
    # create a single entry-level zero const on demand only if needed.
    undef_consts: dict[str, str] = {}

    def current_name(var: str) -> str:
        st = stacks.setdefault(var, [])
        if st:
            return st[-1]
        if var not in undef_consts:
            cname = fresh_ssa_name(f"{var}_undef")
            undef_consts[var] = cname
        return undef_consts[var]

    # Store original incoming var maps for phis before renaming mutates them
    orig_phi_incoming: dict[tuple[str, int], dict[str, str]] = {}
    for b in rpo:
        for idx, ins in enumerate(work["blocks"][b]["instrs"]):
            if ins[0] == "phi":
                orig_phi_incoming[(b, idx)] = dict(ins[2])
                ins[2] = {}

    def rename_block(b: str) -> None:
        pushed: list[str] = []
        instrs = work["blocks"][b]["instrs"]

        # 1. Rename LHS of all phi instructions in b first
        for ins in instrs:
            if ins[0] != "phi":
                break
            orig_dst = ins[1]
            new_dst = fresh_ssa_name(orig_dst)
            ins[1] = new_dst
            stacks.setdefault(orig_dst, []).append(new_dst)
            pushed.append(orig_dst)

        # 2. Rename non-phi instructions sequentially
        for ins in instrs:
            op = ins[0]
            if op == "phi":
                continue
            if op == "const":
                orig_dst = ins[1]
                new_dst = fresh_ssa_name(orig_dst)
                ins[1] = new_dst
                stacks.setdefault(orig_dst, []).append(new_dst)
                pushed.append(orig_dst)
            elif op == "copy":
                ins[2] = current_name(ins[2])
                orig_dst = ins[1]
                new_dst = fresh_ssa_name(orig_dst)
                ins[1] = new_dst
                stacks.setdefault(orig_dst, []).append(new_dst)
                pushed.append(orig_dst)
            elif op == "binop":
                ins[3] = current_name(ins[3])
                ins[4] = current_name(ins[4])
                orig_dst = ins[1]
                new_dst = fresh_ssa_name(orig_dst)
                ins[1] = new_dst
                stacks.setdefault(orig_dst, []).append(new_dst)
                pushed.append(orig_dst)
            else:
                raise ValueError(f"Unknown instruction: {ins}")

        # 3. Rename terminator uses
        term = work["blocks"][b]["term"]
        if term[0] == "br":
            term[1] = current_name(term[1])
        elif term[0] == "ret":
            term[1] = current_name(term[1])

        # 4. Fill phi incoming operands in CFG successors of b
        for s in succs[b]:
            s_instrs = work["blocks"][s]["instrs"]
            for idx, sins in enumerate(s_instrs):
                if sins[0] != "phi":
                    break
                orig_inc = orig_phi_incoming[(s, idx)]
                if b in orig_inc:
                    sins[2][b] = current_name(orig_inc[b])

        # 5. Recurse on dominator tree children
        for child in dom_children[b]:
            rename_block(child)

        # 6. Pop definitions introduced in b
        for orig_var in reversed(pushed):
            stacks[orig_var].pop()

    rename_block(entry)

    # If any uninitialized variable existed in input, define its 0 constant at entry after phis
    if undef_consts:
        entry_instrs = work["blocks"][entry]["instrs"]
        phi_end = 0
        while phi_end < len(entry_instrs) and entry_instrs[phi_end][0] == "phi":
            phi_end += 1
        init_instrs = [["const", cname, 0] for _, cname in sorted(undef_consts.items())]
        work["blocks"][entry]["instrs"] = (
            entry_instrs[:phi_end] + init_instrs + entry_instrs[phi_end:]
        )

    return work


def _eval_binop(op: str, a: int, b: int) -> int:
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


# SCCP Lattice:
# _TOP: undiscovered / undefined
# int: constant value
# _BOT: overdefined / non-constant
_TOP = object()
_BOT = object()


def _lattice_meet(v1: Any, v2: Any) -> Any:
    if v1 is _TOP:
        return v2
    if v2 is _TOP:
        return v1
    if v1 is _BOT or v2 is _BOT:
        return _BOT
    if v1 == v2:
        return v1
    return _BOT


def _eval_sccp_binop(op: str, va: Any, vb: Any) -> Any:
    # Handle short-circuiting or strict Wegman-Zadeck evaluation safely:
    # Note: for div/mod by constant 0, specification explicitly requires returning _BOT (never raising).
    if va is _BOT or vb is _BOT:
        if op in ("div", "mod") and vb == 0:
            return _BOT
        # Standard Wegman-Zadeck: if either operand is BOT, result is BOT
        # (unless we want constant annihilators, wait: if one operand might trap or be arbitrary, BOT is standard & safe)
        return _BOT
    if va is _TOP or vb is _TOP:
        return _TOP
    # Both va and vb are int constants
    if op in ("div", "mod") and vb == 0:
        return _BOT
    return _eval_binop(op, int(va), int(vb))


def optimize_ssa(ssa_cfg: dict) -> dict:
    work = _clone_cfg(ssa_cfg)
    _prune_unreachable(work)
    if not work["blocks"]:
        return work

    entry = work["entry"]
    blocks = work["blocks"]
    params: list[str] = list(work.get("params", []))

    # Build SSA use lists: var -> list of (block_name, instr_or_term_ref)
    # Represent consumer as ("instr", block, idx) or ("term", block, -1)
    ssa_uses: dict[str, list[tuple[str, str, int]]] = {}
    lattice: dict[str, Any] = {}

    for p in params:
        lattice[p] = _BOT
        ssa_uses.setdefault(p, [])

    for b, bdata in blocks.items():
        for idx, ins in enumerate(bdata["instrs"]):
            uses, dst = _instr_uses_and_def(ins)
            if dst is not None and dst not in lattice:
                lattice[dst] = _TOP
            if dst is not None:
                ssa_uses.setdefault(dst, [])
            for u in uses:
                lattice.setdefault(u, _TOP)
                ssa_uses.setdefault(u, []).append(("instr", b, idx))
        term = bdata["term"]
        for u in _term_uses(term):
            lattice.setdefault(u, _TOP)
            ssa_uses.setdefault(u, []).append(("term", b, -1))

    exec_blocks: set[str] = set()
    exec_edges: set[tuple[str, str]] = set()
    cfg_worklist: deque[tuple[str | None, str]] = deque([(None, entry)])
    ssa_worklist: deque[tuple[str, str, int]] = deque()

    def mark_edge(src: str | None, dst: str) -> None:
        if dst not in blocks:
            return
        if src is not None:
            if (src, dst) in exec_edges:
                return
            exec_edges.add((src, dst))
        cfg_worklist.append((src, dst))

    def update_val(var: str, new_val: Any) -> None:
        old_val = lattice.get(var, _TOP)
        if old_val is new_val or (
            old_val is not _TOP
            and old_val is not _BOT
            and new_val is not _TOP
            and new_val is not _BOT
            and old_val == new_val
        ):
            return
        lattice[var] = new_val
        for user in ssa_uses.get(var, ()):
            ssa_worklist.append(user)

    def eval_phi(b: str, ins: list[Any]) -> None:
        dst = ins[1]
        inc: dict[str, str] = ins[2]
        acc: Any = _TOP
        for pred, var in inc.items():
            if (pred, b) in exec_edges:
                acc = _lattice_meet(acc, lattice.get(var, _TOP))
                if acc is _BOT:
                    break
        update_val(dst, acc)

    def eval_instr(b: str, ins: list[Any]) -> None:
        op = ins[0]
        if op == "phi":
            eval_phi(b, ins)
        elif op == "const":
            update_val(ins[1], int(ins[2]))
        elif op == "copy":
            update_val(ins[1], lattice.get(ins[2], _TOP))
        elif op == "binop":
            va = lattice.get(ins[3], _TOP)
            vb = lattice.get(ins[4], _TOP)
            update_val(ins[1], _eval_sccp_binop(ins[2], va, vb))
        else:
            raise ValueError(f"Unknown instruction: {ins}")

    def eval_term(b: str, term: list[Any]) -> None:
        op = term[0]
        if op == "jmp":
            mark_edge(b, term[1])
        elif op == "br":
            cval = lattice.get(term[1], _TOP)
            if cval is _TOP:
                return
            if cval is _BOT:
                mark_edge(b, term[2])
                mark_edge(b, term[3])
            else:
                target = term[2] if int(cval) != 0 else term[3]
                mark_edge(b, target)
        elif op == "ret":
            return
        else:
            raise ValueError(f"Unknown terminator: {term}")

    # Wegman-Zadeck fixed-point loop
    while cfg_worklist or ssa_worklist:
        while cfg_worklist:
            _, b = cfg_worklist.popleft()
            bdata = blocks[b]
            if b not in exec_blocks:
                exec_blocks.add(b)
                for ins in bdata["instrs"]:
                    eval_instr(b, ins)
                eval_term(b, bdata["term"])
            else:
                # Re-evaluate only phi nodes in b when a new incoming edge becomes executable
                for ins in bdata["instrs"]:
                    if ins[0] != "phi":
                        break
                    eval_phi(b, ins)

        while ssa_worklist:
            kind, b, idx = ssa_worklist.popleft()
            if b not in exec_blocks:
                continue
            if kind == "instr":
                eval_instr(b, blocks[b]["instrs"][idx])
            else:
                eval_term(b, blocks[b]["term"])

    # Rewrite CFG based on SCCP lattice & executable blocks/edges
    for b in list(blocks.keys()):
        if b not in exec_blocks:
            del blocks[b]

    # Rewrite terminators first so actual remaining CFG predecessors are exact
    for b, bdata in blocks.items():
        term = bdata["term"]
        if term[0] == "br":
            cval = lattice.get(term[1], _TOP)
            if cval is not _TOP and cval is not _BOT:
                target = term[2] if int(cval) != 0 else term[3]
                bdata["term"] = ["jmp", target]
            elif term[2] == term[3]:
                bdata["term"] = ["jmp", term[2]]

    # Prune any block that became unreachable after terminator folding, and compute exact preds
    _prune_unreachable(work)
    rpo, preds, _ = _reachable_graph(work)

    # Rewrite instructions in each reachable block (ensuring all remaining phis stay at the front)
    for b in rpo:
        bdata = blocks[b]
        valid_preds = set(preds[b])
        kept_phis: list[list[Any]] = []
        normal_instrs: list[list[Any]] = []

        for ins in bdata["instrs"]:
            op = ins[0]
            dst = ins[1]
            val = lattice.get(dst, _TOP)

            if val is not _TOP and val is not _BOT:
                # Constant-folded instruction (phi, copy, binop, or const)
                normal_instrs.append(["const", dst, int(val)])
                continue

            if op == "phi":
                # Keep only incoming edges that were actually executable AND from still-reachable predecessors
                new_inc = {
                    p: v
                    for p, v in ins[2].items()
                    if p in valid_preds and (p, b) in exec_edges
                }
                # Fallback if valid_preds has entries (for phis, every reachable pred that can reach b had an exec_edge)
                if len(new_inc) == 1:
                    only_src = next(iter(new_inc.values()))
                    normal_instrs.append(["copy", dst, only_src])
                elif len(new_inc) > 1:
                    kept_phis.append(["phi", dst, new_inc])
            else:
                normal_instrs.append(ins)

        bdata["instrs"] = kept_phis + normal_instrs

    # Dead Code Elimination (DCE): reverse mark-and-sweep along SSA def-use chains
    def_map: dict[str, tuple[str, int]] = {}
    for b in rpo:
        for idx, ins in enumerate(blocks[b]["instrs"]):
            _, dst = _instr_uses_and_def(ins)
            if dst is not None:
                def_map[dst] = (b, idx)

    live_defs: set[tuple[str, int]] = set()
    dce_worklist: deque[str] = deque()
    seen_vars: set[str] = set()

    def mark_var(v: str) -> None:
        if v in seen_vars:
            return
        seen_vars.add(v)
        dce_worklist.append(v)

    # Roots: variables used in terminators (ret and br) of all reachable blocks
    for b in rpo:
        for u in _term_uses(blocks[b]["term"]):
            mark_var(u)

    while dce_worklist:
        v = dce_worklist.popleft()
        loc = def_map.get(v)
        if loc is None:
            continue
        if loc in live_defs:
            continue
        live_defs.add(loc)
        db, didx = loc
        ins = blocks[db]["instrs"][didx]
        uses, _ = _instr_uses_and_def(ins)
        for u in uses:
            mark_var(u)

    for b in rpo:
        old_instrs = blocks[b]["instrs"]
        blocks[b]["instrs"] = [
            ins for idx, ins in enumerate(old_instrs) if (b, idx) in live_defs
        ]

    return work


def interpret(cfg: dict, env: dict[str, int], max_steps: int = 10000) -> int:
    state: dict[str, int] = {k: int(v) for k, v in env.items()}
    blocks = cfg["blocks"]
    curr_block: str = cfg["entry"]
    prev_block: str | None = None
    steps = 0

    while True:
        if curr_block not in blocks:
            raise KeyError(f"Unknown block: {curr_block}")
        bdata = blocks[curr_block]
        instrs = bdata["instrs"]
        n = len(instrs)

        # 1. Parallel evaluation of all leading phi instructions
        idx = 0
        phi_updates: list[tuple[str, int]] = []
        while idx < n and instrs[idx][0] == "phi":
            steps += 1
            if steps > max_steps:
                raise RuntimeError(f"Execution exceeded max_steps ({max_steps})")
            ins = instrs[idx]
            dst = ins[1]
            inc = ins[2]
            if prev_block is None or prev_block not in inc:
                raise KeyError(
                    f"Phi in block {curr_block!r} missing incoming edge from {prev_block!r}"
                )
            src_var = inc[prev_block]
            if src_var not in state:
                raise KeyError(f"Undefined variable {src_var!r} in phi")
            phi_updates.append((dst, state[src_var]))
            idx += 1

        for dst, val in phi_updates:
            state[dst] = val

        # 2. Sequential execution of non-phi instructions
        while idx < n:
            steps += 1
            if steps > max_steps:
                raise RuntimeError(f"Execution exceeded max_steps ({max_steps})")
            ins = instrs[idx]
            op = ins[0]
            if op == "const":
                state[ins[1]] = int(ins[2])
            elif op == "copy":
                src = ins[2]
                if src not in state:
                    raise KeyError(f"Undefined variable {src!r}")
                state[ins[1]] = state[src]
            elif op == "binop":
                va_name, vb_name = ins[3], ins[4]
                if va_name not in state:
                    raise KeyError(f"Undefined variable {va_name!r}")
                if vb_name not in state:
                    raise KeyError(f"Undefined variable {vb_name!r}")
                state[ins[1]] = _eval_binop(ins[2], state[va_name], state[vb_name])
            elif op == "phi":
                raise ValueError(
                    f"Phi instruction must appear at start of block {curr_block!r}"
                )
            else:
                raise ValueError(f"Unknown instruction: {ins}")
            idx += 1

        # 3. Terminator execution
        steps += 1
        if steps > max_steps:
            raise RuntimeError(f"Execution exceeded max_steps ({max_steps})")
        term = bdata["term"]
        top = term[0]
        if top == "jmp":
            prev_block = curr_block
            curr_block = term[1]
        elif top == "br":
            cond_var = term[1]
            if cond_var not in state:
                raise KeyError(f"Undefined variable {cond_var!r}")
            next_block = term[2] if state[cond_var] != 0 else term[3]
            prev_block = curr_block
            curr_block = next_block
        elif top == "ret":
            ret_var = term[1]
            if ret_var not in state:
                raise KeyError(f"Undefined variable {ret_var!r}")
            return int(state[ret_var])
        else:
            raise ValueError(f"Unknown terminator: {term}")
