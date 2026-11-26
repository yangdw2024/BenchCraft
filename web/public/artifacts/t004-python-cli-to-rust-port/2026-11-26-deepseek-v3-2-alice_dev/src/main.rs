use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::{self, Read};
use std::process;

struct Opts {
    file: String,
    level: Option<String>,
    since: Option<i64>,
    until: Option<i64>,
    grep: Option<String>,
    limit: Option<usize>,
    summary: bool,
}

fn civil_days(y: i64, m: i64, d: i64) -> i64 {
    let y = y - if m <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let doy = (153 * (m + if m > 2 { -3 } else { 9 }) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

fn parse_ts(s: &str) -> Result<i64, String> {
    if s.len() < 20 { return Err(format!("bad ts: {s}")); }
    let b = s.as_bytes();
    let y: i64 = s[0..4].parse().map_err(|_| s.to_string())?;
    let m: i64 = s[5..7].parse().map_err(|_| s.to_string())?;
    let d: i64 = s[8..10].parse().map_err(|_| s.to_string())?;
    let hh: i64 = s[11..13].parse().map_err(|_| s.to_string())?;
    let mm: i64 = s[14..16].parse().map_err(|_| s.to_string())?;
    let ss: i64 = s[17..19].parse().map_err(|_| s.to_string())?;
    if b[4] != b'-' || b[7] != b'-' || (b[10] != b'T' && b[10] != b' ') || b[13] != b':' || b[16] != b':' {
        return Err(s.to_string());
    }
    let mut rest = &s[19..];
    if rest.starts_with('.') {
        let cut = rest[1..].find(|c: char| !c.is_ascii_digit()).map(|x| x + 1).unwrap_or(rest.len());
        rest = &rest[cut..];
    }
    let off: i64 = if rest.eq_ignore_ascii_case("z") { 0 }
    else if rest.len() == 6 && (rest.starts_with('+') || rest.starts_with('-')) && rest.as_bytes()[3] == b':' {
        let sg = if rest.starts_with('+') { 1 } else { -1 };
        let oh: i64 = rest[1..3].parse().map_err(|_| s.to_string())?;
        let om: i64 = rest[4..6].parse().map_err(|_| s.to_string())?;
        sg * (oh * 3600 + om * 60)
    } else { return Err(s.to_string()); };
    Ok(civil_days(y, m, d) * 86400 + hh * 3600 + mm * 60 + ss - off)
}

fn parse_opts() -> Result<Opts, String> {
    let args: Vec<String> = env::args().skip(1).collect();
    let mut o = Opts { file: "-".into(), level: None, since: None, until: None, grep: None, limit: None, summary: false };
    let mut i = 0;
    while i < args.len() {
        let f = args[i].as_str();
        let val = |idx: &mut usize| -> Result<String, String> { *idx += 1; args.get(*idx).cloned().ok_or_else(|| format!("missing value for {f}")) };
        match f {
            "--file" => o.file = val(&mut i)?,
            "--level" => o.level = Some(val(&mut i)?),
            "--since" => o.since = Some(parse_ts(&val(&mut i)?)?),
            "--until" => o.until = Some(parse_ts(&val(&mut i)?)?),
            "--grep" => o.grep = Some(val(&mut i)?),
            "--limit" => {
                let n: i64 = val(&mut i)?.parse().map_err(|_| "invalid --limit".to_string())?;
                if n <= 0 { return Err("--limit <= 0".into()); }
                o.limit = Some(n as usize);
            }
            "--summary" => o.summary = true,
            _ => return Err(format!("unknown flag: {f}")),
        }
        i += 1;
    }
    Ok(o)
}

enum Val { S(String), N(String), B(bool), Null }

fn p_str(c: &[char], i: &mut usize) -> Result<String, ()> {
    if *i >= c.len() || c[*i] != '"' { return Err(()); }
    *i += 1;
    let mut s = String::new();
    while *i < c.len() {
        let ch = c[*i]; *i += 1;
        if ch == '"' { return Ok(s); }
        if ch == '\\' {
            if *i >= c.len() { return Err(()); }
            let e = c[*i]; *i += 1;
            s.push(match e { '"' => '"', '\\' => '\\', '/' => '/', 'n' => '\n', 'r' => '\r', 't' => '\t', o => o });
        } else { s.push(ch); }
    }
    Err(())
}

fn ws(c: &[char], i: &mut usize) { while *i < c.len() && c[*i].is_whitespace() { *i += 1; } }

fn kw(c: &[char], i: usize, w: &str) -> bool {
    let wc: Vec<char> = w.chars().collect();
    i + wc.len() <= c.len() && c[i..i + wc.len()] == wc[..]
}

fn parse_obj(line: &str) -> Result<BTreeMap<String, Val>, ()> {
    let c: Vec<char> = line.chars().collect();
    let mut i = 0; ws(&c, &mut i);
    if i >= c.len() || c[i] != '{' { return Err(()); }
    i += 1; ws(&c, &mut i);
    let mut m = BTreeMap::new();
    if i < c.len() && c[i] == '}' { i += 1; ws(&c, &mut i); return if i == c.len() { Ok(m) } else { Err(()) }; }
    loop {
        ws(&c, &mut i);
        let k = p_str(&c, &mut i)?;
        ws(&c, &mut i);
        if i >= c.len() || c[i] != ':' { return Err(()); }
        i += 1; ws(&c, &mut i);
        if i >= c.len() { return Err(()); }
        let v = if c[i] == '"' { Val::S(p_str(&c, &mut i)?) }
        else if kw(&c, i, "true") { i += 4; Val::B(true) }
        else if kw(&c, i, "false") { i += 5; Val::B(false) }
        else if kw(&c, i, "null") { i += 4; Val::Null }
        else if c[i] == '-' || c[i].is_ascii_digit() {
            let st = i; while i < c.len() && (c[i].is_ascii_digit() || matches!(c[i], '.'|'-'|'+'|'e'|'E')) { i += 1; }
            Val::N(c[st..i].iter().collect())
        } else { return Err(()); };
        m.insert(k, v);
        ws(&c, &mut i);
        if i >= c.len() { return Err(()); }
        if c[i] == ',' { i += 1; continue; }
        if c[i] == '}' { i += 1; ws(&c, &mut i); return if i == c.len() { Ok(m) } else { Err(()) }; }
        return Err(());
    }
}

fn esc(s: &str) -> String {
    let mut out = String::from("\"");
    for ch in s.chars() { match ch { '"' => out.push_str("\\\""), '\\' => out.push_str("\\\\"), '\n' => out.push_str("\\n"), '\r' => out.push_str("\\r"), '\t' => out.push_str("\\t"), x => out.push(x) } }
    out.push('"'); out
}

fn main() {
    let opts = match parse_opts() { Ok(o) => o, Err(e) => { eprintln!("error: {e}"); process::exit(2); } };
    let bytes = if opts.file == "-" { let mut b = Vec::new(); io::stdin().read_to_end(&mut b).unwrap_or(0); b }
    else { match fs::read(&opts.file) { Ok(b) => b, Err(e) => { eprintln!("error: {e}"); process::exit(2); } } };
    let text = String::from_utf8_lossy(&bytes);
    let (mut total, mut matched, mut skipped) = (0usize, 0usize, 0usize);
    let mut by_lvl: BTreeMap<String, usize> = BTreeMap::new();
    let mut lines = Vec::new();
    for raw in text.lines() {
        let s = raw.trim();
        if s.is_empty() { continue; }
        total += 1;
        let obj = match parse_obj(s) { Ok(m) => m, Err(()) => { skipped += 1; continue; } };
        let lvl = match obj.get("level") { Some(Val::S(v)) => v.to_uppercase(), _ => String::new() };
        if let Some(ref tl) = opts.level { if lvl != tl.to_uppercase() { continue; } }
        if let Some(ref g) = opts.grep { let msg = match obj.get("msg") { Some(Val::S(v)) => v.as_str(), _ => "" }; if !msg.contains(g.as_str()) { continue; } }
        if opts.since.is_some() || opts.until.is_some() {
            let ts = match obj.get("ts") { Some(Val::S(v)) => v.as_str(), _ => continue };
            let sec = match parse_ts(ts) { Ok(t) => t, Err(_) => { skipped += 1; continue; } };
            if let Some(mn) = opts.since { if sec < mn { continue; } }
            if let Some(mx) = opts.until { if sec > mx { continue; } }
        }
        matched += 1;
        *by_lvl.entry(if lvl.is_empty() { "UNKNOWN".into() } else { lvl }).or_insert(0) += 1;
        if opts.limit.map_or(true, |l| lines.len() < l) {
            let parts: Vec<String> = obj.iter().map(|(k, v)| {
                let vs = match v { Val::S(x) => esc(x), Val::N(n) => n.clone(), Val::B(b) => b.to_string(), Val::Null => "null".into() };
                format!("{}:{vs}", esc(k))
            }).collect();
            lines.push(format!("{{{}}}", parts.join(",")));
        }
    }
    if opts.summary {
        let lv: Vec<String> = by_lvl.iter().map(|(k, v)| format!("{}:{v}", esc(k))).collect();
        println!("{{\"total\":{total},\"matched\":{matched},\"skipped_malformed\":{skipped},\"by_level\":{{{}}}}}", lv.join(","));
    } else { for l in lines { println!("{l}"); } }
}
