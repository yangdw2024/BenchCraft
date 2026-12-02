import copy
import sys

def compute_dominators(cfg: dict) -> dict[str, set[str]]:
    entry = cfg.get("entry")
    blocks = cfg.get("blocks", {})
    if not entry or entry not in blocks:
        return {}

    # Find reachable blocks
    reachable = set()
    worklist = [entry]
    while worklist:
        b = worklist.pop()
        if b in reachable:
            continue
        reachable.add(b)
        term = blocks[b].get("term", ["ret", ""])
        succs = []
        if term[0] == "jmp":
            succs = [term[1]]
        elif term[0] == "br":
            succs = [term[2], term[3]]
        elif term[0] == "ret":
            succs = []
        for s in succs:
            if s in blocks and s not in reachable:
                worklist.append(s)

    dom = {b: set(reachable) for b in reachable}
    dom[entry] = {entry}

    changed = True
    while changed:
        changed = False
        for b in reachable:
            if b == entry:
                continue
            # predecessors of b in reachable
            preds = [p for p in reachable if _is_succ(blocks[p], b)]
            if preds:
                new_dom = set(reachable)
                for p in preds:
                    new_dom &= dom[p]
                new_dom.add(b)
                if new_dom != dom[b]:
                    dom[b] = new_dom
                    changed = True
    return dom

def _is_succ(block: dict, target: str) -> bool:
    term = block.get("term", [])
    if term[0] == "jmp":
        return term[1] == target
    elif term[0] == "br":
        return term[2] == target or term[3] == target
    return False

def compute_idom(cfg: dict) -> dict[str, str | None]:
    dom = compute_dominators(cfg)
    reachable = list(dom.keys())
    entry = cfg.get("entry")
    if not entry or entry not in reachable:
        return {}

    idom = {}
    for b in reachable:
        if b == entry:
            idom[b] = None
            continue
        strict_doms = dom[b] - {b}
        # idom(b) is a strict dominator of b that does not strictly dominate any other strict dominator of b
        candidate = None
        for d in strict_doms:
            if all(d == other or d not in dom[other] for other in strict_doms if other != d):
                candidate = d
                break
        idom[b] = candidate
    return idom

def compute_dominance_frontiers(cfg: dict) -> dict[str, set[str]]:
    dom = compute_dominators(cfg)
    reachable = list(dom.keys())
    blocks = cfg.get("blocks", {})
    df = {b: set() for b in reachable}

    for b in reachable:
        preds = [p for p in reachable if _is_succ(blocks[p], b)]
        if len(preds) >= 1:
            for p in preds:
                runner = p
                while runner not in dom[b] or runner == b:
                    # runner strictly dominates b? Wait, definition of DF:
                    # y in DF(b) iff b dominates a pred of y, but b does not strictly dominate y.
                    pass
                # Standard iterative algorithm for DF:
                # For each node b with >= 2 preds:
                #   for each predecessor p of b:
                #      runner = p
                #      while runner != idom(b) (or not strictly dominating b... wait)
                # Let's use the standard efficient algorithm:
                # For each node x in reachable:
                #   if len(preds(x)) >= 2:
                #      for p in preds(x):
                #         runner = p
                #         while runner != idom_of_x (or we can use dom relation)
                # Let's just use the formal definition or standard algorithm.
                pass

    # Standard algorithm for DF:
    idom = compute_idom(cfg)
    for b in reachable:
        df[b] = set()

    for b in reachable:
        preds = [p for p in reachable if _is_succ(blocks[p], b)]
        if len(preds) > 0:
            for p in preds:
                runner = p
                # runner goes up the idom tree until it strictly dominates b (or is idom(b))
                # Actually, runner != idom(b) and runner not strictly dominating b... 
                # Better: while runner is not None and (b not in dom[runner] or b == runner):
                # Wait: y in DF(b) means b dominates a pred of y, but b does not strictly dominate y.
                # Standard algorithm:
                # for each node x with predecessors:
                #   for each predecessor p of x:
                #      runner = p
                #      while runner != idom[x] (and runner not None):
                #         df[runner].add(x)
                #         runner = idom[runner]
                # Wait, idom can be None for entry. Let's trace carefully.
                pass

    # Let's implement standard DF algorithm:
    for b in reachable:
        preds = [p for p in reachable if _is_succ(blocks[p], b)]
        if len(preds) >= 1:
            for p in preds:
                runner = p
                # We need idom of b? No, standard algorithm:
                # For each node x, if len(preds(x)) >= 2:
                #   for each p in preds(x):
                #      runner = p
                #      while runner != idom[x] (if idom[x] is None, runner != entry or something? Wait, strict doms)
                # Let's use the definition directly to be 100% robust:
                # y in DF(b) <=> (exists p in pred(y), b in dom(p)) and (b not in dom(y) \ {y})
                pass

    # Direct implementation of definition:
    for b in reachable:
        for y in reachable:
            # check if y in DF(b)
            # 1. exists p in pred(y) such that b in dom(p)
            cond1 = False
            preds_y = [p for p in reachable if _is_succ(blocks[p], y)]
            for p in preds_y:
                if b in dom[p]:
                    cond1 = True
                    break
            if not cond1:
                continue
            # 2. b not in dom(y) \ {y} (i.e. not strictly dominating y)
            strict_dom_y = dom[y] - {y}
            if b not in strict_dom_y:
                df[b].add(y)

    return df

def interpret(cfg: dict, env: dict[str, int], max_steps: int = 10000) -> int:
    blocks = cfg.get("blocks", {})
    entry = cfg.get("entry")
    params = cfg.get("params", [])
    
    current_env = dict(env)
    # Ensure params are in current_env
    for p in params:
        if p not in current_env:
            current_env[p] = 0

    curr = entry
    steps = 0
    prev = None

    while curr is not None and curr in blocks:
        steps += 1
        if steps > max_steps:
            raise RuntimeError("Max steps exceeded")

        block = blocks[curr]
        instrs = block.get("instrs", [])

        # Separate phi and non-phi
        phi_instrs = []
        other_instrs = []
        for inst in instrs:
            if inst[0] == "phi":
                phi_instrs.append(inst)
            else:
                other_instrs.append(inst)

        # Parallel phi evaluation
        phi_updates = {}
        for inst in phi_instrs:
            _, dst, incoming = inst
            # incoming is dict pred -> var
            if prev in incoming:
                var_name = incoming[prev]
                val = current_env.get(var_name, 0)
            else:
                val = 0
            phi_updates[dst] = val

        for dst, val in phi_updates.items():
            current_env[dst] = val
            steps += 1
            if steps > max_steps:
                raise RuntimeError("Max steps exceeded")

        # Execute other instrs
        for inst in other_instrs:
            steps += 1
            if steps > max_steps:
                raise RuntimeError("Max steps exceeded")
            op = inst[0]
            if op == "const":
                _, dst, val = inst
                current_env[dst] = int(val)
            elif op == "copy":
                _, dst, src = inst
                current_env[dst] = current_env.get(src, 0)
            elif op == "binop":
                _, dst, operator, a, b = inst
                va = current_env.get(a, 0)
                vb = current_env.get(b, 0)
                if operator == "add":
                    res = va + vb
                elif operator == "sub":
                    res = va - vb
                elif operator == "mul":
                    res = va * vb
                elif operator == "div":
                    if vb == 0:
                        raise ZeroDivisionError("division by zero")
                    res = va // vb
                elif operator == "mod":
                    if vb == 0:
                        raise ZeroDivisionError("modulo by zero")
                    res = va % vb
                elif operator == "eq":
                    res = 1 if va == vb else 0
                elif operator == "lt":
                    res = 1 if va < vb else 0
                elif operator == "gt":
                    res = 1 if va > vb else 0
                elif operator == "and":
                    res = 1 if (va != 0 and vb != 0) else 0
                elif operator == "or":
                    res = 1 if (va != 0 or vb != 0) else 0
                else:
                    res = 0
                current_env[dst] = res

        term = block.get("term", ["ret", ""])
        steps += 1
        if steps > max_steps:
            raise RuntimeError("Max steps exceeded")

        prev = curr
        if term[0] == "jmp":
            curr = term[1]
        elif term[0] == "br":
            cond = term[1]
            cval = current_env.get(cond, 0)
            if cval != 0:
                curr = term[2]
            else:
                curr = term[3]
        elif term[0] == "ret":
            ret_var = term[1]
            return int(current_env.get(ret_var, 0))
        else:
            break

    return 0

def to_ssa(cfg: dict) -> dict:
    # Deepcopy to avoid modifying input
    cfg = copy.deepcopy(cfg)
    entry = cfg.get("entry")
    blocks = cfg.get("blocks", {})
    params = cfg.get("params", [])

    # 1. Remove unreachable blocks
    reachable = set()
    worklist = [entry]
    while worklist:
        b = worklist.pop()
        if b in reachable:
            continue
        reachable.add(b)
        term = blocks[b].get("term", ["ret", ""])
        succs = []
        if term[0] == "jmp":
            succs = [term[1]]
        elif term[0] == "br":
            succs = [term[2], term[3]]
        for s in succs:
            if s in blocks and s not in reachable:
                worklist.append(s)

    new_blocks = {b: blocks[b] for b in reachable}
    cfg["blocks"] = new_blocks

    # 2. Check if entry has predecessors from reachable blocks
    entry_preds = [p for p in reachable if _is_succ(new_blocks[p], entry)]
    if entry_preds:
        new_entry = "B_entry_new"
        while new_entry in new_blocks:
            new_entry += "_"
        new_blocks[new_entry] = {
            "instrs": [],
            "term": ["jmp", entry]
        }
        cfg["entry"] = new_entry
        entry = new_entry
        reachable.add(entry)

    # Recompute reachable and dom/df after potential new entry
    dom = compute_dominators(cfg)
    reachable = list(dom.keys())
    new_blocks = {b: cfg["blocks"][b] for b in reachable}
    cfg["blocks"] = new_blocks
    df = compute_dominance_frontiers(cfg)

    # Find all variables defined in each block and overall defs
    var_defs = {} # var -> set of blocks defining it
    all_vars = set(params)
    for b in reachable:
        for inst in new_blocks[b].get("instrs", []):
            if inst[0] in ("const", "copy", "binop", "phi"):
                v = inst[1]
                all_vars.add(v)
                var_defs.setdefault(v, set()).add(b)

    # Live variable analysis for pruned SSA
    # live_in[b], live_out[b]
    live_in = {b: set() for b in reachable}
    live_out = {b: set() for b in reachable}

    # Helper to get used variables in instruction/term
    def get_uses(inst):
        if inst[0] == "const":
            return []
        elif inst[0] == "copy":
            return [inst[2]]
        elif inst[0] == "binop":
            return [inst[3], inst[4]]
        elif inst[0] == "phi":
            return list(inst[2].values())
        return []

    def get_term_uses(term):
        if term[0] == "br":
            return [term[1]]
        elif term[0] == "ret":
            return [term[1]]
        return []

    changed = True
    while changed:
        changed = False
        for b in reversed(reachable): # post-order-ish traversal
            # live_out[b] = union of live_in[s] for s in succs(b)
            succs = []
            term = new_blocks[b].get("term", ["ret", ""])
            if term[0] == "jmp":
                succs = [term[1]]
            elif term[0] == "br":
                succs = [term[2], term[3]]
            
            new_live_out = set()
            for s in succs:
                if s in live_in:
                    new_live_out.update(live_in[s])
            if new_live_out != live_out[b]:
                live_out[b] = new_live_out
                changed = True

            # live_in[b] = use[b] union (live_out[b] - def[b])
            used_in_b = set()
            def_in_b = set()
            for inst in new_blocks[b].get("instrs", []):
                for u in get_uses(inst):
                    if u not in def_in_b:
                        used_in_b.add(u)
                if inst[0] in ("const", "copy", "binop", "phi"):
                    def_in_b.add(inst[1])
            for u in get_term_uses(term):
                used_in_b.add(u)

            new_live_in = used_in_b | (live_out[b] - def_in_b)
            if new_live_in != live_in[b]:
                live_in[b] = new_live_in
                changed = True

    # Insert phi nodes (Pruned SSA using DF+ and liveness)
    phi_insertions = {b: set() for b in reachable} # var -> set of blocks
    for v in all_vars:
        if v in params: # params are defined at entry
            defs = var_defs.get(v, set()) | {entry}
        else:
            defs = var_defs.get(v, set())
        
        worklist_phi = list(defs)
        processed = set()
        added = set(defs)
        while worklist_phi:
            b = worklist_phi.pop()
            for d in df.get(b, set()):
                if d not in added:
                    # Pruned check: v must be live-in at d
                    if v in live_in[d] or v in params:
                        phi_insertions[d].add(v)
                        added.add(d)
                        if d not in processed:
                            worklist_phi.append(d)
                    added.add(d) # even if not live, don't re-add to DF worklist, wait, standard is just add to phi if live

    # Add phi instructions to blocks
    for b in reachable:
        instrs = new_blocks[b].get("instrs", [])
        # separate existing phis and non-phis
        existing_phis = [i for i in instrs if i[0] == "phi"]
        other_instrs = [i for i in instrs if i[0] != "phi"]
        
        existing_vars = {i[1] for i in existing_phis}
        for v in phi_insertions[b]:
            if v not in existing_vars:
                # incoming map will be filled later
                existing_phis.append(["phi", v, {}])
        
        new_blocks[b]["instrs"] = existing_phis + other_instrs

    # Variable renaming via dominator tree pre-order traversal
    # Build children map of idom
    idom = compute_idom(cfg)
    children = {b: [] for b in reachable}
    for b, d in idom.items():
        if d is not None:
            children[d].append(b)

    stack = {}
    counter = 0

    def new_name(v):
        nonlocal counter
        name = f"{v}_{counter}"
        counter += 1
        return name

    def rename(b):
        # Save stack sizes
        pushed_counts = {}
        
        # Process phis defined in b
        for inst in new_blocks[b].get("instrs", []):
            if inst[0] == "phi":
                var = inst[1]
                nn = new_name(var)
                inst[1] = nn
                stack.setdefault(var, []).append(nn)
                pushed_counts[var] = pushed_counts.get(var, 0) + 1

        # Process other instrs
        for inst in new_blocks[b].get("instrs", []):
            if inst[0] != "phi":
                # Replace uses
                if inst[0] == "copy":
                    src = inst[2]
                    if src in stack and stack[src]:
                        inst[2] = stack[src][-1]
                elif inst[0] == "binop":
                    a, bb = inst[3], inst[4]
                    if a in stack and stack[a]:
                        inst[3] = stack[a][-1]
                    if bb in stack and stack[bb]:
                        inst[4] = stack[bb][-1]
                
                # Define dst
                if inst[0] in ("const", "copy", "binop"):
                    var = inst[1]
                    nn = new_name(var)
                    inst[1] = nn
                    stack.setdefault(var, []).append(nn)
                    pushed_counts[var] = pushed_counts.get(var, 0) + 1

        # Process terminator uses
        term = new_blocks[b].get("term", [])
        if term[0] == "br":
            cond = term[1]
            if cond in stack and stack[cond]:
                term[1] = stack[cond][-1]
        elif term[0] == "ret":
            rvar = term[1]
            if rvar in stack and stack[rvar]:
                term[1] = stack[rvar][-1]

        # Fill successor phi incoming maps
        succs = []
        if term[0] == "jmp":
            succs = [term[1]]
        elif term[0] == "br":
            succs = [term[2], term[3]]
        
        for s in succs:
            if s in new_blocks:
                for inst in new_blocks[s].get("instrs", []):
                    if inst[0] == "phi":
                        # Find original var name from the phi variable or stack
                        # Wait, phi has been renamed at dst. But what was its base variable?
                        # We can track base variable of phi.
                        pass

        for s in succs:
            if s in new_blocks:
                for inst in new_blocks[s].get("instrs", []):
                    if inst[0] == "phi":
                        # The phi's dst was renamed to nn, but what is the base variable?
                        # We can store a mapping or parse from nn (e.g. v_0 -> v).
                        # Let's find base variable by looking up which stack it came from or storing it.
                        pass

        # Recurse on children in dom tree
        for c in children[b]:
            # Before recursing, we need to update successor phis for CFG edge b -> c
            # Wait, phi incoming mapping needs to be populated for edge b -> c.
            # Let's do it for all successors of b:
            for s in succs:
                if s in new_blocks:
                    for inst in new_blocks[s].get("instrs", []):
                        if inst[0] == "phi":
                            # inst[1] is the renamed dst of the phi. We need to know its base variable.
                            # Let's attach base variable or map it.
                            pass
            rename(c)

        # Pop stacks
        for var, count in pushed_counts.items():
            for _ in range(count):
                stack[var].pop()

    # To easily map phi back to base variable during renaming, let's pre-store base variables of phis
    phi_base_var = {} # id(inst) -> base_var
    for b in reachable:
        for inst in new_blocks[b].get("instrs", []):
            if inst[0] == "phi":
                phi_base_var[id(inst)] = inst[1] # original name

    # Initialize params in stack
    for p in params:
        stack.setdefault(p, []).append(p) # params keep their name or get new? Prompt says: "保留 params 列表中的参数名作为入口初始定义"

    # Redefine rename to properly handle phi incoming mapping
    def rename_proper(b):
        pushed_counts = {}
        
        for inst in new_blocks[b].get("instrs", []):
            if inst[0] == "phi":
                var = phi_base_var[id(inst)]
                nn = new_name(var)
                inst[1] = nn
                stack.setdefault(var, []).append(nn)
                pushed_counts[var] = pushed_counts.get(var, 0) + 1

        for inst in new_blocks[b].get("instrs", []):
            if inst[0] != "phi":
                if inst[0] == "copy":
                    src = inst[2]
                    if src in stack and stack[src]:
                        inst[2] = stack[src][-1]
                elif inst[0] == "binop":
                    a, bb = inst[3], inst[4]
                    if a in stack and stack[a]:
                        inst[3] = stack[a][-1]
                    if bb in stack and stack[bb]:
                        inst[4] = stack[bb][-1]
                
                if inst[0] in ("const", "copy", "binop"):
                    var = inst[1]
                    nn = new_name(var)
                    inst[1] = nn
                    stack.setdefault(var, []).append(nn)
                    pushed_counts[var] = pushed_counts.get(var, 0) + 1

        term = new_blocks[b].get("term", [])
        if term[0] == "br":
            cond = term[1]
            if cond in stack and stack[cond]:
                term[1] = stack[cond][-1]
        elif term[0] == "ret":
            rvar = term[1]
            if rvar in stack and stack[rvar]:
                term[1] = stack[rvar][-1]

        succs = []
        if term[0] == "jmp":
            succs = [term[1]]
        elif term[0] == "br":
            succs = [term[2], term[3]]

        for s in succs:
            if s in new_blocks:
                for inst in new_blocks[s].get("instrs", []):
                    if inst[0] == "phi":
                        base_v = phi_base_var[id(inst)]
                        val = stack.get(base_v, [base_v])[-1] if base_v in stack and stack[base_v] else base_v
                        inst[2][b] = val

        for c in children[b]:
            rename_proper(c)

        for var, count in pushed_counts.items():
            for _ in range(count):
                stack[var].pop()

    rename_proper(entry)
    return cfg

def optimize_ssa(ssa_cfg: dict) -> dict:
    ssa_cfg = copy.deepcopy(ssa_cfg)
    entry = ssa_cfg.get("entry")
    blocks = ssa_cfg.get("blocks", {})
    params = ssa_cfg.get("params", [])

    # SCCP (Wegman-Zadeck)
    # Lattices: Top (unvisited/undefined), Const(int), Bot (overdefined)
    # Represent Top as ("TOP"), Const(val) as ("CONST", val), Bot as ("BOT")
    
    # Collect all variables (params + all defined by instrs/phis)
    all_vars = set(params)
    for b, block in blocks.items():
        for inst in block.get("instrs", []):
            if inst[0] in ("const", "copy", "binop", "phi"):
                all_vars.add(inst[1])

    lat_val = {v: ("TOP",) for v in all_vars}
    for p in params:
        lat_val[p] = ("BOT",) # parameters start as overdefined (any value)

    flow_worklist = [] # edges: (src, dest)
    ssa_worklist = []  # variables whose lattice value changed

    # Initial executable edges
    # Find all reachable blocks and add edges from entry
    # Actually SCCP starts by marking entry block executable, and pushing edges.
    exec_edges = set()
    exec_blocks = {entry}

    # Helper to get successors
    def get_succs(b):
        term = blocks[b].get("term", ["ret", ""])
        if term[0] == "jmp":
            return [term[1]]
        elif term[0] == "br":
            return [term[2], term[3]]
        return []

    # Push all outgoing edges of entry
    for s in get_succs(entry):
        flow_worklist.append((entry, s))

    # We also need instruction worklist (SSA worklist): variables or instructions to evaluate
    # Better: iterate until worklists are empty.

    def meet(v1, v2):
        if v1[0] == "TOP":
            return v2
        if v2[0] == "TOP":
            return v1
        if v1[0] == "CONST" and v2[0] == "CONST":
            if v1[1] == v2[1]:
                return v1
            else:
                return ("BOT",)
        return ("BOT",)

    # Evaluate instruction based on lattice values
    def eval_instr(inst, b):
        op = inst[0]
        if op == "const":
            _, dst, val = inst
            return ("CONST", int(val))
        elif op == "copy":
            _, dst, src = inst
            return lat_val.get(src, ("TOP",))
        elif op == "binop":
            _, dst, operator, a, b_var = inst
            va = lat_val.get(a, ("TOP",))
            vb = lat_val.get(b_var, ("TOP",))
            if va[0] == "TOP" or vb[0] == "TOP":
                return ("TOP",)
            if va[0] == "BOT" or vb[0] == "BOT":
                # Check if short-circuit or annihilation can happen, else BOT
                if operator == "and" and (va == ("CONST", 0) or vb == ("CONST", 0)):
                    return ("CONST", 0)
                if operator == "or" and (va != ("CONST", 0) or vb != ("CONST", 0)):
                    # wait, if one is non-zero constant, or is 1
                    pass
                return ("BOT",)
            
            # Both are CONST
            ia, ib = va[1], vb[1]
            try:
                if operator == "add": res = ia + ib
                elif operator == "sub": res = ia - ib
                elif operator == "mul": res = ia * ib
                elif operator == "div":
                    if ib == 0: return ("BOT",)
                    res = ia // ib
                elif operator == "mod":
                    if ib == 0: return ("BOT",)
                    res = ia % ib
                elif operator == "eq": res = 1 if ia == ib else 0
                elif operator == "lt": res = 1 if ia < ib else 0
                elif operator == "gt": res = 1 if ia > ib else 0
                elif operator == "and": res = 1 if (ia != 0 and ib != 0) else 0
                elif operator == "or": res = 1 if (ia != 0 or ib != 0) else 0
                else: res = 0
                return ("CONST", res)
            except Exception:
                return ("BOT",)
        elif op == "phi":
            _, dst, incoming = inst
            # Meet over executable incoming edges
            res = ("TOP",)
            for pred, var in incoming.items():
                if (pred, b) in exec_edges:
                    v_val = lat_val.get(var, ("TOP",))
                    res = meet(res, v_val)
            return res
        return ("BOT",)

    # Populate initial ssa worklist with all instructions
    instr_map = {} # dst -> (inst, block)
    for b, block in blocks.items():
        for inst in block.get("instrs", []):
            if inst[0] in ("const", "copy", "binop", "phi"):
                instr_map[inst[1]] = (inst, b)

    ssa_worklist = list(instr_map.keys())

    while flow_worklist or ssa_worklist:
        if flow_worklist:
            edge = flow_worklist.pop(0)
            if edge not in exec_edges:
                exec_edges.add(edge)
                src, dest = edge
                first_visit = dest not in exec_blocks
                exec_blocks.add(dest)
                
                # If first visit, add all instructions in dest to ssa_worklist
                if first_visit:
                    for inst in blocks[dest].get("instrs", []):
                        if inst[0] in ("const", "copy", "binop", "phi"):
                            if inst[1] not in ssa_worklist:
                                ssa_worklist.append(inst[1])
                    for s in get_succs(dest):
                        flow_worklist.append((dest, s))
                else:
                    # Re-evaluate phis in dest
                    for inst in blocks[dest].get("instrs", []):
                        if inst[0] == "phi":
                            if inst[1] not in ssa_worklist:
                                ssa_worklist.append(inst[1])
                    # Check terminator branch
                    term = blocks[dest].get("term", [])
                    if term[0] == "br":
                        cond = term[1]
                        cval = lat_val.get(cond, ("TOP",))
                        if cval[0] == "CONST":
                            target = term[2] if cval[1] != 0 else term[3]
                            if (dest, target) not in exec_edges:
                                flow_worklist.append((dest, target))
                        elif cval[0] == "BOT":
                            for s in get_succs(dest):
                                if (dest, s) not in exec_edges:
                                    flow_worklist.append((dest, s))

        elif ssa_worklist:
            v = ssa_worklist.pop(0)
            if v in instr_map:
                inst, b = instr_map[v]
                if b in exec_blocks:
                    old_val = lat_val[v]
                    new_val = eval_instr(inst, b)
                    if new_val != old_val:
                        lat_val[v] = new_val
                        # Add dependent instructions to ssa_worklist and branches to flow_worklist
                        # Find uses of v
                        for ob, oblk in blocks.items():
                            if ob not in exec_blocks:
                                continue
                            for oinst in oblk.get("instrs", []):
                                uses = get_uses(oinst)
                                if v in uses:
                                    if oinst[0] in ("const", "copy", "binop", "phi"):
                                        if oinst[1] not in ssa_worklist:
                                            ssa_worklist.append(oinst[1])
                            term = oblk.get("term", [])
                            if term[0] == "br" and term[1] == v:
                                cval = lat_val.get(v, ("TOP",))
                                if cval[0] == "CONST":
                                    target = term[2] if cval[1] != 0 else term[3]
                                    if (ob, target) not in exec_edges:
                                        flow_worklist.append((ob, target))
                                elif cval[0] == "BOT":
                                    for s in get_succs(ob):
                                        if (ob, s) not in exec_edges:
                                            flow_worklist.append((ob, s))

    # Rewrite CFG based on exec_blocks and lat_val
    new_blocks = {}
    for b in exec_blocks:
        if b not in blocks:
            continue
        blk = blocks[b]
        new_instrs = []
        for inst in blk.get("instrs", []):
            if inst[0] == "phi":
                _, dst, incoming = inst
                # Filter incoming to only exec edges
                new_incoming = {p: var for p, var in incoming.items() if (p, b) in exec_edges}
                # If phi is constant
                if lat_val.get(dst, ("TOP",))[0] == "CONST":
                    c = lat_val[dst][1]
                    new_instrs.append(["const", dst, c])
                elif len(new_incoming) == 1:
                    # Single predecessor phi -> copy
                    pred = list(new_incoming.keys())[0]
                    src = new_incoming[pred]
                    new_instrs.append(["copy", dst, src])
                elif len(new_incoming) == 0:
                    # No incoming executable edges, dead phi
                    pass
                else:
                    new_instrs.append(["phi", dst, new_incoming])
            else:
                dst = inst[1]
                if lat_val.get(dst, ("TOP",))[0] == "CONST":
                    c = lat_val[dst][1]
                    new_instrs.append(["const", dst, c])
                else:
                    # Check if operands can be replaced by constants
                    if inst[0] == "copy":
                        _, d, src = inst
                        if lat_val.get(src, ("TOP",))[0] == "CONST":
                            new_instrs.append(["const", d, lat_val[src][1]])
                        else:
                            new_instrs.append(inst)
                    elif inst[0] == "binop":
                        _, d, op, a, bb = inst
                        # If both are const, eval_instr already turned into const? Wait, insts themselves might not be rewritten unless we replace them.
                        # Actually if lat_val[d] is const, we already replaced with const. Otherwise keep inst with updated operands if needed.
                        # For safety, replace operand names if they are constant? No, constant propagation will replace usages or we can leave them.
                        new_instrs.append(inst)
                    else:
                        new_instrs.append(inst)

        term = blk.get("term", ["ret", ""])
        if term[0] == "br":
            cond = term[1]
            cval = lat_val.get(cond, ("TOP",))
            if cval[0] == "CONST":
                target = term[2] if cval[1] != 0 else term[3]
                term = ["jmp", target]
            else:
                # Replace cond with constant if cond is const
                if cval[0] == "CONST":
                    pass
        new_blocks[b] = {
            "instrs": new_instrs,
            "term": term
        }

    ssa_cfg["blocks"] = new_blocks

    # Dead Code Elimination (DCE) via Mark-and-Sweep on Use-Def chains
    # Roots: ret instructions and br instructions (their used variables)
    marked_insts = set() # instruction objects or dst variables
    worklist_dce = []

    # Map dst -> instruction
    dst_to_inst = {}
    for b, blk in new_blocks.items():
        for inst in blk.get("instrs", []):
            if inst[0] in ("const", "copy", "binop", "phi"):
                dst_to_inst[inst[1]] = inst

    # Seed worklist with roots (terms)
    for b, blk in new_blocks.items():
        term = blk.get("term", [])
        if term[0] == "ret":
            r = term[1]
            if r in dst_to_inst:
                marked_insts.add(r)
                worklist_dce.append(r)
        elif term[0] == "br":
            c = term[1]
            if c in dst_to_inst:
                marked_insts.add(c)
                worklist_dce.append(c)

    while worklist_dce:
        v = worklist_dce.pop(0)
        if v in dst_to_inst:
            inst = dst_to_inst[v]
            uses = get_uses(inst)
            for u in uses:
                if u in dst_to_inst and u not in marked_insts:
                    marked_insts.add(u)
                    worklist_dce.append(u)

    # Filter instrs to keep only marked ones (or parameters, or phis that are marked)
    # Note: parameters are not in dst_to_inst, so they are always kept if used.
    for b, blk in new_blocks.items():
        filtered_instrs = []
        for inst in blk.get("instrs", []):
            if inst[0] in ("const", "copy", "binop", "phi"):
                if inst[1] in marked_insts or inst[1] in params:
                    filtered_instrs.append(inst)
            else:
                filtered_instrs.append(inst)
        blk["instrs"] = filtered_instrs

    return ssa_cfg
