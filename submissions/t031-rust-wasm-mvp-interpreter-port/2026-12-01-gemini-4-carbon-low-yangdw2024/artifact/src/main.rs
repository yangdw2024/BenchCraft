use std::collections::HashMap;
use std::env;
use std::io::{self, Read, Write};
use std::process;

const PAGE_SIZE: usize = 65536;
const MAX_MEM_PAGES: u32 = 16;
const MAX_CALL_DEPTH: usize = 64;
const MAX_STACK_SIZE: usize = 4096;
const DEFAULT_FUEL: u64 = 1_000_000;

const EXIT_PARSE: i32 = 2;
const EXIT_STACK_OVERFLOW: i32 = 5;
const EXIT_FUEL: i32 = 6;
const EXIT_INDIRECT_TRAP: i32 = 7;
const EXIT_ARITH_TRAP: i32 = 8;
const EXIT_MEM_OR_UNREACH: i32 = 9;

struct WasmError {
    code: i32,
    msg: String,
}

impl WasmError {
    fn new(code: i32, msg: impl Into<String>) -> Self {
        WasmError {
            code,
            msg: msg.into(),
        }
    }
}

fn parse_digits_u128(digits: &str, radix: u32) -> Option<u128> {
    if digits.is_empty() {
        return None;
    }
    let mut acc: u128 = 0;
    let mut has_digit = false;
    let bytes = digits.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        let b = bytes[i];
        if b == b'_' {
            // Python int("1_0", 10) actually allows single underscores between digits!
            // Wait: let's check if Python int() rules matter or standard digits.
            // Supporting Python int() underscore rule just in case: single '_' strictly between digits.
            if i == 0 || i + 1 >= bytes.len() || bytes[i - 1] == b'_' || bytes[i + 1] == b'_' {
                return None;
            }
            i += 1;
            continue;
        }
        let d = (b as char).to_digit(radix)?;
        has_digit = true;
        acc = acc.checked_mul(radix as u128)?.checked_add(d as u128)?;
        i += 1;
    }
    if has_digit {
        Some(acc)
    } else {
        None
    }
}

fn parse_py_int_i128(tok: &str, hex_mode: bool) -> Option<i128> {
    let s = tok.trim();
    if s.is_empty() {
        return None;
    }
    let (neg, rest) = if let Some(r) = s.strip_prefix('-') {
        (true, r)
    } else if let Some(r) = s.strip_prefix('+') {
        (false, r)
    } else {
        (false, s)
    };

    let (radix, digits) = if hex_mode {
        let mut d = rest;
        if let Some(r) = d.strip_prefix("0x").or_else(|| d.strip_prefix("0X")) {
            if let Some(r2) = r.strip_prefix('_') {
                if r2.is_empty() || r2.starts_with('_') {
                    return None;
                }
                d = r2;
            } else {
                d = r;
            }
        }
        (16, d)
    } else {
        (10, rest)
    };

    let mag = parse_digits_u128(digits, radix)?;
    if neg {
        if mag > (i128::MAX as u128) + 1 {
            return None;
        }
        if mag == (i128::MAX as u128) + 1 {
            Some(i128::MIN)
        } else {
            Some(-(mag as i128))
        }
    } else {
        if mag > i128::MAX as u128 {
            return None;
        }
        Some(mag as i128)
    }
}

fn parse_i32(tok: &str) -> Result<i32, WasmError> {
    if tok.is_empty() {
        return Err(WasmError::new(EXIT_PARSE, "empty integer literal"));
    }
    let hex_mode = tok.starts_with("+0x")
        || tok.starts_with("+0X")
        || tok.starts_with("-0x")
        || tok.starts_with("-0X")
        || tok.starts_with("0x")
        || tok.starts_with("0X");
    let val = match parse_py_int_i128(tok, hex_mode) {
        Some(v) => v,
        None => return Err(WasmError::new(EXIT_PARSE, format!("invalid i32 literal: {}", tok))),
    };
    if val < -0x8000_0000 || val > 0xFFFF_FFFF {
        return Err(WasmError::new(
            EXIT_PARSE,
            format!("i32 literal out of range: {}", tok),
        ));
    }
    let u = (val & 0xFFFF_FFFF) as u32;
    Ok(u as i32)
}

fn parse_u32(tok: &str) -> Result<u32, WasmError> {
    let hex_mode = tok.starts_with("0x") || tok.starts_with("0X");
    let val = match parse_py_int_i128(tok, hex_mode) {
        Some(v) => v,
        None => {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("invalid unsigned integer: {}", tok),
            ))
        }
    };
    if val < 0 || val > 0xFFFF_FFFF {
        return Err(WasmError::new(
            EXIT_PARSE,
            format!("u32 literal out of range: {}", tok),
        ));
    }
    Ok(val as u32)
}

fn parse_fuel(tok: &str) -> Result<u64, WasmError> {
    let val = match parse_py_int_i128(tok, false) {
        Some(v) => v,
        None => {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("invalid --fuel value: {}", tok),
            ))
        }
    };
    if val < 1 {
        return Err(WasmError::new(EXIT_PARSE, "--fuel must be >= 1"));
    }
    if val > u64::MAX as i128 {
        Ok(u64::MAX)
    } else {
        Ok(val as u64)
    }
}

fn is_ws(ch: char) -> bool {
    matches!(ch, ' ' | '\t' | '\r' | '\n')
}

fn tokenize(src: &str) -> Result<Vec<String>, WasmError> {
    let chars: Vec<char> = src.chars().collect();
    let n = chars.len();
    let mut tokens = Vec::new();
    let mut i = 0;

    while i < n {
        let ch = chars[i];
        if is_ws(ch) {
            i += 1;
        } else if ch == ';' && i + 1 < n && chars[i + 1] == ';' {
            i += 2;
            while i < n && chars[i] != '\n' {
                i += 1;
            }
        } else if ch == '(' && i + 1 < n && chars[i + 1] == ';' {
            let mut depth = 1usize;
            i += 2;
            while i < n && depth > 0 {
                if chars[i] == '(' && i + 1 < n && chars[i + 1] == ';' {
                    depth += 1;
                    i += 2;
                } else if chars[i] == ';' && i + 1 < n && chars[i + 1] == ')' {
                    depth -= 1;
                    i += 2;
                } else {
                    i += 1;
                }
            }
            if depth != 0 {
                return Err(WasmError::new(EXIT_PARSE, "unterminated block comment"));
            }
        } else if ch == '(' || ch == ')' {
            tokens.push(ch.to_string());
            i += 1;
        } else {
            let start = i;
            while i < n && !is_ws(chars[i]) && chars[i] != '(' && chars[i] != ')' {
                if chars[i] == ';' && i + 1 < n && chars[i + 1] == ';' {
                    break;
                }
                i += 1;
            }
            let s: String = chars[start..i].iter().collect();
            tokens.push(s);
        }
    }
    Ok(tokens)
}

#[derive(Clone, Debug)]
enum SExpr {
    Atom(String),
    List(Vec<SExpr>),
}

impl SExpr {
    fn as_atom(&self) -> Option<&str> {
        match self {
            SExpr::Atom(s) => Some(s.as_str()),
            SExpr::List(_) => None,
        }
    }

    fn as_list(&self) -> Option<&[SExpr]> {
        match self {
            SExpr::List(v) => Some(v.as_slice()),
            SExpr::Atom(_) => None,
        }
    }
}

fn parse_one(tokens: &[String], pos: &mut usize) -> Result<SExpr, WasmError> {
    if *pos >= tokens.len() {
        return Err(WasmError::new(EXIT_PARSE, "unexpected end of input"));
    }
    let tok = &tokens[*pos];
    if tok == "(" {
        *pos += 1;
        let mut lst = Vec::new();
        while *pos < tokens.len() && tokens[*pos] != ")" {
            lst.push(parse_one(tokens, pos)?);
        }
        if *pos >= tokens.len() {
            return Err(WasmError::new(EXIT_PARSE, "missing closing ')'"));
        }
        *pos += 1;
        Ok(SExpr::List(lst))
    } else if tok == ")" {
        Err(WasmError::new(EXIT_PARSE, "unexpected ')'"))
    } else {
        let s = tok.clone();
        *pos += 1;
        Ok(SExpr::Atom(s))
    }
}

fn parse_sexpr(tokens: &[String]) -> Result<Vec<SExpr>, WasmError> {
    let mut pos = 0;
    let root = parse_one(tokens, &mut pos)?;
    if pos != tokens.len() {
        return Err(WasmError::new(
            EXIT_PARSE,
            format!("unexpected trailing token: {}", tokens[pos]),
        ));
    }
    match root {
        SExpr::List(items) => {
            if items.is_empty() || items[0].as_atom() != Some("module") {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    "top-level form must be (module ...)",
                ));
            }
            Ok(items)
        }
        SExpr::Atom(_) => Err(WasmError::new(
            EXIT_PARSE,
            "top-level form must be (module ...)",
        )),
    }
}

struct GlobalDef {
    name: String,
    mutable: bool,
    init: i32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum CtrlKind {
    Func,
    Block,
    Loop,
    If,
}

#[derive(Clone, Copy, Debug)]
enum Instr {
    Nop,
    Drop,
    Select,
    Unreachable,
    Return,
    Const(i32),
    LocalGet(usize),
    LocalSet(usize),
    LocalTee(usize),
    GlobalGet(usize),
    GlobalSet(usize),
    Load { offset: u64 },
    Store { offset: u64 },
    Load8U { offset: u64 },
    Load8S { offset: u64 },
    Store8 { offset: u64 },
    Block { arity: u8, end_pc: usize },
    Loop { arity: u8, end_pc: usize },
    If {
        arity: u8,
        else_pc: Option<usize>,
        end_pc: usize,
    },
    Else { end_pc: usize },
    End,
    Br(usize),
    BrIf(usize),
    Call(Option<usize>), // None => $host.print
    CallIndirect { sig_params: usize, sig_result: bool },
    Add,
    Sub,
    Mul,
    DivS,
    DivU,
    RemS,
    RemU,
    And,
    Or,
    Xor,
    Shl,
    ShrS,
    ShrU,
    Rotl,
    Clz,
    Popcnt,
    Eqz,
    Eq,
    Ne,
    LtS,
    LtU,
    GtS,
    GtU,
    LeS,
    LeU,
    GeS,
    GeU,
}

struct FuncDef {
    param_count: usize,
    has_result: bool,
    local_count: usize,
    code: Vec<Instr>,
}

struct Module {
    memory_pages: u32,
    globals_def: Vec<GlobalDef>,
    funcs: Vec<FuncDef>,
    func_map: HashMap<String, usize>,
    table: Vec<Option<usize>>, // None => $host.print
}

fn is_ident_expr(x: &SExpr) -> Option<&str> {
    if let Some(s) = x.as_atom() {
        if s.starts_with('$') && s.chars().count() >= 2 {
            return Some(s);
        }
    }
    None
}

fn resolve_index(
    tok: &SExpr,
    name_map: &HashMap<String, usize>,
    count: usize,
    kind: &str,
) -> Result<usize, WasmError> {
    let s = match tok.as_atom() {
        Some(a) => a,
        None => {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("expected {} index or name", kind),
            ))
        }
    };
    if s.starts_with('$') {
        match name_map.get(s) {
            Some(&idx) => Ok(idx),
            None => Err(WasmError::new(
                EXIT_PARSE,
                format!("unknown {}: {}", kind, s),
            )),
        }
    } else {
        let idx = parse_u32(s)? as usize;
        if idx >= count {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("{} index out of range: {}", kind, idx),
            ));
        }
        Ok(idx)
    }
}

fn is_result_i32_clause(expr: &SExpr) -> bool {
    if let Some(lst) = expr.as_list() {
        lst.len() == 2 && lst[0].as_atom() == Some("result") && lst[1].as_atom() == Some("i32")
    } else {
        false
    }
}

struct CompileCtrl {
    kind: CtrlKind,
    open_pc: usize,
    else_pc: Option<usize>,
    arity: u8,
}

fn compile_func(
    raw: &[SExpr],
    func_map: &HashMap<String, usize>,
    globals_def: &[GlobalDef],
    global_map: &HashMap<String, usize>,
) -> Result<FuncDef, WasmError> {
    let fname = raw[1].as_atom().unwrap_or("");
    let mut pos = 2usize;
    let mut local_map: HashMap<String, usize> = HashMap::new();
    let mut param_count = 0usize;
    let mut has_result = false;

    while pos < raw.len() {
        if let Some(clause) = raw[pos].as_list() {
            if !clause.is_empty() && clause[0].as_atom() == Some("param") {
                if clause.len() == 3
                    && is_ident_expr(&clause[1]).is_some()
                    && clause[2].as_atom() == Some("i32")
                {
                    let pname = is_ident_expr(&clause[1]).unwrap();
                    if local_map.contains_key(pname) {
                        return Err(WasmError::new(
                            EXIT_PARSE,
                            format!("duplicate param {} in {}", pname, fname),
                        ));
                    }
                    local_map.insert(pname.to_string(), param_count);
                    param_count += 1;
                } else if clause.len() >= 2
                    && clause[1..].iter().all(|t| t.as_atom() == Some("i32"))
                {
                    param_count += clause.len() - 1;
                } else {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("invalid param clause in {}", fname),
                    ));
                }
                pos += 1;
                continue;
            }
        }
        break;
    }

    if pos < raw.len() {
        if let Some(clause) = raw[pos].as_list() {
            if !clause.is_empty() && clause[0].as_atom() == Some("result") {
                if !is_result_i32_clause(&raw[pos]) {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("invalid result clause in {}", fname),
                    ));
                }
                has_result = true;
                pos += 1;
            }
        }
    }

    let mut local_count = param_count;
    while pos < raw.len() {
        if let Some(clause) = raw[pos].as_list() {
            if !clause.is_empty() && clause[0].as_atom() == Some("local") {
                if clause.len() == 3
                    && is_ident_expr(&clause[1]).is_some()
                    && clause[2].as_atom() == Some("i32")
                {
                    let lname = is_ident_expr(&clause[1]).unwrap();
                    if local_map.contains_key(lname) {
                        return Err(WasmError::new(
                            EXIT_PARSE,
                            format!("duplicate local {} in {}", lname, fname),
                        ));
                    }
                    local_map.insert(lname.to_string(), local_count);
                    local_count += 1;
                } else if clause.len() >= 2
                    && clause[1..].iter().all(|t| t.as_atom() == Some("i32"))
                {
                    local_count += clause.len() - 1;
                } else {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("invalid local clause in {}", fname),
                    ));
                }
                pos += 1;
                continue;
            }
        }
        break;
    }

    let mut code: Vec<Instr> = Vec::new();
    let mut ctrl: Vec<CompileCtrl> = vec![CompileCtrl {
        kind: CtrlKind::Func,
        open_pc: 0,
        else_pc: None,
        arity: if has_result { 1 } else { 0 },
    }];

    while pos < raw.len() {
        let item_str = match raw[pos].as_atom() {
            Some(s) => s,
            None => {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    format!("unexpected S-expression in body of {}", fname),
                ))
            }
        };
        pos += 1;

        match item_str {
            "nop" => code.push(Instr::Nop),
            "drop" => code.push(Instr::Drop),
            "select" => code.push(Instr::Select),
            "unreachable" => code.push(Instr::Unreachable),
            "return" => code.push(Instr::Return),
            "i32.add" => code.push(Instr::Add),
            "i32.sub" => code.push(Instr::Sub),
            "i32.mul" => code.push(Instr::Mul),
            "i32.div_s" => code.push(Instr::DivS),
            "i32.div_u" => code.push(Instr::DivU),
            "i32.rem_s" => code.push(Instr::RemS),
            "i32.rem_u" => code.push(Instr::RemU),
            "i32.and" => code.push(Instr::And),
            "i32.or" => code.push(Instr::Or),
            "i32.xor" => code.push(Instr::Xor),
            "i32.shl" => code.push(Instr::Shl),
            "i32.shr_s" => code.push(Instr::ShrS),
            "i32.shr_u" => code.push(Instr::ShrU),
            "i32.rotl" => code.push(Instr::Rotl),
            "i32.clz" => code.push(Instr::Clz),
            "i32.popcnt" => code.push(Instr::Popcnt),
            "i32.eqz" => code.push(Instr::Eqz),
            "i32.eq" => code.push(Instr::Eq),
            "i32.ne" => code.push(Instr::Ne),
            "i32.lt_s" => code.push(Instr::LtS),
            "i32.lt_u" => code.push(Instr::LtU),
            "i32.gt_s" => code.push(Instr::GtS),
            "i32.gt_u" => code.push(Instr::GtU),
            "i32.le_s" => code.push(Instr::LeS),
            "i32.le_u" => code.push(Instr::LeU),
            "i32.ge_s" => code.push(Instr::GeS),
            "i32.ge_u" => code.push(Instr::GeU),
            "i32.const" => {
                if pos >= raw.len() {
                    return Err(WasmError::new(EXIT_PARSE, "i32.const expects literal"));
                }
                let lit = match raw[pos].as_atom() {
                    Some(s) => s,
                    None => return Err(WasmError::new(EXIT_PARSE, "i32.const expects literal")),
                };
                code.push(Instr::Const(parse_i32(lit)?));
                pos += 1;
            }
            "local.get" | "local.set" | "local.tee" => {
                if pos >= raw.len() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("{} expects local index", item_str),
                    ));
                }
                let idx = resolve_index(&raw[pos], &local_map, local_count, "local")?;
                pos += 1;
                match item_str {
                    "local.get" => code.push(Instr::LocalGet(idx)),
                    "local.set" => code.push(Instr::LocalSet(idx)),
                    _ => code.push(Instr::LocalTee(idx)),
                }
            }
            "global.get" | "global.set" => {
                if pos >= raw.len() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("{} expects global index", item_str),
                    ));
                }
                let idx = resolve_index(&raw[pos], global_map, globals_def.len(), "global")?;
                pos += 1;
                if item_str == "global.set" && !globals_def[idx].mutable {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("cannot mutate immutable global {}", globals_def[idx].name),
                    ));
                }
                if item_str == "global.get" {
                    code.push(Instr::GlobalGet(idx));
                } else {
                    code.push(Instr::GlobalSet(idx));
                }
            }
            "i32.load" | "i32.store" | "i32.load8_u" | "i32.load8_s" | "i32.store8" => {
                let mut offset: u64 = 0;
                if pos < raw.len() {
                    if let Some(s) = raw[pos].as_atom() {
                        if let Some(off_str) = s.strip_prefix("offset=") {
                            offset = parse_u32(off_str)? as u64;
                            pos += 1;
                        }
                    }
                }
                match item_str {
                    "i32.load" => code.push(Instr::Load { offset }),
                    "i32.store" => code.push(Instr::Store { offset }),
                    "i32.load8_u" => code.push(Instr::Load8U { offset }),
                    "i32.load8_s" => code.push(Instr::Load8S { offset }),
                    _ => code.push(Instr::Store8 { offset }),
                }
            }
            "block" | "loop" | "if" => {
                let mut arity = 0u8;
                if pos < raw.len() {
                    if let Some(cl) = raw[pos].as_list() {
                        if !cl.is_empty() && cl[0].as_atom() == Some("result") {
                            if !is_result_i32_clause(&raw[pos]) {
                                return Err(WasmError::new(
                                    EXIT_PARSE,
                                    format!("invalid block result type in {}", fname),
                                ));
                            }
                            arity = 1;
                            pos += 1;
                        }
                    }
                }
                let open_pc = code.len();
                let kind = match item_str {
                    "block" => {
                        code.push(Instr::Block { arity, end_pc: 0 });
                        CtrlKind::Block
                    }
                    "loop" => {
                        code.push(Instr::Loop { arity, end_pc: 0 });
                        CtrlKind::Loop
                    }
                    _ => {
                        code.push(Instr::If {
                            arity,
                            else_pc: None,
                            end_pc: 0,
                        });
                        CtrlKind::If
                    }
                };
                ctrl.push(CompileCtrl {
                    kind,
                    open_pc,
                    else_pc: None,
                    arity,
                });
            }
            "else" => {
                if ctrl.len() <= 1 {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("misplaced else in {}", fname),
                    ));
                }
                let top = ctrl.last_mut().unwrap();
                if top.kind != CtrlKind::If || top.else_pc.is_some() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("misplaced else in {}", fname),
                    ));
                }
                let else_pc = code.len();
                top.else_pc = Some(else_pc);
                code.push(Instr::Else { end_pc: 0 });
            }
            "end" => {
                if ctrl.len() <= 1 {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("unmatched end in {}", fname),
                    ));
                }
                let entry = ctrl.pop().unwrap();
                let end_pc = code.len();
                code.push(Instr::End);
                match entry.kind {
                    CtrlKind::Block => {
                        code[entry.open_pc] = Instr::Block {
                            arity: entry.arity,
                            end_pc,
                        };
                    }
                    CtrlKind::Loop => {
                        code[entry.open_pc] = Instr::Loop {
                            arity: entry.arity,
                            end_pc,
                        };
                    }
                    CtrlKind::If => {
                        code[entry.open_pc] = Instr::If {
                            arity: entry.arity,
                            else_pc: entry.else_pc,
                            end_pc,
                        };
                    }
                    CtrlKind::Func => unreachable!(),
                }
                if let Some(epc) = entry.else_pc {
                    code[epc] = Instr::Else { end_pc };
                }
            }
            "br" | "br_if" => {
                if pos >= raw.len() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("{} expects depth", item_str),
                    ));
                }
                let depth_str = match raw[pos].as_atom() {
                    Some(s) => s,
                    None => {
                        return Err(WasmError::new(
                            EXIT_PARSE,
                            format!("{} expects depth", item_str),
                        ))
                    }
                };
                let depth = parse_u32(depth_str)? as usize;
                pos += 1;
                if depth >= ctrl.len() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("{} depth {} out of range in {}", item_str, depth, fname),
                    ));
                }
                if item_str == "br" {
                    code.push(Instr::Br(depth));
                } else {
                    code.push(Instr::BrIf(depth));
                }
            }
            "call" => {
                if pos >= raw.len() {
                    return Err(WasmError::new(EXIT_PARSE, "call expects function name"));
                }
                let target_tok = match raw[pos].as_atom() {
                    Some(s) => s,
                    None => return Err(WasmError::new(EXIT_PARSE, "call expects function name")),
                };
                pos += 1;
                if target_tok == "$host.print" {
                    code.push(Instr::Call(None));
                } else if let Some(&fidx) = func_map.get(target_tok) {
                    code.push(Instr::Call(Some(fidx)));
                } else {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("unknown call target: {}", target_tok),
                    ));
                }
            }
            "call_indirect" => {
                let mut sig_params = 0usize;
                let mut sig_result = false;
                while pos < raw.len() {
                    if let Some(cl) = raw[pos].as_list() {
                        if !cl.is_empty() && cl[0].as_atom() == Some("param") {
                            if cl.len() == 3
                                && is_ident_expr(&cl[1]).is_some()
                                && cl[2].as_atom() == Some("i32")
                            {
                                sig_params += 1;
                            } else if cl.len() >= 2
                                && cl[1..].iter().all(|t| t.as_atom() == Some("i32"))
                            {
                                sig_params += cl.len() - 1;
                            } else {
                                return Err(WasmError::new(
                                    EXIT_PARSE,
                                    format!("invalid call_indirect param in {}", fname),
                                ));
                            }
                            pos += 1;
                            continue;
                        }
                    }
                    break;
                }
                if pos < raw.len() {
                    if let Some(cl) = raw[pos].as_list() {
                        if !cl.is_empty() && cl[0].as_atom() == Some("result") {
                            if !is_result_i32_clause(&raw[pos]) {
                                return Err(WasmError::new(
                                    EXIT_PARSE,
                                    format!("invalid call_indirect result in {}", fname),
                                ));
                            }
                            sig_result = true;
                            pos += 1;
                        }
                    }
                }
                code.push(Instr::CallIndirect {
                    sig_params,
                    sig_result,
                });
            }
            _ => {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    format!("unknown instruction '{}' in {}", item_str, fname),
                ));
            }
        }
    }

    if ctrl.len() != 1 {
        return Err(WasmError::new(
            EXIT_PARSE,
            format!("unclosed block/loop/if in {}", fname),
        ));
    }

    Ok(FuncDef {
        param_count,
        has_result,
        local_count,
        code,
    })
}

fn parse_module(src: &str) -> Result<Module, WasmError> {
    let tokens = tokenize(src)?;
    let root = parse_sexpr(&tokens)?;

    let mut mem_pages: Option<u32> = None;
    let mut globals_def: Vec<GlobalDef> = Vec::new();
    let mut global_map: HashMap<String, usize> = HashMap::new();
    let mut table_names: Option<Vec<String>> = None;
    let mut raw_funcs: Vec<Vec<SExpr>> = Vec::new();
    let mut func_map: HashMap<String, usize> = HashMap::new();

    for item in &root[1..] {
        let lst = match item.as_list() {
            Some(l) if !l.is_empty() => l,
            _ => return Err(WasmError::new(EXIT_PARSE, "invalid module field")),
        };
        let tag = match lst[0].as_atom() {
            Some(t) => t,
            None => return Err(WasmError::new(EXIT_PARSE, "invalid module field")),
        };

        match tag {
            "memory" => {
                if mem_pages.is_some() || lst.len() != 2 {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        "invalid or duplicate (memory N)",
                    ));
                }
                let p_str = match lst[1].as_atom() {
                    Some(s) => s,
                    None => {
                        return Err(WasmError::new(
                            EXIT_PARSE,
                            "invalid or duplicate (memory N)",
                        ))
                    }
                };
                let pages = parse_u32(p_str)?;
                if pages > MAX_MEM_PAGES {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("memory pages {} exceeds max {}", pages, MAX_MEM_PAGES),
                    ));
                }
                mem_pages = Some(pages);
            }
            "global" => {
                if lst.len() != 4 {
                    return Err(WasmError::new(EXIT_PARSE, "invalid (global ...) form"));
                }
                let gname = match is_ident_expr(&lst[1]) {
                    Some(n) => n,
                    None => return Err(WasmError::new(EXIT_PARSE, "invalid (global ...) form")),
                };
                if global_map.contains_key(gname) {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("duplicate global: {}", gname),
                    ));
                }
                let mutable = if lst[2].as_atom() == Some("i32") {
                    false
                } else if let Some(gt) = lst[2].as_list() {
                    if gt.len() == 2
                        && gt[0].as_atom() == Some("mut")
                        && gt[1].as_atom() == Some("i32")
                    {
                        true
                    } else {
                        return Err(WasmError::new(EXIT_PARSE, "invalid global type"));
                    }
                } else {
                    return Err(WasmError::new(EXIT_PARSE, "invalid global type"));
                };

                let init_val = match lst[3].as_list() {
                    Some(ie)
                        if ie.len() == 2
                            && ie[0].as_atom() == Some("i32.const")
                            && ie[1].as_atom().is_some() =>
                    {
                        parse_i32(ie[1].as_atom().unwrap())?
                    }
                    _ => {
                        return Err(WasmError::new(
                            EXIT_PARSE,
                            "global initializer must be (i32.const V)",
                        ))
                    }
                };

                global_map.insert(gname.to_string(), globals_def.len());
                globals_def.push(GlobalDef {
                    name: gname.to_string(),
                    mutable,
                    init: init_val,
                });
            }
            "table" => {
                if table_names.is_some() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        "duplicate (table ...) declaration",
                    ));
                }
                let mut tnames = Vec::new();
                for fn_tok in &lst[1..] {
                    match is_ident_expr(fn_tok) {
                        Some(n) => tnames.push(n.to_string()),
                        None => {
                            return Err(WasmError::new(
                                EXIT_PARSE,
                                "table entry must be function name",
                            ))
                        }
                    }
                }
                table_names = Some(tnames);
            }
            "func" => {
                if lst.len() < 2 {
                    return Err(WasmError::new(EXIT_PARSE, "func must have a $name"));
                }
                let fname = match is_ident_expr(&lst[1]) {
                    Some(n) => n,
                    None => return Err(WasmError::new(EXIT_PARSE, "func must have a $name")),
                };
                if fname == "$host.print" || func_map.contains_key(fname) {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("invalid or duplicate func name: {}", fname),
                    ));
                }
                func_map.insert(fname.to_string(), raw_funcs.len());
                raw_funcs.push(lst.to_vec());
            }
            _ => {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    format!("unknown module field: {}", tag),
                ));
            }
        }
    }

    let mut table: Vec<Option<usize>> = Vec::new();
    if let Some(tnames) = table_names {
        for fn_tok in tnames {
            if fn_tok == "$host.print" {
                table.push(None);
            } else if let Some(&fidx) = func_map.get(&fn_tok) {
                table.push(Some(fidx));
            } else {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    format!("unknown function in table: {}", fn_tok),
                ));
            }
        }
    }

    let mut funcs = Vec::with_capacity(raw_funcs.len());
    for raw in &raw_funcs {
        funcs.push(compile_func(raw, &func_map, &globals_def, &global_map)?);
    }

    Ok(Module {
        memory_pages: mem_pages.unwrap_or(0),
        globals_def,
        funcs,
        func_map,
        table,
    })
}

#[derive(Clone, Copy)]
struct Label {
    kind: CtrlKind,
    start_pc: usize,
    end_pc: usize,
    stack_height: usize,
    arity: u8,
}

struct Frame {
    func_idx: usize,
    pc: usize,
    locals_arr: Vec<i32>,
    labels: Vec<Label>,
}

fn push_stack(stack: &mut Vec<i32>, v: i32) -> Result<(), WasmError> {
    if stack.len() >= MAX_STACK_SIZE {
        return Err(WasmError::new(EXIT_STACK_OVERFLOW, "value stack overflow"));
    }
    stack.push(v);
    Ok(())
}

fn pop_stack(stack: &mut Vec<i32>) -> Result<i32, WasmError> {
    match stack.pop() {
        Some(v) => Ok(v),
        None => Err(WasmError::new(EXIT_MEM_OR_UNREACH, "value stack underflow")),
    }
}

fn make_frame(mod_ref: &Module, fidx: usize, args: &[i32], stack_len: usize) -> Frame {
    let fn_def = &mod_ref.funcs[fidx];
    let mut loc = vec![0i32; fn_def.local_count];
    for (i, &a) in args.iter().enumerate() {
        loc[i] = a;
    }
    let root_lbl = Label {
        kind: CtrlKind::Func,
        start_pc: 0,
        end_pc: fn_def.code.len(),
        stack_height: stack_len,
        arity: if fn_def.has_result { 1 } else { 0 },
    };
    Frame {
        func_idx: fidx,
        pc: 0,
        locals_arr: loc,
        labels: vec![root_lbl],
    }
}

fn do_branch(frame: &mut Frame, depth: usize, stack: &mut Vec<i32>) -> Result<bool, WasmError> {
    if depth >= frame.labels.len() {
        return Err(WasmError::new(
            EXIT_MEM_OR_UNREACH,
            "invalid branch depth at runtime",
        ));
    }
    let target_idx = frame.labels.len() - 1 - depth;
    let target = frame.labels[target_idx];
    if target.kind == CtrlKind::Loop {
        frame.labels.truncate(target_idx + 1);
        if stack.len() > target.stack_height {
            stack.truncate(target.stack_height);
        }
        frame.pc = target.start_pc;
        return Ok(false);
    }

    let keep = if target.arity == 1 {
        Some(pop_stack(stack)?)
    } else {
        None
    };

    if stack.len() < target.stack_height {
        return Err(WasmError::new(
            EXIT_MEM_OR_UNREACH,
            "stack underflow on branch unwind",
        ));
    }
    stack.truncate(target.stack_height);
    if let Some(v) = keep {
        push_stack(stack, v)?;
    }
    frame.labels.truncate(target_idx);
    if target.kind == CtrlKind::Func {
        Ok(true)
    } else {
        frame.pc = target.end_pc + 1;
        Ok(false)
    }
}

fn invoke(
    mod_ref: &Module,
    target: Option<usize>,
    frames: &mut Vec<Frame>,
    stack: &mut Vec<i32>,
    prints: &mut Vec<i32>,
) -> Result<(), WasmError> {
    match target {
        None => {
            let v = pop_stack(stack)?;
            prints.push(v);
            Ok(())
        }
        Some(target_idx) => {
            if frames.len() >= MAX_CALL_DEPTH {
                return Err(WasmError::new(EXIT_STACK_OVERFLOW, "call stack overflow"));
            }
            let callee = &mod_ref.funcs[target_idx];
            let mut args = vec![0i32; callee.param_count];
            for i in (0..callee.param_count).rev() {
                args[i] = pop_stack(stack)?;
            }
            let new_frame = make_frame(mod_ref, target_idx, &args, stack.len());
            frames.push(new_frame);
            Ok(())
        }
    }
}

fn execute(
    mod_ref: &Module,
    entry_name: &str,
    entry_args: &[i32],
    mut fuel: u64,
) -> Result<(Vec<i32>, Option<i32>), WasmError> {
    let norm_entry = if entry_name.starts_with('$') {
        entry_name.to_string()
    } else {
        format!("${}", entry_name)
    };
    let entry_idx = match mod_ref.func_map.get(&norm_entry) {
        Some(&idx) => idx,
        None => {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("entry function not found: {}", norm_entry),
            ))
        }
    };
    let entry_fn = &mod_ref.funcs[entry_idx];
    if entry_args.len() != entry_fn.param_count {
        return Err(WasmError::new(
            EXIT_PARSE,
            format!(
                "entry {} expects {} args, got {}",
                norm_entry,
                entry_fn.param_count,
                entry_args.len()
            ),
        ));
    }

    let mut mem = vec![0u8; (mod_ref.memory_pages as usize) * PAGE_SIZE];
    let mut globals_val: Vec<i32> = mod_ref.globals_def.iter().map(|g| g.init).collect();
    let mut stack: Vec<i32> = Vec::new();
    let mut prints: Vec<i32> = Vec::new();
    let mut frames: Vec<Frame> = vec![make_frame(mod_ref, entry_idx, entry_args, 0)];

    while !frames.is_empty() {
        let f_idx = frames.len() - 1;
        let func_idx = frames[f_idx].func_idx;
        let pc = frames[f_idx].pc;
        let code_len = mod_ref.funcs[func_idx].code.len();

        if pc >= code_len {
            let root = frames[f_idx].labels[0];
            let keep_ret = if root.arity == 1 {
                Some(pop_stack(&mut stack)?)
            } else {
                None
            };
            if stack.len() < root.stack_height {
                return Err(WasmError::new(
                    EXIT_MEM_OR_UNREACH,
                    "stack underflow on return",
                ));
            }
            stack.truncate(root.stack_height);
            if let Some(v) = keep_ret {
                push_stack(&mut stack, v)?;
            }
            frames.pop();
            continue;
        }

        if fuel == 0 {
            return Err(WasmError::new(EXIT_FUEL, "fuel exhausted"));
        }
        fuel -= 1;

        let ins = mod_ref.funcs[func_idx].code[pc];
        frames[f_idx].pc += 1;

        match ins {
            Instr::Nop => {}
            Instr::Unreachable => {
                return Err(WasmError::new(EXIT_MEM_OR_UNREACH, "unreachable executed"));
            }
            Instr::Const(v) => push_stack(&mut stack, v)?,
            Instr::Drop => {
                pop_stack(&mut stack)?;
            }
            Instr::Select => {
                let c = pop_stack(&mut stack)?;
                let v2 = pop_stack(&mut stack)?;
                let v1 = pop_stack(&mut stack)?;
                push_stack(&mut stack, if c != 0 { v1 } else { v2 })?;
            }
            Instr::LocalGet(idx) => {
                let v = frames[f_idx].locals_arr[idx];
                push_stack(&mut stack, v)?;
            }
            Instr::LocalSet(idx) => {
                let v = pop_stack(&mut stack)?;
                frames[f_idx].locals_arr[idx] = v;
            }
            Instr::LocalTee(idx) => {
                let v = pop_stack(&mut stack)?;
                frames[f_idx].locals_arr[idx] = v;
                push_stack(&mut stack, v)?;
            }
            Instr::GlobalGet(idx) => {
                push_stack(&mut stack, globals_val[idx])?;
            }
            Instr::GlobalSet(idx) => {
                globals_val[idx] = pop_stack(&mut stack)?;
            }
            Instr::Block { arity, end_pc } => {
                let start_pc = frames[f_idx].pc;
                frames[f_idx].labels.push(Label {
                    kind: CtrlKind::Block,
                    start_pc,
                    end_pc,
                    stack_height: stack.len(),
                    arity,
                });
            }
            Instr::Loop { arity, end_pc } => {
                let start_pc = frames[f_idx].pc;
                frames[f_idx].labels.push(Label {
                    kind: CtrlKind::Loop,
                    start_pc,
                    end_pc,
                    stack_height: stack.len(),
                    arity,
                });
            }
            Instr::If {
                arity,
                else_pc,
                end_pc,
            } => {
                let cond = pop_stack(&mut stack)?;
                if cond != 0 {
                    let start_pc = frames[f_idx].pc;
                    frames[f_idx].labels.push(Label {
                        kind: CtrlKind::If,
                        start_pc,
                        end_pc,
                        stack_height: stack.len(),
                        arity,
                    });
                } else if let Some(epc) = else_pc {
                    frames[f_idx].labels.push(Label {
                        kind: CtrlKind::If,
                        start_pc: epc + 1,
                        end_pc,
                        stack_height: stack.len(),
                        arity,
                    });
                    frames[f_idx].pc = epc + 1;
                } else {
                    frames[f_idx].pc = end_pc + 1;
                }
            }
            Instr::Else { end_pc } => {
                frames[f_idx].labels.pop();
                frames[f_idx].pc = end_pc + 1;
            }
            Instr::End => {
                frames[f_idx].labels.pop();
            }
            Instr::Br(depth) => {
                if do_branch(&mut frames[f_idx], depth, &mut stack)? {
                    frames.pop();
                }
            }
            Instr::BrIf(depth) => {
                let cond = pop_stack(&mut stack)?;
                if cond != 0 && do_branch(&mut frames[f_idx], depth, &mut stack)? {
                    frames.pop();
                }
            }
            Instr::Return => {
                let depth = frames[f_idx].labels.len() - 1;
                do_branch(&mut frames[f_idx], depth, &mut stack)?;
                frames.pop();
            }
            Instr::Call(target) => {
                invoke(mod_ref, target, &mut frames, &mut stack, &mut prints)?;
            }
            Instr::CallIndirect {
                sig_params,
                sig_result,
            } => {
                let idx = pop_stack(&mut stack)?;
                if idx < 0 || (idx as usize) >= mod_ref.table.len() {
                    return Err(WasmError::new(
                        EXIT_INDIRECT_TRAP,
                        format!("call_indirect index out of bounds: {}", idx),
                    ));
                }
                let target = mod_ref.table[idx as usize];
                let (t_params, t_result) = match target {
                    None => (1usize, false),
                    Some(t_idx) => {
                        let tfn = &mod_ref.funcs[t_idx];
                        (tfn.param_count, tfn.has_result)
                    }
                };
                if t_params != sig_params || t_result != sig_result {
                    return Err(WasmError::new(
                        EXIT_INDIRECT_TRAP,
                        "call_indirect signature mismatch",
                    ));
                }
                invoke(mod_ref, target, &mut frames, &mut stack, &mut prints)?;
            }
            Instr::Eqz => {
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, if a == 0 { 1 } else { 0 })?;
            }
            Instr::Clz => {
                let ua = pop_stack(&mut stack)? as u32;
                push_stack(&mut stack, ua.leading_zeros() as i32)?;
            }
            Instr::Popcnt => {
                let ua = pop_stack(&mut stack)? as u32;
                push_stack(&mut stack, ua.count_ones() as i32)?;
            }
            Instr::Store { offset } => {
                let val = pop_stack(&mut stack)?;
                let addr = pop_stack(&mut stack)?;
                let ea = (addr as u32 as u64) + offset;
                if ea + 4 > mem.len() as u64 {
                    return Err(WasmError::new(
                        EXIT_MEM_OR_UNREACH,
                        format!("memory store OOB at {}", ea),
                    ));
                }
                let idx = ea as usize;
                let bytes = (val as u32).to_le_bytes();
                mem[idx..idx + 4].copy_from_slice(&bytes);
            }
            Instr::Store8 { offset } => {
                let val = pop_stack(&mut stack)?;
                let addr = pop_stack(&mut stack)?;
                let ea = (addr as u32 as u64) + offset;
                if ea + 1 > mem.len() as u64 {
                    return Err(WasmError::new(
                        EXIT_MEM_OR_UNREACH,
                        format!("memory store OOB at {}", ea),
                    ));
                }
                mem[ea as usize] = (val & 0xFF) as u8;
            }
            Instr::Load { offset } => {
                let addr = pop_stack(&mut stack)?;
                let ea = (addr as u32 as u64) + offset;
                if ea + 4 > mem.len() as u64 {
                    return Err(WasmError::new(
                        EXIT_MEM_OR_UNREACH,
                        format!("memory load OOB at {}", ea),
                    ));
                }
                let idx = ea as usize;
                let mut bytes = [0u8; 4];
                bytes.copy_from_slice(&mem[idx..idx + 4]);
                push_stack(&mut stack, i32::from_le_bytes(bytes))?;
            }
            Instr::Load8U { offset } => {
                let addr = pop_stack(&mut stack)?;
                let ea = (addr as u32 as u64) + offset;
                if ea + 1 > mem.len() as u64 {
                    return Err(WasmError::new(
                        EXIT_MEM_OR_UNREACH,
                        format!("memory load OOB at {}", ea),
                    ));
                }
                push_stack(&mut stack, mem[ea as usize] as i32)?;
            }
            Instr::Load8S { offset } => {
                let addr = pop_stack(&mut stack)?;
                let ea = (addr as u32 as u64) + offset;
                if ea + 1 > mem.len() as u64 {
                    return Err(WasmError::new(
                        EXIT_MEM_OR_UNREACH,
                        format!("memory load OOB at {}", ea),
                    ));
                }
                push_stack(&mut stack, (mem[ea as usize] as i8) as i32)?;
            }
            Instr::Add => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, a.wrapping_add(b))?;
            }
            Instr::Sub => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, a.wrapping_sub(b))?;
            }
            Instr::Mul => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, a.wrapping_mul(b))?;
            }
            Instr::DivS => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                if b == 0 || (a == i32::MIN && b == -1) {
                    return Err(WasmError::new(EXIT_ARITH_TRAP, "i32.div_s trap"));
                }
                push_stack(&mut stack, a / b)?;
            }
            Instr::DivU => {
                let b = pop_stack(&mut stack)? as u32;
                let a = pop_stack(&mut stack)? as u32;
                if b == 0 {
                    return Err(WasmError::new(
                        EXIT_ARITH_TRAP,
                        "i32.div_u division by zero",
                    ));
                }
                push_stack(&mut stack, (a / b) as i32)?;
            }
            Instr::RemS => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                if b == 0 {
                    return Err(WasmError::new(
                        EXIT_ARITH_TRAP,
                        "i32.rem_s division by zero",
                    ));
                }
                if a == i32::MIN && b == -1 {
                    push_stack(&mut stack, 0)?;
                } else {
                    push_stack(&mut stack, a % b)?;
                }
            }
            Instr::RemU => {
                let b = pop_stack(&mut stack)? as u32;
                let a = pop_stack(&mut stack)? as u32;
                if b == 0 {
                    return Err(WasmError::new(
                        EXIT_ARITH_TRAP,
                        "i32.rem_u division by zero",
                    ));
                }
                push_stack(&mut stack, (a % b) as i32)?;
            }
            Instr::And => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, a & b)?;
            }
            Instr::Or => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, a | b)?;
            }
            Instr::Xor => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, a ^ b)?;
            }
            Instr::Shl => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)? as u32;
                let shift = (b as u32) & 31;
                push_stack(&mut stack, (a << shift) as i32)?;
            }
            Instr::ShrS => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                let shift = (b as u32) & 31;
                push_stack(&mut stack, a >> shift)?;
            }
            Instr::ShrU => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)? as u32;
                let shift = (b as u32) & 31;
                push_stack(&mut stack, (a >> shift) as i32)?;
            }
            Instr::Rotl => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)? as u32;
                let shift = (b as u32) & 31;
                push_stack(&mut stack, a.rotate_left(shift) as i32)?;
            }
            Instr::Eq => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, if a == b { 1 } else { 0 })?;
            }
            Instr::Ne => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, if a != b { 1 } else { 0 })?;
            }
            Instr::LtS => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, if a < b { 1 } else { 0 })?;
            }
            Instr::LtU => {
                let b = pop_stack(&mut stack)? as u32;
                let a = pop_stack(&mut stack)? as u32;
                push_stack(&mut stack, if a < b { 1 } else { 0 })?;
            }
            Instr::GtS => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, if a > b { 1 } else { 0 })?;
            }
            Instr::GtU => {
                let b = pop_stack(&mut stack)? as u32;
                let a = pop_stack(&mut stack)? as u32;
                push_stack(&mut stack, if a > b { 1 } else { 0 })?;
            }
            Instr::LeS => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, if a <= b { 1 } else { 0 })?;
            }
            Instr::LeU => {
                let b = pop_stack(&mut stack)? as u32;
                let a = pop_stack(&mut stack)? as u32;
                push_stack(&mut stack, if a <= b { 1 } else { 0 })?;
            }
            Instr::GeS => {
                let b = pop_stack(&mut stack)?;
                let a = pop_stack(&mut stack)?;
                push_stack(&mut stack, if a >= b { 1 } else { 0 })?;
            }
            Instr::GeU => {
                let b = pop_stack(&mut stack)? as u32;
                let a = pop_stack(&mut stack)? as u32;
                push_stack(&mut stack, if a >= b { 1 } else { 0 })?;
            }
        }
    }

    let ret_val = if entry_fn.has_result && !stack.is_empty() {
        Some(*stack.last().unwrap())
    } else {
        None
    };
    Ok((prints, ret_val))
}

fn parse_cli(argv: &[String]) -> Result<(String, Vec<i32>, u64), WasmError> {
    let mut entry = String::from("main");
    let mut args_list: Vec<i32> = Vec::new();
    let mut fuel = DEFAULT_FUEL;
    let mut i = 0usize;

    while i < argv.len() {
        let flag = argv[i].as_str();
        match flag {
            "--entry" => {
                if i + 1 >= argv.len() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        "--entry requires a function name",
                    ));
                }
                entry = argv[i + 1].clone();
                i += 2;
            }
            "--args" => {
                if i + 1 >= argv.len() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        "--args requires a comma-separated list",
                    ));
                }
                let raw_args = argv[i + 1].trim();
                if raw_args.is_empty() {
                    args_list.clear();
                } else {
                    let mut parsed = Vec::new();
                    for x in raw_args.split(',') {
                        parsed.push(parse_i32(x.trim())?);
                    }
                    args_list = parsed;
                }
                i += 2;
            }
            "--fuel" => {
                if i + 1 >= argv.len() {
                    return Err(WasmError::new(EXIT_PARSE, "--fuel requires an integer"));
                }
                fuel = parse_fuel(&argv[i + 1])?;
                i += 2;
            }
            _ => {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    format!("unknown CLI flag: {}", flag),
                ));
            }
        }
    }

    Ok((entry, args_list, fuel))
}

fn run() -> Result<(), WasmError> {
    let raw_argv: Vec<String> = env::args().skip(1).collect();
    let (entry, args_list, fuel) = parse_cli(&raw_argv)?;

    let mut src = String::new();
    if let Err(e) = io::stdin().read_to_string(&mut src) {
        return Err(WasmError::new(
            EXIT_PARSE,
            format!("failed to read stdin as UTF-8: {}", e),
        ));
    }

    let mod_def = parse_module(&src)?;
    let (prints, ret_val) = execute(&mod_def, &entry, &args_list, fuel)?;

    let mut out = String::new();
    for v in prints {
        out.push_str(&format!("{}\n", v));
    }
    if let Some(rv) = ret_val {
        out.push_str(&format!("{}\n", rv));
    } else {
        out.push('\n');
    }

    let stdout = io::stdout();
    let mut handle = stdout.lock();
    let _ = handle.write_all(out.as_bytes());
    let _ = handle.flush();
    Ok(())
}

fn main() {
    if let Err(err) = run() {
        eprintln!("error: {}", err.msg);
        process::exit(err.code);
    }
}
