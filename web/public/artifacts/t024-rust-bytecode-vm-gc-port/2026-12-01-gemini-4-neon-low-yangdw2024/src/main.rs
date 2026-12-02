use std::collections::{HashMap, HashSet};
use std::env;
use std::io::{self, Read, Write};
use std::process;
use std::rc::Rc;

const MAX_FRAMES: usize = 64;
const MAX_STACK: usize = 4096;
const MAX_JSON_DEPTH: usize = 256;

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

// ============================================================================
// Zero-dependency JSON Parser
// ============================================================================

#[derive(Debug)]
enum JsonVal {
    Null,
    Bool(bool),
    Int(i64),
    Float,
    Str(String),
    Array(Vec<JsonVal>),
    Object(HashMap<String, JsonVal>),
}

struct JsonParser<'a> {
    bytes: &'a [u8],
    pos: usize,
    depth: usize,
}

impl<'a> JsonParser<'a> {
    fn new(input: &'a str) -> Self {
        Self {
            bytes: input.as_bytes(),
            pos: 0,
            depth: 0,
        }
    }

    fn err(&self, msg: &str) -> VMExit {
        VMExit::new(3, format!("Invalid JSON at byte {}: {}", self.pos, msg))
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

    fn next_byte(&mut self) -> Option<u8> {
        let b = self.bytes.get(self.pos).copied()?;
        self.pos += 1;
        Some(b)
    }

    fn parse(mut self) -> Result<JsonVal, VMExit> {
        self.skip_ws();
        let val = self.parse_value()?;
        self.skip_ws();
        if self.pos != self.bytes.len() {
            return Err(self.err("trailing characters after JSON value"));
        }
        Ok(val)
    }

    fn parse_value(&mut self) -> Result<JsonVal, VMExit> {
        self.skip_ws();
        let b = self.peek().ok_or_else(|| self.err("unexpected EOF"))?;
        match b {
            b'n' => self.parse_null(),
            b't' => self.parse_true(),
            b'f' => self.parse_false(),
            b'"' => self.parse_string().map(JsonVal::Str),
            b'[' => self.parse_array(),
            b'{' => self.parse_object(),
            b'-' | b'0'..=b'9' => self.parse_number(),
            _ => Err(self.err("unexpected character")),
        }
    }

    fn expect_literal(&mut self, lit: &[u8]) -> Result<(), VMExit> {
        if self.bytes.len() - self.pos < lit.len()
            || &self.bytes[self.pos..self.pos + lit.len()] != lit
        {
            return Err(self.err("invalid literal"));
        }
        self.pos += lit.len();
        Ok(())
    }

    fn parse_null(&mut self) -> Result<JsonVal, VMExit> {
        self.expect_literal(b"null")?;
        Ok(JsonVal::Null)
    }

    fn parse_true(&mut self) -> Result<JsonVal, VMExit> {
        self.expect_literal(b"true")?;
        Ok(JsonVal::Bool(true))
    }

    fn parse_false(&mut self) -> Result<JsonVal, VMExit> {
        self.expect_literal(b"false")?;
        Ok(JsonVal::Bool(false))
    }

    fn parse_hex4(&mut self) -> Result<u16, VMExit> {
        if self.bytes.len() - self.pos < 4 {
            return Err(self.err("incomplete \\uXXXX escape"));
        }
        let mut val: u16 = 0;
        for _ in 0..4 {
            let b = self.bytes[self.pos];
            self.pos += 1;
            let digit = match b {
                b'0'..=b'9' => (b - b'0') as u16,
                b'a'..=b'f' => (b - b'a' + 10) as u16,
                b'A'..=b'F' => (b - b'A' + 10) as u16,
                _ => return Err(self.err("invalid hex digit in \\uXXXX escape")),
            };
            val = (val << 4) | digit;
        }
        Ok(val)
    }

    fn parse_string(&mut self) -> Result<String, VMExit> {
        if self.next_byte() != Some(b'"') {
            return Err(self.err("expected '\"'"));
        }
        let mut out = String::new();
        while self.pos < self.bytes.len() {
            let b = self.bytes[self.pos];
            if b == b'"' {
                self.pos += 1;
                return Ok(out);
            }
            if b == b'\\' {
                self.pos += 1;
                let esc = self
                    .next_byte()
                    .ok_or_else(|| self.err("unterminated escape sequence"))?;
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
                        let code1 = self.parse_hex4()?;
                        if (0xD800..=0xDBFF).contains(&code1) {
                            if self.bytes.len() - self.pos < 2
                                || self.bytes[self.pos] != b'\\'
                                || self.bytes[self.pos + 1] != b'u'
                            {
                                return Err(self.err("unpaired high surrogate"));
                            }
                            self.pos += 2;
                            let code2 = self.parse_hex4()?;
                            if !(0xDC00..=0xDFFF).contains(&code2) {
                                return Err(self.err("invalid low surrogate"));
                            }
                            let cp = 0x10000
                                + (((code1 as u32 - 0xD800) << 10) | (code2 as u32 - 0xDC00));
                            let ch = char::from_u32(cp)
                                .ok_or_else(|| self.err("invalid unicode scalar"))?;
                            out.push(ch);
                        } else if (0xDC00..=0xDFFF).contains(&code1) {
                            return Err(self.err("unpaired low surrogate"));
                        } else {
                            let ch = char::from_u32(code1 as u32)
                                .ok_or_else(|| self.err("invalid unicode scalar"))?;
                            out.push(ch);
                        }
                    }
                    _ => return Err(self.err("invalid escape character")),
                }
            } else if b < 0x20 {
                return Err(self.err("unescaped control character in string"));
            } else {
                // Valid UTF-8 slice since input is &str
                let rest = &self.bytes[self.pos..];
                let s = std::str::from_utf8(rest).map_err(|_| self.err("invalid UTF-8"))?;
                let ch = s.chars().next().ok_or_else(|| self.err("unexpected EOF"))?;
                out.push(ch);
                self.pos += ch.len_utf8();
            }
        }
        Err(self.err("unterminated string"))
    }

    fn parse_number(&mut self) -> Result<JsonVal, VMExit> {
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
            _ => return Err(self.err("invalid number")),
        }

        let mut is_float = false;
        if self.peek() == Some(b'.') {
            is_float = true;
            self.pos += 1;
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err(self.err("invalid fraction in number"));
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }
        if matches!(self.peek(), Some(b'e' | b'E')) {
            is_float = true;
            self.pos += 1;
            if matches!(self.peek(), Some(b'+' | b'-')) {
                self.pos += 1;
            }
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err(self.err("invalid exponent in number"));
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }

        let slice = std::str::from_utf8(&self.bytes[start..self.pos])
            .map_err(|_| self.err("invalid number UTF-8"))?;
        if is_float {
            let _f: f64 = slice.parse().map_err(|_| self.err("invalid float"))?;
            Ok(JsonVal::Float)
        } else {
            let n: i64 = slice
                .parse()
                .map_err(|_| self.err("integer out of 64-bit range"))?;
            Ok(JsonVal::Int(n))
        }
    }

    fn parse_array(&mut self) -> Result<JsonVal, VMExit> {
        self.depth += 1;
        if self.depth > MAX_JSON_DEPTH {
            return Err(self.err("JSON nesting depth exceeded"));
        }
        self.pos += 1; // '['
        self.skip_ws();
        let mut items = Vec::new();
        if self.peek() == Some(b']') {
            self.pos += 1;
            self.depth -= 1;
            return Ok(JsonVal::Array(items));
        }
        loop {
            let v = self.parse_value()?;
            items.push(v);
            self.skip_ws();
            match self.next_byte() {
                Some(b',') => continue,
                Some(b']') => {
                    self.depth -= 1;
                    return Ok(JsonVal::Array(items));
                }
                _ => return Err(self.err("expected ',' or ']' in array")),
            }
        }
    }

    fn parse_object(&mut self) -> Result<JsonVal, VMExit> {
        self.depth += 1;
        if self.depth > MAX_JSON_DEPTH {
            return Err(self.err("JSON nesting depth exceeded"));
        }
        self.pos += 1; // '{'
        self.skip_ws();
        let mut map = HashMap::new();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            self.depth -= 1;
            return Ok(JsonVal::Object(map));
        }
        loop {
            self.skip_ws();
            if self.peek() != Some(b'"') {
                return Err(self.err("expected string key in object"));
            }
            let key = self.parse_string()?;
            self.skip_ws();
            if self.next_byte() != Some(b':') {
                return Err(self.err("expected ':' after object key"));
            }
            let val = self.parse_value()?;
            map.insert(key, val);
            self.skip_ws();
            match self.next_byte() {
                Some(b',') => continue,
                Some(b'}') => {
                    self.depth -= 1;
                    return Ok(JsonVal::Object(map));
                }
                _ => return Err(self.err("expected ',' or '}' in object")),
            }
        }
    }
}

// ============================================================================
// Bytecode IR & Program Validation
// ============================================================================

#[derive(Clone, Debug)]
enum Instr {
    PushNull,
    PushBool(bool),
    PushInt(i64),
    PushStr(Rc<String>),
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

fn as_non_neg_usize(v: &JsonVal) -> Option<usize> {
    match v {
        JsonVal::Int(n) if *n >= 0 => usize::try_from(*n).ok(),
        _ => None,
    }
}

fn validate_program(raw: &JsonVal) -> Result<Vec<FunctionDef>, VMExit> {
    let root = match raw {
        JsonVal::Object(map) => map,
        _ => return Err(VMExit::new(3, "Program must be a JSON object with a 'functions' array")),
    };
    let funcs_raw = match root.get("functions") {
        Some(JsonVal::Array(arr)) if !arr.is_empty() => arr,
        _ => return Err(VMExit::new(3, "'functions' must be a non-empty array")),
    };

    let num_funcs = funcs_raw.len();
    let mut result = Vec::with_capacity(num_funcs);

    for (fidx, fval) in funcs_raw.iter().enumerate() {
        let fobj = match fval {
            JsonVal::Object(map) => map,
            _ => return Err(VMExit::new(3, format!("Function {} must be an object", fidx))),
        };
        let arity = match fobj.get("arity").and_then(as_non_neg_usize) {
            Some(a) => a,
            None => {
                return Err(VMExit::new(
                    3,
                    format!("Function {} has invalid arity/num_locals", fidx),
                ))
            }
        };
        let num_locals = match fobj.get("num_locals").and_then(as_non_neg_usize) {
            Some(n) if n >= arity => n,
            _ => {
                return Err(VMExit::new(
                    3,
                    format!("Function {} has invalid arity/num_locals", fidx),
                ))
            }
        };
        let code_raw = match fobj.get("code") {
            Some(JsonVal::Array(arr)) if !arr.is_empty() => arr,
            _ => {
                return Err(VMExit::new(
                    3,
                    format!("Function {} 'code' must be a non-empty array", fidx),
                ))
            }
        };

        let code_len = code_raw.len();
        let mut code = Vec::with_capacity(code_len);

        for (pc, instr_val) in code_raw.iter().enumerate() {
            let instr_arr = match instr_val {
                JsonVal::Array(arr) if !arr.is_empty() => arr,
                _ => {
                    return Err(VMExit::new(
                        3,
                        format!("Function {} pc {}: invalid instruction", fidx, pc),
                    ))
                }
            };
            let op = match &instr_arr[0] {
                JsonVal::Str(s) => s.as_str(),
                _ => {
                    return Err(VMExit::new(
                        3,
                        format!("Function {} pc {}: invalid instruction", fidx, pc),
                    ))
                }
            };
            let compiled = validate_instr(fidx, pc, op, instr_arr, num_funcs, num_locals, code_len)?;
            code.push(compiled);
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
    instr: &[JsonVal],
    num_funcs: usize,
    num_locals: usize,
    code_len: usize,
) -> Result<Instr, VMExit> {
    let argc = instr.len() - 1;
    let err = |msg: &str| VMExit::new(3, format!("Function {} pc {}: {}", fidx, pc, msg));

    match op {
        "PUSH_NULL" | "POP" | "DUP" | "ADD" | "SUB" | "MUL" | "DIV" | "MOD" | "EQ" | "LT"
        | "NOT" | "RET" | "LIST_GET" | "LIST_SET" | "LIST_LEN" | "TRY_END" | "THROW" | "PRINT"
        | "HALT" => {
            if argc != 0 {
                return Err(err(&format!("{} expects 0 operands", op)));
            }
            Ok(match op {
                "PUSH_NULL" => Instr::PushNull,
                "POP" => Instr::Pop,
                "DUP" => Instr::Dup,
                "ADD" => Instr::Add,
                "SUB" => Instr::Sub,
                "MUL" => Instr::Mul,
                "DIV" => Instr::Div,
                "MOD" => Instr::Mod,
                "EQ" => Instr::Eq,
                "LT" => Instr::Lt,
                "NOT" => Instr::Not,
                "RET" => Instr::Ret,
                "LIST_GET" => Instr::ListGet,
                "LIST_SET" => Instr::ListSet,
                "LIST_LEN" => Instr::ListLen,
                "TRY_END" => Instr::TryEnd,
                "THROW" => Instr::Throw,
                "PRINT" => Instr::Print,
                "HALT" => Instr::Halt,
                _ => unreachable!(),
            })
        }
        "PUSH_BOOL" => {
            if argc != 1 {
                return Err(err("PUSH_BOOL expects bool"));
            }
            match instr[1] {
                JsonVal::Bool(b) => Ok(Instr::PushBool(b)),
                _ => Err(err("PUSH_BOOL expects bool")),
            }
        }
        "PUSH_INT" => {
            if argc != 1 {
                return Err(err("PUSH_INT expects int"));
            }
            match instr[1] {
                JsonVal::Int(n) => Ok(Instr::PushInt(n)),
                _ => Err(err("PUSH_INT expects int")),
            }
        }
        "PUSH_STR" => {
            if argc != 1 {
                return Err(err("PUSH_STR expects str"));
            }
            match &instr[1] {
                JsonVal::Str(s) => Ok(Instr::PushStr(Rc::new(s.clone()))),
                _ => Err(err("PUSH_STR expects str")),
            }
        }
        "LOAD_LOCAL" | "STORE_LOCAL" => {
            if argc != 1 {
                return Err(err(&format!("{} local index out of range", op)));
            }
            match as_non_neg_usize(&instr[1]) {
                Some(idx) if idx < num_locals => Ok(if op == "LOAD_LOCAL" {
                    Instr::LoadLocal(idx)
                } else {
                    Instr::StoreLocal(idx)
                }),
                _ => Err(err(&format!("{} local index out of range", op))),
            }
        }
        "LOAD_UPVAL" | "STORE_UPVAL" | "CALL" | "TAIL_CALL" | "MAKE_LIST" => {
            if argc != 1 {
                return Err(err(&format!("{} expects non-negative int", op)));
            }
            match as_non_neg_usize(&instr[1]) {
                Some(n) => Ok(match op {
                    "LOAD_UPVAL" => Instr::LoadUpval(n),
                    "STORE_UPVAL" => Instr::StoreUpval(n),
                    "CALL" => Instr::Call(n),
                    "TAIL_CALL" => Instr::TailCall(n),
                    "MAKE_LIST" => Instr::MakeList(n),
                    _ => unreachable!(),
                }),
                None => Err(err(&format!("{} expects non-negative int", op))),
            }
        }
        "JMP" | "JMP_IF_FALSE" | "TRY_BEGIN" => {
            if argc != 1 {
                return Err(err(&format!("{} target ip out of range", op)));
            }
            match as_non_neg_usize(&instr[1]) {
                Some(target) if target < code_len => Ok(match op {
                    "JMP" => Instr::Jmp(target),
                    "JMP_IF_FALSE" => Instr::JmpIfFalse(target),
                    "TRY_BEGIN" => Instr::TryBegin(target),
                    _ => unreachable!(),
                }),
                _ => Err(err(&format!("{} target ip out of range", op))),
            }
        }
        "MAKE_CLOSURE" => {
            if argc != 2 {
                return Err(err("invalid MAKE_CLOSURE operands"));
            }
            let target_fn = match as_non_neg_usize(&instr[1]) {
                Some(t) if t < num_funcs => t,
                _ => return Err(err("invalid MAKE_CLOSURE operands")),
            };
            let caps_raw = match &instr[2] {
                JsonVal::Array(arr) => arr,
                _ => return Err(err("invalid MAKE_CLOSURE operands")),
            };
            let mut captures = Vec::with_capacity(caps_raw.len());
            for cap in caps_raw {
                let cap_arr = match cap {
                    JsonVal::Array(arr) if arr.len() == 2 => arr,
                    _ => return Err(err("invalid capture descriptor")),
                };
                let is_local = match cap_arr[0] {
                    JsonVal::Bool(b) => b,
                    _ => return Err(err("invalid capture descriptor")),
                };
                let slot = match as_non_neg_usize(&cap_arr[1]) {
                    Some(s) => s,
                    None => return Err(err("invalid capture descriptor")),
                };
                if is_local && slot >= num_locals {
                    return Err(err("local capture index out of range"));
                }
                captures.push((is_local, slot));
            }
            Ok(Instr::MakeClosure(target_fn, captures))
        }
        _ => Err(err(&format!("unknown opcode '{}'", op))),
    }
}

// ============================================================================
// Virtual Machine & Mark-Sweep GC
// ============================================================================

#[derive(Clone, PartialEq, Eq)]
enum Val {
    Null,
    Bool(bool),
    Int(i64),
    Str(Rc<String>),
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
    Closure {
        func_idx: usize,
        upvalues: Vec<usize>,
    },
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
    gas: u64,
    gc_threshold: usize,
    stack: Vec<Val>,
    frames: Vec<Frame>,
    handlers: Vec<Handler>,
    heap: HashMap<usize, HeapObj>,
    next_obj_id: usize,
    steps: u64,
    max_frames: usize,
    gc_runs: u64,
    outputs: Vec<String>,
}

impl MiniVM {
    fn new(functions: Vec<FunctionDef>, gas: u64, gc_threshold: usize) -> Self {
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
        self.stack
            .pop()
            .ok_or_else(|| VMExit::new(8, "Value stack underflow"))
    }

    fn maybe_gc(&mut self) {
        if self.heap.len() >= self.gc_threshold {
            self.run_gc();
        }
    }

    fn run_gc(&mut self) {
        self.gc_runs += 1;
        let mut marked: HashSet<usize> = HashSet::new();
        let mut work: Vec<usize> = Vec::new();

        let mark_val = |v: &Val, marked: &mut HashSet<usize>, work: &mut Vec<usize>| {
            match v {
                Val::List(oid) | Val::Closure(oid) => {
                    if marked.insert(*oid) {
                        work.push(*oid);
                    }
                }
                _ => {}
            }
        };

        let mark_id = |oid: usize, marked: &mut HashSet<usize>, work: &mut Vec<usize>| {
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
            Val::Int(n) => n.to_string(),
            Val::Str(s) => {
                if in_list {
                    let esc = s.replace('\\', "\\\\").replace('"', "\\\"");
                    format!("\"{}\"", esc)
                } else {
                    s.as_str().to_string()
                }
            }
            Val::Closure(_) => "<closure>".to_string(),
            Val::List(oid) => {
                if visiting.contains(oid) {
                    return "[...]".to_string();
                }
                visiting.insert(*oid);
                let parts: Vec<String> = match self.heap.get(oid) {
                    Some(HeapObj::List(items)) => items
                        .iter()
                        .map(|item| self.format_val(item, true, visiting))
                        .collect(),
                    _ => Vec::new(),
                };
                visiting.remove(oid);
                format!("[{}]", parts.join(", "))
            }
        }
    }

    fn run(&mut self) -> Result<(), VMExit> {
        while !self.frames.is_empty() {
            if self.steps >= self.gas {
                return Err(VMExit::new(6, "Gas limit exhausted"));
            }
            let (func_idx, ip) = {
                let fr = self.frames.last_mut().unwrap();
                let fidx = fr.func_idx;
                let cur_ip = fr.ip;
                if cur_ip >= self.functions[fidx].code.len() {
                    return Err(VMExit::new(8, "Instruction pointer out of bounds"));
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
                        .ok_or_else(|| VMExit::new(8, "Value stack underflow on DUP"))?;
                    self.push(top)?;
                }
                Instr::Add => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    match (a, b) {
                        (Val::Int(x), Val::Int(y)) => self.push(Val::Int(x.wrapping_add(y)))?,
                        (Val::Str(x), Val::Str(y)) => {
                            let mut s = String::with_capacity(x.len() + y.len());
                            s.push_str(&x);
                            s.push_str(&y);
                            self.push(Val::Str(Rc::new(s)))?;
                        }
                        (x, y) => {
                            return Err(VMExit::new(
                                8,
                                format!("ADD type mismatch: {} and {}", x.kind_name(), y.kind_name()),
                            ))
                        }
                    }
                }
                Instr::Sub | Instr::Mul | Instr::Div | Instr::Mod => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    let (x, y) = match (a, b) {
                        (Val::Int(x), Val::Int(y)) => (x, y),
                        _ => {
                            let op_name = match instr {
                                Instr::Sub => "SUB",
                                Instr::Mul => "MUL",
                                Instr::Div => "DIV",
                                Instr::Mod => "MOD",
                                _ => unreachable!(),
                            };
                            return Err(VMExit::new(8, format!("{} expects two ints", op_name)));
                        }
                    };
                    match instr {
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
                        (x, y) => {
                            return Err(VMExit::new(
                                8,
                                format!("LT type mismatch: {} and {}", x.kind_name(), y.kind_name()),
                            ))
                        }
                    }
                }
                Instr::Not => {
                    let v = self.pop()?;
                    self.push(Val::Bool(!v.is_truthy()))?;
                }
                Instr::LoadLocal(idx) => {
                    let val = {
                        let fr = self.frames.last().unwrap();
                        if let Some(&cid) = fr.open_cells.get(&idx) {
                            match self.heap.get(&cid) {
                                Some(HeapObj::Cell(v)) => v.clone(),
                                _ => return Err(VMExit::new(8, "Invalid heap cell")),
                            }
                        } else {
                            fr.locals[idx].clone()
                        }
                    };
                    self.push(val)?;
                }
                Instr::StoreLocal(idx) => {
                    let val = self.pop()?;
                    let open_cid = self.frames.last().unwrap().open_cells.get(&idx).copied();
                    if let Some(cid) = open_cid {
                        match self.heap.get_mut(&cid) {
                            Some(HeapObj::Cell(slot)) => *slot = val,
                            _ => return Err(VMExit::new(8, "Invalid heap cell")),
                        }
                    } else {
                        self.frames.last_mut().unwrap().locals[idx] = val;
                    }
                }
                Instr::LoadUpval(idx) => {
                    let cid = {
                        let fr = self.frames.last().unwrap();
                        *fr.upvalues
                            .get(idx)
                            .ok_or_else(|| VMExit::new(8, "Upvalue index out of range"))?
                    };
                    let val = match self.heap.get(&cid) {
                        Some(HeapObj::Cell(v)) => v.clone(),
                        _ => return Err(VMExit::new(8, "Invalid heap cell")),
                    };
                    self.push(val)?;
                }
                Instr::StoreUpval(idx) => {
                    let cid = {
                        let fr = self.frames.last().unwrap();
                        *fr.upvalues
                            .get(idx)
                            .ok_or_else(|| VMExit::new(8, "Upvalue index out of range"))?
                    };
                    let val = self.pop()?;
                    match self.heap.get_mut(&cid) {
                        Some(HeapObj::Cell(slot)) => *slot = val,
                        _ => return Err(VMExit::new(8, "Invalid heap cell")),
                    }
                }
                Instr::MakeClosure(target_fn, captures) => {
                    let mut upvals = Vec::with_capacity(captures.len());
                    for (is_local, slot) in captures {
                        if is_local {
                            let existing = self.frames.last().unwrap().open_cells.get(&slot).copied();
                            let cid = if let Some(cid) = existing {
                                cid
                            } else {
                                self.maybe_gc();
                                let local_val = self.frames.last().unwrap().locals[slot].clone();
                                let cid = self.alloc(HeapObj::Cell(local_val));
                                self.frames.last_mut().unwrap().open_cells.insert(slot, cid);
                                cid
                            };
                            upvals.push(cid);
                        } else {
                            let cid = *self
                                .frames
                                .last()
                                .unwrap()
                                .upvalues
                                .get(slot)
                                .ok_or_else(|| {
                                    VMExit::new(8, "Upvalue capture index out of range")
                                })?;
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
                    let (target_func_idx, cl_upvalues) = match self.heap.get(&cl_id) {
                        Some(HeapObj::Closure { func_idx, upvalues }) => {
                            (*func_idx, upvalues.clone())
                        }
                        _ => return Err(VMExit::new(8, "Invalid closure object")),
                    };
                    let target_arity = self.functions[target_func_idx].arity;
                    let target_num_locals = self.functions[target_func_idx].num_locals;
                    if target_arity != argc {
                        return Err(VMExit::new(
                            8,
                            format!("Arity mismatch: expected {}, got {}", target_arity, argc),
                        ));
                    }
                    if !is_tail && self.frames.len() >= MAX_FRAMES {
                        return Err(VMExit::new(5, "Call frame overflow"));
                    }
                    let mut new_locals = Vec::with_capacity(target_num_locals);
                    if argc > 0 {
                        let args_start = self.stack.len() - argc;
                        new_locals.extend(self.stack.drain(args_start..));
                    }
                    // Pop callee
                    self.stack.pop();
                    new_locals.resize(target_num_locals, Val::Null);
                    let new_frame = Frame {
                        func_idx: target_func_idx,
                        ip: 0,
                        locals: new_locals,
                        upvalues: cl_upvalues,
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
                    let ret_val = self.pop()?;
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
                    self.push(ret_val)?;
                }
                Instr::Jmp(target) => {
                    self.frames.last_mut().unwrap().ip = target;
                }
                Instr::JmpIfFalse(target) => {
                    let v = self.pop()?;
                    if !v.is_truthy() {
                        self.frames.last_mut().unwrap().ip = target;
                    }
                }
                Instr::MakeList(n) => {
                    if self.stack.len() < n {
                        return Err(VMExit::new(8, "Value stack underflow on MAKE_LIST"));
                    }
                    self.maybe_gc();
                    let items = if n > 0 {
                        let start = self.stack.len() - n;
                        self.stack.split_off(start)
                    } else {
                        Vec::new()
                    };
                    let lid = self.alloc(HeapObj::List(items));
                    self.push(Val::List(lid))?;
                }
                Instr::ListGet => {
                    let idx_v = self.pop()?;
                    let lst_v = self.pop()?;
                    let (oid, idx) = match (lst_v, idx_v) {
                        (Val::List(oid), Val::Int(idx)) => (oid, idx),
                        _ => return Err(VMExit::new(8, "LIST_GET expects (list, int)")),
                    };
                    let item = match self.heap.get(&oid) {
                        Some(HeapObj::List(items)) => {
                            if idx < 0 || (idx as usize) >= items.len() {
                                return Err(VMExit::new(8, "LIST_GET index out of bounds"));
                            }
                            items[idx as usize].clone()
                        }
                        _ => return Err(VMExit::new(8, "Invalid list object")),
                    };
                    self.push(item)?;
                }
                Instr::ListSet => {
                    let val_v = self.pop()?;
                    let idx_v = self.pop()?;
                    let lst_v = self.pop()?;
                    let (oid, idx) = match (lst_v, idx_v) {
                        (Val::List(oid), Val::Int(idx)) => (oid, idx),
                        _ => return Err(VMExit::new(8, "LIST_SET expects (list, int, val)")),
                    };
                    match self.heap.get_mut(&oid) {
                        Some(HeapObj::List(items)) => {
                            if idx < 0 || (idx as usize) >= items.len() {
                                return Err(VMExit::new(8, "LIST_SET index out of bounds"));
                            }
                            items[idx as usize] = val_v;
                        }
                        _ => return Err(VMExit::new(8, "Invalid list object")),
                    }
                }
                Instr::ListLen => {
                    let lst_v = self.pop()?;
                    let oid = match lst_v {
                        Val::List(oid) => oid,
                        _ => return Err(VMExit::new(8, "LIST_LEN expects list")),
                    };
                    let len = match self.heap.get(&oid) {
                        Some(HeapObj::List(items)) => items.len() as i64,
                        _ => return Err(VMExit::new(8, "Invalid list object")),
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
                    let cur_depth = self.frames.len();
                    match self.handlers.last() {
                        Some(h) if h.frame_depth == cur_depth => {
                            self.handlers.pop();
                        }
                        _ => return Err(VMExit::new(8, "TRY_END without matching TRY_BEGIN")),
                    }
                }
                Instr::Throw => {
                    let ex = self.pop()?;
                    let h = match self.handlers.pop() {
                        Some(h) => h,
                        None => {
                            let mut vis = HashSet::new();
                            let formatted = self.format_val(&ex, false, &mut vis);
                            return Err(VMExit::new(7, format!("Uncaught exception: {}", formatted)));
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
                Instr::Halt => {
                    return Ok(());
                }
            }
        }
        Ok(())
    }
}

// ============================================================================
// CLI & Main
// ============================================================================

fn parse_args(args: &[String]) -> Result<(u64, usize, bool), VMExit> {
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
                if i + 1 >= args.len() {
                    return Err(VMExit::new(3, "Missing value for --gas"));
                }
                let val: i64 = args[i + 1]
                    .parse()
                    .map_err(|_| VMExit::new(3, "Invalid integer for --gas"))?;
                if val < 1 {
                    return Err(VMExit::new(3, "--gas must be >= 1"));
                }
                gas = val as u64;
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
                gc_threshold = usize::try_from(val)
                    .map_err(|_| VMExit::new(3, "Invalid integer for --gc-threshold"))?;
                i += 2;
            }
            other => {
                return Err(VMExit::new(3, format!("Unknown argument: {}", other)));
            }
        }
    }

    Ok((gas, gc_threshold, stats))
}

fn run_cli() -> Result<(), VMExit> {
    let args: Vec<String> = env::args().skip(1).collect();
    let (gas, gc_threshold, show_stats) = parse_args(&args)?;

    let mut raw_text = String::new();
    io::stdin()
        .read_to_string(&mut raw_text)
        .map_err(|e| VMExit::new(3, format!("Failed to read UTF-8 stdin: {}", e)))?;

    let raw_obj = JsonParser::new(&raw_text).parse()?;
    let functions = validate_program(&raw_obj)?;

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
    if let Err(exc) = run_cli() {
        eprintln!("{}", exc.message);
        process::exit(exc.code);
    }
}
