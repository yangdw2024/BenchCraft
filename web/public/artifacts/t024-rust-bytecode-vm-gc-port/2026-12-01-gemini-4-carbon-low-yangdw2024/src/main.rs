use std::collections::{HashMap, HashSet};
use std::env;
use std::io::{self, Read, Write};
use std::process;
use std::rc::Rc;

const MAX_FRAMES: usize = 64;
const MAX_STACK: usize = 4096;

#[derive(Debug)]
struct VMExit {
    code: i32,
    message: String,
}

impl VMExit {
    fn new(code: i32, msg: impl Into<String>) -> Self {
        Self {
            code,
            message: msg.into(),
        }
    }
}

type VMResult<T> = Result<T, VMExit>;

// --- Minimal Strict JSON Parser (RFC 8259 compliant) ---

#[derive(Debug, Clone)]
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

    fn parse_root(&mut self) -> VMResult<JsonVal> {
        // Skip optional UTF-8 BOM if present? Standard Python json.loads rejects BOM unless utf-8-sig,
        // RFC 8259 whitespace is space, tab, LF, CR.
        self.skip_ws();
        let val = self.parse_value()?;
        self.skip_ws();
        if self.pos != self.bytes.len() {
            return Err(VMExit::new(3, "Invalid JSON: trailing characters"));
        }
        Ok(val)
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

    fn next_byte(&mut self) -> VMResult<u8> {
        if let Some(b) = self.bytes.get(self.pos) {
            self.pos += 1;
            Ok(*b)
        } else {
            Err(VMExit::new(3, "Invalid JSON: unexpected EOF"))
        }
    }

    fn expect_bytes(&mut self, expected: &[u8]) -> VMResult<()> {
        if self.pos + expected.len() > self.bytes.len()
            || &self.bytes[self.pos..self.pos + expected.len()] != expected
        {
            return Err(VMExit::new(3, "Invalid JSON: unexpected token"));
        }
        self.pos += expected.len();
        Ok(())
    }

    fn parse_value(&mut self) -> VMResult<JsonVal> {
        if self.depth > 512 {
            return Err(VMExit::new(3, "Invalid JSON: nesting too deep"));
        }
        self.skip_ws();
        let b = self
            .peek()
            .ok_or_else(|| VMExit::new(3, "Invalid JSON: unexpected EOF"))?;
        match b {
            b'n' => {
                self.expect_bytes(b"null")?;
                Ok(JsonVal::Null)
            }
            b't' => {
                self.expect_bytes(b"true")?;
                Ok(JsonVal::Bool(true))
            }
            b'f' => {
                self.expect_bytes(b"false")?;
                Ok(JsonVal::Bool(false))
            }
            b'"' => {
                let s = self.parse_string()?;
                Ok(JsonVal::Str(s))
            }
            b'[' => self.parse_array(),
            b'{' => self.parse_object(),
            b'-' | b'0'..=b'9' => self.parse_number(),
            _ => Err(VMExit::new(3, "Invalid JSON: unexpected character")),
        }
    }

    fn parse_array(&mut self) -> VMResult<JsonVal> {
        self.depth += 1;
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
            match self.next_byte()? {
                b',' => {
                    self.skip_ws();
                }
                b']' => break,
                _ => return Err(VMExit::new(3, "Invalid JSON: expected ',' or ']'")),
            }
        }
        self.depth -= 1;
        Ok(JsonVal::Array(items))
    }

    fn parse_object(&mut self) -> VMResult<JsonVal> {
        self.depth += 1;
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
                return Err(VMExit::new(3, "Invalid JSON: object key must be string"));
            }
            let key = self.parse_string()?;
            self.skip_ws();
            if self.next_byte()? != b':' {
                return Err(VMExit::new(3, "Invalid JSON: expected ':'"));
            }
            let val = self.parse_value()?;
            map.insert(key, val);
            self.skip_ws();
            match self.next_byte()? {
                b',' => {
                    self.skip_ws();
                }
                b'}' => break,
                _ => return Err(VMExit::new(3, "Invalid JSON: expected ',' or '}'")),
            }
        }
        self.depth -= 1;
        Ok(JsonVal::Object(map))
    }

    fn parse_hex4(&mut self) -> VMResult<u16> {
        let mut val: u16 = 0;
        for _ in 0..4 {
            let b = self.next_byte()?;
            let d = match b {
                b'0'..=b'9' => (b - b'0') as u16,
                b'a'..=b'f' => (b - b'a' + 10) as u16,
                b'A'..=b'F' => (b - b'A' + 10) as u16,
                _ => return Err(VMExit::new(3, "Invalid JSON: invalid unicode escape")),
            };
            val = (val << 4) | d;
        }
        Ok(val)
    }

    fn parse_string(&mut self) -> VMResult<String> {
        if self.next_byte()? != b'"' {
            return Err(VMExit::new(3, "Invalid JSON: expected '\"'"));
        }
        let mut out = String::new();
        while self.pos < self.bytes.len() {
            let b = self.bytes[self.pos];
            if b == b'"' {
                self.pos += 1;
                return Ok(out);
            }
            if b < 0x20 {
                return Err(VMExit::new(3, "Invalid JSON: unescaped control character"));
            }
            if b == b'\\' {
                self.pos += 1;
                let esc = self.next_byte()?;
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
                        let u1 = self.parse_hex4()?;
                        if (0xD800..=0xDBFF).contains(&u1) {
                            // High surrogate: must be followed by \uDC00..\uDFFF
                            if self.pos + 2 <= self.bytes.len()
                                && self.bytes[self.pos] == b'\\'
                                && self.bytes[self.pos + 1] == b'u'
                            {
                                self.pos += 2;
                                let u2 = self.parse_hex4()?;
                                if (0xDC00..=0xDFFF).contains(&u2) {
                                    let cp = 0x10000
                                        + (((u1 as u32 - 0xD800) << 10) | (u2 as u32 - 0xDC00));
                                    if let Some(ch) = char::from_u32(cp) {
                                        out.push(ch);
                                    } else {
                                        return Err(VMExit::new(
                                            3,
                                            "Invalid JSON: invalid codepoint",
                                        ));
                                    }
                                } else {
                                    return Err(VMExit::new(
                                        3,
                                        "Invalid JSON: unpaired surrogate",
                                    ));
                                }
                            } else {
                                return Err(VMExit::new(3, "Invalid JSON: unpaired surrogate"));
                            }
                        } else if (0xDC00..=0xDFFF).contains(&u1) {
                            return Err(VMExit::new(3, "Invalid JSON: unpaired low surrogate"));
                        } else if let Some(ch) = char::from_u32(u1 as u32) {
                            out.push(ch);
                        } else {
                            return Err(VMExit::new(3, "Invalid JSON: invalid unicode escape"));
                        }
                    }
                    _ => return Err(VMExit::new(3, "Invalid JSON: invalid escape sequence")),
                }
            } else {
                // Input came from valid UTF-8 &str, decode next UTF-8 char
                let rest = std::str::from_utf8(&self.bytes[self.pos..])
                    .map_err(|_| VMExit::new(3, "Invalid UTF-8"))?;
                let ch = rest
                    .chars()
                    .next()
                    .ok_or_else(|| VMExit::new(3, "Invalid JSON: unexpected EOF"))?;
                out.push(ch);
                self.pos += ch.len_utf8();
            }
        }
        Err(VMExit::new(3, "Invalid JSON: unterminated string"))
    }

    fn parse_number(&mut self) -> VMResult<JsonVal> {
        let start = self.pos;
        if self.peek() == Some(b'-') {
            self.pos += 1;
        }
        match self.peek() {
            Some(b'0') => {
                self.pos += 1;
                if matches!(self.peek(), Some(b'0'..=b'9')) {
                    return Err(VMExit::new(3, "Invalid JSON: leading zero in number"));
                }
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
                return Err(VMExit::new(3, "Invalid JSON: invalid fraction in number"));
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
                return Err(VMExit::new(3, "Invalid JSON: invalid exponent in number"));
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }

        let slice = std::str::from_utf8(&self.bytes[start..self.pos])
            .map_err(|_| VMExit::new(3, "Invalid JSON: invalid UTF-8 in number"))?;
        if is_float {
            let f: f64 = slice
                .parse()
                .map_err(|_| VMExit::new(3, "Invalid JSON: float parse error"))?;
            if !f.is_finite() {
                // Python json.loads actually parses huge floats to inf, which is type float (not int),
                // so representing it as JsonVal::Float preserves validation semantics!
            }
            Ok(JsonVal::Float)
        } else {
            let n: i64 = slice
                .parse()
                .map_err(|_| VMExit::new(3, "Integer literal out of 64-bit signed range"))?;
            Ok(JsonVal::Int(n))
        }
    }
}

// --- Bytecode & VM Data Structures ---

#[derive(Debug, Clone)]
enum Instr {
    PushNull,
    PushBool(bool),
    PushInt(i64),
    PushStr(Rc<str>),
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

#[derive(Debug, Clone)]
struct FunctionDef {
    arity: usize,
    num_locals: usize,
    code: Vec<Instr>,
}

#[derive(Debug, Clone)]
enum Val {
    Null,
    Bool(bool),
    Int(i64),
    Str(Rc<str>),
    List(u64),
    Closure(u64),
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
        match self {
            Val::Null => false,
            Val::Bool(b) => *b,
            _ => true,
        }
    }
}

#[derive(Debug)]
enum HeapObj {
    List(Vec<Val>),
    Closure { func_idx: usize, upvalues: Vec<u64> },
    Cell(Val),
}

#[derive(Debug)]
struct Frame {
    func_idx: usize,
    ip: usize,
    locals: Vec<Val>,
    upvalues: Vec<u64>,
    open_cells: HashMap<usize, u64>,
}

#[derive(Debug)]
struct Handler {
    frame_depth: usize,
    stack_depth: usize,
    catch_ip: usize,
}

fn json_as_int(v: &JsonVal) -> Option<i64> {
    if let JsonVal::Int(n) = v {
        Some(*n)
    } else {
        None
    }
}

fn json_as_nonneg_usize(v: &JsonVal) -> Option<usize> {
    if let JsonVal::Int(n) = v {
        if *n >= 0 {
            usize::try_from(*n).ok()
        } else {
            None
        }
    } else {
        None
    }
}

fn validate_program(raw: JsonVal) -> VMResult<Vec<FunctionDef>> {
    let mut root_map = match raw {
        JsonVal::Object(m) => m,
        _ => {
            return Err(VMExit::new(
                3,
                "Program must be a JSON object with a 'functions' array",
            ))
        }
    };

    let funcs_val = root_map.remove("functions").ok_or_else(|| {
        VMExit::new(3, "Program must be a JSON object with a 'functions' array")
    })?;

    let funcs_raw = match funcs_val {
        JsonVal::Array(arr) if !arr.is_empty() => arr,
        _ => return Err(VMExit::new(3, "'functions' must be a non-empty array")),
    };

    let num_funcs = funcs_raw.len();
    let mut result = Vec::with_capacity(num_funcs);

    for (fidx, fobj) in funcs_raw.into_iter().enumerate() {
        let mut fmap = match fobj {
            JsonVal::Object(m) => m,
            _ => return Err(VMExit::new(3, format!("Function {fidx} must be an object"))),
        };

        let arity_val = fmap.remove("arity");
        let num_locals_val = fmap.remove("num_locals");
        let code_val = fmap.remove("code");

        let arity = match arity_val.as_ref().and_then(json_as_nonneg_usize) {
            Some(a) => a,
            None => {
                return Err(VMExit::new(
                    3,
                    format!("Function {fidx} has invalid arity/num_locals"),
                ))
            }
        };

        let num_locals = match num_locals_val.as_ref().and_then(json_as_nonneg_usize) {
            Some(nl) if nl >= arity => nl,
            _ => {
                return Err(VMExit::new(
                    3,
                    format!("Function {fidx} has invalid arity/num_locals"),
                ))
            }
        };

        let code_raw = match code_val {
            Some(JsonVal::Array(c)) if !c.is_empty() => c,
            _ => {
                return Err(VMExit::new(
                    3,
                    format!("Function {fidx} 'code' must be a non-empty array"),
                ))
            }
        };

        let code_len = code_raw.len();
        let mut compiled = Vec::with_capacity(code_len);

        for (pc, instr_val) in code_raw.into_iter().enumerate() {
            let instr_arr = match instr_val {
                JsonVal::Array(arr) if !arr.is_empty() => arr,
                _ => {
                    return Err(VMExit::new(
                        3,
                        format!("Function {fidx} pc {pc}: invalid instruction"),
                    ))
                }
            };

            let op_str = match &instr_arr[0] {
                JsonVal::Str(s) => s.as_str(),
                _ => {
                    return Err(VMExit::new(
                        3,
                        format!("Function {fidx} pc {pc}: invalid instruction"),
                    ))
                }
            };

            let argc = instr_arr.len() - 1;
            let ins = match op_str {
                "PUSH_NULL" | "POP" | "DUP" | "ADD" | "SUB" | "MUL" | "DIV" | "MOD" | "EQ"
                | "LT" | "NOT" | "RET" | "LIST_GET" | "LIST_SET" | "LIST_LEN" | "TRY_END"
                | "THROW" | "PRINT" | "HALT" => {
                    if argc != 0 {
                        return Err(VMExit::new(
                            3,
                            format!("Function {fidx} pc {pc}: {op_str} expects 0 operands"),
                        ));
                    }
                    match op_str {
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
                    }
                }
                "PUSH_BOOL" => {
                    if argc != 1 {
                        return Err(VMExit::new(
                            3,
                            format!("Function {fidx} pc {pc}: PUSH_BOOL expects bool"),
                        ));
                    }
                    match &instr_arr[1] {
                        JsonVal::Bool(b) => Instr::PushBool(*b),
                        _ => {
                            return Err(VMExit::new(
                                3,
                                format!("Function {fidx} pc {pc}: PUSH_BOOL expects bool"),
                            ))
                        }
                    }
                }
                "PUSH_INT" => {
                    if argc != 1 {
                        return Err(VMExit::new(
                            3,
                            format!("Function {fidx} pc {pc}: PUSH_INT expects int"),
                        ));
                    }
                    match json_as_int(&instr_arr[1]) {
                        Some(n) => Instr::PushInt(n),
                        None => {
                            return Err(VMExit::new(
                                3,
                                format!("Function {fidx} pc {pc}: PUSH_INT expects int"),
                            ))
                        }
                    }
                }
                "PUSH_STR" => {
                    if argc != 1 {
                        return Err(VMExit::new(
                            3,
                            format!("Function {fidx} pc {pc}: PUSH_STR expects str"),
                        ));
                    }
                    match &instr_arr[1] {
                        JsonVal::Str(s) => Instr::PushStr(Rc::from(s.as_str())),
                        _ => {
                            return Err(VMExit::new(
                                3,
                                format!("Function {fidx} pc {pc}: PUSH_STR expects str"),
                            ))
                        }
                    }
                }
                "LOAD_LOCAL" | "STORE_LOCAL" => {
                    if argc != 1 {
                        return Err(VMExit::new(
                            3,
                            format!("Function {fidx} pc {pc}: {op_str} local index out of range"),
                        ));
                    }
                    let idx = match json_as_nonneg_usize(&instr_arr[1]) {
                        Some(idx) if idx < num_locals => idx,
                        _ => {
                            return Err(VMExit::new(
                                3,
                                format!(
                                    "Function {fidx} pc {pc}: {op_str} local index out of range"
                                ),
                            ))
                        }
                    };
                    if op_str == "LOAD_LOCAL" {
                        Instr::LoadLocal(idx)
                    } else {
                        Instr::StoreLocal(idx)
                    }
                }
                "LOAD_UPVAL" | "STORE_UPVAL" | "CALL" | "TAIL_CALL" | "MAKE_LIST" => {
                    if argc != 1 {
                        return Err(VMExit::new(
                            3,
                            format!("Function {fidx} pc {pc}: {op_str} expects non-negative int"),
                        ));
                    }
                    let idx = match json_as_nonneg_usize(&instr_arr[1]) {
                        Some(idx) => idx,
                        None => {
                            return Err(VMExit::new(
                                3,
                                format!(
                                    "Function {fidx} pc {pc}: {op_str} expects non-negative int"
                                ),
                            ))
                        }
                    };
                    match op_str {
                        "LOAD_UPVAL" => Instr::LoadUpval(idx),
                        "STORE_UPVAL" => Instr::StoreUpval(idx),
                        "CALL" => Instr::Call(idx),
                        "TAIL_CALL" => Instr::TailCall(idx),
                        "MAKE_LIST" => Instr::MakeList(idx),
                        _ => unreachable!(),
                    }
                }
                "JMP" | "JMP_IF_FALSE" | "TRY_BEGIN" => {
                    if argc != 1 {
                        return Err(VMExit::new(
                            3,
                            format!("Function {fidx} pc {pc}: {op_str} target ip out of range"),
                        ));
                    }
                    let target = match json_as_nonneg_usize(&instr_arr[1]) {
                        Some(t) if t < code_len => t,
                        _ => {
                            return Err(VMExit::new(
                                3,
                                format!(
                                    "Function {fidx} pc {pc}: {op_str} target ip out of range"
                                ),
                            ))
                        }
                    };
                    match op_str {
                        "JMP" => Instr::Jmp(target),
                        "JMP_IF_FALSE" => Instr::JmpIfFalse(target),
                        "TRY_BEGIN" => Instr::TryBegin(target),
                        _ => unreachable!(),
                    }
                }
                "MAKE_CLOSURE" => {
                    if argc != 2 {
                        return Err(VMExit::new(
                            3,
                            format!("Function {fidx} pc {pc}: invalid MAKE_CLOSURE operands"),
                        ));
                    }
                    let target_fn = match json_as_nonneg_usize(&instr_arr[1]) {
                        Some(tf) if tf < num_funcs => tf,
                        _ => {
                            return Err(VMExit::new(
                                3,
                                format!("Function {fidx} pc {pc}: invalid MAKE_CLOSURE operands"),
                            ))
                        }
                    };
                    let caps_raw = match &instr_arr[2] {
                        JsonVal::Array(c) => c,
                        _ => {
                            return Err(VMExit::new(
                                3,
                                format!("Function {fidx} pc {pc}: invalid MAKE_CLOSURE operands"),
                            ))
                        }
                    };
                    let mut caps = Vec::with_capacity(caps_raw.len());
                    for cap in caps_raw {
                        let cap_arr = match cap {
                            JsonVal::Array(ca) if ca.len() == 2 => ca,
                            _ => {
                                return Err(VMExit::new(
                                    3,
                                    format!("Function {fidx} pc {pc}: invalid capture descriptor"),
                                ))
                            }
                        };
                        let is_local = match &cap_arr[0] {
                            JsonVal::Bool(b) => *b,
                            _ => {
                                return Err(VMExit::new(
                                    3,
                                    format!("Function {fidx} pc {pc}: invalid capture descriptor"),
                                ))
                            }
                        };
                        let slot = match json_as_nonneg_usize(&cap_arr[1]) {
                            Some(s) => s,
                            None => {
                                return Err(VMExit::new(
                                    3,
                                    format!("Function {fidx} pc {pc}: invalid capture descriptor"),
                                ))
                            }
                        };
                        if is_local && slot >= num_locals {
                            return Err(VMExit::new(
                                3,
                                format!(
                                    "Function {fidx} pc {pc}: local capture index out of range"
                                ),
                            ));
                        }
                        caps.push((is_local, slot));
                    }
                    Instr::MakeClosure(target_fn, caps)
                }
                _ => {
                    return Err(VMExit::new(
                        3,
                        format!("Function {fidx} pc {pc}: unknown opcode '{op_str}'"),
                    ))
                }
            };
            compiled.push(ins);
        }

        result.push(FunctionDef {
            arity,
            num_locals,
            code: compiled,
        });
    }

    if result[0].arity != 0 {
        return Err(VMExit::new(3, "Entrypoint function 0 must have arity 0"));
    }

    Ok(result)
}

// --- Virtual Machine ---

struct MiniVM {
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

impl MiniVM {
    fn new(functions: Vec<FunctionDef>, gas: u64, gc_threshold: usize) -> Self {
        let root_locals = vec![Val::Null; functions[0].num_locals];
        Self {
            functions,
            gas,
            gc_threshold,
            stack: Vec::new(),
            frames: vec![Frame {
                func_idx: 0,
                ip: 0,
                locals: root_locals,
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

    #[inline]
    fn push(&mut self, val: Val) -> VMResult<()> {
        if self.stack.len() >= MAX_STACK {
            return Err(VMExit::new(5, "Value stack overflow"));
        }
        self.stack.push(val);
        Ok(())
    }

    #[inline]
    fn pop(&mut self) -> VMResult<Val> {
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
        let mut marked: HashSet<u64> = HashSet::new();
        let mut work: Vec<u64> = Vec::new();

        let mark_val = |v: &Val, marked: &mut HashSet<u64>, work: &mut Vec<u64>| match v {
            Val::List(oid) | Val::Closure(oid) => {
                if marked.insert(*oid) {
                    work.push(*oid);
                }
            }
            _ => {}
        };

        let mark_id = |oid: u64, marked: &mut HashSet<u64>, work: &mut Vec<u64>| {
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

    fn alloc(&mut self, obj: HeapObj) -> u64 {
        let oid = self.next_obj_id;
        self.next_obj_id += 1;
        self.heap.insert(oid, obj);
        oid
    }

    fn format_val(&self, v: &Val) -> String {
        let mut vis = HashSet::new();
        self.format_val_inner(v, false, &mut vis)
    }

    fn format_val_inner(&self, v: &Val, in_list: bool, visiting: &mut HashSet<u64>) -> String {
        match v {
            Val::Null => "null".to_string(),
            Val::Bool(b) => {
                if *b {
                    "true".to_string()
                } else {
                    "false".to_string()
                }
            }
            Val::Int(n) => n.to_string(),
            Val::Str(s) => {
                if in_list {
                    let mut esc = String::with_capacity(s.len() + 2);
                    esc.push('"');
                    for ch in s.chars() {
                        match ch {
                            '\\' => esc.push_str("\\\\"),
                            '"' => esc.push_str("\\\""),
                            _ => esc.push(ch),
                        }
                    }
                    esc.push('"');
                    esc
                } else {
                    s.to_string()
                }
            }
            Val::Closure(_) => "<closure>".to_string(),
            Val::List(oid) => {
                if visiting.contains(oid) {
                    return "[...]".to_string();
                }
                visiting.insert(*oid);
                let out = if let Some(HeapObj::List(items)) = self.heap.get(oid) {
                    let parts: Vec<String> = items
                        .iter()
                        .map(|it| self.format_val_inner(it, true, visiting))
                        .collect();
                    format!("[{}]", parts.join(", "))
                } else {
                    "[]".to_string()
                };
                visiting.remove(oid);
                out
            }
        }
    }

    fn checked_int_add(a: i64, b: i64) -> VMResult<i64> {
        a.checked_add(b)
            .ok_or_else(|| VMExit::new(8, "Integer overflow in ADD"))
    }

    fn checked_int_sub(a: i64, b: i64) -> VMResult<i64> {
        a.checked_sub(b)
            .ok_or_else(|| VMExit::new(8, "Integer overflow in SUB"))
    }

    fn checked_int_mul(a: i64, b: i64) -> VMResult<i64> {
        a.checked_mul(b)
            .ok_or_else(|| VMExit::new(8, "Integer overflow in MUL"))
    }

    fn checked_int_div(a: i64, b: i64) -> VMResult<i64> {
        if b == 0 {
            return Err(VMExit::new(8, "DIV by zero"));
        }
        a.checked_div(b)
            .ok_or_else(|| VMExit::new(8, "Integer overflow in DIV"))
    }

    fn checked_int_mod(a: i64, b: i64) -> VMResult<i64> {
        if b == 0 {
            return Err(VMExit::new(8, "MOD by zero"));
        }
        a.checked_rem(b)
            .ok_or_else(|| VMExit::new(8, "Integer overflow in MOD"))
    }

    fn run(&mut self) -> VMResult<()> {
        while !self.frames.is_empty() {
            if self.steps >= self.gas {
                return Err(VMExit::new(6, "Gas limit exhausted"));
            }

            let (func_idx, ip) = {
                let fr = self.frames.last_mut().unwrap();
                let fn_def = &self.functions[fr.func_idx];
                if fr.ip >= fn_def.code.len() {
                    return Err(VMExit::new(8, "Instruction pointer out of bounds"));
                }
                let cur_ip = fr.ip;
                fr.ip += 1;
                (fr.func_idx, cur_ip)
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
                    match (&a, &b) {
                        (Val::Int(x), Val::Int(y)) => {
                            let res = Self::checked_int_add(*x, *y)?;
                            self.push(Val::Int(res))?;
                        }
                        (Val::Str(x), Val::Str(y)) => {
                            let mut s = String::with_capacity(x.len() + y.len());
                            s.push_str(x);
                            s.push_str(y);
                            self.push(Val::Str(Rc::from(s)))?;
                        }
                        _ => {
                            return Err(VMExit::new(
                                8,
                                format!("ADD type mismatch: {} and {}", a.kind_name(), b.kind_name()),
                            ))
                        }
                    }
                }
                Instr::Sub => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    match (a, b) {
                        (Val::Int(x), Val::Int(y)) => {
                            let res = Self::checked_int_sub(x, y)?;
                            self.push(Val::Int(res))?;
                        }
                        _ => return Err(VMExit::new(8, "SUB expects two ints")),
                    }
                }
                Instr::Mul => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    match (a, b) {
                        (Val::Int(x), Val::Int(y)) => {
                            let res = Self::checked_int_mul(x, y)?;
                            self.push(Val::Int(res))?;
                        }
                        _ => return Err(VMExit::new(8, "MUL expects two ints")),
                    }
                }
                Instr::Div => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    match (a, b) {
                        (Val::Int(x), Val::Int(y)) => {
                            let res = Self::checked_int_div(x, y)?;
                            self.push(Val::Int(res))?;
                        }
                        _ => return Err(VMExit::new(8, "DIV expects two ints")),
                    }
                }
                Instr::Mod => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    match (a, b) {
                        (Val::Int(x), Val::Int(y)) => {
                            let res = Self::checked_int_mod(x, y)?;
                            self.push(Val::Int(res))?;
                        }
                        _ => return Err(VMExit::new(8, "MOD expects two ints")),
                    }
                }
                Instr::Eq => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    let eq = match (&a, &b) {
                        (Val::Null, Val::Null) => true,
                        (Val::Bool(x), Val::Bool(y)) => x == y,
                        (Val::Int(x), Val::Int(y)) => x == y,
                        (Val::Str(x), Val::Str(y)) => x == y,
                        (Val::List(x), Val::List(y)) => x == y,
                        (Val::Closure(x), Val::Closure(y)) => x == y,
                        _ => false,
                    };
                    self.push(Val::Bool(eq))?;
                }
                Instr::Lt => {
                    let b = self.pop()?;
                    let a = self.pop()?;
                    match (&a, &b) {
                        (Val::Int(x), Val::Int(y)) => self.push(Val::Bool(x < y))?,
                        (Val::Str(x), Val::Str(y)) => self.push(Val::Bool(x < y))?,
                        _ => {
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
                    let val = {
                        let fr = self.frames.last().unwrap();
                        if let Some(&cid) = fr.open_cells.get(&idx) {
                            match self.heap.get(&cid) {
                                Some(HeapObj::Cell(v)) => v.clone(),
                                _ => return Err(VMExit::new(8, "Corrupted open cell")),
                            }
                        } else {
                            fr.locals[idx].clone()
                        }
                    };
                    self.push(val)?;
                }
                Instr::StoreLocal(idx) => {
                    let val = self.pop()?;
                    let cid_opt = self.frames.last().unwrap().open_cells.get(&idx).copied();
                    if let Some(cid) = cid_opt {
                        if let Some(HeapObj::Cell(cell_val)) = self.heap.get_mut(&cid) {
                            *cell_val = val;
                        } else {
                            return Err(VMExit::new(8, "Corrupted open cell"));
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
                        _ => return Err(VMExit::new(8, "Corrupted upvalue cell")),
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
                    if let Some(HeapObj::Cell(cell_val)) = self.heap.get_mut(&cid) {
                        *cell_val = val;
                    } else {
                        return Err(VMExit::new(8, "Corrupted upvalue cell"));
                    }
                }
                Instr::MakeClosure(target_fn, captures) => {
                    let mut upvals: Vec<u64> = Vec::with_capacity(captures.len());
                    for (is_local, slot) in captures {
                        if is_local {
                            let existing_cid =
                                self.frames.last().unwrap().open_cells.get(&slot).copied();
                            let cid = if let Some(cid) = existing_cid {
                                cid
                            } else {
                                // Note: previously collected `upvals` are already rooted in
                                // frame.open_cells or frame.upvalues, so GC here is safe.
                                self.maybe_gc();
                                let init_val = self.frames.last().unwrap().locals[slot].clone();
                                let cid = self.alloc(HeapObj::Cell(init_val));
                                self.frames
                                    .last_mut()
                                    .unwrap()
                                    .open_cells
                                    .insert(slot, cid);
                                cid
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
                    // All `upvals` are guaranteed reachable via `fr.open_cells` or `fr.upvalues`.
                    self.maybe_gc();
                    let cl_id = self.alloc(HeapObj::Closure {
                        func_idx: target_fn,
                        upvalues: upvals,
                    });
                    self.push(Val::Closure(cl_id))?;
                }
                Instr::Call(argc) | Instr::TailCall(argc) => {
                    let is_tail = matches!(instr, Instr::TailCall(_));
                    let need = argc
                        .checked_add(1)
                        .ok_or_else(|| VMExit::new(8, "Value stack underflow on call"))?;
                    if self.stack.len() < need {
                        return Err(VMExit::new(8, "Value stack underflow on call"));
                    }
                    let callee_idx = self.stack.len() - need;
                    let cl_id = match &self.stack[callee_idx] {
                        Val::Closure(cid) => *cid,
                        other => {
                            return Err(VMExit::new(
                                8,
                                format!("Cannot call non-closure value of kind {}", other.kind_name()),
                            ))
                        }
                    };
                    let (target_func_idx, cl_upvals) = match self.heap.get(&cl_id) {
                        Some(HeapObj::Closure { func_idx, upvalues }) => {
                            (*func_idx, upvalues.clone())
                        }
                        _ => return Err(VMExit::new(8, "Corrupted closure object")),
                    };
                    let target_arity = self.functions[target_func_idx].arity;
                    let target_num_locals = self.functions[target_func_idx].num_locals;
                    if target_arity != argc {
                        return Err(VMExit::new(
                            8,
                            format!("Arity mismatch: expected {target_arity}, got {argc}"),
                        ));
                    }
                    if !is_tail && self.frames.len() >= MAX_FRAMES {
                        return Err(VMExit::new(5, "Call frame overflow"));
                    }

                    let mut new_locals = Vec::with_capacity(target_num_locals);
                    new_locals.extend_from_slice(&self.stack[callee_idx + 1..]);
                    new_locals.resize(target_num_locals, Val::Null);
                    self.stack.truncate(callee_idx);

                    let new_frame = Frame {
                        func_idx: target_func_idx,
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
                        while let Some(h) = self.handlers.last() {
                            if h.frame_depth >= cur_depth {
                                self.handlers.pop();
                            } else {
                                break;
                            }
                        }
                        *self.frames.last_mut().unwrap() = new_frame;
                    }
                }
                Instr::Ret => {
                    let ret_val = self.pop()?;
                    self.frames.pop();
                    let cur_depth = self.frames.len();
                    while let Some(h) = self.handlers.last() {
                        if h.frame_depth > cur_depth {
                            self.handlers.pop();
                        } else {
                            break;
                        }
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
                    // Run GC BEFORE popping items so all items on stack are traced as roots!
                    self.maybe_gc();
                    let split_at = self.stack.len() - n;
                    let items = self.stack.split_off(split_at);
                    let lid = self.alloc(HeapObj::List(items));
                    self.push(Val::List(lid))?;
                }
                Instr::ListGet => {
                    let idx_v = self.pop()?;
                    let lst_v = self.pop()?;
                    let (lid, idx) = match (lst_v, idx_v) {
                        (Val::List(lid), Val::Int(idx)) => (lid, idx),
                        _ => return Err(VMExit::new(8, "LIST_GET expects (list, int)")),
                    };
                    let item = match self.heap.get(&lid) {
                        Some(HeapObj::List(items)) => {
                            if idx < 0 || (idx as usize) >= items.len() {
                                return Err(VMExit::new(8, "LIST_GET index out of bounds"));
                            }
                            items[idx as usize].clone()
                        }
                        _ => return Err(VMExit::new(8, "Corrupted list object")),
                    };
                    self.push(item)?;
                }
                Instr::ListSet => {
                    let val_v = self.pop()?;
                    let idx_v = self.pop()?;
                    let lst_v = self.pop()?;
                    let (lid, idx) = match (lst_v, idx_v) {
                        (Val::List(lid), Val::Int(idx)) => (lid, idx),
                        _ => return Err(VMExit::new(8, "LIST_SET expects (list, int, val)")),
                    };
                    match self.heap.get_mut(&lid) {
                        Some(HeapObj::List(items)) => {
                            if idx < 0 || (idx as usize) >= items.len() {
                                return Err(VMExit::new(8, "LIST_SET index out of bounds"));
                            }
                            items[idx as usize] = val_v;
                        }
                        _ => return Err(VMExit::new(8, "Corrupted list object")),
                    }
                }
                Instr::ListLen => {
                    let lst_v = self.pop()?;
                    let lid = match lst_v {
                        Val::List(lid) => lid,
                        _ => return Err(VMExit::new(8, "LIST_LEN expects list")),
                    };
                    let len = match self.heap.get(&lid) {
                        Some(HeapObj::List(items)) => items.len() as i64,
                        _ => return Err(VMExit::new(8, "Corrupted list object")),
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
                    match self.handlers.last() {
                        Some(h) if h.frame_depth == self.frames.len() => {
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
                            return Err(VMExit::new(
                                7,
                                format!("Uncaught exception: {}", self.format_val(&ex)),
                            ))
                        }
                    };
                    self.frames.truncate(h.frame_depth);
                    self.stack.truncate(h.stack_depth);
                    self.push(ex)?;
                    self.frames.last_mut().unwrap().ip = h.catch_ip;
                }
                Instr::Print => {
                    let v = self.pop()?;
                    let formatted = self.format_val(&v);
                    self.outputs.push(formatted);
                }
                Instr::Halt => {
                    return Ok(());
                }
            }
        }
        Ok(())
    }
}

// --- CLI Parsing ---

fn parse_py_like_int_u64(s: &str, flag: &str) -> VMResult<u64> {
    let trimmed = s.trim();
    if trimmed.is_empty() {
        return Err(VMExit::new(3, format!("Invalid integer for {flag}")));
    }
    let digits = trimmed.strip_prefix('+').unwrap_or(trimmed);
    if let Some(_neg) = trimmed.strip_prefix('-') {
        // Any negative or -0 is < 1 anyway, verify valid integer digits first
        let rest = &trimmed[1..];
        if rest.is_empty() || !rest.bytes().all(|b| b.is_ascii_digit()) {
            return Err(VMExit::new(3, format!("Invalid integer for {flag}")));
        }
        return Err(VMExit::new(3, format!("{flag} must be >= 1")));
    }
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return Err(VMExit::new(3, format!("Invalid integer for {flag}")));
    }
    if digits.bytes().all(|b| b == b'0') {
        return Err(VMExit::new(3, format!("{flag} must be >= 1")));
    }
    // If valid positive integer > u64::MAX, clamp to u64::MAX (unreachable in steps/heap size anyway)
    Ok(digits.parse::<u64>().unwrap_or(u64::MAX))
}

fn parse_args(args: &[String]) -> VMResult<(u64, usize, bool)> {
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
                gas = parse_py_like_int_u64(&args[i + 1], "--gas")?;
                i += 2;
            }
            "--gc-threshold" => {
                if i + 1 >= args.len() {
                    return Err(VMExit::new(3, "Missing value for --gc-threshold"));
                }
                let k = parse_py_like_int_u64(&args[i + 1], "--gc-threshold")?;
                gc_threshold = usize::try_from(k).unwrap_or(usize::MAX);
                i += 2;
            }
            other => {
                return Err(VMExit::new(3, format!("Unknown argument: {other}")));
            }
        }
    }
    Ok((gas, gc_threshold, stats))
}

fn real_main() -> VMResult<()> {
    let raw_args: Vec<std::ffi::OsString> = env::args_os().skip(1).collect();
    let mut args = Vec::with_capacity(raw_args.len());
    for os_arg in raw_args {
        let s = os_arg
            .into_string()
            .map_err(|_| VMExit::new(3, "Invalid UTF-8 in CLI arguments"))?;
        args.push(s);
    }

    let (gas, gc_threshold, show_stats) = parse_args(&args)?;

    let mut raw_bytes = Vec::new();
    io::stdin()
        .read_to_end(&mut raw_bytes)
        .map_err(|e| VMExit::new(3, format!("Failed reading stdin: {e}")))?;
    let raw_text = String::from_utf8(raw_bytes)
        .map_err(|_| VMExit::new(3, "Invalid UTF-8 in stdin"))?;

    let mut parser = JsonParser::new(&raw_text);
    let raw_obj = parser.parse_root()?;
    let functions = validate_program(raw_obj)?;

    let mut vm = MiniVM::new(functions, gas, gc_threshold);
    vm.run()?;

    let stdout = io::stdout();
    let mut handle = io::BufWriter::new(stdout.lock());
    for line in &vm.outputs {
        let _ = writeln!(handle, "{line}");
    }
    if show_stats {
        let _ = writeln!(
            handle,
            "{{\"gc_runs\":{},\"live_heap\":{},\"max_frames\":{},\"steps\":{}}}",
            vm.gc_runs,
            vm.heap.len(),
            vm.max_frames,
            vm.steps
        );
    }
    let _ = handle.flush();
    Ok(())
}

fn main() {
    if let Err(err) = real_main() {
        eprintln!("{}", err.message);
        process::exit(err.code);
    }
}
