use std::collections::{HashMap, HashSet};
use std::io::{self, Read, Write};
use std::process;

const MAX_FRAMES: usize = 64;
const MAX_STACK: usize = 4096;

struct VMExit {
    code: i32,
    message: String,
}

impl VMExit {
    fn new(code: i32, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
        }
    }
}

// --- Zero-dependency JSON Parser ---

#[derive(Debug, Clone)]
enum Json {
    Null,
    Bool(bool),
    Int(i64),
    Float,
    Str(String),
    Arr(Vec<Json>),
    Obj(HashMap<String, Json>),
}

struct JsonParser<'a> {
    bytes: &'a [u8],
    pos: usize,
}

impl<'a> JsonParser<'a> {
    fn new(input: &'a str) -> Self {
        Self {
            bytes: input.as_bytes(),
            pos: 0,
        }
    }

    fn skip_ws(&mut self) {
        while self.pos < self.bytes.len() {
            match self.bytes[self.pos] {
                b' ' | b'\t' | b'\n' | b'\r' => self.pos += 1,
                _ => break,
            }
        }
    }

    fn peek(&self) -> Option<u8> {
        self.bytes.get(self.pos).copied()
    }

    fn next(&mut self) -> Option<u8> {
        let b = self.peek()?;
        self.pos += 1;
        Some(b)
    }

    fn parse(&mut self) -> Result<Json, VMExit> {
        self.skip_ws();
        let val = self.parse_value()?;
        self.skip_ws();
        if self.pos != self.bytes.len() {
            return Err(VMExit::new(3, "Invalid JSON: trailing characters"));
        }
        Ok(val)
    }

    fn parse_value(&mut self) -> Result<Json, VMExit> {
        self.skip_ws();
        match self.peek() {
            Some(b'n') => self.parse_null(),
            Some(b't') | Some(b'f') => self.parse_bool(),
            Some(b'"') => self.parse_str().map(Json::Str),
            Some(b'[') => self.parse_arr(),
            Some(b'{') => self.parse_obj(),
            Some(b'-') | Some(b'0'..=b'9') => self.parse_num(),
            _ => Err(VMExit::new(3, "Invalid JSON: unexpected token")),
        }
    }

    fn parse_null(&mut self) -> Result<Json, VMExit> {
        if self.bytes[self.pos..].starts_with(b"null") {
            self.pos += 4;
            Ok(Json::Null)
        } else {
            Err(VMExit::new(3, "Invalid JSON: expected null"))
        }
    }

    fn parse_bool(&mut self) -> Result<Json, VMExit> {
        if self.bytes[self.pos..].starts_with(b"true") {
            self.pos += 4;
            Ok(Json::Bool(true))
        } else if self.bytes[self.pos..].starts_with(b"false") {
            self.pos += 5;
            Ok(Json::Bool(false))
        } else {
            Err(VMExit::new(3, "Invalid JSON: expected boolean"))
        }
    }

    fn parse_str(&mut self) -> Result<String, VMExit> {
        if self.next() != Some(b'"') {
            return Err(VMExit::new(3, "Invalid JSON: expected '\"'"));
        }
        let mut out = String::new();
        while let Some(b) = self.next() {
            match b {
                b'"' => return Ok(out),
                b'\\' => {
                    let esc = self.next().ok_or_else(|| VMExit::new(3, "Invalid JSON: unterminated escape"))?;
                    match esc {
                        b'"' => out.push('"'),
                        b'\\' => out.push('\\'),
                        b'/' => out.push('/'),
                        b'b' => out.push('\u{0008}'),
                        b'f' => out.push('\u{000C}'),
                        b'n' => out.push('\n'),
                        b'r' => out.push('\r'),
                        b't' => out.push('\t'),
                        b'u' => {
                            let code = self.parse_hex4()?;
                            if (0xD800..=0xDBFF).contains(&code) {
                                if self.next() != Some(b'\\') || self.next() != Some(b'u') {
                                    return Err(VMExit::new(3, "Invalid JSON: unpaired surrogate"));
                                }
                                let low = self.parse_hex4()?;
                                if !(0xDC00..=0xDFFF).contains(&low) {
                                    return Err(VMExit::new(3, "Invalid JSON: invalid low surrogate"));
                                }
                                let cp = 0x10000 + (((code as u32 - 0xD800) << 10) | (low as u32 - 0xDC00));
                                let ch = char::from_u32(cp).ok_or_else(|| VMExit::new(3, "Invalid JSON: bad unicode"))?;
                                out.push(ch);
                            } else {
                                let ch = char::from_u32(code as u32)
                                    .ok_or_else(|| VMExit::new(3, "Invalid JSON: bad unicode"))?;
                                out.push(ch);
                            }
                        }
                        _ => return Err(VMExit::new(3, "Invalid JSON: invalid escape")),
                    }
                }
                0x00..=0x1F => return Err(VMExit::new(3, "Invalid JSON: control char in string")),
                _ if b < 0x80 => out.push(b as char),
                _ => {
                    self.pos -= 1;
                    let rest = std::str::from_utf8(&self.bytes[self.pos..])
                        .map_err(|_| VMExit::new(3, "Invalid JSON: invalid UTF-8"))?;
                    let ch = rest.chars().next().ok_or_else(|| VMExit::new(3, "Invalid JSON: EOF"))?;
                    self.pos += ch.len_utf8();
                    out.push(ch);
                }
            }
        }
        Err(VMExit::new(3, "Invalid JSON: unterminated string"))
    }

    fn parse_hex4(&mut self) -> Result<u16, VMExit> {
        let mut val: u16 = 0;
        for _ in 0..4 {
            let b = self.next().ok_or_else(|| VMExit::new(3, "Invalid JSON: short \\u escape"))?;
            let d = match b {
                b'0'..=b'9' => (b - b'0') as u16,
                b'a'..=b'f' => (b - b'a' + 10) as u16,
                b'A'..=b'F' => (b - b'A' + 10) as u16,
                _ => return Err(VMExit::new(3, "Invalid JSON: bad hex digit")),
            };
            val = (val << 4) | d;
        }
        Ok(val)
    }

    fn parse_num(&mut self) -> Result<Json, VMExit> {
        let start = self.pos;
        if self.peek() == Some(b'-') {
            self.pos += 1;
        }
        match self.peek() {
            Some(b'0') => {
                self.pos += 1;
            }
            Some(b'1'..=b'9') => {
                self.pos += 1;
                while matches!(self.peek(), Some(b'0'..=b'9')) {
                    self.pos += 1;
                }
            }
            _ => return Err(VMExit::new(3, "Invalid JSON: invalid number")),
        }
        let mut is_float = false;
        if self.peek() == Some(b'.') {
            is_float = true;
            self.pos += 1;
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err(VMExit::new(3, "Invalid JSON: invalid fraction"));
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }
        if matches!(self.peek(), Some(b'e') | Some(b'E')) {
            is_float = true;
            self.pos += 1;
            if matches!(self.peek(), Some(b'+') | Some(b'-')) {
                self.pos += 1;
            }
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err(VMExit::new(3, "Invalid JSON: invalid exponent"));
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }
        let s = std::str::from_utf8(&self.bytes[start..self.pos])
            .map_err(|_| VMExit::new(3, "Invalid JSON: bad number"))?;
        if is_float {
            Ok(Json::Float)
        } else {
            let n = s.parse::<i64>().map_err(|_| VMExit::new(3, "Invalid JSON: integer out of range"))?;
            Ok(Json::Int(n))
        }
    }

    fn parse_arr(&mut self) -> Result<Json, VMExit> {
        self.pos += 1; // '['
        self.skip_ws();
        let mut items = Vec::new();
        if self.peek() == Some(b']') {
            self.pos += 1;
            return Ok(Json::Arr(items));
        }
        loop {
            items.push(self.parse_value()?);
            self.skip_ws();
            match self.next() {
                Some(b',') => {}
                Some(b']') => return Ok(Json::Arr(items)),
                _ => return Err(VMExit::new(3, "Invalid JSON: expected ',' or ']'")),
            }
        }
    }

    fn parse_obj(&mut self) -> Result<Json, VMExit> {
        self.pos += 1; // '{'
        self.skip_ws();
        let mut map = HashMap::new();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            return Ok(Json::Obj(map));
        }
        loop {
            self.skip_ws();
            let key = self.parse_str()?;
            self.skip_ws();
            if self.next() != Some(b':') {
                return Err(VMExit::new(3, "Invalid JSON: expected ':'"));
            }
            let val = self.parse_value()?;
            map.insert(key, val);
            self.skip_ws();
            match self.next() {
                Some(b',') => {}
                Some(b'}') => return Ok(Json::Obj(map)),
                _ => return Err(VMExit::new(3, "Invalid JSON: expected ',' or '}'")),
            }
        }
    }
}

// --- Bytecode & Program Validation ---

#[derive(Clone, Debug)]
enum Instr {
    PushNull,
    PushBool(bool),
    PushInt(i64),
    PushStr(String),
    Pop,
    Dup,
    Add,
    Sub,
    Mul,
    Div,
    Mod,
    Eq,
    Lt,
    Not,
    LoadLocal(usize),
    StoreLocal(usize),
    LoadUpval(usize),
    StoreUpval(usize),
    MakeClosure(usize, Vec<(bool, usize)>),
    Call(usize),
    TailCall(usize),
    Ret,
    Jmp(usize),
    JmpIfFalse(usize),
    MakeList(usize),
    ListGet,
    ListSet,
    ListLen,
    TryBegin(usize),
    TryEnd,
    Throw,
    Print,
    Halt,
}

struct FunctionDef {
    arity: usize,
    num_locals: usize,
    code: Vec<Instr>,
}

fn validate_program(raw: &Json) -> Result<Vec<FunctionDef>, VMExit> {
    let root = match raw {
        Json::Obj(m) => m,
        _ => return Err(VMExit::new(3, "Program must be a JSON object with a 'functions' array")),
    };
    let funcs_raw = match root.get("functions") {
        Some(Json::Arr(a)) if !a.is_empty() => a,
        _ => return Err(VMExit::new(3, "'functions' must be a non-empty array")),
    };
    let num_funcs = funcs_raw.len();
    let mut result = Vec::with_capacity(num_funcs);

    for (fidx, fval) in funcs_raw.iter().enumerate() {
        let fobj = match fval {
            Json::Obj(m) => m,
            _ => return Err(VMExit::new(3, format!("Function {} must be an object", fidx))),
        };
        let arity = match fobj.get("arity") {
            Some(Json::Int(n)) if *n >= 0 => *n as usize,
            _ => return Err(VMExit::new(3, format!("Function {} has invalid arity/num_locals", fidx))),
        };
        let num_locals = match fobj.get("num_locals") {
            Some(Json::Int(n)) if *n >= 0 && (*n as usize) >= arity => *n as usize,
            _ => return Err(VMExit::new(3, format!("Function {} has invalid arity/num_locals", fidx))),
        };
        let code_raw = match fobj.get("code") {
            Some(Json::Arr(a)) if !a.is_empty() => a,
            _ => return Err(VMExit::new(3, format!("Function {} 'code' must be a non-empty array", fidx))),
        };
        let code_len = code_raw.len();
        let mut code = Vec::with_capacity(code_len);
        for (pc, ival) in code_raw.iter().enumerate() {
            let arr = match ival {
                Json::Arr(a) if !a.is_empty() => a,
                _ => return Err(VMExit::new(3, format!("Function {} pc {}: invalid instruction", fidx, pc))),
            };
            let op = match &arr[0] {
                Json::Str(s) => s.as_str(),
                _ => return Err(VMExit::new(3, format!("Function {} pc {}: invalid instruction", fidx, pc))),
            };
            let instr = validate_instr(fidx, pc, op, arr, num_funcs, num_locals, code_len)?;
            code.push(instr);
        }
        result.push(FunctionDef {
            arity,
            num_locals,
            code,
        });
    }

    if result[0].arity != 0 {
        return Err(VMExit::new(3, "Entrypoint function 0 must have arity 0"));
    }
    Ok(result)
}

fn validate_instr(
    fidx: usize,
    pc: usize,
    op: &str,
    arr: &[Json],
    num_funcs: usize,
    num_locals: usize,
    code_len: usize,
) -> Result<Instr, VMExit> {
    let argc = arr.len() - 1;
    let err0 = || VMExit::new(3, format!("Function {} pc {}: {} expects 0 operands", fidx, pc, op));
    match op {
        "PUSH_NULL" => if argc != 0 { Err(err0()) } else { Ok(Instr::PushNull) },
        "POP" => if argc != 0 { Err(err0()) } else { Ok(Instr::Pop) },
        "DUP" => if argc != 0 { Err(err0()) } else { Ok(Instr::Dup) },
        "ADD" => if argc != 0 { Err(err0()) } else { Ok(Instr::Add) },
        "SUB" => if argc != 0 { Err(err0()) } else { Ok(Instr::Sub) },
        "MUL" => if argc != 0 { Err(err0()) } else { Ok(Instr::Mul) },
        "DIV" => if argc != 0 { Err(err0()) } else { Ok(Instr::Div) },
        "MOD" => if argc != 0 { Err(err0()) } else { Ok(Instr::Mod) },
        "EQ" => if argc != 0 { Err(err0()) } else { Ok(Instr::Eq) },
        "LT" => if argc != 0 { Err(err0()) } else { Ok(Instr::Lt) },
        "NOT" => if argc != 0 { Err(err0()) } else { Ok(Instr::Not) },
        "RET" => if argc != 0 { Err(err0()) } else { Ok(Instr::Ret) },
        "LIST_GET" => if argc != 0 { Err(err0()) } else { Ok(Instr::ListGet) },
        "LIST_SET" => if argc != 0 { Err(err0()) } else { Ok(Instr::ListSet) },
        "LIST_LEN" => if argc != 0 { Err(err0()) } else { Ok(Instr::ListLen) },
        "TRY_END" => if argc != 0 { Err(err0()) } else { Ok(Instr::TryEnd) },
        "THROW" => if argc != 0 { Err(err0()) } else { Ok(Instr::Throw) },
        "PRINT" => if argc != 0 { Err(err0()) } else { Ok(Instr::Print) },
        "HALT" => if argc != 0 { Err(err0()) } else { Ok(Instr::Halt) },
        "PUSH_BOOL" => match (argc, arr.get(1)) {
            (1, Some(Json::Bool(b))) => Ok(Instr::PushBool(*b)),
            _ => Err(VMExit::new(3, format!("Function {} pc {}: PUSH_BOOL expects bool", fidx, pc))),
        },
        "PUSH_INT" => match (argc, arr.get(1)) {
            (1, Some(Json::Int(n))) => Ok(Instr::PushInt(*n)),
            _ => Err(VMExit::new(3, format!("Function {} pc {}: PUSH_INT expects int", fidx, pc))),
        },
        "PUSH_STR" => match (argc, arr.get(1)) {
            (1, Some(Json::Str(s))) => Ok(Instr::PushStr(s.clone())),
            _ => Err(VMExit::new(3, format!("Function {} pc {}: PUSH_STR expects str", fidx, pc))),
        },
        "LOAD_LOCAL" | "STORE_LOCAL" => match (argc, arr.get(1)) {
            (1, Some(Json::Int(n))) if *n >= 0 && (*n as usize) < num_locals => {
                let idx = *n as usize;
                Ok(if op == "LOAD_LOCAL" { Instr::LoadLocal(idx) } else { Instr::StoreLocal(idx) })
            }
            _ => Err(VMExit::new(3, format!("Function {} pc {}: {} local index out of range", fidx, pc, op))),
        },
        "LOAD_UPVAL" | "STORE_UPVAL" | "CALL" | "TAIL_CALL" | "MAKE_LIST" => match (argc, arr.get(1)) {
            (1, Some(Json::Int(n))) if *n >= 0 => {
                let v = *n as usize;
                Ok(match op {
                    "LOAD_UPVAL" => Instr::LoadUpval(v),
                    "STORE_UPVAL" => Instr::StoreUpval(v),
                    "CALL" => Instr::Call(v),
                    "TAIL_CALL" => Instr::TailCall(v),
                    _ => Instr::MakeList(v),
                })
            }
            _ => Err(VMExit::new(3, format!("Function {} pc {}: {} expects non-negative int", fidx, pc, op))),
        },
        "JMP" | "JMP_IF_FALSE" | "TRY_BEGIN" => match (argc, arr.get(1)) {
            (1, Some(Json::Int(n))) if *n >= 0 && (*n as usize) < code_len => {
                let target = *n as usize;
                Ok(match op {
                    "JMP" => Instr::Jmp(target),
                    "JMP_IF_FALSE" => Instr::JmpIfFalse(target),
                    _ => Instr::TryBegin(target),
                })
            }
            _ => Err(VMExit::new(3, format!("Function {} pc {}: {} target ip out of range", fidx, pc, op))),
        },
        "MAKE_CLOSURE" => {
            if argc != 2 {
                return Err(VMExit::new(3, format!("Function {} pc {}: invalid MAKE_CLOSURE operands", fidx, pc)));
            }
            let target_fn = match &arr[1] {
                Json::Int(n) if *n >= 0 && (*n as usize) < num_funcs => *n as usize,
                _ => return Err(VMExit::new(3, format!("Function {} pc {}: invalid MAKE_CLOSURE operands", fidx, pc))),
            };
            let caps_raw = match &arr[2] {
                Json::Arr(a) => a,
                _ => return Err(VMExit::new(3, format!("Function {} pc {}: invalid MAKE_CLOSURE operands", fidx, pc))),
            };
            let mut caps = Vec::with_capacity(caps_raw.len());
            for cap in caps_raw {
                let c_arr = match cap {
                    Json::Arr(a) if a.len() == 2 => a,
                    _ => return Err(VMExit::new(3, format!("Function {} pc {}: invalid capture descriptor", fidx, pc))),
                };
                let is_local = match c_arr[0] {
                    Json::Bool(b) => b,
                    _ => return Err(VMExit::new(3, format!("Function {} pc {}: invalid capture descriptor", fidx, pc))),
                };
                let slot = match c_arr[1] {
                    Json::Int(n) if n >= 0 => n as usize,
                    _ => return Err(VMExit::new(3, format!("Function {} pc {}: invalid capture descriptor", fidx, pc))),
                };
                if is_local && slot >= num_locals {
                    return Err(VMExit::new(3, format!("Function {} pc {}: local capture index out of range", fidx, pc)));
                }
                caps.push((is_local, slot));
            }
            Ok(Instr::MakeClosure(target_fn, caps))
        }
        _ => Err(VMExit::new(3, format!("Function {} pc {}: unknown opcode {:?}", fidx, pc, op))),
    }
}

// --- VM Runtime ---

#[derive(Clone, Debug, PartialEq, Eq)]
enum Val {
    Null,
    Bool(bool),
    Int(i64),
    Str(String),
    List(usize),
    Closure(usize),
}

impl Val {
    fn kind_name(&self) -> &'static str {
        match self {
            Val::Null => "null",
            Val::Bool(_) => "bool",
            Val::Int(_) => "int",
            Val::Str(_) => "str",
            Val::List(_) => "list",
            Val::Closure(_) => "closure",
        }
    }

    fn is_truthy(&self) -> bool {
        !matches!(self, Val::Null | Val::Bool(false))
    }
}

enum HeapObj {
    List(Vec<Val>),
    Closure { func_idx: usize, upvalues: Vec<usize> },
    Cell(Val),
}

struct Frame {
    func_idx: usize,
    ip: usize,
    locals: Vec<Val>,
    upvalues: Vec<usize>,
    open_cells: HashMap<usize, usize>,
}

struct Handler {
    frame_depth: usize,
    stack_depth: usize,
    catch_ip: usize,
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

impl MiniVM {
    fn new(functions: Vec<FunctionDef>, gas: usize, gc_threshold: usize) -> Self {
        let init_locals = vec![Val::Null; functions[0].num_locals];
        Self {
            functions,
            gas,
            gc_threshold,
            stack: Vec::new(),
            frames: vec![Frame {
                func_idx: 0,
                ip: 0,
                locals: init_locals,
                upvalues: Vec::new(),
                open_cells: HashMap::new(),
            }],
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
            return Err(VMExit::new(5, "Value stack overflow"));
        }
        self.stack.push(val);
        Ok(())
    }

    fn pop(&mut self) -> Result<Val, VMExit> {
        self.stack.pop().ok_or_else(|| VMExit::new(8, "Value stack underflow"))
    }

    fn maybe_gc(&mut self) {
        if self.heap.len() >= self.gc_threshold {
            self.run_gc();
        }
    }

    fn run_gc(&mut self) {
        self.gc_runs += 1;
        let mut marked = HashSet::new();
        let mut work = Vec::new();

        let mark_val = |v: &Val, marked: &mut HashSet<usize>, work: &mut Vec<usize>| {
            if let Val::List(id) | Val::Closure(id) = v {
                if marked.insert(*id) {
                    work.push(*id);
                }
            }
        };
        let mark_id = |id: usize, marked: &mut HashSet<usize>, work: &mut Vec<usize>| {
            if marked.insert(id) {
                work.push(id);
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
                    HeapObj::Closure { upvalues, .. } => {
                        for &cid in upvalues {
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
        match v {
            Val::Null => "null".to_string(),
            Val::Bool(b) => if *b { "true" } else { "false" }.to_string(),
            Val::Int(i) => i.to_string(),
            Val::Str(s) => {
                if in_list {
                    let esc = s.replace('\\', "\\\\").replace('"', "\\\"");
                    format!("\"{}\"", esc)
                } else {
                    s.clone()
                }
            }
            Val::Closure(_) => "<closure>".to_string(),
            Val::List(id) => {
                if visiting.contains(id) {
                    return "[...]".to_string();
                }
                visiting.insert(*id);
                let parts: Vec<String> = match self.heap.get(id) {
                    Some(HeapObj::List(items)) => items
                        .iter()
                        .map(|item| self.format_val(item, true, visiting))
                        .collect(),
                    _ => Vec::new(),
                };
                visiting.remove(id);
                format!("[{}]", parts.join(", "))
            }
        }
    }

    fn run(&mut self) -> Result<(), VMExit> {
        while let Some(fr) = self.frames.last_mut() {
            if self.steps >= self.gas {
                return Err(VMExit::new(6, "Gas limit exhausted"));
            }
            let func_idx = fr.func_idx;
            let ip = fr.ip;
            if ip >= self.functions[func_idx].code.len() {
                return Err(VMExit::new(8, "Instruction pointer out of bounds"));
            }
            fr.ip += 1;
            self.steps += 1;
            let instr = self.functions[func_idx].code[ip].clone();

            match instr {
                Instr::PushNull => self.push(Val::Null)?,
                Instr::PushBool(b) => self.push(Val::Bool(b))?,
                Instr::PushInt(i) => self.push(Val::Int(i))?,
                Instr::PushStr(s) => self.push(Val::Str(s))?,
                Instr::Pop => {
                    self.pop()?;
                }
                Instr::Dup => {
                    let top = self
                        .stack
                        .last()
                        .cloned()
                        .ok_or_else(|| VMExit::new(8, "Value stack underflow on DUP"))?;
                    self.push(top)?;
                }
                Instr::Add => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    match (a, b) {
                        (Val::Int(x), Val::Int(y)) => self.push(Val::Int(x.wrapping_add(y)))?,
                        (Val::Str(x), Val::Str(y)) => self.push(Val::Str(format!("{}{}", x, y)))?,
                        (a, b) => {
                            return Err(VMExit::new(
                                8,
                                format!("ADD type mismatch: {} and {}", a.kind_name(), b.kind_name()),
                            ))
                        }
                    }
                }
                Instr::Sub | Instr::Mul | Instr::Div | Instr::Mod => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    match (a, b) {
                        (Val::Int(x), Val::Int(y)) => match instr {
                            Instr::Sub => self.push(Val::Int(x.wrapping_sub(y)))?,
                            Instr::Mul => self.push(Val::Int(x.wrapping_mul(y)))?,
                            Instr::Div => {
                                if y == 0 {
                                    return Err(VMExit::new(8, "DIV by zero"));
                                }
                                self.push(Val::Int(x.wrapping_div(y)))?;
                            }
                            Instr::Mod => {
                                if y == 0 {
                                    return Err(VMExit::new(8, "MOD by zero"));
                                }
                                self.push(Val::Int(x.wrapping_rem(y)))?;
                            }
                            _ => unreachable!(),
                        },
                        _ => return Err(VMExit::new(8, "Arithmetic expects two ints")),
                    }
                }
                Instr::Eq => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    self.push(Val::Bool(a == b))?;
                }
                Instr::Lt => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    match (a, b) {
                        (Val::Int(x), Val::Int(y)) => self.push(Val::Bool(x < y))?,
                        (Val::Str(x), Val::Str(y)) => self.push(Val::Bool(x < y))?,
                        (a, b) => {
                            return Err(VMExit::new(
                                8,
                                format!("LT type mismatch: {} and {}", a.kind_name(), b.kind_name()),
                            ))
                        }
                    }
                }
                Instr::Not => {
                    let v = self.pop()?;
                    self.push(Val::Bool(!v.is_truthy()))?;
                }
                Instr::LoadLocal(idx) => {
                    let fr = self.frames.last().unwrap();
                    let val = if let Some(&cid) = fr.open_cells.get(&idx) {
                        match self.heap.get(&cid) {
                            Some(HeapObj::Cell(v)) => v.clone(),
                            _ => return Err(VMExit::new(8, "Invalid cell reference")),
                        }
                    } else {
                        fr.locals[idx].clone()
                    };
                    self.push(val)?;
                }
                Instr::StoreLocal(idx) => {
                    let val = self.pop()?;
                    let cid_opt = self.frames.last().unwrap().open_cells.get(&idx).copied();
                    if let Some(cid) = cid_opt {
                        match self.heap.get_mut(&cid) {
                            Some(HeapObj::Cell(v)) => *v = val,
                            _ => return Err(VMExit::new(8, "Invalid cell reference")),
                        }
                    } else {
                        self.frames.last_mut().unwrap().locals[idx] = val;
                    }
                }
                Instr::LoadUpval(idx) => {
                    let cid = {
                        let fr = self.frames.last().unwrap();
                        if idx >= fr.upvalues.len() {
                            return Err(VMExit::new(8, "Upvalue index out of range"));
                        }
                        fr.upvalues[idx]
                    };
                    let val = match self.heap.get(&cid) {
                        Some(HeapObj::Cell(v)) => v.clone(),
                        _ => return Err(VMExit::new(8, "Invalid upvalue cell")),
                    };
                    self.push(val)?;
                }
                Instr::StoreUpval(idx) => {
                    let cid = {
                        let fr = self.frames.last().unwrap();
                        if idx >= fr.upvalues.len() {
                            return Err(VMExit::new(8, "Upvalue index out of range"));
                        }
                        fr.upvalues[idx]
                    };
                    let val = self.pop()?;
                    match self.heap.get_mut(&cid) {
                        Some(HeapObj::Cell(v)) => *v = val,
                        _ => return Err(VMExit::new(8, "Invalid upvalue cell")),
                    }
                }
                Instr::MakeClosure(target_fn, captures) => {
                    let mut upvals = Vec::with_capacity(captures.len());
                    for (is_local, slot) in captures {
                        if is_local {
                            let existing = self.frames.last().unwrap().open_cells.get(&slot).copied();
                            let cid = if let Some(id) = existing {
                                id
                            } else {
                                self.maybe_gc();
                                let val = self.frames.last().unwrap().locals[slot].clone();
                                let id = self.alloc(HeapObj::Cell(val));
                                self.frames.last_mut().unwrap().open_cells.insert(slot, id);
                                id
                            };
                            upvals.push(cid);
                        } else {
                            let fr = self.frames.last().unwrap();
                            if slot >= fr.upvalues.len() {
                                return Err(VMExit::new(8, "Upvalue capture index out of range"));
                            }
                            upvals.push(fr.upvalues[slot]);
                        }
                    }
                    self.maybe_gc();
                    let cl_id = self.alloc(HeapObj::Closure {
                        func_idx: target_fn,
                        upvalues: upvals,
                    });
                    self.push(Val::Closure(cl_id))?;
                }
                Instr::Call(argc) | Instr::TailCall(argc) => {
                    let is_tail = matches!(instr, Instr::TailCall(_));
                    if self.stack.len() < argc + 1 {
                        return Err(VMExit::new(8, "Value stack underflow on call"));
                    }
                    let callee_idx = self.stack.len() - (argc + 1);
                    let cl_id = match &self.stack[callee_idx] {
                        Val::Closure(id) => *id,
                        other => {
                            return Err(VMExit::new(
                                8,
                                format!("Cannot call non-closure value of kind {}", other.kind_name()),
                            ))
                        }
                    };
                    let (target_fn, cl_upvals) = match self.heap.get(&cl_id) {
                        Some(HeapObj::Closure { func_idx, upvalues }) => (*func_idx, upvalues.clone()),
                        _ => return Err(VMExit::new(8, "Invalid closure reference")),
                    };
                    let target_def = &self.functions[target_fn];
                    if target_def.arity != argc {
                        return Err(VMExit::new(
                            8,
                            format!("Arity mismatch: expected {}, got {}", target_def.arity, argc),
                        ));
                    }
                    if !is_tail && self.frames.len() >= MAX_FRAMES {
                        return Err(VMExit::new(5, "Call frame overflow"));
                    }
                    let mut new_locals = Vec::with_capacity(target_def.num_locals);
                    if argc > 0 {
                        new_locals.extend_from_slice(&self.stack[self.stack.len() - argc..]);
                    }
                    new_locals.resize(target_def.num_locals, Val::Null);
                    self.stack.truncate(callee_idx);

                    let new_frame = Frame {
                        func_idx: target_fn,
                        ip: 0,
                        locals: new_locals,
                        upvalues: cl_upvals,
                        open_cells: HashMap::new(),
                    };
                    if !is_tail {
                        self.frames.push(new_frame);
                        if self.frames.len() > self.max_frames {
                            self.max_frames = self.frames.len();
                        }
                    } else {
                        let cur_depth = self.frames.len();
                        while self.handlers.last().map_or(false, |h| h.frame_depth >= cur_depth) {
                            self.handlers.pop();
                        }
                        *self.frames.last_mut().unwrap() = new_frame;
                    }
                }
                Instr::Ret => {
                    let ret_val = self.pop()?;
                    self.frames.pop();
                    let cur_depth = self.frames.len();
                    while self.handlers.last().map_or(false, |h| h.frame_depth > cur_depth) {
                        self.handlers.pop();
                    }
                    if self.frames.is_empty() {
                        return Ok(());
                    }
                    self.push(ret_val)?;
                }
                Instr::Jmp(target) => {
                    self.frames.last_mut().unwrap().ip = target;
                }
                Instr::JmpIfFalse(target) => {
                    if !self.pop()?.is_truthy() {
                        self.frames.last_mut().unwrap().ip = target;
                    }
                }
                Instr::MakeList(n) => {
                    if self.stack.len() < n {
                        return Err(VMExit::new(8, "Value stack underflow on MAKE_LIST"));
                    }
                    self.maybe_gc();
                    let start = self.stack.len() - n;
                    let items = self.stack.split_off(start);
                    let lid = self.alloc(HeapObj::List(items));
                    self.push(Val::List(lid))?;
                }
                Instr::ListGet => {
                    let idx_v = self.pop()?;
                    let lst_v = self.pop()?;
                    match (lst_v, idx_v) {
                        (Val::List(lid), Val::Int(idx)) => {
                            let val = match self.heap.get(&lid) {
                                Some(HeapObj::List(items)) => {
                                    if idx < 0 || (idx as usize) >= items.len() {
                                        return Err(VMExit::new(8, "LIST_GET index out of bounds"));
                                    }
                                    items[idx as usize].clone()
                                }
                                _ => return Err(VMExit::new(8, "Invalid list reference")),
                            };
                            self.push(val)?;
                        }
                        _ => return Err(VMExit::new(8, "LIST_GET expects (list, int)")),
                    }
                }
                Instr::ListSet => {
                    let val_v = self.pop()?;
                    let idx_v = self.pop()?;
                    let lst_v = self.pop()?;
                    match (lst_v, idx_v) {
                        (Val::List(lid), Val::Int(idx)) => match self.heap.get_mut(&lid) {
                            Some(HeapObj::List(items)) => {
                                if idx < 0 || (idx as usize) >= items.len() {
                                    return Err(VMExit::new(8, "LIST_SET index out of bounds"));
                                }
                                items[idx as usize] = val_v;
                            }
                            _ => return Err(VMExit::new(8, "Invalid list reference")),
                        },
                        _ => return Err(VMExit::new(8, "LIST_SET expects (list, int, val)")),
                    }
                }
                Instr::ListLen => {
                    let lst_v = self.pop()?;
                    match lst_v {
                        Val::List(lid) => {
                            let len = match self.heap.get(&lid) {
                                Some(HeapObj::List(items)) => items.len() as i64,
                                _ => return Err(VMExit::new(8, "Invalid list reference")),
                            };
                            self.push(Val::Int(len))?;
                        }
                        _ => return Err(VMExit::new(8, "LIST_LEN expects list")),
                    }
                }
                Instr::TryBegin(catch_ip) => {
                    self.handlers.push(Handler {
                        frame_depth: self.frames.len(),
                        stack_depth: self.stack.len(),
                        catch_ip,
                    });
                }
                Instr::TryEnd => {
                    let cur_depth = self.frames.len();
                    if self.handlers.last().map_or(true, |h| h.frame_depth != cur_depth) {
                        return Err(VMExit::new(8, "TRY_END without matching TRY_BEGIN"));
                    }
                    self.handlers.pop();
                }
                Instr::Throw => {
                    let ex = self.pop()?;
                    let h = match self.handlers.pop() {
                        Some(h) => h,
                        None => {
                            let mut vis = HashSet::new();
                            let msg = self.format_val(&ex, false, &mut vis);
                            return Err(VMExit::new(7, format!("Uncaught exception: {}", msg)));
                        }
                    };
                    self.frames.truncate(h.frame_depth);
                    self.stack.truncate(h.stack_depth);
                    self.push(ex)?;
                    self.frames.last_mut().unwrap().ip = h.catch_ip;
                }
                Instr::Print => {
                    let v = self.pop()?;
                    let mut vis = HashSet::new();
                    let s = self.format_val(&v, false, &mut vis);
                    self.outputs.push(s);
                }
                Instr::Halt => return Ok(()),
            }
        }
        Ok(())
    }
}

// --- CLI & Entrypoint ---

fn parse_args(args: &[String]) -> Result<(usize, usize, bool), VMExit> {
    let mut gas: usize = 1_000_000;
    let mut gc_threshold: usize = 64;
    let mut stats = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--stats" => {
                stats = true;
                i += 1;
            }
            "--gas" => {
                if i + 1 >= args.len() {
                    return Err(VMExit::new(3, "Missing value for --gas"));
                }
                let val: i64 = args[i + 1]
                    .parse()
                    .map_err(|_| VMExit::new(3, "Invalid integer for --gas"))?;
                if val < 1 {
                    return Err(VMExit::new(3, "--gas must be >= 1"));
                }
                gas = val as usize;
                i += 2;
            }
            "--gc-threshold" => {
                if i + 1 >= args.len() {
                    return Err(VMExit::new(3, "Missing value for --gc-threshold"));
                }
                let val: i64 = args[i + 1]
                    .parse()
                    .map_err(|_| VMExit::new(3, "Invalid integer for --gc-threshold"))?;
                if val < 1 {
                    return Err(VMExit::new(3, "--gc-threshold must be >= 1"));
                }
                gc_threshold = val as usize;
                i += 2;
            }
            other => return Err(VMExit::new(3, format!("Unknown argument: {}", other))),
        }
    }
    Ok((gas, gc_threshold, stats))
}

fn run_main() -> Result<(), VMExit> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let (gas, gc_threshold, show_stats) = parse_args(&args)?;

    let mut raw_text = String::new();
    io::stdin()
        .read_to_string(&mut raw_text)
        .map_err(|e| VMExit::new(3, format!("Failed to read stdin: {}", e)))?;

    let json = JsonParser::new(&raw_text).parse()?;
    let functions = validate_program(&json)?;

    let mut vm = MiniVM::new(functions, gas, gc_threshold);
    vm.run()?;

    let stdout = io::stdout();
    let mut out = io::BufWriter::new(stdout.lock());
    for line in &vm.outputs {
        let _ = writeln!(out, "{}", line);
    }
    if show_stats {
        let _ = writeln!(
            out,
            "{{\"gc_runs\":{},\"live_heap\":{},\"max_frames\":{},\"steps\":{}}}",
            vm.gc_runs,
            vm.heap.len(),
            vm.max_frames,
            vm.steps
        );
    }
    let _ = out.flush();
    Ok(())
}

fn main() {
    if let Err(exc) = run_main() {
        eprintln!("{}", exc.message);
        process::exit(exc.code);
    }
}
