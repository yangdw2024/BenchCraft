#!/usr/bin/env python3
"""Zero-dependency Reference Stack-Based Bytecode VM with Closures, TCO, Exceptions & Mark-Sweep GC."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import sys
from typing import Any

MAX_FRAMES = 64
MAX_STACK = 4096

VALID_OPCODES = frozenset({
    "PUSH_NULL", "PUSH_BOOL", "PUSH_INT", "PUSH_STR", "POP", "DUP",
    "ADD", "SUB", "MUL", "DIV", "MOD", "EQ", "LT", "NOT",
    "LOAD_LOCAL", "STORE_LOCAL", "LOAD_UPVAL", "STORE_UPVAL",
    "MAKE_CLOSURE", "CALL", "TAIL_CALL", "RET", "JMP", "JMP_IF_FALSE",
    "MAKE_LIST", "LIST_GET", "LIST_SET", "LIST_LEN",
    "TRY_BEGIN", "TRY_END", "THROW", "PRINT", "HALT",
})


class VMExit(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Val:
    kind: str  # "null" | "bool" | "int" | "str" | "list" | "closure"
    data: Any = None


VAL_NULL = Val("null", None)


@dataclass
class HeapList:
    items: list[Val]


@dataclass
class HeapClosure:
    func_idx: int
    upvalues: list[int]


@dataclass
class HeapCell:
    value: Val


@dataclass
class FunctionDef:
    arity: int
    num_locals: int
    code: list[list[Any]]


@dataclass
class Frame:
    func_idx: int
    ip: int
    locals: list[Val]
    upvalues: list[int]
    open_cells: dict[int, int] = field(default_factory=dict)


@dataclass
class Handler:
    frame_depth: int
    stack_depth: int
    catch_ip: int


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _trunc_div(a: int, b: int) -> int:
    q = abs(a) // abs(b)
    return -q if (a < 0) ^ (b < 0) else q


def _is_truthy(v: Val) -> bool:
    if v.kind == "null":
        return False
    if v.kind == "bool":
        return bool(v.data)
    return True


def validate_program(raw: Any) -> list[FunctionDef]:
    if not isinstance(raw, dict) or "functions" not in raw:
        raise VMExit(3, "Program must be a JSON object with a 'functions' array")
    funcs_raw = raw["functions"]
    if not isinstance(funcs_raw, list) or not funcs_raw:
        raise VMExit(3, "'functions' must be a non-empty array")
    num_funcs = len(funcs_raw)
    result: list[FunctionDef] = []
    for fidx, fobj in enumerate(funcs_raw):
        if not isinstance(fobj, dict):
            raise VMExit(3, f"Function {fidx} must be an object")
        arity = fobj.get("arity")
        num_locals = fobj.get("num_locals")
        code = fobj.get("code")
        if not _is_int(arity) or arity < 0 or not _is_int(num_locals) or num_locals < arity:
            raise VMExit(3, f"Function {fidx} has invalid arity/num_locals")
        if not isinstance(code, list) or not code:
            raise VMExit(3, f"Function {fidx} 'code' must be a non-empty array")
        for pc, instr in enumerate(code):
            if not isinstance(instr, list) or not instr or not isinstance(instr[0], str):
                raise VMExit(3, f"Function {fidx} pc {pc}: invalid instruction")
            op = instr[0]
            if op not in VALID_OPCODES:
                raise VMExit(3, f"Function {fidx} pc {pc}: unknown opcode {op!r}")
            _validate_instr(fidx, pc, op, instr, num_funcs, num_locals, len(code))
        result.append(FunctionDef(arity=arity, num_locals=num_locals, code=code))
    if result[0].arity != 0:
        raise VMExit(3, "Entrypoint function 0 must have arity 0")
    return result


def _validate_instr(
    fidx: int, pc: int, op: str, instr: list[Any], num_funcs: int, num_locals: int, code_len: int
) -> None:
    argc = len(instr) - 1
    if op in ("PUSH_NULL", "POP", "DUP", "ADD", "SUB", "MUL", "DIV", "MOD", "EQ", "LT", "NOT",
              "RET", "LIST_GET", "LIST_SET", "LIST_LEN", "TRY_END", "THROW", "PRINT", "HALT"):
        if argc != 0:
            raise VMExit(3, f"Function {fidx} pc {pc}: {op} expects 0 operands")
    elif op == "PUSH_BOOL":
        if argc != 1 or not isinstance(instr[1], bool):
            raise VMExit(3, f"Function {fidx} pc {pc}: PUSH_BOOL expects bool")
    elif op == "PUSH_INT":
        if argc != 1 or not _is_int(instr[1]):
            raise VMExit(3, f"Function {fidx} pc {pc}: PUSH_INT expects int")
    elif op == "PUSH_STR":
        if argc != 1 or not isinstance(instr[1], str):
            raise VMExit(3, f"Function {fidx} pc {pc}: PUSH_STR expects str")
    elif op in ("LOAD_LOCAL", "STORE_LOCAL"):
        if argc != 1 or not _is_int(instr[1]) or not (0 <= instr[1] < num_locals):
            raise VMExit(3, f"Function {fidx} pc {pc}: {op} local index out of range")
    elif op in ("LOAD_UPVAL", "STORE_UPVAL", "CALL", "TAIL_CALL", "MAKE_LIST"):
        if argc != 1 or not _is_int(instr[1]) or instr[1] < 0:
            raise VMExit(3, f"Function {fidx} pc {pc}: {op} expects non-negative int")
    elif op in ("JMP", "JMP_IF_FALSE", "TRY_BEGIN"):
        if argc != 1 or not _is_int(instr[1]) or not (0 <= instr[1] < code_len):
            raise VMExit(3, f"Function {fidx} pc {pc}: {op} target ip out of range")
    elif op == "MAKE_CLOSURE":
        if argc != 2 or not _is_int(instr[1]) or not (0 <= instr[1] < num_funcs) or not isinstance(instr[2], list):
            raise VMExit(3, f"Function {fidx} pc {pc}: invalid MAKE_CLOSURE operands")
        for cap in instr[2]:
            if (not isinstance(cap, list) or len(cap) != 2
                    or not isinstance(cap[0], bool) or not _is_int(cap[1]) or cap[1] < 0):
                raise VMExit(3, f"Function {fidx} pc {pc}: invalid capture descriptor")
            if cap[0] and cap[1] >= num_locals:
                raise VMExit(3, f"Function {fidx} pc {pc}: local capture index out of range")


class MiniVM:
    def __init__(self, functions: list[FunctionDef], gas: int = 1_000_000, gc_threshold: int = 64) -> None:
        self.functions = functions
        self.gas = gas
        self.gc_threshold = gc_threshold
        self.stack: list[Val] = []
        self.frames: list[Frame] = [
            Frame(func_idx=0, ip=0, locals=[VAL_NULL] * functions[0].num_locals, upvalues=[])
        ]
        self.handlers: list[Handler] = []
        self.heap: dict[int, HeapList | HeapClosure | HeapCell] = {}
        self.next_obj_id = 1
        self.steps = 0
        self.max_frames = 1
        self.gc_runs = 0
        self.outputs: list[str] = []

    def _push(self, val: Val) -> None:
        if len(self.stack) >= MAX_STACK:
            raise VMExit(5, "Value stack overflow")
        self.stack.append(val)

    def _pop(self) -> Val:
        if not self.stack:
            raise VMExit(8, "Value stack underflow")
        return self.stack.pop()

    def _maybe_gc(self) -> None:
        if len(self.heap) >= self.gc_threshold:
            self._run_gc()

    def _run_gc(self) -> None:
        self.gc_runs += 1
        marked: set[int] = set()
        work: list[int] = []

        def mark_val(v: Val) -> None:
            if v.kind in ("list", "closure") and v.data not in marked:
                marked.add(v.data)
                work.append(v.data)

        def mark_id(oid: int) -> None:
            if oid not in marked:
                marked.add(oid)
                work.append(oid)

        for v in self.stack:
            mark_val(v)
        for fr in self.frames:
            for v in fr.locals:
                mark_val(v)
            for cid in fr.open_cells.values():
                mark_id(cid)
            for cid in fr.upvalues:
                mark_id(cid)

        while work:
            oid = work.pop()
            obj = self.heap.get(oid)
            if isinstance(obj, HeapList):
                for item in obj.items:
                    mark_val(item)
            elif isinstance(obj, HeapClosure):
                for cid in obj.upvalues:
                    mark_id(cid)
            elif isinstance(obj, HeapCell):
                mark_val(obj.value)

        dead = [oid for oid in self.heap if oid not in marked]
        for oid in dead:
            del self.heap[oid]

    def _alloc(self, obj: HeapList | HeapClosure | HeapCell) -> int:
        oid = self.next_obj_id
        self.next_obj_id += 1
        self.heap[oid] = obj
        return oid

    def _format_val(self, v: Val, in_list: bool = False, visiting: set[int] | None = None) -> str:
        if v.kind == "null":
            return "null"
        if v.kind == "bool":
            return "true" if v.data else "false"
        if v.kind == "int":
            return str(v.data)
        if v.kind == "str":
            if in_list:
                esc = v.data.replace("\\", "\\\\").replace('"', '\\"')
                return f'"{esc}"'
            return v.data
        if v.kind == "closure":
            return "<closure>"
        if v.kind == "list":
            vis = set() if visiting is None else visiting
            if v.data in vis:
                return "[...]"
            vis.add(v.data)
            obj = self.heap[v.data]
            assert isinstance(obj, HeapList)
            parts = [self._format_val(item, in_list=True, visiting=vis) for item in obj.items]
            vis.remove(v.data)
            return "[" + ", ".join(parts) + "]"
        return "null"

    def run(self) -> None:
        while self.frames:
            if self.steps >= self.gas:
                raise VMExit(6, "Gas limit exhausted")
            fr = self.frames[-1]
            fn = self.functions[fr.func_idx]
            if fr.ip >= len(fn.code):
                raise VMExit(8, "Instruction pointer out of bounds")
            instr = fn.code[fr.ip]
            fr.ip += 1
            self.steps += 1
            op = instr[0]

            if op == "PUSH_NULL":
                self._push(VAL_NULL)
            elif op == "PUSH_BOOL":
                self._push(Val("bool", instr[1]))
            elif op == "PUSH_INT":
                self._push(Val("int", instr[1]))
            elif op == "PUSH_STR":
                self._push(Val("str", instr[1]))
            elif op == "POP":
                self._pop()
            elif op == "DUP":
                if not self.stack:
                    raise VMExit(8, "Value stack underflow on DUP")
                self._push(self.stack[-1])
            elif op == "ADD":
                b, a = self._pop(), self._pop()
                if a.kind == "int" and b.kind == "int":
                    self._push(Val("int", a.data + b.data))
                elif a.kind == "str" and b.kind == "str":
                    self._push(Val("str", a.data + b.data))
                else:
                    raise VMExit(8, f"ADD type mismatch: {a.kind} and {b.kind}")
            elif op in ("SUB", "MUL", "DIV", "MOD"):
                b, a = self._pop(), self._pop()
                if a.kind != "int" or b.kind != "int":
                    raise VMExit(8, f"{op} expects two ints")
                if op == "SUB":
                    self._push(Val("int", a.data - b.data))
                elif op == "MUL":
                    self._push(Val("int", a.data * b.data))
                elif b.data == 0:
                    raise VMExit(8, f"{op} by zero")
                elif op == "DIV":
                    self._push(Val("int", _trunc_div(a.data, b.data)))
                else:
                    q = _trunc_div(a.data, b.data)
                    self._push(Val("int", a.data - q * b.data))
            elif op == "EQ":
                b, a = self._pop(), self._pop()
                self._push(Val("bool", a.kind == b.kind and a.data == b.data))
            elif op == "LT":
                b, a = self._pop(), self._pop()
                if a.kind == b.kind and a.kind in ("int", "str"):
                    self._push(Val("bool", a.data < b.data))
                else:
                    raise VMExit(8, f"LT type mismatch: {a.kind} and {b.kind}")
            elif op == "NOT":
                self._push(Val("bool", not _is_truthy(self._pop())))
            elif op == "LOAD_LOCAL":
                idx = instr[1]
                if idx in fr.open_cells:
                    cell = self.heap[fr.open_cells[idx]]
                    assert isinstance(cell, HeapCell)
                    self._push(cell.value)
                else:
                    self._push(fr.locals[idx])
            elif op == "STORE_LOCAL":
                idx = instr[1]
                val = self._pop()
                if idx in fr.open_cells:
                    cell = self.heap[fr.open_cells[idx]]
                    assert isinstance(cell, HeapCell)
                    cell.value = val
                else:
                    fr.locals[idx] = val
            elif op == "LOAD_UPVAL":
                idx = instr[1]
                if idx >= len(fr.upvalues):
                    raise VMExit(8, "Upvalue index out of range")
                cell = self.heap[fr.upvalues[idx]]
                assert isinstance(cell, HeapCell)
                self._push(cell.value)
            elif op == "STORE_UPVAL":
                idx = instr[1]
                if idx >= len(fr.upvalues):
                    raise VMExit(8, "Upvalue index out of range")
                cell = self.heap[fr.upvalues[idx]]
                assert isinstance(cell, HeapCell)
                cell.value = self._pop()
            elif op == "MAKE_CLOSURE":
                target_fn, captures = instr[1], instr[2]
                upvals: list[int] = []
                for is_local, slot in captures:
                    if is_local:
                        if slot not in fr.open_cells:
                            self._maybe_gc()
                            cid = self._alloc(HeapCell(fr.locals[slot]))
                            fr.open_cells[slot] = cid
                        upvals.append(fr.open_cells[slot])
                    else:
                        if slot >= len(fr.upvalues):
                            raise VMExit(8, "Upvalue capture index out of range")
                        upvals.append(fr.upvalues[slot])
                self._maybe_gc()
                cl_id = self._alloc(HeapClosure(target_fn, upvals))
                self._push(Val("closure", cl_id))
            elif op in ("CALL", "TAIL_CALL"):
                argc = instr[1]
                if len(self.stack) < argc + 1:
                    raise VMExit(8, "Value stack underflow on call")
                callee = self.stack[-(argc + 1)]
                if callee.kind != "closure":
                    raise VMExit(8, f"Cannot call non-closure value of kind {callee.kind}")
                cl_obj = self.heap[callee.data]
                assert isinstance(cl_obj, HeapClosure)
                target_def = self.functions[cl_obj.func_idx]
                if target_def.arity != argc:
                    raise VMExit(8, f"Arity mismatch: expected {target_def.arity}, got {argc}")
                if op == "CALL" and len(self.frames) >= MAX_FRAMES:
                    raise VMExit(5, "Call frame overflow")
                args = self.stack[-argc:] if argc > 0 else []
                del self.stack[-(argc + 1):]
                new_locals = list(args) + [VAL_NULL] * (target_def.num_locals - argc)
                new_frame = Frame(cl_obj.func_idx, 0, new_locals, list(cl_obj.upvalues))
                if op == "CALL":
                    self.frames.append(new_frame)
                    if len(self.frames) > self.max_frames:
                        self.max_frames = len(self.frames)
                else:
                    cur_depth = len(self.frames)
                    while self.handlers and self.handlers[-1].frame_depth >= cur_depth:
                        self.handlers.pop()
                    self.frames[-1] = new_frame
            elif op == "RET":
                ret_val = self._pop()
                self.frames.pop()
                cur_depth = len(self.frames)
                while self.handlers and self.handlers[-1].frame_depth > cur_depth:
                    self.handlers.pop()
                if not self.frames:
                    return
                self._push(ret_val)
            elif op == "JMP":
                fr.ip = instr[1]
            elif op == "JMP_IF_FALSE":
                if not _is_truthy(self._pop()):
                    fr.ip = instr[1]
            elif op == "MAKE_LIST":
                n = instr[1]
                if len(self.stack) < n:
                    raise VMExit(8, "Value stack underflow on MAKE_LIST")
                self._maybe_gc()
                items = self.stack[-n:] if n > 0 else []
                if n > 0:
                    del self.stack[-n:]
                lid = self._alloc(HeapList(list(items)))
                self._push(Val("list", lid))
            elif op == "LIST_GET":
                idx_v, lst_v = self._pop(), self._pop()
                if lst_v.kind != "list" or idx_v.kind != "int":
                    raise VMExit(8, "LIST_GET expects (list, int)")
                lobj = self.heap[lst_v.data]
                assert isinstance(lobj, HeapList)
                if not (0 <= idx_v.data < len(lobj.items)):
                    raise VMExit(8, "LIST_GET index out of bounds")
                self._push(lobj.items[idx_v.data])
            elif op == "LIST_SET":
                val_v, idx_v, lst_v = self._pop(), self._pop(), self._pop()
                if lst_v.kind != "list" or idx_v.kind != "int":
                    raise VMExit(8, "LIST_SET expects (list, int, val)")
                lobj = self.heap[lst_v.data]
                assert isinstance(lobj, HeapList)
                if not (0 <= idx_v.data < len(lobj.items)):
                    raise VMExit(8, "LIST_SET index out of bounds")
                lobj.items[idx_v.data] = val_v
            elif op == "LIST_LEN":
                lst_v = self._pop()
                if lst_v.kind != "list":
                    raise VMExit(8, "LIST_LEN expects list")
                lobj = self.heap[lst_v.data]
                assert isinstance(lobj, HeapList)
                self._push(Val("int", len(lobj.items)))
            elif op == "TRY_BEGIN":
                self.handlers.append(Handler(len(self.frames), len(self.stack), instr[1]))
            elif op == "TRY_END":
                if not self.handlers or self.handlers[-1].frame_depth != len(self.frames):
                    raise VMExit(8, "TRY_END without matching TRY_BEGIN")
                self.handlers.pop()
            elif op == "THROW":
                ex = self._pop()
                if not self.handlers:
                    raise VMExit(7, f"Uncaught exception: {self._format_val(ex)}")
                h = self.handlers.pop()
                del self.frames[h.frame_depth:]
                del self.stack[h.stack_depth:]
                self._push(ex)
                self.frames[-1].ip = h.catch_ip
            elif op == "PRINT":
                self.outputs.append(self._format_val(self._pop()))
            elif op == "HALT":
                return


def parse_args(argv: list[str]) -> tuple[int, int, bool]:
    gas = 1_000_000
    gc_threshold = 64
    stats = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--stats":
            stats = True
            i += 1
        elif arg == "--gas":
            if i + 1 >= len(argv):
                raise VMExit(3, "Missing value for --gas")
            try:
                gas = int(argv[i + 1])
            except ValueError:
                raise VMExit(3, "Invalid integer for --gas") from None
            if gas < 1:
                raise VMExit(3, "--gas must be >= 1")
            i += 2
        elif arg == "--gc-threshold":
            if i + 1 >= len(argv):
                raise VMExit(3, "Missing value for --gc-threshold")
            try:
                gc_threshold = int(argv[i + 1])
            except ValueError:
                raise VMExit(3, "Invalid integer for --gc-threshold") from None
            if gc_threshold < 1:
                raise VMExit(3, "--gc-threshold must be >= 1")
            i += 2
        else:
            raise VMExit(3, f"Unknown argument: {arg}")
    return gas, gc_threshold, stats


def main() -> int:
    try:
        gas, gc_threshold, show_stats = parse_args(sys.argv[1:])
        raw_text = sys.stdin.read()
        try:
            raw_obj = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise VMExit(3, f"Invalid JSON: {exc}") from None
        functions = validate_program(raw_obj)
        vm = MiniVM(functions, gas=gas, gc_threshold=gc_threshold)
        vm.run()
        for line in vm.outputs:
            sys.stdout.write(line + "\n")
        if show_stats:
            stats_obj = {
                "gc_runs": vm.gc_runs,
                "live_heap": len(vm.heap),
                "max_frames": vm.max_frames,
                "steps": vm.steps,
            }
            sys.stdout.write(json.dumps(stats_obj, sort_keys=True, separators=(",", ":")) + "\n")
        return 0
    except VMExit as exc:
        sys.stderr.write(exc.message + "\n")
        return exc.code


if __name__ == "__main__":
    raise SystemExit(main())
