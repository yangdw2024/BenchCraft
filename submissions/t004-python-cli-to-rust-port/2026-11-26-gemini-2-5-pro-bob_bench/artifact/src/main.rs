use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::{self, Read};
use std::process;

#[derive(Default)]
struct Cfg { file: String, level: Option<String>, since: Option<String>, until: Option<String>, grep: Option<String>, limit: Option<usize>, summary: bool }
enum Val { S(String), N(String), B(bool), Null }

fn parse_iso_naive(s: &str) -> Result<String, String> {
    if !s.ends_with('Z') || s.len() < 20 { return Err("bad iso".into()); }
    Ok(s.to_string())
}

fn pstr(c: &[char], i: &mut usize) -> Result<String, ()> {
    if *i >= c.len() || c[*i] != '"' { return Err(()); }
    *i += 1; let mut s = String::new();
    while *i < c.len() {
        let ch = c[*i]; *i += 1;
        if ch == '"' { return Ok(s); }
        if ch == '\\' { if *i >= c.len() { return Err(()); } let e = c[*i]; *i += 1; s.push(e); } else { s.push(ch); }
    }
    Err(())
}
fn ws(c: &[char], i: &mut usize) { while *i < c.len() && c[*i].is_whitespace() { *i += 1; } }
fn kw(c: &[char], i: usize, w: &str) -> bool { let k: Vec<char> = w.chars().collect(); i + k.len() <= c.len() && c[i..i + k.len()] == k[..] }
fn pobj(line: &str) -> Result<BTreeMap<String, Val>, ()> {
    let c: Vec<char> = line.chars().collect(); let mut i = 0; ws(&c, &mut i);
    if i >= c.len() || c[i] != '{' { return Err(()); }
    i += 1; ws(&c, &mut i); let mut m = BTreeMap::new();
    if i < c.len() && c[i] == '}' { return Ok(m); }
    loop {
        ws(&c, &mut i); let k = pstr(&c, &mut i)?; ws(&c, &mut i);
        if i >= c.len() || c[i] != ':' { return Err(()); }
        i += 1; ws(&c, &mut i);
        if i >= c.len() { return Err(()); }
        let v = if c[i] == '"' { Val::S(pstr(&c, &mut i)?) }
        else if kw(&c, i, "true") { i += 4; Val::B(true) }
        else if kw(&c, i, "false") { i += 5; Val::B(false) }
        else if kw(&c, i, "null") { i += 4; Val::Null }
        else if c[i] == '-' || c[i].is_ascii_digit() { let st = i; while i < c.len() && (c[i].is_ascii_digit() || matches!(c[i], '.'|'-'|'+'|'e'|'E')) { i += 1; } Val::N(c[st..i].iter().collect()) }
        else { return Err(()); };
        m.insert(k, v); ws(&c, &mut i);
        if i >= c.len() { return Err(()); }
        if c[i] == ',' { i += 1; continue; }
        if c[i] == '}' { return Ok(m); }
        return Err(());
    }
}
fn esc(s: &str) -> String { format!("\"{}\"", s.replace('\\', "\\\\").replace('"', "\\\"")) }

fn main() {
    let argv: Vec<String> = env::args().skip(1).collect();
    let mut cfg = Cfg { file: "-".into(), ..Cfg::default() };
    let mut i = 0;
    while i < argv.len() {
        let f = argv[i].as_str();
        if f == "--summary" { cfg.summary = true; i += 1; continue; }
        i += 1;
        let Some(v) = argv.get(i) else { eprintln!("missing {f}"); process::exit(2); };
        match f {
            "--file" => cfg.file = v.clone(),
            "--level" => cfg.level = Some(v.clone()),
            "--since" => cfg.since = Some(parse_iso_naive(v).unwrap_or_else(|e| { eprintln!("{e}"); process::exit(2); })),
            "--until" => cfg.until = Some(parse_iso_naive(v).unwrap_or_else(|e| { eprintln!("{e}"); process::exit(2); })),
            "--grep" => cfg.grep = Some(v.clone()),
            "--limit" => { let n: i64 = v.parse().unwrap_or(0); if n <= 0 { eprintln!("bad limit"); process::exit(2); } cfg.limit = Some(n as usize); }
            _ => { eprintln!("unknown {f}"); process::exit(2); }
        }
        i += 1;
    }
    let bytes = if cfg.file == "-" { let mut b = Vec::new(); io::stdin().read_to_end(&mut b).ok(); b } else { fs::read(&cfg.file).unwrap_or_default() };
    let text = String::from_utf8_lossy(&bytes);
    let (mut total, mut matched, mut skipped) = (0usize, 0usize, 0usize);
    let mut by_lvl: BTreeMap<String, usize> = BTreeMap::new();
    let mut out = Vec::new();
    for raw in text.lines() {
        let s = raw.trim(); if s.is_empty() { continue; }
        total += 1;
        let Ok(obj) = pobj(s) else { skipped += 1; continue; };
        let lvl = match obj.get("level") { Some(Jv::S(v)) => v.to_uppercase(), _ => String::new() };
        if let Some(ref tl) = cfg.level { if lvl != tl.to_uppercase() { continue; } }
        if let Some(ref g) = cfg.grep { let msg = match obj.get("msg") { Some(Jv::S(v)) => v.as_str(), _ => "" }; if !msg.contains(g.as_str()) { continue; } }
        if cfg.since.is_some() || cfg.until.is_some() {
            let ts = match obj.get("ts") { Some(Jv::S(v)) => v.as_str(), _ => continue };
            if let Some(ref mn) = cfg.since { if ts < mn.as_str() { continue; } }
            if let Some(ref mx) = cfg.until { if ts > mx.as_str() { continue; } }
        }
        matched += 1;
        *by_lvl.entry(if lvl.is_empty() { "UNKNOWN".into() } else { lvl }).or_insert(0) += 1;
        if cfg.limit.map_or(true, |l| out.len() < l) {
            let ps: Vec<String> = obj.iter().map(|(k, v)| format!("{}:{}", esc(k), match v { Val::S(x) => esc(x), Val::N(n) => n.clone(), Val::B(b) => b.to_string(), Val::Null => "null".into() })).collect();
            out.push(format!("{{{}}}", ps.join(",")));
        }
    }
    if cfg.summary {
        let lv: Vec<String> = by_lvl.iter().map(|(k, v)| format!("{}:{v}", esc(k))).collect();
        println!("{{\"total\":{total},\"matched\":{matched},\"skipped_malformed\":{skipped},\"by_level\":{{{}}}}}", lv.join(","));
    } else { for l in out { println!("{l}"); } }
}
