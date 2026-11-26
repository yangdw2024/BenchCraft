use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::{self, Read};
use std::process;

#[derive(Default)]
struct Args { file: String, level: Option<String>, since: Option<i64>, until: Option<i64>, grep: Option<String>, limit: Option<usize>, summary: bool }

fn days(y: i64, m: i64, d: i64) -> i64 {
    let y = y - if m <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let doy = (153 * (m + if m > 2 { -3 } else { 9 }) + 2) / 5 + d - 1;
    era * 146097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719468
}

fn parse_iso(s: &str) -> Result<i64, String> {
    if s.len() < 20 { return Err("bad".into()); }
    let b = s.as_bytes();
    if b[4] != b'-' || b[7] != b'-' || (b[10] != b'T' && b[10] != b' ') || b[13] != b':' || b[16] != b':' { return Err("bad".into()); }
    let y: i64 = s[0..4].parse().map_err(|_| "y".to_string())?;
    let m: i64 = s[5..7].parse().map_err(|_| "m".to_string())?;
    let d: i64 = s[8..10].parse().map_err(|_| "d".to_string())?;
    let hh: i64 = s[11..13].parse().map_err(|_| "h".to_string())?;
    let mm: i64 = s[14..16].parse().map_err(|_| "mm".to_string())?;
    let ss: i64 = s[17..19].parse().map_err(|_| "ss".to_string())?;
    let mut rest = &s[19..];
    if rest.starts_with('.') { let e = rest[1..].find(|c: char| !c.is_ascii_digit()).map(|x| x + 1).unwrap_or(rest.len()); rest = &rest[e..]; }
    let off = if rest == "Z" { 0 } else if rest.len() == 6 && (rest.starts_with('+') || rest.starts_with('-')) && rest.as_bytes()[3] == b':' {
        let sg = if rest.starts_with('+') { 1 } else { -1 };
        let oh: i64 = rest[1..3].parse().map_err(|_| "oh".to_string())?;
        let om: i64 = rest[4..6].parse().map_err(|_| "om".to_string())?;
        sg * (oh * 3600 + om * 60)
    } else { return Err("tz".into()); };
    Ok(days(y, m, d) * 86400 + hh * 3600 + mm * 60 + ss - off)
}

enum Val { S(String), N(String), B(bool), Null }
fn pstr(c: &[char], i: &mut usize) -> Result<String, ()> {
    if *i >= c.len() || c[*i] != '"' { return Err(()); }
    *i += 1; let mut s = String::new();
    while *i < c.len() {
        let ch = c[*i]; *i += 1;
        if ch == '"' { return Ok(s); }
        if ch == '\\' { if *i >= c.len() { return Err(()); } let e = c[*i]; *i += 1; s.push(match e { 'n' => '\n', 'r' => '\r', 't' => '\t', _ => e }); }
        else { s.push(ch); }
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

fn parse_args() -> Result<Args, String> {
    let argv: Vec<String> = env::args().skip(1).collect();
    let mut a = Args { file: "-".into(), ..Args::default() };
    let mut i = 0;
    while i < argv.len() {
        let f = argv[i].as_str();
        let next = |idx: &mut usize| -> Result<String, String> { *idx += 1; argv.get(*idx).cloned().ok_or_else(|| format!("missing {f}")) };
        match f {
            "--file" => a.file = next(&mut i)?,
            "--level" => a.level = Some(next(&mut i)?),
            "--since" => a.since = Some(parse_iso(&next(&mut i)?)?),
            "--until" => a.until = Some(parse_iso(&next(&mut i)?)?),
            "--grep" => a.grep = Some(next(&mut i)?),
            "--limit" => { let n: i64 = next(&mut i)?.parse().map_err(|_| "bad limit".to_string())?; if n <= 0 { return Err("limit <= 0".into()); } a.limit = Some(n as usize); }
            "--summary" => a.summary = true,
            _ => return Err(format!("unknown {f}")),
        }
        i += 1;
    }
    Ok(a)
}

fn main() {
    let args = match parse_args() { Ok(a) => a, Err(e) => { eprintln!("error: {e}"); process::exit(2); } };
    let bytes = if args.file == "-" { let mut b = Vec::new(); io::stdin().read_to_end(&mut b).ok(); b } else { match fs::read(&args.file) { Ok(b) => b, Err(e) => { eprintln!("error: {e}"); process::exit(2); } } };
    let text = String::from_utf8_lossy(&bytes);
    let (mut total, mut matched, mut skipped) = (0usize, 0usize, 0usize);
    let mut by_lvl: BTreeMap<String, usize> = BTreeMap::new();
    let mut out = Vec::new();
    for raw in text.lines() {
        let s = raw.trim(); if s.is_empty() { continue; }
        total += 1;
        let Ok(obj) = pobj(s) else { skipped += 1; continue; };
        let lvl = match obj.get("level") { Some(Jv::S(v)) => v.to_uppercase(), _ => String::new() };
        if let Some(ref tl) = args.level { if lvl != tl.to_uppercase() { continue; } }
        if let Some(ref g) = args.grep { let msg = match obj.get("msg") { Some(Jv::S(v)) => v.as_str(), _ => "" }; if !msg.contains(g.as_str()) { continue; } }
        if args.since.is_some() || args.until.is_some() {
            let ts = match obj.get("ts") { Some(Jv::S(v)) => v.as_str(), _ => continue };
            let Ok(sec) = parse_iso(ts) else { skipped += 1; continue; };
            if let Some(mn) = args.since { if sec < mn { continue; } }
            if let Some(mx) = args.until { if sec > mx { continue; } }
        }
        matched += 1;
        *by_lvl.entry(if lvl.is_empty() { "UNKNOWN".into() } else { lvl }).or_insert(0) += 1;
        if args.limit.map_or(true, |l| out.len() < l) {
            let ps: Vec<String> = obj.iter().map(|(k, v)| format!("{}:{}", esc(k), match v { Jv::S(x) => esc(x), Jv::N(n) => n.clone(), Jv::B(b) => b.to_string(), Jv::Null => "null".into() })).collect();
            out.push(format!("{{{}}}", ps.join(",")));
        }
    }
    if args.summary {
        let lv: Vec<String> = by_lvl.iter().map(|(k, v)| format!("{}:{v}", esc(k))).collect();
        println!("{{\"total\":{total},\"matched\":{matched},\"skipped_malformed\":{skipped},\"by_level\":{{{}}}}}", lv.join(","));
    } else { for l in out { println!("{l}"); } }
}
