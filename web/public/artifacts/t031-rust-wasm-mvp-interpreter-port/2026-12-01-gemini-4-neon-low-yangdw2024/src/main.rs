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

fn parse_i32(tok: &str) -> Result<i32, WasmError> {
    if tok.is_empty() {
        return Err(WasmError::new(EXIT_PARSE, "empty integer literal"));
    }
    let (neg, rest) = if let Some(r) = tok.strip_prefix('-') {
        (true, r)
    } else if let Some(r) = tok.strip_prefix('+') {
        (false, r)
    } else {
        (false, tok)
    };

    if rest.starts_with('+') || rest.starts_with('-') {
        return Err(WasmError::new(
            EXIT_PARSE,
            format!("invalid i32 literal: {}", tok),
        ));
    }

    let (radix, digits) = if let Some(d) = rest.strip_prefix("0x").or_else(|| rest.strip_prefix("0X"))
    {
        (16, d)
    } else {
        (10, rest)
    };

    if digits.is_empty() || digits.starts_with('+') || digits.starts_with('-') {
        return Err(WasmError::new(
            EXIT_PARSE,
            format!("invalid i32 literal: {}", tok),
        ));
    }

    let val = u64::from_str_radix(digits, radix)
        .map_err(|_| WasmError::new(EXIT_PARSE, format!("invalid i32 literal: {}", tok)))?;

    if neg {
        if val > 0x8000_0000 {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("i32 literal out of range: {}", tok),
            ));
        }
        if val == 0x8000_0000 {
            Ok(i32::MIN)
        } else {
            Ok(-(val as i32))
        }
    } else {
        if val > 0xFFFF_FFFF {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("i32 literal out of range: {}", tok),
            ));
        }
        Ok((val as u32) as i32)
    }
}

fn parse_u32(tok: &str) -> Result<u32, WasmError> {
    if tok.is_empty() {
        return Err(WasmError::new(
            EXIT_PARSE,
            format!("invalid unsigned integer: {}", tok),
        ));
    }
    let (radix, digits) = if let Some(d) = tok.strip_prefix("0x").or_else(|| tok.strip_prefix("0X"))
    {
        (16, d)
    } else {
        (10, tok)
    };

    if digits.is_empty() || digits.starts_with('-') {
        return Err(WasmError::new(
            EXIT_PARSE,
            format!("invalid unsigned integer: {}", tok),
        ));
    }
    if radix == 16 && digits.starts_with('+') {
        return Err(WasmError::new(
            EXIT_PARSE,
            format!("invalid unsigned integer: {}", tok),
        ));
    }

    u32::from_str_radix(digits, radix)
        .map_err(|_| WasmError::new(EXIT_PARSE, format!("invalid unsigned integer: {}", tok)))
}

fn tokenize(src: &str) -> Result<Vec<String>, WasmError> {
    let bytes = src.as_bytes();
    let n = bytes.len();
    let mut tokens = Vec::new();
    let mut i = 0;

    while i < n {
        let ch = bytes[i];
        if ch == b' ' || ch == b'\t' || ch == b'\r' || ch == b'\n' {
            i += 1;
        } else if ch == b';' && i + 1 < n && bytes[i + 1] == b';' {
            i += 2;
            while i < n && bytes[i] != b'\n' {
                i += 1;
            }
        } else if ch == b'(' && i + 1 < n && bytes[i + 1] == b';' {
            let mut depth = 1usize;
            i += 2;
            while i < n && depth > 0 {
                if bytes[i] == b'(' && i + 1 < n && bytes[i + 1] == b';' {
                    depth += 1;
                    i += 2;
                } else if bytes[i] == b';' && i + 1 < n && bytes[i + 1] == b')' {
                    depth -= 1;
                    i += 2;
                } else {
                    i += 1;
                }
            }
            if depth != 0 {
                return Err(WasmError::new(EXIT_PARSE, "unterminated block comment"));
            }
        } else if ch == b'(' {
            tokens.push("(".to_string());
            i += 1;
        } else if ch == b')' {
            tokens.push(")".to_string());
            i += 1;
        } else {
            let start = i;
            while i < n {
                let c = bytes[i];
                if c == b' ' || c == b'\t' || c == b'\r' || c == b'\n' || c == b'(' || c == b')' {
                    break;
                }
                if c == b';' && i + 1 < n && bytes[i + 1] == b';' {
                    break;
                }
                i += 1;
            }
            tokens.push(src[start..i].to_string());
        }
    }

    Ok(tokens)
}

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

fn parse_sexpr_one(tokens: &[String], pos: &mut usize) -> Result<SExpr, WasmError> {
    if *pos >= tokens.len() {
        return Err(WasmError::new(EXIT_PARSE, "unexpected end of input"));
    }
    let tok = &tokens[*pos];
    if tok == "(" {
        *pos += 1;
        let mut list = Vec::new();
        while *pos < tokens.len() && tokens[*pos] != ")" {
            list.push(parse_sexpr_one(tokens, pos)?);
        }
        if *pos >= tokens.len() {
            return Err(WasmError::new(EXIT_PARSE, "missing closing ')'"));
        }
        *pos += 1;
        Ok(SExpr::List(list))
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
    let root = parse_sexpr_one(tokens, &mut pos)?;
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

#[derive(Clone, Copy)]
enum Instr {
    Nop,
    Drop,
    Select,
    Unreachable,
    Return,
    I32Const(i32),
    LocalGet(usize),
    LocalSet(usize),
    LocalTee(usize),
    GlobalGet(usize),
    GlobalSet(usize),
    I32Load(u32),
    I32Store(u32),
    I32Load8U(u32),
    I32Load8S(u32),
    I32Store8(u32),
    Block {
        arity: usize,
        end_pc: usize,
    },
    Loop {
        arity: usize,
        end_pc: usize,
    },
    If {
        arity: usize,
        else_pc: Option<usize>,
        end_pc: usize,
    },
    Else {
        end_pc: usize,
    },
    End,
    Br(usize),
    BrIf(usize),
    Call(isize),
    CallIndirect {
        sig_params: usize,
        sig_result: bool,
    },
    I32Add,
    I32Sub,
    I32Mul,
    I32DivS,
    I32DivU,
    I32RemS,
    I32RemU,
    I32And,
    I32Or,
    I32Xor,
    I32Shl,
    I32ShrS,
    I32ShrU,
    I32Rotl,
    I32Clz,
    I32Popcnt,
    I32Eqz,
    I32Eq,
    I32Ne,
    I32LtS,
    I32LtU,
    I32GtS,
    I32GtU,
    I32LeS,
    I32LeU,
    I32GeS,
    I32GeU,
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
    table: Vec<isize>,
}

fn is_ident(s: &str) -> bool {
    s.len() >= 2 && s.starts_with('$')
}

fn is_ident_expr(e: &SExpr) -> Option<&str> {
    e.as_atom().filter(|s| is_ident(s))
}

fn resolve_index(
    expr: &SExpr,
    name_map: &HashMap<String, usize>,
    count: usize,
    kind: &str,
) -> Result<usize, WasmError> {
    let tok = match expr.as_atom() {
        Some(s) => s,
        None => {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("expected {} index or name", kind),
            ))
        }
    };
    if tok.starts_with('$') {
        match name_map.get(tok) {
            Some(&idx) => Ok(idx),
            None => Err(WasmError::new(
                EXIT_PARSE,
                format!("unknown {}: {}", kind, tok),
            )),
        }
    } else {
        let idx = parse_u32(tok)? as usize;
        if idx >= count {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("{} index out of range: {}", kind, idx),
            ));
        }
        Ok(idx)
    }
}

fn is_result_i32(clause: &[SExpr]) -> bool {
    clause.len() == 2 && clause[0].as_atom() == Some("result") && clause[1].as_atom() == Some("i32")
}

fn parse_module(src: &str) -> Result<Module, WasmError> {
    let tokens = tokenize(src)?;
    let root = parse_sexpr(&tokens)?;

    let mut mem_pages: Option<u32> = None;
    let mut globals_def: Vec<GlobalDef> = Vec::new();
    let mut global_map: HashMap<String, usize> = HashMap::new();
    let mut table_names: Option<Vec<String>> = None;
    let mut raw_funcs: Vec<&[SExpr]> = Vec::new();
    let mut func_map: HashMap<String, usize> = HashMap::new();

    for item_expr in &root[1..] {
        let item = match item_expr.as_list() {
            Some(l) if !l.is_empty() => l,
            _ => return Err(WasmError::new(EXIT_PARSE, "invalid module field")),
        };
        let tag = match item[0].as_atom() {
            Some(t) => t,
            None => return Err(WasmError::new(EXIT_PARSE, "invalid module field")),
        };

        match tag {
            "memory" => {
                if mem_pages.is_some() || item.len() != 2 {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        "invalid or duplicate (memory N)",
                    ));
                }
                let tok = match item[1].as_atom() {
                    Some(t) => t,
                    None => {
                        return Err(WasmError::new(
                            EXIT_PARSE,
                            "invalid or duplicate (memory N)",
                        ))
                    }
                };
                let pages = parse_u32(tok)?;
                if pages > MAX_MEM_PAGES {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("memory pages {} exceeds max {}", pages, MAX_MEM_PAGES),
                    ));
                }
                mem_pages = Some(pages);
            }
            "global" => {
                if item.len() != 4 {
                    return Err(WasmError::new(EXIT_PARSE, "invalid (global ...) form"));
                }
                let gname = match is_ident_expr(&item[1]) {
                    Some(n) => n,
                    None => return Err(WasmError::new(EXIT_PARSE, "invalid (global ...) form")),
                };
                if global_map.contains_key(gname) {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("duplicate global: {}", gname),
                    ));
                }
                let mutable = match &item[2] {
                    SExpr::Atom(s) if s == "i32" => false,
                    SExpr::List(l)
                        if l.len() == 2
                            && l[0].as_atom() == Some("mut")
                            && l[1].as_atom() == Some("i32") =>
                    {
                        true
                    }
                    _ => return Err(WasmError::new(EXIT_PARSE, "invalid global type")),
                };
                let init_val = match item[3].as_list() {
                    Some(l) if l.len() == 2 && l[0].as_atom() == Some("i32.const") => {
                        match l[1].as_atom() {
                            Some(v) => parse_i32(v)?,
                            None => {
                                return Err(WasmError::new(
                                    EXIT_PARSE,
                                    "global initializer must be (i32.const V)",
                                ))
                            }
                        }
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
                let mut names = Vec::new();
                for fn_expr in &item[1..] {
                    match is_ident_expr(fn_expr) {
                        Some(n) => names.push(n.to_string()),
                        None => {
                            return Err(WasmError::new(
                                EXIT_PARSE,
                                "table entry must be function name",
                            ))
                        }
                    }
                }
                table_names = Some(names);
            }
            "func" => {
                if item.len() < 2 {
                    return Err(WasmError::new(EXIT_PARSE, "func must have a $name"));
                }
                let fname = match is_ident_expr(&item[1]) {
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
                raw_funcs.push(item);
            }
            _ => {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    format!("unknown module field: {}", tag),
                ))
            }
        }
    }

    let mut table = Vec::new();
    if let Some(names) = table_names {
        for fn_tok in names {
            if fn_tok == "$host.print" {
                table.push(-1);
            } else if let Some(&idx) = func_map.get(&fn_tok) {
                table.push(idx as isize);
            } else {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    format!("unknown function in table: {}", fn_tok),
                ));
            }
        }
    }

    let mut funcs = Vec::with_capacity(raw_funcs.len());
    for raw in raw_funcs {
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

#[derive(Clone, Copy, PartialEq, Eq)]
enum CtrlKind {
    Func,
    Block,
    Loop,
    If,
}

struct CtrlEntry {
    kind: CtrlKind,
    open_pc: usize,
    else_pc: Option<usize>,
    arity: usize,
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
        let clause = match raw[pos].as_list() {
            Some(l) if !l.is_empty() && l[0].as_atom() == Some("param") => l,
            _ => break,
        };
        if clause.len() == 3
            && is_ident_expr(&clause[1]).is_some()
            && clause[2].as_atom() == Some("i32")
        {
            let pname = clause[1].as_atom().unwrap();
            if local_map.contains_key(pname) {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    format!("duplicate param {} in {}", pname, fname),
                ));
            }
            local_map.insert(pname.to_string(), param_count);
            param_count += 1;
        } else if clause.len() >= 2 && clause[1..].iter().all(|t| t.as_atom() == Some("i32")) {
            param_count += clause.len() - 1;
        } else {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("invalid param clause in {}", fname),
            ));
        }
        pos += 1;
    }

    if pos < raw.len() {
        if let Some(clause) = raw[pos].as_list() {
            if !clause.is_empty() && clause[0].as_atom() == Some("result") {
                if !is_result_i32(clause) {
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
        let clause = match raw[pos].as_list() {
            Some(l) if !l.is_empty() && l[0].as_atom() == Some("local") => l,
            _ => break,
        };
        if clause.len() == 3
            && is_ident_expr(&clause[1]).is_some()
            && clause[2].as_atom() == Some("i32")
        {
            let lname = clause[1].as_atom().unwrap();
            if local_map.contains_key(lname) {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    format!("duplicate local {} in {}", lname, fname),
                ));
            }
            local_map.insert(lname.to_string(), local_count);
            local_count += 1;
        } else if clause.len() >= 2 && clause[1..].iter().all(|t| t.as_atom() == Some("i32")) {
            local_count += clause.len() - 1;
        } else {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("invalid local clause in {}", fname),
            ));
        }
        pos += 1;
    }

    let mut code: Vec<Instr> = Vec::new();
    let mut ctrl: Vec<CtrlEntry> = vec![CtrlEntry {
        kind: CtrlKind::Func,
        open_pc: 0,
        else_pc: None,
        arity: if has_result { 1 } else { 0 },
    }];

    while pos < raw.len() {
        let item = match raw[pos].as_atom() {
            Some(s) => s,
            None => {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    format!("unexpected S-expression in body of {}", fname),
                ))
            }
        };
        pos += 1;

        match item {
            "nop" => code.push(Instr::Nop),
            "drop" => code.push(Instr::Drop),
            "select" => code.push(Instr::Select),
            "unreachable" => code.push(Instr::Unreachable),
            "return" => code.push(Instr::Return),
            "i32.add" => code.push(Instr::I32Add),
            "i32.sub" => code.push(Instr::I32Sub),
            "i32.mul" => code.push(Instr::I32Mul),
            "i32.div_s" => code.push(Instr::I32DivS),
            "i32.div_u" => code.push(Instr::I32DivU),
            "i32.rem_s" => code.push(Instr::I32RemS),
            "i32.rem_u" => code.push(Instr::I32RemU),
            "i32.and" => code.push(Instr::I32And),
            "i32.or" => code.push(Instr::I32Or),
            "i32.xor" => code.push(Instr::I32Xor),
            "i32.shl" => code.push(Instr::I32Shl),
            "i32.shr_s" => code.push(Instr::I32ShrS),
            "i32.shr_u" => code.push(Instr::I32ShrU),
            "i32.rotl" => code.push(Instr::I32Rotl),
            "i32.clz" => code.push(Instr::I32Clz),
            "i32.popcnt" => code.push(Instr::I32Popcnt),
            "i32.eqz" => code.push(Instr::I32Eqz),
            "i32.eq" => code.push(Instr::I32Eq),
            "i32.ne" => code.push(Instr::I32Ne),
            "i32.lt_s" => code.push(Instr::I32LtS),
            "i32.lt_u" => code.push(Instr::I32LtU),
            "i32.gt_s" => code.push(Instr::I32GtS),
            "i32.gt_u" => code.push(Instr::I32GtU),
            "i32.le_s" => code.push(Instr::I32LeS),
            "i32.le_u" => code.push(Instr::I32LeU),
            "i32.ge_s" => code.push(Instr::I32GeS),
            "i32.ge_u" => code.push(Instr::I32GeU),
            "i32.const" => {
                if pos >= raw.len() {
                    return Err(WasmError::new(EXIT_PARSE, "i32.const expects literal"));
                }
                let lit = match raw[pos].as_atom() {
                    Some(s) => s,
                    None => return Err(WasmError::new(EXIT_PARSE, "i32.const expects literal")),
                };
                code.push(Instr::I32Const(parse_i32(lit)?));
                pos += 1;
            }
            "local.get" | "local.set" | "local.tee" => {
                if pos >= raw.len() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("{} expects local index", item),
                    ));
                }
                let idx = resolve_index(&raw[pos], &local_map, local_count, "local")?;
                pos += 1;
                match item {
                    "local.get" => code.push(Instr::LocalGet(idx)),
                    "local.set" => code.push(Instr::LocalSet(idx)),
                    _ => code.push(Instr::LocalTee(idx)),
                }
            }
            "global.get" | "global.set" => {
                if pos >= raw.len() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("{} expects global index", item),
                    ));
                }
                let idx = resolve_index(&raw[pos], global_map, globals_def.len(), "global")?;
                pos += 1;
                if item == "global.set" && !globals_def[idx].mutable {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("cannot mutate immutable global {}", globals_def[idx].name),
                    ));
                }
                if item == "global.get" {
                    code.push(Instr::GlobalGet(idx));
                } else {
                    code.push(Instr::GlobalSet(idx));
                }
            }
            "i32.load" | "i32.store" | "i32.load8_u" | "i32.load8_s" | "i32.store8" => {
                let mut offset = 0u32;
                if pos < raw.len() {
                    if let Some(s) = raw[pos].as_atom() {
                        if let Some(rest) = s.strip_prefix("offset=") {
                            offset = parse_u32(rest)?;
                            pos += 1;
                        }
                    }
                }
                match item {
                    "i32.load" => code.push(Instr::I32Load(offset)),
                    "i32.store" => code.push(Instr::I32Store(offset)),
                    "i32.load8_u" => code.push(Instr::I32Load8U(offset)),
                    "i32.load8_s" => code.push(Instr::I32Load8S(offset)),
                    _ => code.push(Instr::I32Store8(offset)),
                }
            }
            "block" | "loop" | "if" => {
                let mut arity = 0usize;
                if pos < raw.len() {
                    if let Some(clause) = raw[pos].as_list() {
                        if !clause.is_empty() && clause[0].as_atom() == Some("result") {
                            if !is_result_i32(clause) {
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
                let kind = match item {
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
                ctrl.push(CtrlEntry {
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
                code[entry.open_pc] = match entry.kind {
                    CtrlKind::Block => Instr::Block {
                        arity: entry.arity,
                        end_pc,
                    },
                    CtrlKind::Loop => Instr::Loop {
                        arity: entry.arity,
                        end_pc,
                    },
                    CtrlKind::If => Instr::If {
                        arity: entry.arity,
                        else_pc: entry.else_pc,
                        end_pc,
                    },
                    CtrlKind::Func => unreachable!(),
                };
                if let Some(epc) = entry.else_pc {
                    code[epc] = Instr::Else { end_pc };
                }
            }
            "br" | "br_if" => {
                if pos >= raw.len() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("{} expects depth", item),
                    ));
                }
                let tok = match raw[pos].as_atom() {
                    Some(s) => s,
                    None => {
                        return Err(WasmError::new(
                            EXIT_PARSE,
                            format!("{} expects depth", item),
                        ))
                    }
                };
                let depth = parse_u32(tok)? as usize;
                pos += 1;
                if depth >= ctrl.len() {
                    return Err(WasmError::new(
                        EXIT_PARSE,
                        format!("{} depth {} out of range in {}", item, depth, fname),
                    ));
                }
                if item == "br" {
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
                    code.push(Instr::Call(-1));
                } else if let Some(&idx) = func_map.get(target_tok) {
                    code.push(Instr::Call(idx as isize));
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
                    let cl = match raw[pos].as_list() {
                        Some(l) if !l.is_empty() && l[0].as_atom() == Some("param") => l,
                        _ => break,
                    };
                    if cl.len() == 3
                        && is_ident_expr(&cl[1]).is_some()
                        && cl[2].as_atom() == Some("i32")
                    {
                        sig_params += 1;
                    } else if cl.len() >= 2 && cl[1..].iter().all(|t| t.as_atom() == Some("i32")) {
                        sig_params += cl.len() - 1;
                    } else {
                        return Err(WasmError::new(
                            EXIT_PARSE,
                            format!("invalid call_indirect param in {}", fname),
                        ));
                    }
                    pos += 1;
                }
                if pos < raw.len() {
                    if let Some(clause) = raw[pos].as_list() {
                        if !clause.is_empty() && clause[0].as_atom() == Some("result") {
                            if !is_result_i32(clause) {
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
                    format!("unknown instruction {:?} in {}", item, fname),
                ))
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

struct Label {
    kind: CtrlKind,
    start_pc: usize,
    end_pc: usize,
    stack_height: usize,
    arity: usize,
}

struct Frame {
    func_idx: usize,
    pc: usize,
    locals: Vec<i32>,
    labels: Vec<Label>,
}

fn push_val(stack: &mut Vec<i32>, v: i32) -> Result<(), WasmError> {
    if stack.len() >= MAX_STACK_SIZE {
        return Err(WasmError::new(EXIT_STACK_OVERFLOW, "value stack overflow"));
    }
    stack.push(v);
    Ok(())
}

fn pop_val(stack: &mut Vec<i32>) -> Result<i32, WasmError> {
    match stack.pop() {
        Some(v) => Ok(v),
        None => Err(WasmError::new(EXIT_MEM_OR_UNREACH, "value stack underflow")),
    }
}

fn make_frame(module: &Module, fidx: usize, args: &[i32], stack_len: usize) -> Frame {
    let fn_def = &module.funcs[fidx];
    let mut locals = vec![0i32; fn_def.local_count];
    for (i, &a) in args.iter().enumerate() {
        locals[i] = a;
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
        locals,
        labels: vec![root_lbl],
    }
}

fn do_branch(frame: &mut Frame, stack: &mut Vec<i32>, depth: usize) -> Result<bool, WasmError> {
    if depth >= frame.labels.len() {
        return Err(WasmError::new(
            EXIT_MEM_OR_UNREACH,
            "invalid branch depth at runtime",
        ));
    }
    let target_idx = frame.labels.len() - 1 - depth;
    let target_kind = frame.labels[target_idx].kind;
    let target_start_pc = frame.labels[target_idx].start_pc;
    let target_end_pc = frame.labels[target_idx].end_pc;
    let target_stack_height = frame.labels[target_idx].stack_height;
    let target_arity = frame.labels[target_idx].arity;

    if target_kind == CtrlKind::Loop {
        frame.labels.truncate(target_idx + 1);
        stack.truncate(target_stack_height);
        frame.pc = target_start_pc;
        return Ok(false);
    }

    let keep = if target_arity == 1 {
        Some(pop_val(stack)?)
    } else {
        None
    };

    if stack.len() < target_stack_height {
        return Err(WasmError::new(
            EXIT_MEM_OR_UNREACH,
            "stack underflow on branch unwind",
        ));
    }
    stack.truncate(target_stack_height);
    if let Some(v) = keep {
        push_val(stack, v)?;
    }
    frame.labels.truncate(target_idx);
    if target_kind == CtrlKind::Func {
        return Ok(true);
    }
    frame.pc = target_end_pc + 1;
    Ok(false)
}

fn invoke(
    module: &Module,
    target_idx: isize,
    frames: &mut Vec<Frame>,
    stack: &mut Vec<i32>,
    prints: &mut Vec<i32>,
) -> Result<(), WasmError> {
    if target_idx == -1 {
        prints.push(pop_val(stack)?);
        return Ok(());
    }
    if frames.len() >= MAX_CALL_DEPTH {
        return Err(WasmError::new(EXIT_STACK_OVERFLOW, "call stack overflow"));
    }
    let fidx = target_idx as usize;
    let callee = &module.funcs[fidx];
    let mut args = vec![0i32; callee.param_count];
    for i in (0..callee.param_count).rev() {
        args[i] = pop_val(stack)?;
    }
    let frame = make_frame(module, fidx, &args, stack.len());
    frames.push(frame);
    Ok(())
}

fn execute(
    module: &Module,
    entry_name: &str,
    entry_args: &[i32],
    mut fuel: u64,
) -> Result<(Vec<i32>, Option<i32>), WasmError> {
    let norm_entry = if entry_name.starts_with('$') {
        entry_name.to_string()
    } else {
        format!("${}", entry_name)
    };

    let entry_idx = match module.func_map.get(&norm_entry) {
        Some(&idx) => idx,
        None => {
            return Err(WasmError::new(
                EXIT_PARSE,
                format!("entry function not found: {}", norm_entry),
            ))
        }
    };
    let entry_fn = &module.funcs[entry_idx];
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

    let mut mem = vec![0u8; (module.memory_pages as usize) * PAGE_SIZE];
    let mut globals_val: Vec<i32> = module.globals_def.iter().map(|g| g.init).collect();
    let mut stack: Vec<i32> = Vec::new();
    let mut prints: Vec<i32> = Vec::new();
    let mut frames: Vec<Frame> = vec![make_frame(module, entry_idx, entry_args, 0)];

    while !frames.is_empty() {
        let frame_idx = frames.len() - 1;
        let fidx = frames[frame_idx].func_idx;
        let pc = frames[frame_idx].pc;
        let code_len = module.funcs[fidx].code.len();

        if pc >= code_len {
            let root_arity = frames[frame_idx].labels[0].arity;
            let root_stack_height = frames[frame_idx].labels[0].stack_height;
            let keep_ret = if root_arity == 1 {
                Some(pop_val(&mut stack)?)
            } else {
                None
            };
            if stack.len() < root_stack_height {
                return Err(WasmError::new(
                    EXIT_MEM_OR_UNREACH,
                    "stack underflow on return",
                ));
            }
            stack.truncate(root_stack_height);
            if let Some(v) = keep_ret {
                push_val(&mut stack, v)?;
            }
            frames.pop();
            continue;
        }

        if fuel == 0 {
            return Err(WasmError::new(EXIT_FUEL, "fuel exhausted"));
        }
        fuel -= 1;

        let ins = module.funcs[fidx].code[pc];
        frames[frame_idx].pc += 1;

        match ins {
            Instr::Nop => {}
            Instr::Unreachable => {
                return Err(WasmError::new(EXIT_MEM_OR_UNREACH, "unreachable executed"));
            }
            Instr::I32Const(v) => push_val(&mut stack, v)?,
            Instr::Drop => {
                pop_val(&mut stack)?;
            }
            Instr::Select => {
                let c = pop_val(&mut stack)?;
                let v2 = pop_val(&mut stack)?;
                let v1 = pop_val(&mut stack)?;
                push_val(&mut stack, if c != 0 { v1 } else { v2 })?;
            }
            Instr::LocalGet(idx) => {
                let v = frames[frame_idx].locals[idx];
                push_val(&mut stack, v)?;
            }
            Instr::LocalSet(idx) => {
                let v = pop_val(&mut stack)?;
                frames[frame_idx].locals[idx] = v;
            }
            Instr::LocalTee(idx) => {
                let v = pop_val(&mut stack)?;
                frames[frame_idx].locals[idx] = v;
                push_val(&mut stack, v)?;
            }
            Instr::GlobalGet(idx) => {
                push_val(&mut stack, globals_val[idx])?;
            }
            Instr::GlobalSet(idx) => {
                globals_val[idx] = pop_val(&mut stack)?;
            }
            Instr::Block { arity, end_pc } => {
                let start_pc = frames[frame_idx].pc;
                frames[frame_idx].labels.push(Label {
                    kind: CtrlKind::Block,
                    start_pc,
                    end_pc,
                    stack_height: stack.len(),
                    arity,
                });
            }
            Instr::Loop { arity, end_pc } => {
                let start_pc = frames[frame_idx].pc;
                frames[frame_idx].labels.push(Label {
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
                let cond = pop_val(&mut stack)?;
                if cond != 0 {
                    let start_pc = frames[frame_idx].pc;
                    frames[frame_idx].labels.push(Label {
                        kind: CtrlKind::If,
                        start_pc,
                        end_pc,
                        stack_height: stack.len(),
                        arity,
                    });
                } else if let Some(epc) = else_pc {
                    frames[frame_idx].labels.push(Label {
                        kind: CtrlKind::If,
                        start_pc: epc + 1,
                        end_pc,
                        stack_height: stack.len(),
                        arity,
                    });
                    frames[frame_idx].pc = epc + 1;
                } else {
                    frames[frame_idx].pc = end_pc + 1;
                }
            }
            Instr::Else { end_pc } => {
                frames[frame_idx].labels.pop();
                frames[frame_idx].pc = end_pc + 1;
            }
            Instr::End => {
                frames[frame_idx].labels.pop();
            }
            Instr::Br(depth) => {
                if do_branch(&mut frames[frame_idx], &mut stack, depth)? {
                    frames.pop();
                }
            }
            Instr::BrIf(depth) => {
                let cond = pop_val(&mut stack)?;
                if cond != 0 && do_branch(&mut frames[frame_idx], &mut stack, depth)? {
                    frames.pop();
                }
            }
            Instr::Return => {
                let depth = frames[frame_idx].labels.len() - 1;
                do_branch(&mut frames[frame_idx], &mut stack, depth)?;
                frames.pop();
            }
            Instr::Call(target_idx) => {
                invoke(module, target_idx, &mut frames, &mut stack, &mut prints)?;
            }
            Instr::CallIndirect {
                sig_params,
                sig_result,
            } => {
                let idx = pop_val(&mut stack)?;
                if idx < 0 || (idx as usize) >= module.table.len() {
                    return Err(WasmError::new(
                        EXIT_INDIRECT_TRAP,
                        format!("call_indirect index out of bounds: {}", idx),
                    ));
                }
                let target_idx = module.table[idx as usize];
                let (t_params, t_result) = if target_idx == -1 {
                    (1, false)
                } else {
                    let tfn = &module.funcs[target_idx as usize];
                    (tfn.param_count, tfn.has_result)
                };
                if t_params != sig_params || t_result != sig_result {
                    return Err(WasmError::new(
                        EXIT_INDIRECT_TRAP,
                        "call_indirect signature mismatch",
                    ));
                }
                invoke(module, target_idx, &mut frames, &mut stack, &mut prints)?;
            }
            Instr::I32Eqz => {
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, if a == 0 { 1 } else { 0 })?;
            }
            Instr::I32Clz => {
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, (a as u32).leading_zeros() as i32)?;
            }
            Instr::I32Popcnt => {
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, (a as u32).count_ones() as i32)?;
            }
            Instr::I32Load(offset) => {
                let addr = pop_val(&mut stack)?;
                let ea = (addr as u32 as u64) + (offset as u64);
                if ea + 4 > mem.len() as u64 {
                    return Err(WasmError::new(
                        EXIT_MEM_OR_UNREACH,
                        format!("memory load OOB at {}", ea),
                    ));
                }
                let i = ea as usize;
                let v = i32::from_le_bytes([mem[i], mem[i + 1], mem[i + 2], mem[i + 3]]);
                push_val(&mut stack, v)?;
            }
            Instr::I32Load8U(offset) => {
                let addr = pop_val(&mut stack)?;
                let ea = (addr as u32 as u64) + (offset as u64);
                if ea + 1 > mem.len() as u64 {
                    return Err(WasmError::new(
                        EXIT_MEM_OR_UNREACH,
                        format!("memory load OOB at {}", ea),
                    ));
                }
                push_val(&mut stack, mem[ea as usize] as i32)?;
            }
            Instr::I32Load8S(offset) => {
                let addr = pop_val(&mut stack)?;
                let ea = (addr as u32 as u64) + (offset as u64);
                if ea + 1 > mem.len() as u64 {
                    return Err(WasmError::new(
                        EXIT_MEM_OR_UNREACH,
                        format!("memory load OOB at {}", ea),
                    ));
                }
                push_val(&mut stack, (mem[ea as usize] as i8) as i32)?;
            }
            Instr::I32Store(offset) => {
                let val = pop_val(&mut stack)?;
                let addr = pop_val(&mut stack)?;
                let ea = (addr as u32 as u64) + (offset as u64);
                if ea + 4 > mem.len() as u64 {
                    return Err(WasmError::new(
                        EXIT_MEM_OR_UNREACH,
                        format!("memory store OOB at {}", ea),
                    ));
                }
                let i = ea as usize;
                mem[i..i + 4].copy_from_slice(&val.to_le_bytes());
            }
            Instr::I32Store8(offset) => {
                let val = pop_val(&mut stack)?;
                let addr = pop_val(&mut stack)?;
                let ea = (addr as u32 as u64) + (offset as u64);
                if ea + 1 > mem.len() as u64 {
                    return Err(WasmError::new(
                        EXIT_MEM_OR_UNREACH,
                        format!("memory store OOB at {}", ea),
                    ));
                }
                mem[ea as usize] = (val & 0xFF) as u8;
            }
            Instr::I32Add => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, a.wrapping_add(b))?;
            }
            Instr::I32Sub => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, a.wrapping_sub(b))?;
            }
            Instr::I32Mul => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, a.wrapping_mul(b))?;
            }
            Instr::I32DivS => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                if b == 0 || (a == i32::MIN && b == -1) {
                    return Err(WasmError::new(EXIT_ARITH_TRAP, "i32.div_s trap"));
                }
                push_val(&mut stack, a.wrapping_div(b))?;
            }
            Instr::I32DivU => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                let ub = b as u32;
                if ub == 0 {
                    return Err(WasmError::new(EXIT_ARITH_TRAP, "i32.div_u division by zero"));
                }
                push_val(&mut stack, ((a as u32) / ub) as i32)?;
            }
            Instr::I32RemS => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                if b == 0 {
                    return Err(WasmError::new(EXIT_ARITH_TRAP, "i32.rem_s division by zero"));
                }
                if a == i32::MIN && b == -1 {
                    push_val(&mut stack, 0)?;
                } else {
                    push_val(&mut stack, a.wrapping_rem(b))?;
                }
            }
            Instr::I32RemU => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                let ub = b as u32;
                if ub == 0 {
                    return Err(WasmError::new(EXIT_ARITH_TRAP, "i32.rem_u division by zero"));
                }
                push_val(&mut stack, ((a as u32) % ub) as i32)?;
            }
            Instr::I32And => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, a & b)?;
            }
            Instr::I32Or => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, a | b)?;
            }
            Instr::I32Xor => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, a ^ b)?;
            }
            Instr::I32Shl => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, a.wrapping_shl((b as u32) & 31))?;
            }
            Instr::I32ShrS => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, a.wrapping_shr((b as u32) & 31))?;
            }
            Instr::I32ShrU => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, ((a as u32).wrapping_shr((b as u32) & 31)) as i32)?;
            }
            Instr::I32Rotl => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, ((a as u32).rotate_left((b as u32) & 31)) as i32)?;
            }
            Instr::I32Eq => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, if a == b { 1 } else { 0 })?;
            }
            Instr::I32Ne => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, if a != b { 1 } else { 0 })?;
            }
            Instr::I32LtS => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, if a < b { 1 } else { 0 })?;
            }
            Instr::I32LtU => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, if (a as u32) < (b as u32) { 1 } else { 0 })?;
            }
            Instr::I32GtS => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, if a > b { 1 } else { 0 })?;
            }
            Instr::I32GtU => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, if (a as u32) > (b as u32) { 1 } else { 0 })?;
            }
            Instr::I32LeS => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, if a <= b { 1 } else { 0 })?;
            }
            Instr::I32LeU => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, if (a as u32) <= (b as u32) { 1 } else { 0 })?;
            }
            Instr::I32GeS => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, if a >= b { 1 } else { 0 })?;
            }
            Instr::I32GeU => {
                let b = pop_val(&mut stack)?;
                let a = pop_val(&mut stack)?;
                push_val(&mut stack, if (a as u32) >= (b as u32) { 1 } else { 0 })?;
            }
        }
    }

    let ret_val = if entry_fn.has_result {
        stack.last().copied()
    } else {
        None
    };
    Ok((prints, ret_val))
}

fn parse_cli(argv: &[String]) -> Result<(String, Vec<i32>, u64), WasmError> {
    let mut entry = "main".to_string();
    let mut args_list: Vec<i32> = Vec::new();
    let mut fuel = DEFAULT_FUEL;
    let mut i = 0;

    while i < argv.len() {
        match argv[i].as_str() {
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
                args_list.clear();
                if !raw_args.is_empty() {
                    for part in raw_args.split(',') {
                        args_list.push(parse_i32(part.trim())?);
                    }
                }
                i += 2;
            }
            "--fuel" => {
                if i + 1 >= argv.len() {
                    return Err(WasmError::new(EXIT_PARSE, "--fuel requires an integer"));
                }
                let val: i64 = argv[i + 1].parse().map_err(|_| {
                    WasmError::new(EXIT_PARSE, format!("invalid --fuel value: {}", argv[i + 1]))
                })?;
                if val < 1 {
                    return Err(WasmError::new(EXIT_PARSE, "--fuel must be >= 1"));
                }
                fuel = val as u64;
                i += 2;
            }
            flag => {
                return Err(WasmError::new(
                    EXIT_PARSE,
                    format!("unknown CLI flag: {}", flag),
                ));
            }
        }
    }

    Ok((entry, args_list, fuel))
}

fn run() -> Result<(Vec<i32>, Option<i32>), WasmError> {
    let argv: Vec<String> = env::args().skip(1).collect();
    let (entry, args_list, fuel) = parse_cli(&argv)?;
    let mut src = String::new();
    io::stdin()
        .read_to_string(&mut src)
        .map_err(|e| WasmError::new(EXIT_PARSE, format!("failed to read stdin: {}", e)))?;
    let module = parse_module(&src)?;
    execute(&module, &entry, &args_list, fuel)
}

fn main() {
    match run() {
        Ok((prints, ret_val)) => {
            let stdout = io::stdout();
            let mut out = io::BufWriter::new(stdout.lock());
            for v in prints {
                let _ = writeln!(out, "{}", v);
            }
            match ret_val {
                Some(v) => {
                    let _ = writeln!(out, "{}", v);
                }
                None => {
                    let _ = writeln!(out);
                }
            }
            let _ = out.flush();
        }
        Err(err) => {
            eprintln!("error: {}", err.msg);
            process::exit(err.code);
        }
    }
}
