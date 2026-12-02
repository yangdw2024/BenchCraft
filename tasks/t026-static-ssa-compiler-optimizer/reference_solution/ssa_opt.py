"""Zero-dependency CFG Dominators, Minimal Pruned SSA, Wegman-Zadeck SCCP, DCE & Interpreter."""
from __future__ import annotations

from collections import deque
from typing import Any

_VALID_BINOPS = frozenset(
    {"add", "sub", "mul", "div", "mod", "eq", "lt", "gt", "and", "or"}
)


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
    raise ValueError(f"Unknown binop operator: {op!r}")


def _term_succs(term: list[Any]) -> list[str]:
    op = term[0]
    if op == "jmp":
        return [term[1]]
    if op == "br":
        t_bb, f_bb = term[2], term[3]
        return [t_bb] if t_bb == f_bb else [t_bb, f_bb]
    if op == "ret":
        return []
    raise ValueError(f"Unknown terminator: {term!r}")


def _reachable_graph(
    cfg: dict[str, Any],
) -> tuple[list[str], dict[str, list[str]], dict[str, list[str]]]:
    """Return (rpo_blocks, succs, preds) restricted to blocks reachable from entry."""
    entry = cfg["entry"]
    blocks = cfg["blocks"]
    if entry not in blocks:
        raise ValueError(f"Entry block {entry!r} not found in cfg['blocks']")

    visited: set[str] = set()
    postorder: list[str] = []

    # Iterative DFS for deterministic Reverse Postorder (RPO)
    stack: list[tuple[str, int, list[str]]] = []
    visited.add(entry)
    stack.append((entry, 0, _term_succs(blocks[entry]["term"])))

    while stack:
        bb, idx, succ_list = stack[-1]
        if idx < len(succ_list):
            stack[-1] = (bb, idx + 1, succ_list)
            nxt = succ_list[idx]
            if nxt not in blocks:
                raise ValueError(f"Missing successor block {nxt!r} referenced by {bb!r}")
            if nxt not in visited:
                visited.add(nxt)
                stack.append((nxt, 0, _term_succs(blocks[nxt]["term"])))
        else:
            stack.pop()
            postorder.append(bb)

    rpo = list(reversed(postorder))
    succs: dict[str, list[str]] = {}
    preds: dict[str, list[str]] = {b: [] for b in rpo}
    for b in rpo:
        s_list = _term_succs(blocks[b]["term"])
        succs[b] = s_list
        for s in s_list:
            if b not in preds[s]:
                preds[s].append(b)

    return rpo, succs, preds


def compute_dominators(cfg: dict[str, Any]) -> dict[str, set[str]]:
    """Compute dominator sets for all reachable blocks."""
    entry = cfg["entry"]
    rpo, _, preds = _reachable_graph(cfg)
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
            p_list = preds[b]
            if not p_list:
                new_dom = {b}
            else:
                new_dom = set.intersection(*(dom[p] for p in p_list))
                new_dom.add(b)
            if new_dom != dom[b]:
                dom[b] = new_dom
                changed = True

    return dom


def compute_idom(cfg: dict[str, Any]) -> dict[str, str | None]:
    """Compute immediate dominators for all reachable blocks (None for entry)."""
    entry = cfg["entry"]
    dom = compute_dominators(cfg)
    idom: dict[str, str | None] = {entry: None}
    for b, dset in dom.items():
        if b == entry:
            continue
        strict = dset - {b}
        # The immediate dominator is the unique strict dominator dominated by all other strict dominators
        # Equivalently, the strict dominator with the largest dominator set size (|dom[d]| == |dom[b]| - 1)
        target_len = len(dset) - 1
        found = None
        for cand in strict:
            if len(dom[cand]) == target_len:
                found = cand
                break
        if found is None:
            raise RuntimeError(f"Failed to determine immediate dominator for block {b!r}")
        idom[b] = found
    return idom


def compute_dominance_frontiers(cfg: dict[str, Any]) -> dict[str, set[str]]:
    """Compute dominance frontiers for all reachable blocks."""
    rpo, _, preds = _reachable_graph(cfg)
    idom = compute_idom(cfg)
    df: dict[str, set[str]] = {b: set() for b in rpo}

    for y in rpo:
        for p in preds[y]:
            runner: str | None = p
            while runner is not None and runner != idom[y]:
                df[runner].add(y)
                runner = idom[runner]

    return df


def _instr_uses(instr: list[Any]) -> list[str]:
    op = instr[0]
    if op == "const":
        return []
    if op == "copy":
        return [instr[2]]
    if op == "binop":
        return [instr[3], instr[4]]
    if op == "phi":
        return list(instr[2].values())
    raise ValueError(f"Unknown instruction: {instr!r}")


def _term_uses(term: list[Any]) -> list[str]:
    op = term[0]
    if op == "jmp":
        return []
    if op == "br":
        return [term[1]]
    if op == "ret":
        return [term[1]]
    raise ValueError(f"Unknown terminator: {term!r}")


def _copy_block(blk: dict[str, Any]) -> dict[str, Any]:
    new_instrs: list[list[Any]] = []
    for ins in blk["instrs"]:
        if ins[0] == "phi":
            new_instrs.append(["phi", ins[1], dict(ins[2])])
        else:
            new_instrs.append(list(ins))
    return {"instrs": new_instrs, "term": list(blk["term"])}


def _compute_liveness(
    rpo: list[str],
    blocks: dict[str, dict[str, Any]],
    succs: dict[str, list[str]],
) -> dict[str, set[str]]:
    """Compute live-in variable sets at the entry of each reachable block."""
    block_use: dict[str, set[str]] = {}
    block_def: dict[str, set[str]] = {}

    for b in rpo:
        uses: set[str] = set()
        defs: set[str] = set()
        for ins in blocks[b]["instrs"]:
            for u in _instr_uses(ins):
                if u not in defs:
                    uses.add(u)
            defs.add(ins[1])
        for u in _term_uses(blocks[b]["term"]):
            if u not in defs:
                uses.add(u)
        block_use[b] = uses
        block_def[b] = defs

    live_in: dict[str, set[str]] = {b: set() for b in rpo}
    live_out: dict[str, set[str]] = {b: set() for b in rpo}

    changed = True
    while changed:
        changed = False
        for b in reversed(rpo):
            out_b: set[str] = set()
            for s in succs[b]:
                out_b |= live_in[s]
            in_b = block_use[b] | (out_b - block_def[b])
            if out_b != live_out[b] or in_b != live_in[b]:
                live_out[b] = out_b
                live_in[b] = in_b
                changed = True

    return live_in


def to_ssa(cfg: dict[str, Any]) -> dict[str, Any]:
    """Convert a CFG into Pruned Minimal SSA form without mutating the input."""
    orig_entry = cfg["entry"]
    params = list(cfg.get("params", []))
    rpo_orig, _, preds_orig = _reachable_graph(cfg)

    # Copy only reachable blocks
    blocks: dict[str, dict[str, Any]] = {
        b: _copy_block(cfg["blocks"][b]) for b in rpo_orig
    }
    entry = orig_entry

    # If the entry block has incoming edges (e.g., entry self-loop), insert a fresh pre-entry block
    if preds_orig[orig_entry]:
        pre_name = "__entry"
        suffix = 0
        while pre_name in blocks:
            suffix += 1
            pre_name = f"__entry_{suffix}"
        blocks[pre_name] = {"instrs": [], "term": ["jmp", orig_entry]}
        entry = pre_name

    work_cfg = {"entry": entry, "params": list(params), "blocks": blocks}
    rpo, succs, preds = _reachable_graph(work_cfg)
    idom = compute_idom(work_cfg)
    df = compute_dominance_frontiers(work_cfg)
    live_in = _compute_liveness(rpo, blocks, succs)

    # Collect defining blocks per variable
    def_blocks: dict[str, set[str]] = {}
    for p in params:
        def_blocks.setdefault(p, set()).add(entry)
    for b in rpo:
        for ins in blocks[b]["instrs"]:
            def_blocks.setdefault(ins[1], set()).add(b)

    # Place minimal pruned phi-nodes at Iterated Dominance Frontiers
    # phi_vars[b] holds ordered list of original variable names needing a phi in block b
    phi_vars: dict[str, list[str]] = {b: [] for b in rpo}
    phi_set: dict[str, set[str]] = {b: set() for b in rpo}

    for var in sorted(def_blocks.keys()):
        defs = def_blocks[var]
        worklist: deque[str] = deque(sorted(defs))
        in_worklist: set[str] = set(defs)
        while worklist:
            d = worklist.popleft()
            for y in sorted(df[d]):
                if var not in phi_set[y] and var in live_in[y]:
                    phi_set[y].add(var)
                    phi_vars[y].append(var)
                    if y not in in_worklist:
                        in_worklist.add(y)
                        worklist.append(y)

    # Build dominator tree children in RPO order for deterministic traversal
    dom_children: dict[str, list[str]] = {b: [] for b in rpo}
    for b in rpo:
        parent = idom[b]
        if parent is not None:
            dom_children[parent].append(b)

    # Rename variables along dominator tree preorder
    used_names: set[str] = set(params)
    counters: dict[str, int] = {}
    stacks: dict[str, list[str]] = {}

    for p in params:
        stacks[p] = [p]

    def fresh_name(base: str) -> str:
        c = counters.get(base, 0)
        while True:
            cand = f"{base}_{c}"
            c += 1
            if cand not in used_names:
                counters[base] = c
                used_names.add(cand)
                return cand

    def current_name(var: str) -> str:
        st = stacks.get(var)
        if not st:
            raise ValueError(f"Use of undefined variable {var!r} during SSA renaming")
        return st[-1]

    # Pre-allocate phi entries: phis_in_block[b][orig_var] = [dst_ssa, {pred: ssa_var}]
    phis_in_block: dict[str, dict[str, tuple[str, dict[str, str]]]] = {
        b: {} for b in rpo
    }
    renamed_instrs: dict[str, list[list[Any]]] = {b: [] for b in rpo}
    renamed_terms: dict[str, list[Any]] = {}

    def rename_block(b: str) -> None:
        pushed: list[str] = []

        # 1. Define fresh names for phis at block b
        for orig_v in phi_vars[b]:
            dst = fresh_name(orig_v)
            phis_in_block[b][orig_v] = (dst, {})
            stacks.setdefault(orig_v, []).append(dst)
            pushed.append(orig_v)

        # 2. Rename non-phi instructions
        out_instrs: list[list[Any]] = []
        for ins in blocks[b]["instrs"]:
            op = ins[0]
            if op == "const":
                orig_dst = ins[1]
                new_dst = fresh_name(orig_dst)
                stacks.setdefault(orig_dst, []).append(new_dst)
                pushed.append(orig_dst)
                out_instrs.append(["const", new_dst, int(ins[2])])
            elif op == "copy":
                orig_dst, src = ins[1], ins[2]
                src_ssa = current_name(src)
                new_dst = fresh_name(orig_dst)
                stacks.setdefault(orig_dst, []).append(new_dst)
                pushed.append(orig_dst)
                out_instrs.append(["copy", new_dst, src_ssa])
            elif op == "binop":
                orig_dst, bop, a, c = ins[1], ins[2], ins[3], ins[4]
                a_ssa = current_name(a)
                c_ssa = current_name(c)
                new_dst = fresh_name(orig_dst)
                stacks.setdefault(orig_dst, []).append(new_dst)
                pushed.append(orig_dst)
                out_instrs.append(["binop", new_dst, bop, a_ssa, c_ssa])
            elif op == "phi":
                raise ValueError(
                    f"Input CFG to to_ssa() already contains phi in block {b!r}; expected non-SSA CFG"
                )
            else:
                raise ValueError(f"Unknown instruction: {ins!r}")
        renamed_instrs[b] = out_instrs

        # 3. Rename terminator
        term = blocks[b]["term"]
        top = term[0]
        if top == "jmp":
            renamed_terms[b] = ["jmp", term[1]]
        elif top == "br":
            renamed_terms[b] = ["br", current_name(term[1]), term[2], term[3]]
        elif top == "ret":
            renamed_terms[b] = ["ret", current_name(term[1])]
        else:
            raise ValueError(f"Unknown terminator: {term!r}")

        # 4. Fill incoming phi operands in CFG successors
        for s in succs[b]:
            for orig_v in phi_vars[s]:
                # Note: phis_in_block[s] may not yet be visited; record via deferred map if needed
                incoming_val = current_name(orig_v)
                phi_incoming_records[(s, orig_v)][b] = incoming_val

        # 5. Recurse into dominator-tree children
        for child in dom_children[b]:
            rename_block(child)

        # 6. Restore stacks
        for orig_v in reversed(pushed):
            stacks[orig_v].pop()

    phi_incoming_records: dict[tuple[str, str], dict[str, str]] = {
        (b, v): {} for b in rpo for v in phi_vars[b]
    }

    rename_block(entry)

    # Assemble final SSA CFG
    ssa_blocks: dict[str, dict[str, Any]] = {}
    for b in rpo:
        block_phis: list[list[Any]] = []
        for orig_v in phi_vars[b]:
            dst, _ = phis_in_block[b][orig_v]
            inc = dict(phi_incoming_records[(b, orig_v)])
            block_phis.append(["phi", dst, inc])
        ssa_blocks[b] = {
            "instrs": block_phis + renamed_instrs[b],
            "term": renamed_terms[b],
        }

    return {
        "entry": entry,
        "params": list(params),
        "blocks": ssa_blocks,
    }


# Lattice tags for Wegman-Zadeck SCCP
_TOP = ("TOP",)
_BOTTOM = ("BOTTOM",)


def _const_val(c: int) -> tuple[str, int]:
    return ("CONST", c)


def _meet(a: tuple[Any, ...], b: tuple[Any, ...]) -> tuple[Any, ...]:
    if a[0] == "TOP":
        return b
    if b[0] == "TOP":
        return a
    if a[0] == "BOTTOM" or b[0] == "BOTTOM":
        return _BOTTOM
    if a[1] == b[1]:
        return a
    return _BOTTOM


def optimize_ssa(ssa_cfg: dict[str, Any]) -> dict[str, Any]:
    """Run Wegman-Zadeck SCCP + unreachable block elimination + SSA mark-and-sweep DCE."""
    entry = ssa_cfg["entry"]
    params = list(ssa_cfg.get("params", []))
    rpo, _, _ = _reachable_graph(ssa_cfg)
    blocks = {b: _copy_block(ssa_cfg["blocks"][b]) for b in rpo}

    # Build def-use indices across reachable blocks
    # var -> list of (block_name, instr_index) or (block_name, -1) for terminator
    ssa_users: dict[str, list[tuple[str, int]]] = {}
    lattice: dict[str, tuple[Any, ...]] = {}

    for p in params:
        lattice[p] = _BOTTOM

    for b in rpo:
        for idx, ins in enumerate(blocks[b]["instrs"]):
            dst = ins[1]
            lattice[dst] = _TOP
            for u in _instr_uses(ins):
                ssa_users.setdefault(u, []).append((b, idx))
        for u in _term_uses(blocks[b]["term"]):
            ssa_users.setdefault(u, []).append((b, -1))

    exec_edges: set[tuple[str | None, str]] = set()
    exec_blocks: set[str] = set()
    cfg_worklist: deque[tuple[str | None, str]] = deque([(None, entry)])
    ssa_worklist: deque[str] = deque()

    def get_val(var: str) -> tuple[Any, ...]:
        return lattice.get(var, _BOTTOM)

    def update_val(var: str, new_val: tuple[Any, ...]) -> None:
        old = lattice.get(var, _TOP)
        merged = _meet(old, new_val)
        if merged != old:
            lattice[var] = merged
            ssa_worklist.append(var)

    def eval_phi(bb: str, ins: list[Any]) -> None:
        dst = ins[1]
        incoming: dict[str, str] = ins[2]
        acc: tuple[Any, ...] = _TOP
        for pred, var in incoming.items():
            if (pred, bb) in exec_edges:
                acc = _meet(acc, get_val(var))
        if acc[0] != "TOP":
            update_val(dst, acc)

    def eval_instr(bb: str, ins: list[Any]) -> None:
        op = ins[0]
        if op == "phi":
            eval_phi(bb, ins)
        elif op == "const":
            update_val(ins[1], _const_val(int(ins[2])))
        elif op == "copy":
            v = get_val(ins[2])
            if v[0] != "TOP":
                update_val(ins[1], v)
        elif op == "binop":
            dst, bop, a, c = ins[1], ins[2], ins[3], ins[4]
            va = get_val(a)
            vc = get_val(c)
            if va[0] == "BOTTOM" or vc[0] == "BOTTOM":
                update_val(dst, _BOTTOM)
            elif va[0] == "CONST" and vc[0] == "CONST":
                if bop in ("div", "mod") and vc[1] == 0:
                    update_val(dst, _BOTTOM)
                else:
                    update_val(dst, _const_val(_eval_binop(bop, va[1], vc[1])))
            # Else at least one operand is TOP and neither is BOTTOM -> wait

    def eval_term(bb: str) -> None:
        term = blocks[bb]["term"]
        top = term[0]
        if top == "jmp":
            edge = (bb, term[1])
            if edge not in exec_edges:
                cfg_worklist.append(edge)
        elif top == "br":
            cond_val = get_val(term[1])
            if cond_val[0] == "CONST":
                target = term[2] if cond_val[1] != 0 else term[3]
                edge = (bb, target)
                if edge not in exec_edges:
                    cfg_worklist.append(edge)
            elif cond_val[0] == "BOTTOM":
                for target in (term[2], term[3]):
                    edge = (bb, target)
                    if edge not in exec_edges:
                        cfg_worklist.append(edge)
        elif top == "ret":
            pass

    # Main SCCP fixed-point loop
    while cfg_worklist or ssa_worklist:
        while cfg_worklist:
            edge = cfg_worklist.popleft()
            if edge in exec_edges:
                continue
            exec_edges.add(edge)
            _, dst_bb = edge
            first_visit = dst_bb not in exec_blocks
            exec_blocks.add(dst_bb)

            instrs = blocks[dst_bb]["instrs"]
            # Always re-evaluate phis when a new incoming edge becomes executable
            for ins in instrs:
                if ins[0] == "phi":
                    eval_phi(dst_bb, ins)
                else:
                    break

            if first_visit:
                for ins in instrs:
                    if ins[0] != "phi":
                        eval_instr(dst_bb, ins)
                eval_term(dst_bb)

        while ssa_worklist:
            var = ssa_worklist.popleft()
            for use_bb, use_idx in ssa_users.get(var, ()):
                if use_bb not in exec_blocks:
                    continue
                if use_idx == -1:
                    eval_term(use_bb)
                else:
                    eval_instr(use_bb, blocks[use_bb]["instrs"][use_idx])

    # Rewrite CFG using SCCP results
    rewritten_blocks: dict[str, dict[str, Any]] = {}
    for b in rpo:
        if b not in exec_blocks:
            continue

        orig_term = blocks[b]["term"]
        if orig_term[0] == "br":
            cv = get_val(orig_term[1])
            if cv[0] == "CONST":
                new_term = ["jmp", orig_term[2] if cv[1] != 0 else orig_term[3]]
            else:
                new_term = list(orig_term)
        else:
            new_term = list(orig_term)

        kept_phis: list[list[Any]] = []
        promoted_after_phis: list[list[Any]] = []
        non_phis: list[list[Any]] = []

        for ins in blocks[b]["instrs"]:
            op = ins[0]
            dst = ins[1]
            dv = get_val(dst)

            if op == "phi":
                filtered_inc = {
                    p: v for p, v in ins[2].items() if (p, b) in exec_edges
                }
                if dv[0] == "CONST":
                    promoted_after_phis.append(["const", dst, dv[1]])
                elif len(filtered_inc) == 1:
                    only_src = next(iter(filtered_inc.values()))
                    promoted_after_phis.append(["copy", dst, only_src])
                else:
                    kept_phis.append(["phi", dst, filtered_inc])
            else:
                if dv[0] == "CONST":
                    non_phis.append(["const", dst, dv[1]])
                else:
                    non_phis.append(list(ins))

        rewritten_blocks[b] = {
            "instrs": kept_phis + promoted_after_phis + non_phis,
            "term": new_term,
        }

    # Re-prune to strictly reachable blocks after rewriting (defensive)
    post_cfg = {"entry": entry, "params": list(params), "blocks": rewritten_blocks}
    rpo2, _, _ = _reachable_graph(post_cfg)
    rewritten_blocks = {b: rewritten_blocks[b] for b in rpo2}

    # Mark-and-Sweep Dead Code Elimination (DCE) over SSA def-use chains
    def_map: dict[str, tuple[str, int]] = {}
    for b in rpo2:
        for idx, ins in enumerate(rewritten_blocks[b]["instrs"]):
            def_map[ins[1]] = (b, idx)

    live_vars: set[str] = set()
    live_queue: deque[str] = deque()

    def mark_var(v: str) -> None:
        if v not in live_vars:
            live_vars.add(v)
            live_queue.append(v)

    for b in rpo2:
        for u in _term_uses(rewritten_blocks[b]["term"]):
            mark_var(u)

    while live_queue:
        v = live_queue.popleft()
        loc = def_map.get(v)
        if loc is None:
            continue
        bb, idx = loc
        ins = rewritten_blocks[bb]["instrs"][idx]
        for u in _instr_uses(ins):
            mark_var(u)

    final_blocks: dict[str, dict[str, Any]] = {}
    for b in rpo2:
        kept = [
            ins
            for ins in rewritten_blocks[b]["instrs"]
            if ins[1] in live_vars
        ]
        final_blocks[b] = {
            "instrs": kept,
            "term": rewritten_blocks[b]["term"],
        }

    return {
        "entry": entry,
        "params": list(params),
        "blocks": final_blocks,
    }


def interpret(cfg: dict[str, Any], env: dict[str, int], max_steps: int = 10000) -> int:
    """Execute a non-SSA or SSA CFG with parallel phi semantics and return integer result."""
    blocks = cfg["blocks"]
    curr = cfg["entry"]
    if curr not in blocks:
        raise ValueError(f"Entry block {curr!r} not found in cfg['blocks']")

    state: dict[str, int] = {k: int(v) for k, v in env.items()}
    prev: str | None = None
    steps = 0

    while True:
        if curr not in blocks:
            raise ValueError(f"Missing block {curr!r}")
        blk = blocks[curr]
        instrs = blk["instrs"]

        # 1. Evaluate all leading phi instructions in parallel
        idx = 0
        n = len(instrs)
        if idx < n and instrs[idx][0] == "phi":
            if prev is None:
                raise ValueError(f"Block {curr!r} has phi instructions on entry with no predecessor")
            phi_updates: dict[str, int] = {}
            while idx < n and instrs[idx][0] == "phi":
                steps += 1
                if steps > max_steps:
                    raise RuntimeError("Step limit exceeded")
                _, dst, incoming = instrs[idx]
                if prev not in incoming:
                    raise ValueError(
                        f"Phi for {dst!r} in block {curr!r} missing incoming predecessor {prev!r}"
                    )
                src_var = incoming[prev]
                if src_var not in state:
                    raise ValueError(f"Undefined variable {src_var!r} in phi of block {curr!r}")
                phi_updates[dst] = state[src_var]
                idx += 1
            state.update(phi_updates)

        # 2. Execute remaining non-phi instructions sequentially
        while idx < n:
            steps += 1
            if steps > max_steps:
                raise RuntimeError("Step limit exceeded")
            ins = instrs[idx]
            op = ins[0]
            if op == "const":
                state[ins[1]] = int(ins[2])
            elif op == "copy":
                src = ins[2]
                if src not in state:
                    raise ValueError(f"Undefined variable {src!r} in block {curr!r}")
                state[ins[1]] = state[src]
            elif op == "binop":
                dst, bop, a, c = ins[1], ins[2], ins[3], ins[4]
                if bop not in _VALID_BINOPS:
                    raise ValueError(f"Unknown binop {bop!r}")
                if a not in state:
                    raise ValueError(f"Undefined variable {a!r} in block {curr!r}")
                if c not in state:
                    raise ValueError(f"Undefined variable {c!r} in block {curr!r}")
                state[dst] = _eval_binop(bop, state[a], state[c])
            elif op == "phi":
                raise ValueError(f"Phi instruction must appear at start of block {curr!r}")
            else:
                raise ValueError(f"Unknown instruction {ins!r}")
            idx += 1

        # 3. Execute terminator
        steps += 1
        if steps > max_steps:
            raise RuntimeError("Step limit exceeded")
        term = blk["term"]
        top = term[0]
        if top == "ret":
            rv = term[1]
            if rv not in state:
                raise ValueError(f"Undefined return variable {rv!r} in block {curr!r}")
            return int(state[rv])
        if top == "jmp":
            prev, curr = curr, term[1]
        elif top == "br":
            cv = term[1]
            if cv not in state:
                raise ValueError(f"Undefined branch condition {cv!r} in block {curr!r}")
            nxt = term[2] if state[cv] != 0 else term[3]
            prev, curr = curr, nxt
        else:
            raise ValueError(f"Unknown terminator {term!r}")
