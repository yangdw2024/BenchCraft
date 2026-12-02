use std::collections::{HashMap, HashSet};
use std::io::{self, Read};

const MAX_FRAMES: usize = 64;
const MAX_STACK: usize = 4096;

#[derive(Clone, Debug, PartialEq)]
enum ValKind {
    Null,
    Bool,
    Int,
    Str,
    List,
    Closure,
}

#[derive(Clone, Debug)]
struct Val {
    kind: ValKind,
    data: i64,
    sdata: String,
}

impl Val {
    fn null() -> Self {
        Val { kind: ValKind::Null, data: 0, sdata: String::new() }
    }
    fn bool(b: bool) -> Self {
        Val { kind: ValKind::Bool, data: if b { 1 } else { 0 }, sdata: String::new() }
    }
    fn int(i: i64) -> Self {
        Val { kind: ValKind::Int, data: i, sdata: String::new() }
    }
    fn str(s: String) -> Self {
        Val { kind: ValKind::Str, data: 0, sdata: s }
    }
    fn list(id: usize) -> Self {
        Val { kind: ValKind::List, data: id as i64, sdata: String::new() }
    }
    fn closure(id: usize) -> Self {
        Val { kind: ValKind::Closure, data: id as i64, sdata: String::new() }
    }

    fn is_truthy(&self) -> bool {
        match self.kind {
            ValKind::Null => false,
            ValKind::Bool => self.data != 0,
            _ => true,
        }
    }
}

#[derive(Clone, Debug)]
enum HeapObj {
    List(Vec<Val>),
    Closure(usize, Vec<usize>),
    Cell(Val),
}

#[derive(Clone, Debug)]
struct FunctionDef {
    arity: usize,
    num_locals: usize,
    code: Vec<Vec<serde_json::Value>>,
}

#[derive(Clone, Debug)]
struct Frame {
    func_idx: usize,
    ip: usize,
    locals: Vec<Val>,
    upvalues: Vec<usize>,
    open_cells: HashMap<usize, usize>,
}

#[derive(Clone, Debug)]
struct Handler {
    frame_depth: usize,
    stack_depth: usize,
    catch_ip: usize,
}

struct VMExit {
    code: i32,
    message: String,
}

struct MiniVM {
    functions: Vec<FunctionDef>,
    gas: usize,
    gc_threshold: usize,
    stack: Vec<Val>,
    frames: Vec<Frame>,
    handlers: Vec<Handler>,
    heap: HashMap<usize, HeapObj>,
    next_obj_id: usize,
    steps: usize,
    max_frames: usize,
    gc_runs: usize,
    outputs: Vec<String>,
}

fn trunc_div(a: i64, b: i64) -> i64 {
    let q = a.abs() / b.abs();
    if (a < 0) ^ (b < 0) { -q } else { q }
}

impl MiniVM {
    fn new(functions: Vec<FunctionDef>, gas: usize, gc_threshold: usize) -> Self {
        let f0 = &functions[0];
        let root_frame = Frame {
            func_idx: 0,
            ip: 0,
            locals: vec![Val::null(); f0.num_locals],
            upvalues: vec![],
            open_cells: HashMap::new(),
        };
        MiniVM {
            functions,
            gas,
            gc_threshold,
            stack: Vec::new(),
            frames: vec![root_frame],
            handlers: Vec::new(),
            heap: HashMap::new(),
            next_obj_id: 1,
            steps: 0,
            max_frames: 1,
            gc_runs: 0,
            outputs: Vec::new(),
        }
    }

    fn push(&mut self, val: Val) -> Result<(), VMExit> {
        if self.stack.len() >= MAX_STACK {
            return Err(VMExit { code: 5, message: "Value stack overflow".to_string() });
        }
        self.stack.push(val);
        Ok(())
    }

    fn pop(&mut self) -> Result<Val, VMExit> {
        self.stack.pop().ok_or_else(|| VMExit {
            code: 8,
            message: "Value stack underflow".to_string(),
        })
    }

    fn maybe_gc(&mut self) -> Result<(), VMExit> {
        if self.heap.len() >= self.gc_threshold {
            self.run_gc();
        }
        Ok(())
    }

    fn run_gc(&mut self) {
        self.gc_runs += 1;
        let mut marked = HashSet::new();
        let mut work = Vec::new();

        let mut mark_val = |v: &Val, marked: &mut HashSet<usize>, work: &mut Vec<usize>| {
            if matches!(v.kind, ValKind::List | ValKind::Closure) {
                let oid = v.data as usize;
                if marked.insert(oid) {
                    work.push(oid);
                }
            }
        };

        let mut mark_id = |oid: usize, marked: &mut HashSet<usize>, work: &mut Vec<usize>| {
            if marked.insert(oid) {
                work.push(oid);
            }
        };

        for v in &self.stack {
            mark_val(v, &mut marked, &mut work);
        }
        for fr in &self.frames {
            for v in &fr.locals {
                mark_val(v, &mut marked, &mut work);
            }
            for &cid in fr.open_cells.values() {
                mark_id(cid, &mut marked, &mut work);
            }
            for &cid in &fr.upvalues {
                mark_id(cid, &mut marked, &mut work);
            }
        }

        while let Some(oid) = work.pop() {
            if let Some(obj) = self.heap.get(&oid) {
                match obj {
                    HeapObj::List(items) => {
                        for item in items {
                            mark_val(item, &mut marked, &mut work);
                        }
                    }
                    HeapObj::Closure(_, upvals) => {
                        for &cid in upvals {
                            mark_id(cid, &mut marked, &mut work);
                        }
                    }
                    HeapObj::Cell(val) => {
                        mark_val(val, &mut marked, &mut work);
                    }
                }
            }
        }

        self.heap.retain(|oid, _| marked.contains(oid));
    }

    fn alloc(&mut self, obj: HeapObj) -> usize {
        let oid = self.next_obj_id;
        self.next_obj_id += 1;
        self.heap.insert(oid, obj);
        oid
    }

    fn format_val(&self, v: &Val, in_list: bool, visiting: &mut HashSet<usize>) -> String {
        match v.kind {
            ValKind::Null => "null".to_string(),
            ValKind::Bool => if v.data != 0 { "true".to_string() } else { "false".to_string() },
            ValKind::Int => v.data.to_string(),
            ValKind::Str => {
                if in_list {
                    let esc = v.sdata.replace('\\', "\\\\").replace('"', "\\\"");
                    format!("\"{}\"", esc)
                } else {
                    v.sdata.clone()
                }
            }
            ValKind::Closure => "<closure>".to_string(),
            ValKind::List => {
                let oid = v.data as usize;
                if visiting.contains(&oid) {
                    return "[...]".to_string();
                }
                visiting.insert(oid);
                let res = if let Some(HeapObj::List(items)) = self.heap.get(&oid) {
                    let parts: Vec<String> = items
                        .iter()
                        .map(|item| self.format_val(item, true, visiting))
                        .collect();
                    format!("[{}]", parts.join(", "))
                } else {
                    "[]".to_string()
                };
                visiting.remove(&oid);
                res
            }
        }
    }

    fn run(&mut self) -> Result<(), VMExit> {
        while !self.frames.is_empty() {
            if self.steps >= self.gas {
                return Err(VMExit { code: 6, message: "Gas limit exhausted".to_string() });
            }
            let (func_idx, ip) = {
                let fr = self.frames.last().unwrap();
                (fr.func_idx, fr.ip)
            };
            let fn_def = &self.functions[func_idx];
            if ip >= fn_def.code.len() {
                return Err(VMExit { code: 8, message: "Instruction pointer out of bounds".to_string() });
            }
            let instr = &fn_def.code[ip];
            if instr.is_empty() || !instr[0].is_string() {
                return Err(VMExit { code: 3, message: "Invalid instruction format".to_string() });
            }
            let op = instr[0].as_str().unwrap();

            self.frames.last_mut().unwrap().ip += 1;
            self.steps += 1;

            match op {
                "PUSH_NULL" => {
                    self.push(Val::null())?;
                }
                "PUSH_BOOL" => {
                    let b = instr[1].as_bool().ok_or_else(|| VMExit { code: 3, message: "Invalid bool".into() })?;
                    self.push(Val::bool(b))?;
                }
                "PUSH_INT" => {
                    let i = instr[1].as_i64().ok_or_else(|| VMExit { code: 3, message: "Invalid int".into() })?;
                    self.push(Val::int(i))?;
                }
                "PUSH_STR" => {
                    let s = instr[1].as_str().ok_or_else(|| VMExit { code: 3, message: "Invalid str".into() })?;
                    self.push(Val::str(s.to_string()))?;
                }
                "POP" => {
                    self.pop()?;
                }
                "DUP" => {
                    if self.stack.is_empty() {
                        return Err(VMExit { code: 8, message: "Value stack underflow on DUP".to_string() });
                    }
                    let top = self.stack.last().unwrap().clone();
                    self.push(top)?;
                }
                "ADD" => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    if a.kind == ValKind::Int && b.kind == ValKind::Int {
                        self.push(Val::int(a.data + b.data))?;
                    } else if a.kind == ValKind::Str && b.kind == ValKind::Str {
                        let mut s = a.sdata;
                        s.push_str(&b.sdata);
                        self.push(Val::str(s))?;
                    } else {
                        return Err(VMExit { code: 8, message: "ADD type mismatch".to_string() });
                    }
                }
                "SUB" | "MUL" | "DIV" | "MOD" => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    if a.kind != ValKind::Int || b.kind != ValKind::Int {
                        return Err(VMExit { code: 8, message: format!("{} expects two ints", op) });
                    }
                    if op == "SUB" {
                        self.push(Val::int(a.data - b.data))?;
                    } else if op == "MUL" {
                        self.push(Val::int(a.data * b.data))?;
                    } else if b.data == 0 {
                        return Err(VMExit { code: 8, message: format!("{} by zero", op) });
                    } else if op == "DIV" {
                        self.push(Val::int(trunc_div(a.data, b.data)))?;
                    } else {
                        let q = trunc_div(a.data, b.data);
                        self.push(Val::int(a.data - q * b.data))?;
                    }
                }
                "EQ" => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    let eq = a.kind == b.kind && match a.kind {
                        ValKind::Null => true,
                        ValKind::Bool | ValKind::Int | ValKind::List | ValKind::Closure => a.data == b.data,
                        ValKind::Str => a.sdata == b.sdata,
                    };
                    self.push(Val::bool(eq))?;
                }
                "LT" => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    if a.kind == b.kind && matches!(a.kind, ValKind::Int | ValKind::Str) {
                        let lt = if a.kind == ValKind::Int { a.data < b.data } else { a.sdata < b.sdata };
                        self.push(Val::bool(lt))?;
                    } else {
                        return Err(VMExit { code: 8, message: "LT type mismatch".to_string() });
                    }
                }
                "NOT" => {
                    let v = self.pop()?;
                    self.push(Val::bool(!v.is_truthy()))?;
                }
                "LOAD_LOCAL" => {
                    let idx = instr[1].as_u64().unwrap() as usize;
                    let fr = self.frames.last().unwrap();
                    let val = if let Some(&cid) = fr.open_cells.get(&idx) {
                        if let Some(HeapObj::Cell(v)) = self.heap.get(&cid) {
                            v.clone()
                        } else {
                            panic!("Invalid cell");
                        }
                    } else {
                        fr.locals[idx].clone()
                    };
                    self.push(val)?;
                }
                "STORE_LOCAL" => {
                    let idx = instr[1].as_u64().unwrap() as usize;
                    let val = self.pop()?;
                    let fr = self.frames.last_mut().unwrap();
                    if let Some(&cid) = fr.open_cells.get(&idx) {
                        if let Some(HeapObj::Cell(c)) = self.heap.get_mut(&cid) {
                            c.value = val;
                        }
                    } else {
                        fr.locals[idx] = val;
                    }
                }
                "LOAD_UPVAL" => {
                    let idx = instr[1].as_u64().unwrap() as usize;
                    let fr = self.frames.last().unwrap();
                    if idx >= fr.upvalues.len() {
                        return Err(VMExit { code: 8, message: "Upvalue index out of range".to_string() });
                    }
                    let cid = fr.upvalues[idx];
                    let val = if let Some(HeapObj::Cell(v)) = self.heap.get(&cid) {
                        v.clone()
                    } else {
                        panic!("Invalid cell");
                    };
                    self.push(val)?;
                }
                "STORE_UPVAL" => {
                    let idx = instr[1].as_u64().unwrap() as usize;
                    let val = self.pop()?;
                    let fr = self.frames.last().unwrap();
                    if idx >= fr.upvalues.len() {
                        return Err(VMExit { code: 8, message: "Upvalue index out of range".to_string() });
                    }
                    let cid = fr.upvalues[idx];
                    if let Some(HeapObj::Cell(c)) = self.heap.get_mut(&cid) {
                        c.value = val;
                    }
                }
                "MAKE_CLOSURE" => {
                    let target_fn = instr[1].as_u64().unwrap() as usize;
                    let captures = instr[2].as_array().unwrap();
                    let mut upvals = Vec::new();
                    for cap in captures {
                        let arr = cap.as_array().unwrap();
                        let is_local = arr[0].as_bool().unwrap();
                        let slot = arr[1].as_u64().unwrap() as usize;
                        if is_local {
                            let fr = self.frames.last_mut().unwrap();
                            let cid = *fr.open_cells.entry(slot).or_insert_with(|| {
                                let local_val = fr.locals[slot].clone();
                                let mut vm_temp = MiniVM {
                                    functions: vec![], gas: 0, gc_threshold: 0, stack: vec![], frames: vec![], handlers: vec![], heap: std::mem::take(&mut self.heap), next_obj_id: self.next_obj_id, steps: 0, max_frames: 0, gc_runs: 0, outputs: vec![]
                                };
                                let id = vm_temp.alloc(HeapObj::Cell(local_val));
                                self.heap = vm_temp.heap;
                                self.next_obj_id = vm_temp.next_obj_id;
                                id
                            });
                            upvals.push(cid);
                        } else {
                            let fr = self.frames.last().unwrap();
                            if slot >= fr.upvalues.len() {
                                return Err(VMExit { code: 8, message: "Upvalue capture index out of range".to_string() });
                            }
                            upvals.push(fr.upvalues[slot]);
                        }
                    }
                    self.maybe_gc()?;
                    let cl_id = self.alloc(HeapObj::Closure(target_fn, upvals));
                    self.push(Val::closure(cl_id))?;
                }
                "CALL" | "TAIL_CALL" => {
                    let argc = instr[1].as_u64().unwrap() as usize;
                    if self.stack.len() < argc + 1 {
                        return Err(VMExit { code: 8, message: "Value stack underflow on call".to_string() });
                    }
                    let callee = self.stack[self.stack.len() - argc - 1].clone();
                    if callee.kind != ValKind::Closure {
                        return Err(VMExit { code: 8, message: "Cannot call non-closure".to_string() });
                    }
                    let cl_obj = match self.heap.get(&(callee.data as usize)) {
                        Some(HeapObj::Closure(fidx, upvals)) => (*fidx, upvals.clone()),
                        _ => panic!("Invalid closure"),
                    };
                    let target_def = &self.functions[cl_obj.0];
                    if target_def.arity != argc {
                        return Err(VMExit { code: 8, message: "Arity mismatch".to_string() });
                    }
                    if op == "CALL" && self.frames.len() >= MAX_FRAMES {
                        return Err(VMExit { code: 5, message: "Call frame overflow".to_string() });
                    }
                    let mut args = Vec::new();
                    for _ in 0..argc {
                        args.push(self.pop()?);
                    }
                    args.reverse();
                    self.pop()?; // pop callee

                    let mut new_locals = args;
                    for _ in new_locals.len()..target_def.num_locals {
                        new_locals.push(Val::null());
                    }
                    let new_frame = Frame {
                        func_idx: cl_obj.0,
                        ip: 0,
                        locals: new_locals,
                        upvalues: cl_obj.1,
                        open_cells: HashMap::new(),
                    };

                    if op == "CALL" {
                        self.frames.push(new_frame);
                        if self.frames.len() > self.max_frames {
                            self.max_frames = self.frames.len();
                        }
                    } else {
                        let cur_depth = self.frames.len();
                        self.handlers.retain(|h| h.frame_depth < cur_depth);
                        *self.frames.last_mut().unwrap() = new_frame;
                    }
                }
                "RET" => {
                    let ret_val = self.pop()?;
                    self.frames.pop();
                    let cur_depth = self.frames.len();
                    self.handlers.retain(|h| h.frame_depth <= cur_depth);
                    if self.frames.is_empty() {
                        self.push(ret_val)?;
                        return Ok(());
                    }
                    self.push(ret_val)?;
                }
                "JMP" => {
                    let target = instr[1].as_u64().unwrap() as usize;
                    self.frames.last_mut().unwrap().ip = target;
                }
                "JMP_IF_FALSE" => {
                    let target = instr[1].as_u64().unwrap() as usize;
                    let cond = self.pop()?;
                    if !cond.is_truthy() {
                        self.frames.last_mut().unwrap().ip = target;
                    }
                }
                "MAKE_LIST" => {
                    let n = instr[1].as_u64().unwrap() as usize;
                    if self.stack.len() < n {
                        return Err(VMExit { code: 8, message: "Stack underflow on MAKE_LIST".to_string() });
                    }
                    let mut items = Vec::new();
                    for _ in 0..n {
                        items.push(self.pop()?);
                    }
                    items.reverse();
                    self.maybe_gc()?;
                    let lid = self.alloc(HeapObj::List(items));
                    self.push(Val::list(lid))?;
                }
                "LIST_GET" => {
                    let idx_v = self.pop()?;
                    let lst_v = self.pop()?;
                    if lst_v.kind != ValKind::List || idx_v.kind != ValKind::Int {
                        return Err(VMExit { code: 8, message: "LIST_GET expects (list, int)".to_string() });
                    }
                    let lobj = match self.heap.get(&(lst_v.data as usize)) {
                        Some(HeapObj::List(items)) => items,
                        _ => panic!("Invalid list"),
                    };
                    let idx = idx_v.data;
                    if idx < 0 || idx >= lobj.len() as i64 {
                        return Err(VMExit { code: 8, message: "Index out of bounds".to_string() });
                    }
                    let val = lobj[idx as usize].clone();
                    self.push(val)?;
                }
                "LIST_SET" => {
                    let val_v = self.pop()?;
                    let idx_v = self.pop()?;
                    let lst_v = self.pop()?;
                    if lst_v.kind != ValKind::List || idx_v.kind != ValKind::Int {
                        return Err(VMExit { code: 8, message: "LIST_SET expects (list, int, val)".to_string() });
                    }
                    let idx = idx_v.data;
                    let lobj = match self.heap.get_mut(&(lst_v.data as usize)) {
                        Some(HeapObj::List(items)) => items,
                        _ => panic!("Invalid list"),
                    };
                    if idx < 0 || idx >= lobj.len() as i64 {
                        return Err(VMExit { code: 8, message: "Index out of bounds".to_string() });
                    }
                    lobj[idx as usize] = val_v;
                }
                "LIST_LEN" => {
                    let lst_v = self.pop()?;
                    if lst_v.kind != ValKind::List {
                        return Err(VMExit { code: 8, message: "LIST_LEN expects list".to_string() });
                    }
                    let lobj = match self.heap.get(&(lst_v.data as usize)) {
                        Some(HeapObj::List(items)) => items,
                        _ => panic!("Invalid list"),
                    };
                    self.push(Val::int(lobj.len() as i64))?;
                }
                "TRY_BEGIN" => {
                    let catch_ip = instr[1].as_u64().unwrap() as usize;
                    self.handlers.push(Handler {
                        frame_depth: self.frames.len(),
                        stack_depth: self.stack.len(),
                        catch_ip,
                    });
                }
                "TRY_END" => {
                    if self.handlers.is_empty() || self.handlers.last().unwrap().frame_depth != self.frames.len() {
                        return Err(VMExit { code: 8, message: "TRY_END without matching TRY_BEGIN".to_string() });
                    }
                    self.handlers.pop();
                }
                "THROW" => {
                    let ex = self.pop()?;
                    if self.handlers.is_empty() {
                        let mut visiting = HashSet::new();
                        let msg = self.format_val(&ex, false, &mut visiting);
                        return Err(VMExit { code: 7, message: format!("Uncaught exception: {}", msg) });
                    }
                    let h = self.handlers.pop().unwrap();
                    self.frames.truncate(h.frame_depth);
                    self.stack.truncate(h.stack_depth);
                    self.push(ex)?;
                    self.frames.last_mut().unwrap().ip = h.catch_ip;
                }
                "PRINT" => {
                    let v = self.pop()?;
                    let mut visiting = HashSet::new();
                    let s = self.format_val(&v, false, &mut visiting);
                    self.outputs.push(s);
                }
                "HALT" => {
                    return Ok(());
                }
                _ => {
                    return Err(VMExit { code: 3, message: format!("Unknown opcode {}", op) });
                }
            }
        }
        Ok(())
    }
}

fn validate_program(raw: &serde_json::Value) -> Result<Vec<FunctionDef>, VMExit> {
    let obj = raw.as_object().ok_or_else(|| VMExit { code: 3, message: "Program must be an object".into() })?;
    let funcs_raw = obj.get("functions").and_then(|v| v.as_array()).ok_or_else(|| VMExit { code: 3, message: "Missing functions".into() })?;
    if funcs_raw.is_empty() {
        return Err(VMExit { code: 3, message: "Empty functions".into() });
    }
    let mut result = Vec::new();
    let num_funcs = funcs_raw.len();
    for (fidx, fobj) in funcs_raw.iter().enumerate() {
        let fmap = fobj.as_object().ok_or_else(|| VMExit { code: 3, message: "Function not object".into() })?;
        let arity = fmap.get("arity").and_then(|v| v.as_i64()).ok_or_else(|| VMExit { code: 3, message: "Invalid arity".into() })? as usize;
        let num_locals = fmap.get("num_locals").and_then(|v| v.as_i64()).ok_or_else(|| VMExit { code: 3, message: "Invalid num_locals".into() })? as usize;
        let code = fmap.get("code").and_then(|v| v.as_array()).ok_or_else(|| VMExit { code: 3, message: "Invalid code".into() })?;
        if num_locals < arity || code.is_empty() {
            return Err(VMExit { code: 3, message: "Invalid arity/locals".into() });
        }
        let mut code_parsed = Vec::new();
        for instr_val in code {
            let instr = instr_val.as_array().ok_or_else(|| VMExit { code: 3, message: "Invalid instruction".into() })?;
            if instr.is_empty() || !instr[0].is_string() {
                return Err(VMExit { code: 3, message: "Invalid instruction".into() });
            }
            code_parsed.push(instr.clone());
        }
        result.push(FunctionDef { arity, num_locals, code: code_parsed });
    }
    if result[0].arity != 0 {
        return Err(VMExit { code: 3, message: "Entrypoint arity must be 0".into() });
    }
    Ok(result)
}

fn parse_args() -> Result<(usize, usize, bool), VMExit> {
    let args: Vec<String> = std::env::args().collect();
    let mut gas = 1_000_000;
    let mut gc_threshold = 64;
    let mut stats = false;
    let mut i = 1;
    while i < args.len() {
        if args[i] == "--stats" {
            stats = true;
            i += 1;
        } else if args[i] == "--gas" {
            if i + 1 >= args.len() {
                return Err(VMExit { code: 3, message: "Missing gas".into() });
            }
            gas = args[i + 1].parse().map_err(|_| VMExit { code: 3, message: "Invalid gas".into() })?;
            if gas < 1 { return Err(VMExit { code: 3, message: "Gas >= 1".into() }); }
            i += 2;
        } else if args[i] == "--gc-threshold" {
            if i + 1 >= args.len() {
                return Err(VMExit { code: 3, message: "Missing gc-threshold".into() });
            }
            gc_threshold = args[i + 1].parse().map_err(|_| VMExit { code: 3, message: "Invalid gc".into() })?;
            if gc_threshold < 1 { return Err(VMExit { code: 3, message: "GC >= 1".into() }); }
            i += 2;
        } else {
            return Err(VMExit { code: 3, message: "Unknown arg".into() });
        }
    }
    Ok((gas, gc_threshold, stats))
}

fn real_main() -> Result<(), VMExit> {
    let (gas, gc_threshold, show_stats) = parse_args()?;
    let mut input = String::new();
    io::stdin().read_to_string(&mut input).map_err(|_| VMExit { code: 3, message: "Read error".into() })?;
    let raw: serde_json::Value = serde_json::from_str(&input).map_err(|e| VMExit { code: 3, message: format!("JSON error: {}", e) })?;
    let functions = validate_program(&raw)?;
    let mut vm = MiniVM::new(functions, gas, gc_threshold);
    vm.run()?;
    for line in vm.outputs {
        println!("{}", line);
    }
    if show_stats {
        print!("{{\"gc_runs\":{},\"live_heap\":{},\"max_frames\":{},\"steps\":{}}}\n", vm.gc_runs, vm.heap.len(), vm.max_frames, vm.steps);
    }
    Ok(())
}

fn main() {
    match real_main() {
        Ok(()) => std::process::exit(0),
        Err(e) => {
            eprintln!("{}", e.message);
            std::process::exit(e.code);
        }
    }
}
