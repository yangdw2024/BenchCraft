use std::collections::{HashMap, HashSet};
use std::io::{self, Read, Write};
use std::process;

const MAX_FRAMES: usize = 64;
const MAX_STACK: usize = 4096;

struct VmExit {
    code: i32,
    message: String,
}

impl VmExit {
    fn new(code: i32, msg: impl Into<String>) -> Self {
        Self {
            code,
            message: msg.into(),
        }
    }
}

#[derive(Clone, Debug)]
enum JsonVal {
    Null,
    Bool(bool),
    Int(i64),
    Str(String),
    Arr(Vec<JsonVal>),
    Obj(HashMap<String, JsonVal>),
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

    fn parse_root(&mut self) -> Result<JsonVal, VmExit> {
        self.skip_ws();
        let val = self.parse_value()?;
        self.skip_ws();
        if self.pos != self.bytes.len() {
            return Err(VmExit::new(3, "Trailing characters in JSON input"));
        }
        Ok(val)
    }

    fn parse_value(&mut self) -> Result<JsonVal, VmExit> {
        self.skip_ws();
        let b = self
            .peek()
            .ok_or_else(|| VmExit::new(3, "Unexpected end of JSON input"))?;
        match b {
            b'n' => self.parse_literal(b"null", JsonVal::Null),
            b't' => self.parse_literal(b"true", JsonVal::Bool(true)),
            b'f' => self.parse_literal(b"false", JsonVal::Bool(false)),
            b'"' => self.parse_string().map(JsonVal::Str),
            b'[' => self.parse_array(),
            b'{' => self.parse_object(),
            b'-' | b'0'..=b'9' => self.parse_int(),
            _ => Err(VmExit::new(3, format!("Unexpected byte in JSON: {}", b as char))),
        }
    }

    fn parse_literal(&mut self, lit: &[u8], val: JsonVal) -> Result<JsonVal, VmExit> {
        if self.bytes.get(self.pos..self.pos + lit.len()) == Some(lit) {
            self.pos += lit.len();
            Ok(val)
        } else {
            Err(VmExit::new(3, "Invalid JSON literal"))
        }
    }

    fn parse_hex4(&mut self) -> Result<u16, VmExit> {
        if self.pos + 4 > self.bytes.len() {
            return Err(VmExit::new(3, "Incomplete \\uXXXX escape"));
        }
        let s = std::str::from_utf8(&self.bytes[self.pos..self.pos + 4])
            .map_err(|_| VmExit::new(3, "Invalid UTF-8 in \\uXXXX escape"))?;
        let code = u16::from_str_radix(s, 16)
            .map_err(|_| VmExit::new(3, "Invalid hex digits in \\uXXXX escape"))?;
        self.pos += 4;
        Ok(code)
    }

    fn parse_string(&mut self) -> Result<String, VmExit> {
        if self.peek() != Some(b'"') {
            return Err(VmExit::new(3, "Expected '\"'"));
        }
        self.pos += 1;
        let mut out = String::new();
        while self.pos < self.bytes.len() {
            let b = self.bytes[self.pos];
            if b == b'"' {
                self.pos += 1;
                return Ok(out);
            }
            if b == b'\\' {
                self.pos += 1;
                let esc = *self
                    .bytes
                    .get(self.pos)
                    .ok_or_else(|| VmExit::new(3, "Unterminated string escape"))?;
                self.pos += 1;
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
                        let first = self.parse_hex4()?;
                        if (0xD800..=0xDBFF).contains(&first) {
                            if self.bytes.get(self.pos..self.pos + 2) != Some(b"\\u") {
                                return Err(VmExit::new(3, "Missing low surrogate in JSON string"));
                            }
                            self.pos += 2;
                            let second = self.parse_hex4()?;
                            if !(0xDC00..=0xDFFF).contains(&second) {
                                return Err(VmExit::new(3, "Invalid low surrogate in JSON string"));
                            }
                            let cp = 0x10000
                                + (((first as u32 - 0xD800) << 10) | (second as u32 - 0xDC00));
                            let ch = char::from_u32(cp)
                                .ok_or_else(|| VmExit::new(3, "Invalid surrogate code point"))?;
                            out.push(ch);
                        } else {
                            let ch = char::from_u32(first as u32)
                                .ok_or_else(|| VmExit::new(3, "Invalid Unicode scalar value"))?;
                            out.push(ch);
                        }
                    }
                    _ => return Err(VmExit::new(3, "Invalid escape character in JSON string")),
                }
            } else if b < 0x20 {
                return Err(VmExit::new(3, "Unescaped control char in JSON string"));
            } else {
                let start = self.pos;
                while self.pos < self.bytes.len()
                    && self.bytes[self.pos] != b'"'
                    && self.bytes[self.pos] != b'\\'
                    && self.bytes[self.pos] >= 0x20
                {
                    self.pos += 1;
                }
                let slice = std::str::from_utf8(&self.bytes[start..self.pos])
                    .map_err(|_| VmExit::new(3, "Invalid UTF-8 in JSON string"))?;
                out.push_str(slice);
            }
        }
        Err(VmExit::new(3, "Unterminated JSON string"))
    }

    fn parse_int(&mut self) -> Result<JsonVal, VmExit> {
        let start = self.pos;
        if self.peek() == Some(b'-') {
            self.pos += 1;
        }
        let digit_start = self.pos;
        while let Some(b'0'..=b'9') = self.peek() {
            self.pos += 1;
        }
        if self.pos == digit_start {
            return Err(VmExit::new(3, "Invalid integer in JSON"));
        }
        if matches!(self.peek(), Some(b'.' | b'e' | b'E')) {
            return Err(VmExit::new(3, "Floating point numbers are not supported in bytecode"));
        }
        let s = std::str::from_utf8(&self.bytes[start..self.pos])
            .map_err(|_| VmExit::new(3, "Invalid UTF-8 in integer"))?;
        let n = s
            .parse::<i64>()
            .map_err(|_| VmExit::new(3, "Integer out of 64-bit range"))?;
        Ok(JsonVal::Int(n))
    }

    fn parse_array(&mut self) -> Result<JsonVal, VmExit> {
        self.pos += 1;
        let mut items = Vec::new();
        self.skip_ws();
        if self.peek() == Some(b']') {
            self.pos += 1;
            return Ok(JsonVal::Arr(items));
        }
        loop {
            items.push(self.parse_value()?);
            self.skip_ws();
            match self.peek() {
                Some(b',') => self.pos += 1,
                Some(b']') => {
                    self.pos += 1;
                    return Ok(JsonVal::Arr(items));
                }
                _ => return Err(VmExit::new(3, "Expected ',' or ']' in JSON array")),
            }
        }
    }

    fn parse_object(&mut self) -> Result<JsonVal, VmExit> {
        self.pos += 1;
        let mut map = HashMap::new();
        self.skip_ws();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            return Ok(JsonVal::Obj(map));
        }
        loop {
            self.skip_ws();
            let key = self.parse_string()?;
            self.skip_ws();
            if self.peek() != Some(b':') {
                return Err(VmExit::new(3, "Expected ':' in JSON object"));
            }
            self.pos += 1;
            let val = self.parse_value()?;
            map.insert(key, val);
            self.skip_ws();
            match self.peek() {
                Some(b',') => self.pos += 1,
                Some(b'}') => {
                    self.pos += 1;
                    return Ok(JsonVal::Obj(map));
                }
                _ => return Err(VmExit::new(3, "Expected ',' or '}' in JSON object")),
            }
        }
    }
}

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

fn expect_nonneg_usize(v: &JsonVal, ctx: &str) -> Result<usize, VmExit> {
    match v {
        JsonVal::Int(n) if *n >= 0 => Ok(*n as usize),
        _ => Err(VmExit::new(3, format!("{ctx}: expected non-negative int"))),
    }
}

fn validate_program(root: JsonVal) -> Result<Vec<FunctionDef>, VmExit> {
    let mut obj = match root {
        JsonVal::Obj(m) => m,
        _ => return Err(VmExit::new(3, "Program must be a JSON object")),
    };
    let funcs_arr = match obj.remove("functions") {
        Some(JsonVal::Arr(a)) if !a.is_empty() => a,
        _ => return Err(VmExit::new(3, "'functions' must be a non-empty array")),
    };
    let num_funcs = funcs_arr.len();
    let mut out = Vec::with_capacity(num_funcs);

    for (fidx, fval) in funcs_arr.into_iter().enumerate() {
        let mut fmap = match fval {
            JsonVal::Obj(m) => m,
            _ => return Err(VmExit::new(3, format!("Function {fidx} must be an object"))),
        };
        let arity = match fmap.get("arity") {
            Some(v) => expect_nonneg_usize(v, &format!("Function {fidx} arity"))?,
            None => return Err(VmExit::new(3, format!("Function {fidx} missing arity"))),
        };
        let num_locals = match fmap.get("num_locals") {
            Some(v) => expect_nonneg_usize(v, &format!("Function {fidx} num_locals"))?,
            None => return Err(VmExit::new(3, format!("Function {fidx} missing num_locals"))),
        };
        if num_locals < arity {
            return Err(VmExit::new(3, format!("Function {fidx} num_locals < arity")));
        }
        let code_arr = match fmap.remove("code") {
            Some(JsonVal::Arr(a)) if !a.is_empty() => a,
            _ => return Err(VmExit::new(3, format!("Function {fidx} code must be non-empty array"))),
        };
        let code_len = code_arr.len();
        let mut code = Vec::with_capacity(code_len);
        for (pc, ival) in code_arr.into_iter().enumerate() {
            let parts = match ival {
                JsonVal::Arr(a) if !a.is_empty() => a,
                _ => return Err(VmExit::new(3, format!("Function {fidx} pc {pc}: invalid instruction"))),
            };
            let op = match &parts[0] {
                JsonVal::Str(s) => s.as_str(),
                _ => return Err(VmExit::new(3, format!("Function {fidx} pc {pc}: opcode must be string"))),
            };
            let argc = parts.len() - 1;
            let instr = match op {
                "PUSH_NULL" if argc == 0 => Instr::PushNull,
                "POP" if argc == 0 => Instr::Pop,
                "DUP" if argc == 0 => Instr::Dup,
                "ADD" if argc == 0 => Instr::Add,
                "SUB" if argc == 0 => Instr::Sub,
                "MUL" if argc == 0 => Instr::Mul,
                "DIV" if argc == 0 => Instr::Div,
                "MOD" if argc == 0 => Instr::Mod,
                "EQ" if argc == 0 => Instr::Eq,
                "LT" if argc == 0 => Instr::Lt,
                "NOT" if argc == 0 => Instr::Not,
                "RET" if argc == 0 => Instr::Ret,
                "LIST_GET" if argc == 0 => Instr::ListGet,
                "LIST_SET" if argc == 0 => Instr::ListSet,
                "LIST_LEN" if argc == 0 => Instr::ListLen,
                "TRY_END" if argc == 0 => Instr::TryEnd,
                "THROW" if argc == 0 => Instr::Throw,
                "PRINT" if argc == 0 => Instr::Print,
                "HALT" if argc == 0 => Instr::Halt,
                "PUSH_BOOL" if argc == 1 => match &parts[1] {
                    JsonVal::Bool(b) => Instr::PushBool(*b),
                    _ => return Err(VmExit::new(3, "PUSH_BOOL expects bool")),
                },
                "PUSH_INT" if argc == 1 => match &parts[1] {
                    JsonVal::Int(n) => Instr::PushInt(*n),
                    _ => return Err(VmExit::new(3, "PUSH_INT expects int")),
                },
                "PUSH_STR" if argc == 1 => match &parts[1] {
                    JsonVal::Str(s) => Instr::PushStr(s.clone()),
                    _ => return Err(VmExit::new(3, "PUSH_STR expects str")),
                },
                "LOAD_LOCAL" if argc == 1 => {
                    let idx = expect_nonneg_usize(&parts[1], "LOAD_LOCAL")?;
                    if idx >= num_locals {
                        return Err(VmExit::new(3, "LOAD_LOCAL index out of range"));
                    }
                    Instr::LoadLocal(idx)
                }
                "STORE_LOCAL" if argc == 1 => {
                    let idx = expect_nonneg_usize(&parts[1], "STORE_LOCAL")?;
                    if idx >= num_locals {
                        return Err(VmExit::new(3, "STORE_LOCAL index out of range"));
                    }
                    Instr::StoreLocal(idx)
                }
                "LOAD_UPVAL" if argc == 1 => {
                    Instr::LoadUpval(expect_nonneg_usize(&parts[1], "LOAD_UPVAL")?)
                }
                "STORE_UPVAL" if argc == 1 => {
                    Instr::StoreUpval(expect_nonneg_usize(&parts[1], "STORE_UPVAL")?)
                }
                "CALL" if argc == 1 => Instr::Call(expect_nonneg_usize(&parts[1], "CALL")?),
                "TAIL_CALL" if argc == 1 => {
                    Instr::TailCall(expect_nonneg_usize(&parts[1], "TAIL_CALL")?)
                }
                "MAKE_LIST" if argc == 1 => {
                    Instr::MakeList(expect_nonneg_usize(&parts[1], "MAKE_LIST")?)
                }
                "JMP" if argc == 1 => {
                    let t = expect_nonneg_usize(&parts[1], "JMP")?;
                    if t >= code_len {
                        return Err(VmExit::new(3, "JMP target out of range"));
                    }
                    Instr::Jmp(t)
                }
                "JMP_IF_FALSE" if argc == 1 => {
                    let t = expect_nonneg_usize(&parts[1], "JMP_IF_FALSE")?;
                    if t >= code_len {
                        return Err(VmExit::new(3, "JMP_IF_FALSE target out of range"));
                    }
                    Instr::JmpIfFalse(t)
                }
                "TRY_BEGIN" if argc == 1 => {
                    let t = expect_nonneg_usize(&parts[1], "TRY_BEGIN")?;
                    if t >= code_len {
                        return Err(VmExit::new(3, "TRY_BEGIN target out of range"));
                    }
                    Instr::TryBegin(t)
                }
                "MAKE_CLOSURE" if argc == 2 => {
                    let target = expect_nonneg_usize(&parts[1], "MAKE_CLOSURE")?;
                    if target >= num_funcs {
                        return Err(VmExit::new(3, "MAKE_CLOSURE func_idx out of range"));
                    }
                    let caps_arr = match &parts[2] {
                        JsonVal::Arr(a) => a,
                        _ => return Err(VmExit::new(3, "MAKE_CLOSURE captures must be array")),
                    };
                    let mut caps = Vec::with_capacity(caps_arr.len());
                    for cap in caps_arr {
                        let pair = match cap {
                            JsonVal::Arr(p) if p.len() == 2 => p,
                            _ => return Err(VmExit::new(3, "Invalid capture descriptor")),
                        };
                        let is_local = match &pair[0] {
                            JsonVal::Bool(b) => *b,
                            _ => return Err(VmExit::new(3, "Capture is_local must be bool")),
                        };
                        let slot = expect_nonneg_usize(&pair[1], "capture slot")?;
                        if is_local && slot >= num_locals {
                            return Err(VmExit::new(3, "Local capture index out of range"));
                        }
                        caps.push((is_local, slot));
                    }
                    Instr::MakeClosure(target, caps)
                }
                _ => {
                    return Err(VmExit::new(
                        3,
                        format!("Function {fidx} pc {pc}: invalid opcode or operand count for {op}"),
                    ))
                }
            };
            code.push(instr);
        }
        out.push(FunctionDef {
            arity,
            num_locals,
            code,
        });
    }
    if out[0].arity != 0 {
        return Err(VmExit::new(3, "Entrypoint function 0 must have arity 0"));
    }
    Ok(out)
}

#[derive(Clone, Debug)]
enum Val {
    Null,
    Bool(bool),
    Int(i64),
    Str(String),
    List(u64),
    Closure(u64),
}

impl Val {
    fn is_truthy(&self) -> bool {
        !matches!(self, Val::Null | Val::Bool(false))
    }

    fn eq_val(&self, other: &Val) -> bool {
        match (self, other) {
            (Val::Null, Val::Null) => true,
            (Val::Bool(a), Val::Bool(b)) => a == b,
            (Val::Int(a), Val::Int(b)) => a == b,
            (Val::Str(a), Val::Str(b)) => a == b,
            (Val::List(a), Val::List(b)) => a == b,
            (Val::Closure(a), Val::Closure(b)) => a == b,
            _ => false,
        }
    }
}

enum HeapObj {
    List(Vec<Val>),
    Closure { func_idx: usize, upvalues: Vec<u64> },
    Cell(Val),
}

struct Frame {
    func_idx: usize,
    ip: usize,
    locals: Vec<Val>,
    upvalues: Vec<u64>,
    open_cells: HashMap<usize, u64>,
}

struct Handler {
    frame_depth: usize,
    stack_depth: usize,
    catch_ip: usize,
}

struct MiniVm {
    functions: Vec<FunctionDef>,
    gas: u64,
    gc_threshold: usize,
    stack: Vec<Val>,
    frames: Vec<Frame>,
    handlers: Vec<Handler>,
    heap: HashMap<u64, HeapObj>,
    next_obj_id: u64,
    steps: u64,
    max_frames: usize,
    gc_runs: u64,
    outputs: Vec<String>,
}

impl MiniVm {
    fn new(functions: Vec<FunctionDef>, gas: u64, gc_threshold: usize) -> Self {
        let entry_locals = functions[0].num_locals;
        let root_frame = Frame {
            func_idx: 0,
            ip: 0,
            locals: vec![Val::Null; entry_locals],
            upvalues: Vec::new(),
            open_cells: HashMap::new(),
        };
        Self {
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

    fn push(&mut self, val: Val) -> Result<(), VmExit> {
        if self.stack.len() >= MAX_STACK {
            return Err(VmExit::new(5, "Value stack overflow"));
        }
        self.stack.push(val);
        Ok(())
    }

    fn pop(&mut self) -> Result<Val, VmExit> {
        self.stack
            .pop()
            .ok_or_else(|| VmExit::new(8, "Value stack underflow"))
    }

    fn maybe_gc(&mut self) {
        if self.heap.len() >= self.gc_threshold {
            self.run_gc();
        }
    }

    fn run_gc(&mut self) {
        self.gc_runs += 1;
        let mut marked: HashSet<u64> = HashSet::new();
        let mut work: Vec<u64> = Vec::new();

        let mark_id = |oid: u64, marked: &mut HashSet<u64>, work: &mut Vec<u64>| {
            if marked.insert(oid) {
                work.push(oid);
            }
        };
        let mark_val = |v: &Val, marked: &mut HashSet<u64>, work: &mut Vec<u64>| match v {
            Val::List(oid) | Val::Closure(oid) => mark_id(*oid, marked, work),
            _ => {}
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
                    HeapObj::Cell(v) => mark_val(v, &mut marked, &mut work),
                }
            }
        }

        self.heap.retain(|oid, _| marked.contains(oid));
    }

    fn alloc(&mut self, obj: HeapObj) -> u64 {
        let oid = self.next_obj_id;
        self.next_obj_id += 1;
        self.heap.insert(oid, obj);
        oid
    }

    fn format_val(&self, v: &Val, in_list: bool, visiting: &mut HashSet<u64>) -> String {
        match v {
            Val::Null => "null".to_string(),
            Val::Bool(b) => if *b { "true" } else { "false" }.to_string(),
            Val::Int(n) => n.to_string(),
            Val::Str(s) => {
                if in_list {
                    let escaped = s.replace('\\', "\\\\").replace('"', "\\\"");
                    format!("\"{escaped}\"")
                } else {
                    s.clone()
                }
            }
            Val::Closure(_) => "<closure>".to_string(),
            Val::List(oid) => {
                if !visiting.insert(*oid) {
                    return "[...]".to_string();
                }
                let mut out = String::from("[");
                if let Some(HeapObj::List(items)) = self.heap.get(oid) {
                    for (idx, item) in items.iter().enumerate() {
                        if idx > 0 {
                            out.push_str(", ");
                        }
                        out.push_str(&self.format_val(item, true, visiting));
                    }
                }
                out.push(']');
                visiting.remove(oid);
                out
            }
        }
    }

    fn run(&mut self) -> Result<(), VmExit> {
        while !self.frames.is_empty() {
            if self.steps >= self.gas {
                return Err(VmExit::new(6, "Gas limit exhausted"));
            }
            let (func_idx, ip) = {
                let fr = self.frames.last_mut().unwrap();
                let fidx = fr.func_idx;
                let cur_ip = fr.ip;
                if cur_ip >= self.functions[fidx].code.len() {
                    return Err(VmExit::new(8, "Instruction pointer out of bounds"));
                }
                fr.ip += 1;
                (fidx, cur_ip)
            };
            self.steps += 1;
            let instr = self.functions[func_idx].code[ip].clone();

            match instr {
                Instr::PushNull => self.push(Val::Null)?,
                Instr::PushBool(b) => self.push(Val::Bool(b))?,
                Instr::PushInt(n) => self.push(Val::Int(n))?,
                Instr::PushStr(s) => self.push(Val::Str(s))?,
                Instr::Pop => {
                    self.pop()?;
                }
                Instr::Dup => {
                    let top = self
                        .stack
                        .last()
                        .cloned()
                        .ok_or_else(|| VmExit::new(8, "Value stack underflow on DUP"))?;
                    self.push(top)?;
                }
                Instr::Add => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    match (a, b) {
                        (Val::Int(x), Val::Int(y)) => self.push(Val::Int(x.wrapping_add(y)))?,
                        (Val::Str(mut x), Val::Str(y)) => {
                            x.push_str(&y);
                            self.push(Val::Str(x))?;
                        }
                        _ => return Err(VmExit::new(8, "ADD type mismatch")),
                    }
                }
                Instr::Sub | Instr::Mul | Instr::Div | Instr::Mod => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    let (x, y) = match (a, b) {
                        (Val::Int(x), Val::Int(y)) => (x, y),
                        _ => return Err(VmExit::new(8, "Arithmetic expects two ints")),
                    };
                    let res = match instr {
                        Instr::Sub => x.wrapping_sub(y),
                        Instr::Mul => x.wrapping_mul(y),
                        Instr::Div => {
                            if y == 0 || (x == i64::MIN && y == -1) {
                                return Err(VmExit::new(8, "DIV by zero or overflow"));
                            }
                            x / y
                        }
                        Instr::Mod => {
                            if y == 0 || (x == i64::MIN && y == -1) {
                                return Err(VmExit::new(8, "MOD by zero or overflow"));
                            }
                            x % y
                        }
                        _ => unreachable!(),
                    };
                    self.push(Val::Int(res))?;
                }
                Instr::Eq => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    self.push(Val::Bool(a.eq_val(&b)))?;
                }
                Instr::Lt => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    let res = match (a, b) {
                        (Val::Int(x), Val::Int(y)) => x < y,
                        (Val::Str(x), Val::Str(y)) => x < y,
                        _ => return Err(VmExit::new(8, "LT type mismatch")),
                    };
                    self.push(Val::Bool(res))?;
                }
                Instr::Not => {
                    let a = self.pop()?;
                    self.push(Val::Bool(!a.is_truthy()))?;
                }
                Instr::LoadLocal(idx) => {
                    let cell_opt = self.frames.last().unwrap().open_cells.get(&idx).copied();
                    let val = if let Some(cid) = cell_opt {
                        match self.heap.get(&cid) {
                            Some(HeapObj::Cell(v)) => v.clone(),
                            _ => return Err(VmExit::new(8, "Corrupt cell reference")),
                        }
                    } else {
                        self.frames.last().unwrap().locals[idx].clone()
                    };
                    self.push(val)?;
                }
                Instr::StoreLocal(idx) => {
                    let val = self.pop()?;
                    let cell_opt = self.frames.last().unwrap().open_cells.get(&idx).copied();
                    if let Some(cid) = cell_opt {
                        match self.heap.get_mut(&cid) {
                            Some(HeapObj::Cell(slot)) => *slot = val,
                            _ => return Err(VmExit::new(8, "Corrupt cell reference")),
                        }
                    } else {
                        self.frames.last_mut().unwrap().locals[idx] = val;
                    }
                }
                Instr::LoadUpval(idx) => {
                    let cid = *self
                        .frames
                        .last()
                        .unwrap()
                        .upvalues
                        .get(idx)
                        .ok_or_else(|| VmExit::new(8, "Upvalue index out of range"))?;
                    let val = match self.heap.get(&cid) {
                        Some(HeapObj::Cell(v)) => v.clone(),
                        _ => return Err(VmExit::new(8, "Corrupt upvalue cell")),
                    };
                    self.push(val)?;
                }
                Instr::StoreUpval(idx) => {
                    let val = self.pop()?;
                    let cid = *self
                        .frames
                        .last()
                        .unwrap()
                        .upvalues
                        .get(idx)
                        .ok_or_else(|| VmExit::new(8, "Upvalue index out of range"))?;
                    match self.heap.get_mut(&cid) {
                        Some(HeapObj::Cell(slot)) => *slot = val,
                        _ => return Err(VmExit::new(8, "Corrupt upvalue cell")),
                    }
                }
                Instr::MakeClosure(target_fn, captures) => {
                    let mut upvals = Vec::with_capacity(captures.len());
                    for (is_local, slot) in captures {
                        if is_local {
                            let existing = self.frames.last().unwrap().open_cells.get(&slot).copied();
                            let cid = if let Some(c) = existing {
                                c
                            } else {
                                self.maybe_gc();
                                let cur_val = self.frames.last().unwrap().locals[slot].clone();
                                let c = self.alloc(HeapObj::Cell(cur_val));
                                self.frames.last_mut().unwrap().open_cells.insert(slot, c);
                                c
                            };
                            upvals.push(cid);
                        } else {
                            let cid = *self
                                .frames
                                .last()
                                .unwrap()
                                .upvalues
                                .get(slot)
                                .ok_or_else(|| VmExit::new(8, "Upvalue capture index out of range"))?;
                            upvals.push(cid);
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
                        return Err(VmExit::new(8, "Value stack underflow on call"));
                    }
                    let callee_idx = self.stack.len() - argc - 1;
                    let cl_id = match self.stack[callee_idx] {
                        Val::Closure(id) => id,
                        _ => return Err(VmExit::new(8, "Cannot call non-closure value")),
                    };
                    let (target_fidx, cl_upvals) = match self.heap.get(&cl_id) {
                        Some(HeapObj::Closure { func_idx, upvalues }) => {
                            (*func_idx, upvalues.clone())
                        }
                        _ => return Err(VmExit::new(8, "Corrupt closure reference")),
                    };
                    let target_def = &self.functions[target_fidx];
                    if target_def.arity != argc {
                        return Err(VmExit::new(8, "Arity mismatch"));
                    }
                    if !is_tail && self.frames.len() >= MAX_FRAMES {
                        return Err(VmExit::new(5, "Call frame overflow"));
                    }
                    let mut new_locals = Vec::with_capacity(target_def.num_locals);
                    for v in self.stack.drain((callee_idx + 1)..) {
                        new_locals.push(v);
                    }
                    self.stack.pop(); // pop callee
                    new_locals.resize(target_def.num_locals, Val::Null);
                    let new_frame = Frame {
                        func_idx: target_fidx,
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
                        while self
                            .handlers
                            .last()
                            .map_or(false, |h| h.frame_depth >= cur_depth)
                        {
                            self.handlers.pop();
                        }
                        *self.frames.last_mut().unwrap() = new_frame;
                    }
                }
                Instr::Ret => {
                    let rv = self.pop()?;
                    self.frames.pop();
                    let cur_depth = self.frames.len();
                    while self
                        .handlers
                        .last()
                        .map_or(false, |h| h.frame_depth > cur_depth)
                    {
                        self.handlers.pop();
                    }
                    if self.frames.is_empty() {
                        return Ok(());
                    }
                    self.push(rv)?;
                }
                Instr::Jmp(target) => {
                    self.frames.last_mut().unwrap().ip = target;
                }
                Instr::JmpIfFalse(target) => {
                    let cond = self.pop()?;
                    if !cond.is_truthy() {
                        self.frames.last_mut().unwrap().ip = target;
                    }
                }
                Instr::MakeList(n) => {
                    if self.stack.len() < n {
                        return Err(VmExit::new(8, "Value stack underflow on MAKE_LIST"));
                    }
                    self.maybe_gc();
                    let split_at = self.stack.len() - n;
                    let items: Vec<Val> = self.stack.drain(split_at..).collect();
                    let lid = self.alloc(HeapObj::List(items));
                    self.push(Val::List(lid))?;
                }
                Instr::ListGet => {
                    let idx_v = self.pop()?;
                    let lst_v = self.pop()?;
                    let (lid, idx) = match (lst_v, idx_v) {
                        (Val::List(l), Val::Int(i)) => (l, i),
                        _ => return Err(VmExit::new(8, "LIST_GET expects (list, int)")),
                    };
                    let val = match self.heap.get(&lid) {
                        Some(HeapObj::List(items)) => {
                            if idx < 0 || (idx as usize) >= items.len() {
                                return Err(VmExit::new(8, "LIST_GET index out of bounds"));
                            }
                            items[idx as usize].clone()
                        }
                        _ => return Err(VmExit::new(8, "Corrupt list reference")),
                    };
                    self.push(val)?;
                }
                Instr::ListSet => {
                    let val_v = self.pop()?;
                    let idx_v = self.pop()?;
                    let lst_v = self.pop()?;
                    let (lid, idx) = match (lst_v, idx_v) {
                        (Val::List(l), Val::Int(i)) => (l, i),
                        _ => return Err(VmExit::new(8, "LIST_SET expects (list, int, val)")),
                    };
                    match self.heap.get_mut(&lid) {
                        Some(HeapObj::List(items)) => {
                            if idx < 0 || (idx as usize) >= items.len() {
                                return Err(VmExit::new(8, "LIST_SET index out of bounds"));
                            }
                            items[idx as usize] = val_v;
                        }
                        _ => return Err(VmExit::new(8, "Corrupt list reference")),
                    }
                }
                Instr::ListLen => {
                    let lst_v = self.pop()?;
                    let lid = match lst_v {
                        Val::List(l) => l,
                        _ => return Err(VmExit::new(8, "LIST_LEN expects list")),
                    };
                    let len = match self.heap.get(&lid) {
                        Some(HeapObj::List(items)) => items.len() as i64,
                        _ => return Err(VmExit::new(8, "Corrupt list reference")),
                    };
                    self.push(Val::Int(len))?;
                }
                Instr::TryBegin(catch_ip) => {
                    self.handlers.push(Handler {
                        frame_depth: self.frames.len(),
                        stack_depth: self.stack.len(),
                        catch_ip,
                    });
                }
                Instr::TryEnd => {
                    if self
                        .handlers
                        .last()
                        .map_or(true, |h| h.frame_depth != self.frames.len())
                    {
                        return Err(VmExit::new(8, "TRY_END without matching TRY_BEGIN"));
                    }
                    self.handlers.pop();
                }
                Instr::Throw => {
                    let ex = self.pop()?;
                    let h = match self.handlers.pop() {
                        Some(handler) => handler,
                        None => {
                            let mut vis = HashSet::new();
                            let formatted = self.format_val(&ex, false, &mut vis);
                            return Err(VmExit::new(7, format!("Uncaught exception: {formatted}")));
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

fn parse_args(args: &[String]) -> Result<(u64, usize, bool), VmExit> {
    let mut gas: u64 = 1_000_000;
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
                let raw = args
                    .get(i + 1)
                    .ok_or_else(|| VmExit::new(3, "Missing value for --gas"))?;
                let parsed: i64 = raw
                    .parse()
                    .map_err(|_| VmExit::new(3, "Invalid integer for --gas"))?;
                if parsed < 1 {
                    return Err(VmExit::new(3, "--gas must be >= 1"));
                }
                gas = parsed as u64;
                i += 2;
            }
            "--gc-threshold" => {
                let raw = args
                    .get(i + 1)
                    .ok_or_else(|| VmExit::new(3, "Missing value for --gc-threshold"))?;
                let parsed: i64 = raw
                    .parse()
                    .map_err(|_| VmExit::new(3, "Invalid integer for --gc-threshold"))?;
                if parsed < 1 {
                    return Err(VmExit::new(3, "--gc-threshold must be >= 1"));
                }
                gc_threshold = parsed as usize;
                i += 2;
            }
            other => return Err(VmExit::new(3, format!("Unknown argument: {other}"))),
        }
    }
    Ok((gas, gc_threshold, stats))
}

fn run_cli() -> Result<(), VmExit> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let (gas, gc_threshold, show_stats) = parse_args(&args)?;

    let mut input = String::new();
    io::stdin()
        .read_to_string(&mut input)
        .map_err(|e| VmExit::new(3, format!("Failed to read stdin: {e}")))?;

    let mut parser = JsonParser::new(&input);
    let json_val = parser.parse_root()?;
    let functions = validate_program(json_val)?;

    let mut vm = MiniVm::new(functions, gas, gc_threshold);
    vm.run()?;

    let stdout = io::stdout();
    let mut out = io::BufWriter::new(stdout.lock());
    for line in &vm.outputs {
        let _ = writeln!(out, "{line}");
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
    if let Err(err) = run_cli() {
        eprintln!("{}", err.message);
        process::exit(err.code);
    }
}
