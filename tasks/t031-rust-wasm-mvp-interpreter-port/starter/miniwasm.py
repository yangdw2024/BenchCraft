#!/usr/bin/env python3
"""MiniWasm: Deterministic zero-dependency WebAssembly Text (WAT-MVP) subset interpreter."""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any

PAGE_SIZE = 65536
MAX_MEM_PAGES = 16
MAX_CALL_DEPTH = 64
MAX_STACK_SIZE = 4096
DEFAULT_FUEL = 1_000_000

EXIT_PARSE = 2
EXIT_STACK_OVERFLOW = 5
EXIT_FUEL = 6
EXIT_INDIRECT_TRAP = 7
EXIT_ARITH_TRAP = 8
EXIT_MEM_OR_UNREACH = 9


class WasmError(Exception):
    def __init__(self, code: int, msg: str) -> None:
        super().__init__(msg)
        self.code = code
        self.msg = msg


def to_u32(v: int) -> int:
    return v & 0xFFFFFFFF


def to_i32(v: int) -> int:
    u = v & 0xFFFFFFFF
    return u - 0x100000000 if u >= 0x80000000 else u


def parse_i32(tok: str) -> int:
    s = tok
    if not s:
        raise WasmError(EXIT_PARSE, "empty integer literal")
    try:
        if s.startswith(("+0x", "+0X", "-0x", "-0X", "0x", "0X")):
            val = int(s, 16)
        else:
            val = int(s, 10)
    except ValueError as exc:
        raise WasmError(EXIT_PARSE, f"invalid i32 literal: {tok}") from exc
    if val < -0x80000000 or val > 0xFFFFFFFF:
        raise WasmError(EXIT_PARSE, f"i32 literal out of range: {tok}")
    return to_i32(val)


def parse_u32(tok: str) -> int:
    try:
        val = int(tok, 16) if tok.startswith(("0x", "0X")) else int(tok, 10)
    except ValueError as exc:
        raise WasmError(EXIT_PARSE, f"invalid unsigned integer: {tok}") from exc
    if val < 0 or val > 0xFFFFFFFF:
        raise WasmError(EXIT_PARSE, f"u32 literal out of range: {tok}")
    return val


def tokenize(src: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        if ch in " \t\r\n":
            i += 1
        elif ch == ";" and i + 1 < n and src[i + 1] == ";":
            i += 2
            while i < n and src[i] != "\n":
                i += 1
        elif ch == "(" and i + 1 < n and src[i + 1] == ";":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if src[i] == "(" and i + 1 < n and src[i + 1] == ";":
                    depth += 1
                    i += 2
                elif src[i] == ";" and i + 1 < n and src[i + 1] == ")":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            if depth != 0:
                raise WasmError(EXIT_PARSE, "unterminated block comment")
        elif ch in "()":
            tokens.append(ch)
            i += 1
        else:
            start = i
            while i < n and src[i] not in " \t\r\n()":
                if src[i] == ";" and i + 1 < n and src[i + 1] == ";":
                    break
                i += 1
            tokens.append(src[start:i])
    return tokens


def parse_sexpr(tokens: list[str]) -> list[Any]:
    pos = 0

    def parse_one() -> Any:
        nonlocal pos
        if pos >= len(tokens):
            raise WasmError(EXIT_PARSE, "unexpected end of input")
        tok = tokens[pos]
        if tok == "(":
            pos += 1
            lst: list[Any] = []
            while pos < len(tokens) and tokens[pos] != ")":
                lst.append(parse_one())
            if pos >= len(tokens):
                raise WasmError(EXIT_PARSE, "missing closing ')'")
            pos += 1
            return lst
        if tok == ")":
            raise WasmError(EXIT_PARSE, "unexpected ')'")
        pos += 1
        return tok

    root = parse_one()
    if pos != len(tokens):
        raise WasmError(EXIT_PARSE, f"unexpected trailing token: {tokens[pos]}")
    if not isinstance(root, list) or not root or root[0] != "module":
        raise WasmError(EXIT_PARSE, "top-level form must be (module ...)")
    return root


@dataclass
class GlobalDef:
    name: str
    mutable: bool
    init: int


@dataclass
class FuncDef:
    name: str
    param_count: int
    has_result: bool
    local_count: int
    code: list[tuple[Any, ...]] = field(default_factory=list)


@dataclass
class Module:
    memory_pages: int
    globals_def: list[GlobalDef]
    funcs: list[FuncDef]
    func_map: dict[str, int]
    table: list[int]  # -1 represents built-in $host.print


SIMPLE_OPS = frozenset({
    "nop", "drop", "select", "unreachable", "return",
    "i32.add", "i32.sub", "i32.mul", "i32.div_s", "i32.div_u",
    "i32.rem_s", "i32.rem_u", "i32.and", "i32.or", "i32.xor",
    "i32.shl", "i32.shr_s", "i32.shr_u", "i32.rotl",
    "i32.clz", "i32.popcnt", "i32.eqz",
    "i32.eq", "i32.ne", "i32.lt_s", "i32.lt_u",
    "i32.gt_s", "i32.gt_u", "i32.le_s", "i32.le_u",
    "i32.ge_s", "i32.ge_u",
})

MEM_OPS = frozenset({"i32.load", "i32.store", "i32.load8_u", "i32.load8_s", "i32.store8"})


def _is_ident(x: Any) -> bool:
    return isinstance(x, str) and len(x) >= 2 and x.startswith("$")


def _resolve_index(tok: Any, name_map: dict[str, int], count: int, kind: str) -> int:
    if not isinstance(tok, str):
        raise WasmError(EXIT_PARSE, f"expected {kind} index or name")
    if tok.startswith("$"):
        if tok not in name_map:
            raise WasmError(EXIT_PARSE, f"unknown {kind}: {tok}")
        return name_map[tok]
    idx = parse_u32(tok)
    if idx >= count:
        raise WasmError(EXIT_PARSE, f"{kind} index out of range: {idx}")
    return idx


def parse_module(src: str) -> Module:
    root = parse_sexpr(tokenize(src))
    mem_pages: int | None = None
    globals_def: list[GlobalDef] = []
    global_map: dict[str, int] = {}
    table_names: list[str] | None = None
    raw_funcs: list[list[Any]] = []
    func_map: dict[str, int] = {}

    for item in root[1:]:
        if not isinstance(item, list) or not item or not isinstance(item[0], str):
            raise WasmError(EXIT_PARSE, "invalid module field")
        tag = item[0]
        if tag == "memory":
            if mem_pages is not None or len(item) != 2 or not isinstance(item[1], str):
                raise WasmError(EXIT_PARSE, "invalid or duplicate (memory N)")
            pages = parse_u32(item[1])
            if pages > MAX_MEM_PAGES:
                raise WasmError(EXIT_PARSE, f"memory pages {pages} exceeds max {MAX_MEM_PAGES}")
            mem_pages = pages
        elif tag == "global":
            if len(item) != 4 or not _is_ident(item[1]):
                raise WasmError(EXIT_PARSE, "invalid (global ...) form")
            gname = item[1]
            if gname in global_map:
                raise WasmError(EXIT_PARSE, f"duplicate global: {gname}")
            gtype = item[2]
            if gtype == "i32":
                mutable = False
            elif gtype == ["mut", "i32"]:
                mutable = True
            else:
                raise WasmError(EXIT_PARSE, f"invalid global type: {gtype}")
            init_expr = item[3]
            if not (isinstance(init_expr, list) and len(init_expr) == 2 and init_expr[0] == "i32.const" and isinstance(init_expr[1], str)):
                raise WasmError(EXIT_PARSE, "global initializer must be (i32.const V)")
            global_map[gname] = len(globals_def)
            globals_def.append(GlobalDef(gname, mutable, parse_i32(init_expr[1])))
        elif tag == "table":
            if table_names is not None:
                raise WasmError(EXIT_PARSE, "duplicate (table ...) declaration")
            table_names = []
            for fn_tok in item[1:]:
                if not _is_ident(fn_tok):
                    raise WasmError(EXIT_PARSE, f"table entry must be function name: {fn_tok}")
                table_names.append(fn_tok)
        elif tag == "func":
            if len(item) < 2 or not _is_ident(item[1]):
                raise WasmError(EXIT_PARSE, "func must have a $name")
            fname = item[1]
            if fname == "$host.print" or fname in func_map:
                raise WasmError(EXIT_PARSE, f"invalid or duplicate func name: {fname}")
            func_map[fname] = len(raw_funcs)
            raw_funcs.append(item)
        else:
            raise WasmError(EXIT_PARSE, f"unknown module field: {tag}")

    table: list[int] = []
    if table_names is not None:
        for fn_tok in table_names:
            if fn_tok == "$host.print":
                table.append(-1)
            elif fn_tok in func_map:
                table.append(func_map[fn_tok])
            else:
                raise WasmError(EXIT_PARSE, f"unknown function in table: {fn_tok}")

    funcs: list[FuncDef] = []
    for raw in raw_funcs:
        funcs.append(_compile_func(raw, func_map, globals_def, global_map))
    return Module(mem_pages or 0, globals_def, funcs, func_map, table)


def _compile_func(
    raw: list[Any],
    func_map: dict[str, int],
    globals_def: list[GlobalDef],
    global_map: dict[str, int],
) -> FuncDef:
    fname: str = raw[1]
    pos = 2
    local_map: dict[str, int] = {}
    param_count = 0
    has_result = False

    while pos < len(raw) and isinstance(raw[pos], list) and raw[pos] and raw[pos][0] == "param":
        clause = raw[pos]
        if len(clause) == 3 and _is_ident(clause[1]) and clause[2] == "i32":
            if clause[1] in local_map:
                raise WasmError(EXIT_PARSE, f"duplicate param {clause[1]} in {fname}")
            local_map[clause[1]] = param_count
            param_count += 1
        elif len(clause) >= 2 and all(t == "i32" for t in clause[1:]):
            param_count += len(clause) - 1
        else:
            raise WasmError(EXIT_PARSE, f"invalid param clause in {fname}")
        pos += 1

    if pos < len(raw) and isinstance(raw[pos], list) and raw[pos] and raw[pos][0] == "result":
        if raw[pos] != ["result", "i32"]:
            raise WasmError(EXIT_PARSE, f"invalid result clause in {fname}")
        has_result = True
        pos += 1

    local_count = param_count
    while pos < len(raw) and isinstance(raw[pos], list) and raw[pos] and raw[pos][0] == "local":
        clause = raw[pos]
        if len(clause) == 3 and _is_ident(clause[1]) and clause[2] == "i32":
            if clause[1] in local_map:
                raise WasmError(EXIT_PARSE, f"duplicate local {clause[1]} in {fname}")
            local_map[clause[1]] = local_count
            local_count += 1
        elif len(clause) >= 2 and all(t == "i32" for t in clause[1:]):
            local_count += len(clause) - 1
        else:
            raise WasmError(EXIT_PARSE, f"invalid local clause in {fname}")
        pos += 1

    code: list[tuple[Any, ...]] = []
    # Control stack entries: [kind, open_pc, else_pc_or_None, arity]
    ctrl: list[list[Any]] = [["func", 0, None, 1 if has_result else 0]]

    while pos < len(raw):
        item = raw[pos]
        pos += 1
        if not isinstance(item, str):
            raise WasmError(EXIT_PARSE, f"unexpected S-expression in body of {fname}: {item}")

        if item in SIMPLE_OPS:
            code.append((item,))
        elif item == "i32.const":
            if pos >= len(raw) or not isinstance(raw[pos], str):
                raise WasmError(EXIT_PARSE, "i32.const expects literal")
            code.append(("i32.const", parse_i32(raw[pos])))
            pos += 1
        elif item in ("local.get", "local.set", "local.tee"):
            if pos >= len(raw):
                raise WasmError(EXIT_PARSE, f"{item} expects local index")
            idx = _resolve_index(raw[pos], local_map, local_count, "local")
            pos += 1
            code.append((item, idx))
        elif item in ("global.get", "global.set"):
            if pos >= len(raw):
                raise WasmError(EXIT_PARSE, f"{item} expects global index")
            idx = _resolve_index(raw[pos], global_map, len(globals_def), "global")
            pos += 1
            if item == "global.set" and not globals_def[idx].mutable:
                raise WasmError(EXIT_PARSE, f"cannot mutate immutable global {globals_def[idx].name}")
            code.append((item, idx))
        elif item in MEM_OPS:
            offset = 0
            if pos < len(raw) and isinstance(raw[pos], str) and raw[pos].startswith("offset="):
                offset = parse_u32(raw[pos][7:])
                pos += 1
            code.append((item, offset))
        elif item in ("block", "loop", "if"):
            arity = 0
            if pos < len(raw) and isinstance(raw[pos], list) and raw[pos] and raw[pos][0] == "result":
                if raw[pos] != ["result", "i32"]:
                    raise WasmError(EXIT_PARSE, f"invalid block result type in {fname}")
                arity = 1
                pos += 1
            open_pc = len(code)
            code.append((item, arity, -1, -1))  # (op, arity, else_pc, end_pc)
            ctrl.append([item, open_pc, None, arity])
        elif item == "else":
            if len(ctrl) <= 1 or ctrl[-1][0] != "if" or ctrl[-1][2] is not None:
                raise WasmError(EXIT_PARSE, f"misplaced else in {fname}")
            else_pc = len(code)
            ctrl[-1][2] = else_pc
            code.append(("else", -1))  # patched with end_pc
        elif item == "end":
            if len(ctrl) <= 1:
                raise WasmError(EXIT_PARSE, f"unmatched end in {fname}")
            kind, open_pc, else_pc, arity = ctrl.pop()
            end_pc = len(code)
            code.append(("end",))
            code[open_pc] = (kind, arity, -1 if else_pc is None else else_pc, end_pc)
            if else_pc is not None:
                code[else_pc] = ("else", end_pc)
        elif item in ("br", "br_if"):
            if pos >= len(raw) or not isinstance(raw[pos], str):
                raise WasmError(EXIT_PARSE, f"{item} expects depth")
            depth = parse_u32(raw[pos])
            pos += 1
            if depth >= len(ctrl):
                raise WasmError(EXIT_PARSE, f"{item} depth {depth} out of range in {fname}")
            code.append((item, depth))
        elif item == "call":
            if pos >= len(raw) or not isinstance(raw[pos], str):
                raise WasmError(EXIT_PARSE, "call expects function name")
            target_tok = raw[pos]
            pos += 1
            if target_tok == "$host.print":
                code.append(("call", -1))
            elif target_tok in func_map:
                code.append(("call", func_map[target_tok]))
            else:
                raise WasmError(EXIT_PARSE, f"unknown call target: {target_tok}")
        elif item == "call_indirect":
            sig_params = 0
            sig_result = False
            while pos < len(raw) and isinstance(raw[pos], list) and raw[pos] and raw[pos][0] == "param":
                cl = raw[pos]
                if len(cl) == 3 and _is_ident(cl[1]) and cl[2] == "i32":
                    sig_params += 1
                elif len(cl) >= 2 and all(t == "i32" for t in cl[1:]):
                    sig_params += len(cl) - 1
                else:
                    raise WasmError(EXIT_PARSE, f"invalid call_indirect param in {fname}")
                pos += 1
            if pos < len(raw) and isinstance(raw[pos], list) and raw[pos] and raw[pos][0] == "result":
                if raw[pos] != ["result", "i32"]:
                    raise WasmError(EXIT_PARSE, f"invalid call_indirect result in {fname}")
                sig_result = True
                pos += 1
            code.append(("call_indirect", sig_params, sig_result))
        else:
            raise WasmError(EXIT_PARSE, f"unknown instruction {item!r} in {fname}")

    if len(ctrl) != 1:
        raise WasmError(EXIT_PARSE, f"unclosed block/loop/if in {fname}")
    return FuncDef(fname, param_count, has_result, local_count, code)


@dataclass
class Label:
    kind: str  # "func" | "block" | "loop" | "if"
    start_pc: int
    end_pc: int
    stack_height: int
    arity: int


@dataclass
class Frame:
    func_idx: int
    pc: int
    locals_arr: list[int]
    labels: list[Label]


def execute(mod: Module, entry_name: str, entry_args: list[int], fuel: int) -> tuple[list[int], int | None]:
    norm_entry = entry_name if entry_name.startswith("$") else f"${entry_name}"
    if norm_entry not in mod.func_map:
        raise WasmError(EXIT_PARSE, f"entry function not found: {norm_entry}")
    entry_idx = mod.func_map[norm_entry]
    entry_fn = mod.funcs[entry_idx]
    if len(entry_args) != entry_fn.param_count:
        raise WasmError(EXIT_PARSE, f"entry {norm_entry} expects {entry_fn.param_count} args, got {len(entry_args)}")

    mem = bytearray(mod.memory_pages * PAGE_SIZE)
    globals_val = [g.init for g in mod.globals_def]
    stack: list[int] = []
    prints: list[int] = []

    def push(v: int) -> None:
        if len(stack) >= MAX_STACK_SIZE:
            raise WasmError(EXIT_STACK_OVERFLOW, "value stack overflow")
        stack.append(to_i32(v))

    def pop() -> int:
        if not stack:
            raise WasmError(EXIT_MEM_OR_UNREACH, "value stack underflow")
        return stack.pop()

    def make_frame(fidx: int, args: list[int]) -> Frame:
        fn = mod.funcs[fidx]
        loc = [0] * fn.local_count
        for i, a in enumerate(args):
            loc[i] = to_i32(a)
        root_lbl = Label("func", 0, len(fn.code), len(stack), 1 if fn.has_result else 0)
        return Frame(fidx, 0, loc, [root_lbl])

    frames: list[Frame] = [make_frame(entry_idx, entry_args)]

    def do_branch(frame: Frame, depth: int) -> bool:
        # Returns True if branching exited the function
        target_idx = len(frame.labels) - 1 - depth
        if target_idx < 0:
            raise WasmError(EXIT_MEM_OR_UNREACH, "invalid branch depth at runtime")
        target = frame.labels[target_idx]
        if target.kind == "loop":
            del frame.labels[target_idx + 1 :]
            del stack[target.stack_height :]
            frame.pc = target.start_pc
            return False
        keep: list[int] = []
        if target.arity == 1:
            keep.append(pop())
        if len(stack) < target.stack_height:
            raise WasmError(EXIT_MEM_OR_UNREACH, "stack underflow on branch unwind")
        del stack[target.stack_height :]
        for v in keep:
            push(v)
        del frame.labels[target_idx:]
        if target.kind == "func":
            return True
        frame.pc = target.end_pc + 1
        return False

    def invoke(target_idx: int) -> None:
        if target_idx == -1:
            prints.append(pop())
            return
        if len(frames) >= MAX_CALL_DEPTH:
            raise WasmError(EXIT_STACK_OVERFLOW, "call stack overflow")
        callee = mod.funcs[target_idx]
        args = [0] * callee.param_count
        for i in range(callee.param_count - 1, -1, -1):
            args[i] = pop()
        frames.append(make_frame(target_idx, args))

    while frames:
        frame = frames[-1]
        fn = mod.funcs[frame.func_idx]
        if frame.pc >= len(fn.code):
            root = frame.labels[0]
            keep_ret = [pop()] if root.arity == 1 else []
            if len(stack) < root.stack_height:
                raise WasmError(EXIT_MEM_OR_UNREACH, "stack underflow on return")
            del stack[root.stack_height :]
            for v in keep_ret:
                push(v)
            frames.pop()
            continue

        if fuel <= 0:
            raise WasmError(EXIT_FUEL, "fuel exhausted")
        fuel -= 1

        ins = fn.code[frame.pc]
        op = ins[0]
        frame.pc += 1

        if op == "nop":
            pass
        elif op == "unreachable":
            raise WasmError(EXIT_MEM_OR_UNREACH, "unreachable executed")
        elif op == "i32.const":
            push(ins[1])
        elif op == "drop":
            pop()
        elif op == "select":
            c = pop()
            v2 = pop()
            v1 = pop()
            push(v1 if c != 0 else v2)
        elif op == "local.get":
            push(frame.locals_arr[ins[1]])
        elif op == "local.set":
            frame.locals_arr[ins[1]] = pop()
        elif op == "local.tee":
            val = pop()
            frame.locals_arr[ins[1]] = val
            push(val)
        elif op == "global.get":
            push(globals_val[ins[1]])
        elif op == "global.set":
            globals_val[ins[1]] = pop()
        elif op == "block":
            _, arity, _, end_pc = ins
            frame.labels.append(Label("block", frame.pc, end_pc, len(stack), arity))
        elif op == "loop":
            _, arity, _, end_pc = ins
            frame.labels.append(Label("loop", frame.pc, end_pc, len(stack), arity))
        elif op == "if":
            _, arity, else_pc, end_pc = ins
            cond = pop()
            if cond != 0:
                frame.labels.append(Label("if", frame.pc, end_pc, len(stack), arity))
            elif else_pc != -1:
                frame.labels.append(Label("if", else_pc + 1, end_pc, len(stack), arity))
                frame.pc = else_pc + 1
            else:
                frame.pc = end_pc + 1
        elif op == "else":
            end_pc = ins[1]
            frame.labels.pop()
            frame.pc = end_pc + 1
        elif op == "end":
            frame.labels.pop()
        elif op == "br":
            if do_branch(frame, ins[1]):
                frames.pop()
        elif op == "br_if":
            cond = pop()
            if cond != 0 and do_branch(frame, ins[1]):
                frames.pop()
        elif op == "return":
            do_branch(frame, len(frame.labels) - 1)
            frames.pop()
        elif op == "call":
            invoke(ins[1])
        elif op == "call_indirect":
            _, sig_params, sig_result = ins
            idx = pop()
            if idx < 0 or idx >= len(mod.table):
                raise WasmError(EXIT_INDIRECT_TRAP, f"call_indirect index out of bounds: {idx}")
            target_idx = mod.table[idx]
            if target_idx == -1:
                t_params, t_result = 1, False
            else:
                tfn = mod.funcs[target_idx]
                t_params, t_result = tfn.param_count, tfn.has_result
            if t_params != sig_params or t_result != sig_result:
                raise WasmError(EXIT_INDIRECT_TRAP, "call_indirect signature mismatch")
            invoke(target_idx)
        elif op == "i32.eqz":
            push(1 if pop() == 0 else 0)
        elif op == "i32.clz":
            ua = to_u32(pop())
            push(32 if ua == 0 else 32 - ua.bit_length())
        elif op == "i32.popcnt":
            push(to_u32(pop()).bit_count())
        elif op in MEM_OPS:
            offset = ins[1]
            if op in ("i32.store", "i32.store8"):
                val = pop()
                addr = pop()
                ea = to_u32(addr) + offset
                width = 4 if op == "i32.store" else 1
                if ea + width > len(mem):
                    raise WasmError(EXIT_MEM_OR_UNREACH, f"memory store OOB at {ea}")
                if width == 4:
                    mem[ea : ea + 4] = to_u32(val).to_bytes(4, "little")
                else:
                    mem[ea] = val & 0xFF
            else:
                addr = pop()
                ea = to_u32(addr) + offset
                width = 4 if op == "i32.load" else 1
                if ea + width > len(mem):
                    raise WasmError(EXIT_MEM_OR_UNREACH, f"memory load OOB at {ea}")
                if op == "i32.load":
                    push(int.from_bytes(mem[ea : ea + 4], "little", signed=True))
                elif op == "i32.load8_u":
                    push(mem[ea])
                else:
                    b = mem[ea]
                    push(b - 256 if b >= 128 else b)
        else:
            b = pop()
            a = pop()
            if op == "i32.add":
                push(a + b)
            elif op == "i32.sub":
                push(a - b)
            elif op == "i32.mul":
                push(a * b)
            elif op == "i32.div_s":
                if b == 0 or (a == -0x80000000 and b == -1):
                    raise WasmError(EXIT_ARITH_TRAP, "i32.div_s trap")
                q = abs(a) // abs(b)
                push(-q if (a < 0) ^ (b < 0) else q)
            elif op == "i32.div_u":
                ub = to_u32(b)
                if ub == 0:
                    raise WasmError(EXIT_ARITH_TRAP, "i32.div_u division by zero")
                push(to_u32(a) // ub)
            elif op == "i32.rem_s":
                if b == 0:
                    raise WasmError(EXIT_ARITH_TRAP, "i32.rem_s division by zero")
                if a == -0x80000000 and b == -1:
                    push(0)
                else:
                    r = abs(a) % abs(b)
                    push(-r if a < 0 else r)
            elif op == "i32.rem_u":
                ub = to_u32(b)
                if ub == 0:
                    raise WasmError(EXIT_ARITH_TRAP, "i32.rem_u division by zero")
                push(to_u32(a) % ub)
            elif op == "i32.and":
                push(to_u32(a) & to_u32(b))
            elif op == "i32.or":
                push(to_u32(a) | to_u32(b))
            elif op == "i32.xor":
                push(to_u32(a) ^ to_u32(b))
            elif op == "i32.shl":
                push(to_u32(a) << (b & 31))
            elif op == "i32.shr_s":
                push(a >> (b & 31))
            elif op == "i32.shr_u":
                push(to_u32(a) >> (b & 31))
            elif op == "i32.rotl":
                s = b & 31
                ua = to_u32(a)
                push(((ua << s) | (ua >> ((32 - s) & 31))) & 0xFFFFFFFF)
            elif op == "i32.eq":
                push(1 if a == b else 0)
            elif op == "i32.ne":
                push(1 if a != b else 0)
            elif op == "i32.lt_s":
                push(1 if a < b else 0)
            elif op == "i32.lt_u":
                push(1 if to_u32(a) < to_u32(b) else 0)
            elif op == "i32.gt_s":
                push(1 if a > b else 0)
            elif op == "i32.gt_u":
                push(1 if to_u32(a) > to_u32(b) else 0)
            elif op == "i32.le_s":
                push(1 if a <= b else 0)
            elif op == "i32.le_u":
                push(1 if to_u32(a) <= to_u32(b) else 0)
            elif op == "i32.ge_s":
                push(1 if a >= b else 0)
            elif op == "i32.ge_u":
                push(1 if to_u32(a) >= to_u32(b) else 0)
            else:
                raise WasmError(EXIT_PARSE, f"unhandled op: {op}")

    ret_val = stack[-1] if entry_fn.has_result and stack else None
    return prints, ret_val


def parse_cli(argv: list[str]) -> tuple[str, list[int], int]:
    entry = "main"
    args_list: list[int] = []
    fuel = DEFAULT_FUEL
    i = 0
    while i < len(argv):
        flag = argv[i]
        if flag == "--entry":
            if i + 1 >= len(argv):
                raise WasmError(EXIT_PARSE, "--entry requires a function name")
            entry = argv[i + 1]
            i += 2
        elif flag == "--args":
            if i + 1 >= len(argv):
                raise WasmError(EXIT_PARSE, "--args requires a comma-separated list")
            raw_args = argv[i + 1].strip()
            args_list = [parse_i32(x.strip()) for x in raw_args.split(",")] if raw_args else []
            i += 2
        elif flag == "--fuel":
            if i + 1 >= len(argv):
                raise WasmError(EXIT_PARSE, "--fuel requires an integer")
            try:
                fuel = int(argv[i + 1], 10)
            except ValueError as exc:
                raise WasmError(EXIT_PARSE, f"invalid --fuel value: {argv[i + 1]}") from exc
            if fuel < 1:
                raise WasmError(EXIT_PARSE, "--fuel must be >= 1")
            i += 2
        else:
            raise WasmError(EXIT_PARSE, f"unknown CLI flag: {flag}")
    return entry, args_list, fuel


def main() -> None:
    try:
        entry, args_list, fuel = parse_cli(sys.argv[1:])
        src = sys.stdin.read()
        mod = parse_module(src)
        prints, ret_val = execute(mod, entry, args_list, fuel)
    except WasmError as err:
        sys.stderr.write(f"error: {err.msg}\n")
        sys.exit(err.code)

    out_parts = [f"{v}\n" for v in prints]
    if ret_val is not None:
        out_parts.append(f"{ret_val}\n")
    else:
        out_parts.append("\n")
    sys.stdout.write("".join(out_parts))


if __name__ == "__main__":
    main()
