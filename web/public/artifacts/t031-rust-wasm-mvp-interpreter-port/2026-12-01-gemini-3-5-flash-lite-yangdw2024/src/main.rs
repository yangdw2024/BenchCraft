use std::io::{self, Read};
use std::process;

const PAGE_SIZE: usize = 65536;
const MAX_MEM_PAGES: usize = 16;
const MAX_CALL_DEPTH: usize = 64;
const MAX_STACK_SIZE: usize = 4096;
const DEFAULT_FUEL: i64 = 1_000_000;

const EXIT_PARSE: i32 = 2;
const EXIT_STACK_OVERFLOW: i32 = 5;
const EXIT_FUEL: i32 = 6;
const EXIT_INDIRECT_TRAP: i32 = 7;
const EXIT_ARITH_TRAP: i32 = 8;
const EXIT_MEM_OR_UNREACH: i32 = 9;

#[derive(Debug)]
struct WasmError {
    code: i32,
    msg: String,
}

type Result<T> = std::result::Result<T, WasmError>;

fn to_u32(v: i32) -> u32 {
    v as u32
}

fn to_i32(v: u32) -> i32 {
    v as i32
}

fn parse_i32(tok: &str) -> Result<i32> {
    if tok.is_empty() {
        return Err(WasmError { code: EXIT_PARSE, msg: "empty integer literal".into() });
    }
    let val: i64 = if tok.starts_with("+0x") || tok.starts_with("+0X") {
        i64::from_str_radix(&tok[3:], 16)
    } else if tok.starts_with("-0x") || tok.starts_with("-0X") {
        match i64::from_str_radix(&tok[3:], 16) {
            Ok(v) => Ok(-v),
            Err(e) => Err(e),
        }
    } else if tok.starts_with("0x") || tok.starts_with("0X") {
        i64::from_str_radix(&tok[2:], 16)
    } else if tok.starts_with('+') {
        tok[1:].parse::<i64>()
    } else {
        tok.parse::<i64>()
    }.map_err(|_| WasmError { code: EXIT_PARSE, msg: format!("invalid i32 literal: {}", tok) })?;

    if val < -2147483648 || val > 4294967295 {
        return Err(WasmError { code: EXIT_PARSE, msg: format!("i32 literal out of range: {}", tok) });
    }
    Ok(val as i32)
}

fn parse_u32(tok: &str) -> Result<u32> {
    let val: i64 = if tok.starts_with("0x") || tok.starts_with("0X") {
        i64::from_str_radix(&tok[2:], 16)
    } else {
        tok.parse::<i64>()
    }.map_err(|_| WasmError { code: EXIT_PARSE, msg: format!("invalid unsigned integer: {}", tok) })?;

    if val < 0 || val > 0xFFFFFFFF {
        return Err(WasmError { code: EXIT_PARSE, msg: format!("u32 literal out of range: {}", tok) });
    }
    Ok(val as u32)
}

#[derive(Clone)]
enum SExpr {
    Atom(String),
    List(Vec<SExpr>),
}

fn tokenize(src: &str) -> Result<Vec<String>> {
    let bytes = src.as_bytes();
    let mut tokens = Vec::new();
    let mut i = 0;
    let n = bytes.len();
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
            let mut depth = 1;
            i += 2;
            while i < n && depth > 0 {
                if i + 1 < n && bytes[i] == b'(' && bytes[i + 1] == b';' {
                    depth += 1;
                    i += 2;
                } else if i + 1 < n && bytes[i] == b';' && bytes[i + 1] == b')' {
                    depth -= 1;
                    i += 2;
                } else {
                    i += 1;
                }
            }
            if depth != 0 {
                return Err(WasmError { code: EXIT_PARSE, msg: "unterminated block comment".into() });
            }
        } else if ch == b'(' || ch == b')' {
            tokens.push((ch as char).to_string());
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

fn parse_sexpr(tokens: &[String]) -> Result<SExpr> {
    let mut pos = 0;
    fn parse_one(tokens: &[String], pos: &mut usize) -> Result<SExpr> {
        if *pos >= tokens.len() {
            return Err(WasmError { code: EXIT_PARSE, msg: "unexpected end of input".into() });
        }
        let tok = &tokens[*pos];
        if tok == "(" {
            *pos += 1;
            let mut list = Vec::new();
            while *pos < tokens.len() && tokens[*pos] != ")" {
                list.push(parse_one(tokens, pos)?);
            }
            if *pos >= tokens.len() {
                return Err(WasmError { code: EXIT_PARSE, msg: "missing closing ')'".into() });
            }
            *pos += 1;
            Ok(SExpr::List(list))
        } else if tok == ")" {
            Err(WasmError { code: EXIT_PARSE, msg: "unexpected ')'".into() })
        } else {
            *pos += 1;
            Ok(SExpr::Atom(tok.clone()))
        }
    }

    let root = parse_one(tokens, &mut pos)?;
    if pos != tokens.len() {
        return Err(WasmError { code: EXIT_PARSE, msg: format!("unexpected trailing token: {}", tokens[pos]) });
    }
    match &root {
        SExpr::List(lst) if !lst.is_empty() => {
            if let SExpr::Atom(ref s) = lst[0] {
                if s == "module" {
                    return Ok(root);
                }
            }
        }
        _ => {}
    }
    Err(WasmError { code: EXIT_PARSE, msg: "top-level form must be (module ...)".into() })
}

#[derive(Clone)]
struct GlobalDef {
    name: String,
    mutable: bool,
    init: i32,
}

#[derive(Clone)]
enum Instruction {
    Simple(String),
    Const(i32),
    LocalGet(usize),
    LocalSet(usize),
    LocalTee(usize),
    GlobalGet(usize),
    GlobalSet(usize),
    MemOp(String, u32),
    Block(usize, i32, i32, usize), // (op_type, arity, else_pc, end_pc) -> 0: block, 1: loop, 2: if
    Else(usize),
    End,
    Br(usize),
    BrIf(usize),
    Call(i32),
    CallIndirect(usize, bool),
}

#[derive(Clone)]
struct FuncDef {
    name: String,
    param_count: usize,
    has_result: bool,
    local_count: usize,
    code: Vec<Instruction>,
}

#[derive(Clone)]
struct Module {
    memory_pages: usize,
    globals_def: Vec<GlobalDef>,
    funcs: Vec<FuncDef>,
    func_map: std::collections::HashMap<String, usize>,
    table: Vec<i32>,
}

fn is_ident(x: &str) -> bool {
    x.len() >= 2 && x.starts_with('$')
}

fn resolve_index(tok: &str, name_map: &std::collections::HashMap<String, usize>, count: usize, kind: &str) -> Result<usize> {
    if tok.starts_with('$') {
        match name_map.get(tok) {
            Some(&idx) => Ok(idx),
            None => Err(WasmError { code: EXIT_PARSE, msg: format!("unknown {}: {}", kind, tok) }),
        }
    } else {
        let idx = parse_u32(tok)? as usize;
        if idx >= count {
            return Err(WasmError { code: EXIT_PARSE, msg: format!("{} index out of range: {}", kind, idx) });
        }
        Ok(idx)
    }
}

fn parse_module(src: &str) -> Result<Module> {
    let root = parse_sexpr(&tokenize(src)?)?;
    let lst = match root {
        SExpr::List(l) => l,
        _ => unreachable!(),
    };

    let mut mem_pages: Option<usize> = None;
    let mut globals_def = Vec::new();
    let mut global_map = std::collections::HashMap::new();
    let mut table_names: Option<Vec<String>> = None;
    let mut raw_funcs = Vec::new();
    let mut func_map = std::collections::HashMap::new();

    for item in &lst[1:] {
        let sub = match item {
            SExpr::List(l) if !l.is_empty() => l,
            _ => return Err(WasmError { code: EXIT_PARSE, msg: "invalid module field".into() }),
        };
        let tag = match &sub[0] {
            SExpr::Atom(s) => s,
            _ => return Err(WasmError { code: EXIT_PARSE, msg: "invalid module field".into() }),
        };

        if tag == "memory" {
            if mem_pages.is_some() || sub.len() != 2 {
                return Err(WasmError { code: EXIT_PARSE, msg: "invalid or duplicate (memory N)".into() });
            }
            let p_str = match &sub[1] {
                SExpr::Atom(s) => s,
                _ => return Err(WasmError { code: EXIT_PARSE, msg: "invalid (memory N)".into() }),
            };
            let pages = parse_u32(p_str)? as usize;
            if pages > MAX_MEM_PAGES {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("memory pages {} exceeds max {}", pages, MAX_MEM_PAGES) });
            }
            mem_pages = Some(pages);
        } else if tag == "global" {
            if sub.len() != 4 {
                return Err(WasmError { code: EXIT_PARSE, msg: "invalid (global ...) form".into() });
            }
            let gname = match &sub[1] {
                SExpr::Atom(s) if is_ident(s) => s.clone(),
                _ => return Err(WasmError { code: EXIT_PARSE, msg: "invalid global name".into() }),
            };
            if global_map.contains_key(&gname) {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("duplicate global: {}", gname) });
            }
            let mutable = match &sub[2] {
                SExpr::Atom(s) if s == "i32" => false,
                SExpr::List(l) if l.len() == 2 => {
                    if let (SExpr::Atom(a), SExpr::Atom(b)) = (&l[0], &l[1]) {
                        if a == "mut" && b == "i32" {
                            true
                        } else {
                            return Err(WasmError { code: EXIT_PARSE, msg: "invalid global type".into() });
                        }
                    } else {
                        return Err(WasmError { code: EXIT_PARSE, msg: "invalid global type".into() });
                    }
                }
                _ => return Err(WasmError { code: EXIT_PARSE, msg: "invalid global type".into() }),
            };
            let init_expr = match &sub[3] {
                SExpr::List(l) => l,
                _ => return Err(WasmError { code: EXIT_PARSE, msg: "global initializer must be (i32.const V)".into() }),
            };
            if init_expr.len() != 2 {
                return Err(WasmError { code: EXIT_PARSE, msg: "global initializer must be (i32.const V)".into() });
            }
            let op_name = match &init_expr[0] {
                SExpr::Atom(s) => s,
                _ => return Err(WasmError { code: EXIT_PARSE, msg: "global initializer must be (i32.const V)".into() });
            };
            let val_str = match &init_expr[1] {
                SExpr::Atom(s) => s,
                _ => return Err(WasmError { code: EXIT_PARSE, msg: "global initializer must be (i32.const V)".into() });
            };
            if op_name != "i32.const" {
                return Err(WasmError { code: EXIT_PARSE, msg: "global initializer must be (i32.const V)".into() });
            }
            let init_val = parse_i32(val_str)?;
            global_map.insert(gname.clone(), globals_def.len());
            globals_def.push(GlobalDef { name: gname, mutable, init: init_val });
        } else if tag == "table" {
            if table_names.is_some() {
                return Err(WasmError { code: EXIT_PARSE, msg: "duplicate (table ...) declaration".into() });
            }
            let mut t_names = Vec::new();
            for fn_tok in &sub[1:] {
                let s = match fn_tok {
                    SExpr::Atom(st) if is_ident(st) => st.clone(),
                    _ => return Err(WasmError { code: EXIT_PARSE, msg: "table entry must be function name".into() }),
                };
                t_names.push(s);
            }
            table_names = Some(t_names);
        } else if tag == "func" {
            if sub.len() < 2 {
                return Err(WasmError { code: EXIT_PARSE, msg: "func must have a $name".into() });
            }
            let fname = match &sub[1] {
                SExpr::Atom(s) if is_ident(s) => s.clone(),
                _ => return Err(WasmError { code: EXIT_PARSE, msg: "func must have a $name".into() }),
            };
            if fname == "$host.print" || func_map.contains_key(&fname) {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("invalid or duplicate func name: {}", fname) });
            }
            func_map.insert(fname.clone(), raw_funcs.len());
            raw_funcs.push(sub.clone());
        } else {
            return Err(WasmError { code: EXIT_PARSE, msg: format!("unknown module field: {}", tag) });
        }
    }

    let mut table = Vec::new();
    if let Some(t_names) = table_names {
        for fn_tok in t_names {
            if fn_tok == "$host.print" {
                table.push(-1);
            } else if let Some(&idx) = func_map.get(&fn_tok) {
                table.push(idx as i32);
            } else {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("unknown function in table: {}", fn_tok) });
            }
        }
    }

    let mut funcs = Vec::new();
    for raw in raw_funcs {
        funcs.push(compile_func(&raw, &func_map, &globals_def, &global_map)?);
    }
    Ok(Module {
        memory_pages: mem_pages.unwrap_or(0),
        globals_def,
        funcs,
        func_map,
        table,
    })
}

fn compile_func(
    raw: &[SExpr],
    func_map: &std::collections::HashMap<String, usize>,
    globals_def: &[GlobalDef],
    global_map: &std::collections::HashMap<String, usize>,
) -> Result<FuncDef> {
    let fname = match &raw[1] {
        SExpr::Atom(s) => s.clone(),
        _ => return Err(WasmError { code: EXIT_PARSE, msg: "expected function name".into() }),
    };
    let mut pos = 2;
    let mut local_map = std::collections::HashMap::new();
    let mut param_count = 0;
    let mut has_result = false;

    while pos < raw.len() {
        if let SExpr::List(clause) = &raw[pos] {
            if !clause.is_empty() {
                if let SExpr::Atom(ref tag) = clause[0] {
                    if tag == "param" {
                        if clause.len() == 3 {
                            if let (SExpr::Atom(name), SExpr::Atom(typ)) = (&clause[1], &clause[2]) {
                                if is_ident(name) && typ == "i32" {
                                    if local_map.contains_key(name) {
                                        return Err(WasmError { code: EXIT_PARSE, msg: format!("duplicate param {} in {}", name, fname) });
                                    }
                                    local_map.insert(name.clone(), param_count);
                                    param_count += 1;
                                    pos += 1;
                                    continue;
                                }
                            }
                        }
                        if clause.len() >= 2 && clause[1..].iter().all(|t| match t { SExpr::Atom(s) => s == "i32", _ => false }) {
                            param_count += clause.len() - 1;
                            pos += 1;
                            continue;
                        }
                        return Err(WasmError { code: EXIT_PARSE, msg: format!("invalid param clause in {}", fname) });
                    }
                }
            }
        }
        break;
    }

    if pos < raw.len() {
        if let SExpr::List(clause) = &raw[pos] {
            if clause.len() == 2 {
                if let (SExpr::Atom(a), SExpr::Atom(b)) = (&clause[0], &clause[1]) {
                    if a == "result" && b == "i32" {
                        has_result = true;
                        pos += 1;
                    }
                }
            }
        }
    }

    let mut local_count = param_count;
    while pos < raw.len() {
        if let SExpr::List(clause) = &raw[pos] {
            if !clause.is_empty() {
                if let SExpr::Atom(ref tag) = clause[0] {
                    if tag == "local" {
                        if clause.len() == 3 {
                            if let (SExpr::Atom(name), SExpr::Atom(typ)) = (&clause[1], &clause[2]) {
                                if is_ident(name) && typ == "i32" {
                                    if local_map.contains_key(name) {
                                        return Err(WasmError { code: EXIT_PARSE, msg: format!("duplicate local {} in {}", name, fname) });
                                    }
                                    local_map.insert(name.clone(), local_count);
                                    local_count += 1;
                                    pos += 1;
                                    continue;
                                }
                            }
                        }
                        if clause.len() >= 2 && clause[1..].iter().all(|t| match t { SExpr::Atom(s) => s == "i32", _ => false }) {
                            local_count += clause.len() - 1;
                            pos += 1;
                            continue;
                        }
                        return Err(WasmError { code: EXIT_PARSE, msg: format!("invalid local clause in {}", fname) });
                    }
                }
            }
        }
        break;
    }

    let mut code = Vec::new();
    let mut ctrl: Vec<(String, usize, Option<usize>, usize)> = vec![("func".into(), 0, None, if has_result { 1 } else { 0 })];

    let simple_ops = [
        "nop", "drop", "select", "unreachable", "return",
        "i32.add", "i32.sub", "i32.mul", "i32.div_s", "i32.div_u",
        "i32.rem_s", "i32.rem_u", "i32.and", "i32.or", "i32.xor",
        "i32.shl", "i32.shr_s", "i32.shr_u", "i32.rotl",
        "i32.clz", "i32.popcnt", "i32.eqz",
        "i32.eq", "i32.ne", "i32.lt_s", "i32.lt_u",
        "i32.gt_s", "i32.gt_u", "i32.le_s", "i32.le_u",
        "i32.ge_s", "i32.ge_u",
    ];

    while pos < raw.len() {
        let item = &raw[pos];
        pos += 1;
        let op = match item {
            SExpr::Atom(s) => s.clone(),
            _ => return Err(WasmError { code: EXIT_PARSE, msg: format!("unexpected S-expression in body of {}: {:?}", fname, item) }),
        };

        if simple_ops.contains(&op.as_str()) {
            code.push(Instruction::Simple(op));
        } else if op == "i32.const" {
            if pos >= raw.len() {
                return Err(WasmError { code: EXIT_PARSE, msg: "i32.const expects literal".into() });
            }
            let tok = match &raw[pos] {
                SExpr::Atom(s) => s,
                _ => return Err(WasmError { code: EXIT_PARSE, msg: "i32.const expects literal".into() }),
            };
            let val = parse_i32(tok)?;
            pos += 1;
            code.push(Instruction::Const(val));
        } else if op == "local.get" || op == "local.set" || op == "local.tee" {
            if pos >= raw.len() {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("{} expects local index", op) });
            }
            let tok = match &raw[pos] {
                SExpr::Atom(s) => s,
                _ => return Err(WasmError { code: EXIT_PARSE, msg: format!("{} expects local index", op) }),
            };
            let idx = resolve_index(tok, &local_map, local_count, "local")?;
            pos += 1;
            if op == "local.get" {
                code.push(Instruction::LocalGet(idx));
            } else if op == "local.set" {
                code.push(Instruction::LocalSet(idx));
            } else {
                code.push(Instruction::LocalTee(idx));
            }
        } else if op == "global.get" || op == "global.set" {
            if pos >= raw.len() {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("{} expects global index", op) });
            }
            let tok = match &raw[pos] {
                SExpr::Atom(s) => s,
                _ => return Err(WasmError { code: EXIT_PARSE, msg: format!("{} expects global index", op) }),
            };
            let idx = resolve_index(tok, global_map, globals_def.len(), "global")?;
            pos += 1;
            if op == "global.set" && !globals_def[idx].mutable {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("cannot mutate immutable global {}", globals_def[idx].name) });
            }
            if op == "global.get" {
                code.push(Instruction::GlobalGet(idx));
            } else {
                code.push(Instruction::GlobalSet(idx));
            }
        } else if op == "i32.load" || op == "i32.store" || op == "i32.load8_u" || op == "i32.load8_s" || op == "i32.store8" {
            let mut offset = 0;
            if pos < raw.len() {
                if let SExpr::Atom(s) = &raw[pos] {
                    if s.starts_with("offset=") {
                        offset = parse_u32(&s[7:])?;
                        pos += 1;
                    }
                }
            }
            code.push(Instruction::MemOp(op, offset));
        } else if op == "block" || op == "loop" || op == "if" {
            let mut arity = 0;
            if pos < raw.len() {
                if let SExpr::List(clause) = &raw[pos] {
                    if clause.len() == 2 {
                        if let (SExpr::Atom(a), SExpr::Atom(b)) = (&clause[0], &clause[1]) {
                            if a == "result" && b == "i32" {
                                arity = 1;
                                pos += 1;
                            }
                        }
                    }
                }
            }
            let open_pc = code.len();
            let op_type = if op == "block" { 0 } else if op == "loop" { 1 } else { 2 };
            code.push(Instruction::Block(op_type, arity, -1, -1));
            ctrl.push((op, open_pc, None, arity));
        } else if op == "else" {
            if ctrl.is_empty() || ctrl[ctrl.len() - 1].0 != "if" || ctrl[ctrl.len() - 1].2.is_some() {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("misplaced else in {}", fname) });
            }
            let else_pc = code.len();
            ctrl[ctrl.len() - 1].2 = Some(else_pc);
            code.push(Instruction::Else(-1));
        } else if op == "end" {
            if ctrl.len() <= 1 {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("unmatched end in {}", fname) });
            }
            let (kind, open_pc, else_pc, arity) = ctrl.pop().unwrap();
            let end_pc = code.len();
            code.push(Instruction::End);
            let op_type = if kind == "block" { 0 } else if kind == "loop" { 1 } else { 2 };
            code[open_pc] = Instruction::Block(op_type, arity, else_pc.unwrap_or(-1), end_pc);
            if let Some(ep) = else_pc {
                code[ep] = Instruction::Else(end_pc as i32);
            }
        } else if op == "br" || op == "br_if" {
            if pos >= raw.len() {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("{} expects depth", op) });
            }
            let tok = match &raw[pos] {
                SExpr::Atom(s) => s,
                _ => return Err(WasmError { code: EXIT_PARSE, msg: format!("{} expects depth", op) }),
            };
            let depth = parse_u32(tok)? as usize;
            pos += 1;
            if depth >= ctrl.len() {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("{} depth {} out of range in {}", op, depth, fname) });
            }
            if op == "br" {
                code.push(Instruction::Br(depth));
            } else {
                code.push(Instruction::BrIf(depth));
            }
        } else if op == "call" {
            if pos >= raw.len() {
                return Err(WasmError { code: EXIT_PARSE, msg: "call expects function name".into() });
            }
            let target_tok = match &raw[pos] {
                SExpr::Atom(s) => s,
                _ => return Err(WasmError { code: EXIT_PARSE, msg: "call expects function name".into() });
            };
            pos += 1;
            if target_tok == "$host.print" {
                code.push(Instruction::Call(-1));
            } else if let Some(&idx) = func_map.get(target_tok) {
                code.push(Instruction::Call(idx as i32));
            } else {
                return Err(WasmError { code: EXIT_PARSE, msg: format!("unknown call target: {}", target_tok) });
            }
        } else if op == "call_indirect" {
            let mut sig_params = 0;
            let mut sig_result = false;
            while pos < raw.len() {
                if let SExpr::List(cl) = &raw[pos] {
                    if !cl.is_empty() {
                        if let SExpr::Atom(ref tag) = cl[0] {
                            if tag == "param" {
                                if cl.len() == 3 {
                                    if let (SExpr::Atom(_), SExpr::Atom(typ)) = (&cl[1], &cl[2]) {
                                        if typ == "i32" {
                                            sig_params += 1;
                                            pos += 1;
                                            continue;
                                        }
                                    }
                                }
                                if cl.len() >= 2 && cl[1..].iter().all(|t| match t { SExpr::Atom(s) => s == "i32", _ => false }) {
                                    sig_params += cl.len() - 1;
                                    pos += 1;
                                    continue;
                                }
                                return Err(WasmError { code: EXIT_PARSE, msg: format!("invalid call_indirect param in {}", fname) });
                            }
                        }
                    }
                }
                break;
            }
            if pos < raw.len() {
                if let SExpr::List(cl) = &raw[pos] {
                    if cl.len() == 2 {
                        if let (SExpr::Atom(a), SExpr::Atom(b)) = (&cl[0], &cl[1]) {
                            if a == "result" && b == "i32" {
                                sig_result = true;
                                pos += 1;
                            }
                        }
                    }
                }
            }
            code.push(Instruction::CallIndirect(sig_params, sig_result));
        } else {
            return Err(WasmError { code: EXIT_PARSE, msg: format!("unknown instruction {:?} in {}", op, fname) });
        }
    }

    if ctrl.len() != 1 {
        return Err(WasmError { code: EXIT_PARSE, msg: format!("unclosed block/loop/if in {}", fname) });
    }
    Ok(FuncDef {
        name: fname,
        param_count,
        has_result,
        local_count,
        code,
    })
}

#[derive(Clone)]
struct Label {
    kind: String,
    start_pc: usize,
    end_pc: usize,
    stack_height: usize,
    arity: usize,
}

#[derive(Clone)]
struct Frame {
    func_idx: usize,
    pc: usize,
    locals_arr: Vec<i32>,
    labels: Vec<Label>,
}

fn execute(mod_def: &Module, entry_name: &str, entry_args: &[i32], mut fuel: i64) -> Result<(Vec<i32>, Option<i32>)> {
    let norm_entry = if entry_name.starts_with('$') { entry_name.to_string() } else { format!("${}", entry_name) };
    let entry_idx = match mod_def.func_map.get(&norm_entry) {
        Some(&idx) => idx,
        None => return Err(WasmError { code: EXIT_PARSE, msg: format!("entry function not found: {}", norm_entry) }),
    };
    let entry_fn = &mod_def.funcs[entry_idx];
    if entry_args.len() != entry_fn.param_count {
        return Err(WasmError { code: EXIT_PARSE, msg: format!("entry {} expects {} args, got {}", norm_entry, entry_fn.param_count, entry_args.len()) });
    }

    let mut mem = vec![0u8; mod_def.memory_pages * PAGE_SIZE];
    let mut globals_val: Vec<i32> = mod_def.globals_def.iter().map(|g| g.init).collect();
    let mut stack: Vec<i32> = Vec::new();
    let mut prints = Vec::new();

    let mut push = |v: i32| -> Result<()> {
        if stack.len() >= MAX_STACK_SIZE {
            return Err(WasmError { code: EXIT_STACK_OVERFLOW, msg: "value stack overflow".into() });
        }
        stack.push(v);
        Ok(())
    };

    let mut pop = || -> Result<i32> {
        match stack.pop() {
            Some(v) => Ok(v),
            None => Err(WasmError { code: EXIT_MEM_OR_UNREACH, msg: "value stack underflow".into() }),
        }
    };

    let make_frame = |fidx: usize, args: &[i32], stack_len: usize| -> Result<Frame> {
        let fn_def = &mod_def.funcs[fidx];
        let mut loc = vec![0; fn_def.local_count];
        for (i, &a) in args.iter().enumerate() {
            loc[i] = a;
        }
        let root_lbl = Label {
            kind: "func".into(),
            start_pc: 0,
            end_pc: fn_def.code.len(),
            stack_height: stack_len,
            arity: if fn_def.has_result { 1 } else { 0 },
        };
        Ok(Frame {
            func_idx: fidx,
            pc: 0,
            locals_arr: loc,
            labels: vec![root_lbl],
        })
    };

    let mut frames = vec![make_frame(entry_idx, entry_args, 0)?];

    let mut do_branch = |frame: &mut Frame, depth: usize| -> Result<bool> {
        let target_idx = frame.labels.len().checked_sub(1 + depth).ok_or_else(|| WasmError { code: EXIT_MEM_OR_UNREACH, msg: "invalid branch depth at runtime".into() })?;
        let target = frame.labels[target_idx].clone();
        if target.kind == "loop" {
            frame.labels.truncate(target_idx + 1);
            if stack.len() < target.stack_height {
                return Err(WasmError { code: EXIT_MEM_OR_UNREACH, msg: "stack underflow on branch unwind".into() });
            }
            stack.truncate(target.stack_height);
            frame.pc = target.start_pc;
            return Ok(false);
        }
        let mut keep = Vec::new();
        if target.arity == 1 {
            keep.push(pop()?);
        }
        if stack.len() < target.stack_height {
            return Err(WasmError { code: EXIT_MEM_OR_UNREACH, msg: "stack underflow on branch unwind".into() });
        }
        stack.truncate(target.stack_height);
        for v in keep {
            push(v)?;
        }
        frame.labels.truncate(target_idx);
        if target.kind == "func" {
            return Ok(true);
        }
        frame.pc = target.end_pc + 1;
        Ok(false)
    };

    let mut invoke = |target_idx: i32| -> Result<()> {
        if target_idx == -1 {
            prints.push(pop()?);
            return Ok(());
        }
        let t_idx = target_idx as usize;
        if frames.len() >= MAX_CALL_DEPTH {
            return Err(WasmError { code: EXIT_STACK_OVERFLOW, msg: "call stack overflow".into() });
        }
        let callee = &mod_def.funcs[t_idx];
        let mut args = vec![0; callee.param_count];
        for i in (0..callee.param_count).rev() {
            args[i] = pop()?;
        }
        let f = make_frame(t_idx, &args, stack.len())?;
        frames.push(f);
        Ok(())
    };

    while !frames.is_empty() {
        let frame_len = frames.len();
        let frame = &mut frames[frame_len - 1];
        let fn_def = &mod_def.funcs[frame.func_idx];

        if frame.pc >= fn_def.code.len() {
            let root = frame.labels[0].clone();
            let mut keep_ret = Vec::new();
            if root.arity == 1 {
                keep_ret.push(pop()?);
            }
            if stack.len() < root.stack_height {
                return Err(WasmError { code: EXIT_MEM_OR_UNREACH, msg: "stack underflow on return".into() });
            }
            stack.truncate(root.stack_height);
            for v in keep_ret {
                push(v)?;
            }
            frames.pop();
            continue;
        }

        if fuel <= 0 {
            return Err(WasmError { code: EXIT_FUEL, msg: "fuel exhausted".into() });
        }
        fuel -= 1;

        let ins = fn_def.code[frame.pc].clone();
        frame.pc += 1;

        match ins {
            Instruction::Simple(op) => {
                if op == "nop" {
                } else if op == "unreachable" {
                    return Err(WasmError { code: EXIT_MEM_OR_UNREACH, msg: "unreachable executed".into() });
                } else if op == "drop" {
                    pop()?;
                } else if op == "select" {
                    let c = pop()?;
                    let v2 = pop()?;
                    let v1 = pop()?;
                    push(if c != 0 { v1 } else { v2 })?;
                } else if op == "return" {
                    let d = frame.labels.len() - 1;
                    if do_branch(frame, d)? {
                        frames.pop();
                    }
                } else if op == "i32.eqz" {
                    push(if pop()? == 0 { 1 } else { 0 })?;
                } else if op == "i32.clz" {
                    let ua = to_u32(pop()?);
                    let res = if ua == 0 { 32 } else { 32 - ua.leading_zeros() as i32 };
                    push(res)?;
                } else if op == "i32.popcnt" {
                    let ua = to_u32(pop()?);
                    push(ua.count_ones() as i32)?;
                } else {
                    let b = pop()?;
                    let a = pop()?;
                    let r = match op.as_str() {
                        "i32.add" => a.wrapping_add(b),
                        "i32.sub" => a.wrapping_sub(b),
                        "i32.mul" => a.wrapping_mul(b),
                        "i32.div_s" => {
                            if b == 0 || (a == -2147483648 && b == -1) {
                                return Err(WasmError { code: EXIT_ARITH_TRAP, msg: "i32.div_s trap".into() });
                            }
                            a / b
                        }
                        "i32.div_u" => {
                            let ub = to_u32(b);
                            if ub == 0 {
                                return Err(WasmError { code: EXIT_ARITH_TRAP, msg: "i32.div_u division by zero".into() });
                            }
                            to_i32(to_u32(a) / ub)
                        }
                        "i32.rem_s" => {
                            if b == 0 {
                                return Err(WasmError { code: EXIT_ARITH_TRAP, msg: "i32.rem_s division by zero".into() });
                            }
                            if a == -2147483648 && b == -1 {
                                0
                            } else {
                                a % b
                            }
                        }
                        "i32.rem_u" => {
                            let ub = to_u32(b);
                            if ub == 0 {
                                return Err(WasmError { code: EXIT_ARITH_TRAP, msg: "i32.rem_u division by zero".into() });
                            }
                            to_i32(to_u32(a) % ub)
                        }
                        "i32.and" => to_i32(to_u32(a) & to_u32(b)),
                        "i32.or" => to_i32(to_u32(a) | to_u32(b)),
                        "i32.xor" => to_i32(to_u32(a) ^ to_u32(b)),
                        "i32.shl" => to_i32(to_u32(a) << (b & 31)),
                        "i32.shr_s" => a >> (b & 31),
                        "i32.shr_u" => to_i32(to_u32(a) >> (b & 31)),
                        "i32.rotl" => {
                            let s = (b & 31) as u32;
                            let ua = to_u32(a);
                            to_i32(ua.rotate_left(s))
                        }
                        "i32.eq" => if a == b { 1 } else { 0 },
                        "i32.ne" => if a != b { 1 } else { 0 },
                        "i32.lt_s" => if a < b { 1 } else { 0 },
                        "i32.lt_u" => if to_u32(a) < to_u32(b) { 1 } else { 0 },
                        "i32.gt_s" => if a > b { 1 } else { 0 },
                        "i32.gt_u" => if to_u32(a) > to_u32(b) { 1 } else { 0 },
                        "i32.le_s" => if a <= b { 1 } else { 0 },
                        "i32.le_u" => if to_u32(a) <= to_u32(b) { 1 } else { 0 },
                        "i32.ge_s" => if a >= b { 1 } else { 0 },
                        "i32.ge_u" => if to_u32(a) >= to_u32(b) { 1 } else { 0 },
                        _ => return Err(WasmError { code: EXIT_PARSE, msg: format!("unhandled op: {}", op) }),
                    };
                    push(r)?;
                }
            }
            Instruction::Const(v) => push(v)?,
            Instruction::LocalGet(idx) => push(frame.locals_arr[idx])?,
            Instruction::LocalSet(idx) => {
                let v = pop()?;
                frame.locals_arr[idx] = v;
            }
            Instruction::LocalTee(idx) => {
                let v = pop()?;
                frame.locals_arr[idx] = v;
                push(v)?;
            }
            Instruction::GlobalGet(idx) => push(globals_val[idx])?,
            Instruction::GlobalSet(idx) => {
                let v = pop()?;
                globals_val[idx] = v;
            }
            Instruction::Block(op_type, arity, else_pc, end_pc) => {
                let kind = if op_type == 0 { "block" } else if op_type == 1 { "loop" } else { "if" };
                if kind == "if" {
                    let cond = pop()?;
                    if cond != 0 {
                        frame.labels.push(Label { kind: "if".into(), start_pc: frame.pc, end_pc, stack_height: stack.len(), arity });
                    } else if else_pc != -1 {
                        let ep = else_pc as usize;
                        frame.labels.push(Label { kind: "if".into(), start_pc: ep + 1, end_pc, stack_height: stack.len(), arity });
                        frame.pc = ep + 1;
                    } else {
                        frame.pc = end_pc + 1;
                    }
                } else if kind == "loop" {
                    frame.labels.push(Label { kind: "loop".into(), start_pc: frame.pc - 1, end_pc, stack_height: stack.len(), arity });
                } else {
                    frame.labels.push(Label { kind: "block".into(), start_pc: frame.pc, end_pc, stack_height: stack.len(), arity });
                }
            }
            Instruction::Else(end_pc) => {
                frame.labels.pop();
                frame.pc = end_pc as usize + 1;
            }
            Instruction::End => {
                frame.labels.pop();
            }
            Instruction::Br(depth) => {
                if do_branch(frame, depth)? {
                    frames.pop();
                }
            }
            Instruction::BrIf(depth) => {
                let cond = pop()?;
                if cond != 0 {
                    if do_branch(frame, depth)? {
                        frames.pop();
                    }
                }
            }
            Instruction::Call(target) => invoke(target)?,
            Instruction::CallIndirect(sig_params, sig_result) => {
                let idx = pop()?;
                if idx < 0 || (idx as usize) >= mod_def.table.len() {
                    return Err(WasmError { code: EXIT_INDIRECT_TRAP, msg: format!("call_indirect index out of bounds: {}", idx) });
                }
                let target_idx = mod_def.table[idx as usize];
                let (t_params, t_result) = if target_idx == -1 {
                    (1, false)
                } else {
                    let tfn = &mod_def.funcs[target_idx as usize];
                    (tfn.param_count, tfn.has_result)
                };
                if t_params != sig_params || t_result != sig_result {
                    return Err(WasmError { code: EXIT_INDIRECT_TRAP, msg: "call_indirect signature mismatch".into() });
                }
                invoke(target_idx)?;
            }
            Instruction::MemOp(op, offset) => {
                if op == "i32.store" || op == "i32.store8" {
                    let val = pop()?;
                    let addr = pop()?;
                    let ea = (to_u32(addr) as u64) + (offset as u64);
                    let width = if op == "i32.store" { 4 } else { 1 };
                    if ea + (width as u64) > mem.len() as u64 {
                        return Err(WasmError { code: EXIT_MEM_OR_UNREACH, msg: format!("memory store OOB at {}", ea) });
                    }
                    let ea_usize = ea as usize;
                    if width == 4 {
                        let bytes = to_u32(val).to_le_bytes();
                        mem[ea_usize..ea_usize + 4].copy_from_slice(&bytes);
                    } else {
                        mem[ea_usize] = (val & 0xFF) as u8;
                    }
                } else {
                    let addr = pop()?;
                    let ea = (to_u32(addr) as u64) + (offset as u64);
                    let width = if op == "i32.load" { 4 } else { 1 };
                    if ea + (width as u64) > mem.len() as u64 {
                        return Err(WasmError { code: EXIT_MEM_OR_UNREACH, msg: format!("memory load OOB at {}", ea) });
                    }
                    let ea_usize = ea as usize;
                    if op == "i32.load" {
                        let mut bytes = [0u8; 4];
                        bytes.copy_from_slice(&mem[ea_usize..ea_usize + 4]);
                        push(i32::from_le_bytes(bytes))?;
                    } else if op == "i32.load8_u" {
                        push(mem[ea_usize] as i32)?;
                    } else {
                        let b = mem[ea_usize];
                        let val = if b >= 128 { (b as i32) - 256 } else { b as i32 };
                        push(val)?;
                    }
                }
            }
        }
    }

    let ret_val = if entry_fn.has_result && !stack.is_empty() {
        Some(stack[stack.len() - 1])
    } else {
        None
    };
    Ok((prints, ret_val))
}

fn parse_cli(argv: &[String]) -> Result<(String, Vec<i32>, i64)> {
    let mut entry = "main".to_string();
    let mut args_list = Vec::new();
    let mut fuel = DEFAULT_FUEL;
    let mut i = 0;
    while i < argv.len() {
        let flag = &argv[i];
        if flag == "--entry" {
            if i + 1 >= argv.len() {
                return Err(WasmError { code: EXIT_PARSE, msg: "--entry requires a function name".into() });
            }
            entry = argv[i + 1].clone();
            i += 2;
        } else if flag == "--args" {
            if i + 1 >= argv.len() {
                return Err(WasmError { code: EXIT_PARSE, msg: "--args requires a comma-separated list".into() });
            }
            let raw_args = argv[i + 1].trim();
            if !raw_args.is_empty() {
                for x in raw_args.split(',') {
                    args_list.push(parse_i32(x.trim())?);
                }
            }
            i += 2;
        } else if flag == "--fuel" {
            if i + 1 >= argv.len() {
                return Err(WasmError { code: EXIT_PARSE, msg: "--fuel requires an integer".into() });
            }
            fuel = argv[i + 1].parse::<i64>().map_err(|_| WasmError { code: EXIT_PARSE, msg: format!("invalid --fuel value: {}", argv[i + 1]) })?;
            if fuel < 1 {
                return Err(WasmError { code: EXIT_PARSE, msg: "--fuel must be >= 1".into() });
            }
            i += 2;
        } else {
            return Err(WasmError { code: EXIT_PARSE, msg: format!("unknown CLI flag: {}", flag) });
        }
    }
    Ok((entry, args_list, fuel))
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let res = (|| -> Result<()> {
        let (entry, args_list, fuel) = parse_cli(&args[1..])?;
        let mut src = String::new();
        io::stdin().read_to_string(&mut src).map_err(|e| WasmError { code: EXIT_PARSE, msg: e.to_string() })?;
        let mod_def = parse_module(&src)?;
        let (prints, ret_val) = execute(&mod_def, &entry, &args_list, fuel)?;

        let mut out_str = String::new();
        for v in prints {
            out_str.push_str(&format!("{}\n", v));
        }
        if let Some(rv) = ret_val {
            out_str.push_str(&format!("{}\n", rv));
        } else {
            out_str.push('\n');
        }
        print!("{}", out_str);
        Ok(())
    })();

    if let Err(err) = res {
        eprintln!("error: {}", err.msg);
        process::exit(err.code);
    }
}
