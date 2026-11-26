use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::{self, Read};
use std::process;

#[derive(Default)]
struct Config {
    file: String,
    level: Option<String>,
    since: Option<i64>,
    until: Option<i64>,
    grep: Option<String>,
    limit: Option<usize>,
    summary: bool,
}

fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = y - if m <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let doy = (153 * (m + if m > 2 { -3 } else { 9 }) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

fn parse_iso8601(s: &str) -> Result<i64, String> {
    if s.len() < 20 {
        return Err(format!("Invalid ISO timestamp: {s}"));
    }
    let b = s.as_bytes();
    let y: i64 = s[0..4].parse().map_err(|_| format!("Invalid year: {s}"))?;
    if b[4] != b'-' || b[7] != b'-' || (b[10] != b'T' && b[10] != b' ') {
        return Err(format!("Invalid separator: {s}"));
    }
    let m: i64 = s[5..7].parse().map_err(|_| format!("Invalid month: {s}"))?;
    let d: i64 = s[8..10].parse().map_err(|_| format!("Invalid day: {s}"))?;
    let hh: i64 = s[11..13].parse().map_err(|_| format!("Invalid hour: {s}"))?;
    if b[13] != b':' || b[16] != b':' {
        return Err(format!("Invalid time: {s}"));
    }
    let mm: i64 = s[14..16].parse().map_err(|_| format!("Invalid minute: {s}"))?;
    let ss: i64 = s[17..19].parse().map_err(|_| format!("Invalid second: {s}"))?;
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) || hh > 23 || mm > 59 || ss > 59 {
        return Err(format!("Out-of-range datetime: {s}"));
    }
    let mut rest = &s[19..];
    if rest.starts_with('.') {
        let end = rest[1..].find(|c: char| !c.is_ascii_digit()).map(|i| i + 1).unwrap_or(rest.len());
        rest = &rest[end..];
    }
    let tz: i64 = if rest == "Z" || rest == "z" {
        0
    } else if rest.len() == 6 && (rest.starts_with('+') || rest.starts_with('-')) && rest.as_bytes()[3] == b':' {
        let sign = if rest.starts_with('+') { 1 } else { -1 };
        let oh: i64 = rest[1..3].parse().map_err(|_| format!("Invalid tz: {s}"))?;
        let om: i64 = rest[4..6].parse().map_err(|_| format!("Invalid tz: {s}"))?;
        sign * (oh * 3600 + om * 60)
    } else {
        return Err(format!("Missing timezone: {s}"));
    };
    Ok(days_from_civil(y, m, d) * 86400 + hh * 3600 + mm * 60 + ss - tz)
}

fn parse_args() -> Result<Config, String> {
    let args: Vec<String> = env::args().skip(1).collect();
    let mut cfg = Config { file: "-".to_string(), ..Config::default() };
    let mut i = 0;
    while i < args.len() {
        let flag = &args[i];
        let next = |idx: &mut usize| -> Result<String, String> {
            *idx += 1;
            args.get(*idx).cloned().ok_or_else(|| format!("Missing value for {flag}"))
        };
        match flag.as_str() {
            "--file" => cfg.file = next(&mut i)?,
            "--level" => cfg.level = Some(next(&mut i)?),
            "--since" => cfg.since = Some(parse_iso8601(&next(&mut i)?)?),
            "--until" => cfg.until = Some(parse_iso8601(&next(&mut i)?)?),
            "--grep" => cfg.grep = Some(next(&mut i)?),
            "--limit" => {
                let v: i64 = next(&mut i)?.parse().map_err(|_| "--limit must be integer".to_string())?;
                if v <= 0 { return Err("--limit must be positive".to_string()); }
                cfg.limit = Some(v as usize);
            }
            "--summary" => cfg.summary = true,
            other => return Err(format!("Unknown flag: {other}")),
        }
        i += 1;
    }
    Ok(cfg)
}

enum JsonVal { Str(String), Num(String), Bool(bool), Null }

fn parse_str(ch: &[char], idx: &mut usize) -> Result<String, ()> {
    if *idx >= ch.len() || ch[*idx] != '"' { return Err(()); }
    *idx += 1;
    let mut s = String::new();
    while *idx < ch.len() {
        let c = ch[*idx]; *idx += 1;
        if c == '"' { return Ok(s); }
        if c == '\\' {
            if *idx >= ch.len() { return Err(()); }
            let e = ch[*idx]; *idx += 1;
            match e { '"' => s.push('"'), '\\' => s.push('\\'), '/' => s.push('/'), 'n' => s.push('\n'), 'r' => s.push('\r'), 't' => s.push('\t'), _ => s.push(e) }
        } else { s.push(c); }
    }
    Err(())
}

fn skip_ws(ch: &[char], idx: &mut usize) { while *idx < ch.len() && ch[*idx].is_whitespace() { *idx += 1; } }

fn starts(ch: &[char], idx: usize, kw: &str) -> bool {
    let k: Vec<char> = kw.chars().collect();
    idx + k.len() <= ch.len() && ch[idx..idx + k.len()] == k[..]
}

fn parse_obj(line: &str) -> Result<BTreeMap<String, JsonVal>, ()> {
    let ch: Vec<char> = line.chars().collect();
    let mut idx = 0;
    skip_ws(&ch, &mut idx);
    if idx >= ch.len() || ch[idx] != '{' { return Err(()); }
    idx += 1; skip_ws(&ch, &mut idx);
    let mut map = BTreeMap::new();
    if idx < ch.len() && ch[idx] == '}' { idx += 1; skip_ws(&ch, &mut idx); return if idx == ch.len() { Ok(map) } else { Err(()) }; }
    loop {
        skip_ws(&ch, &mut idx);
        let k = parse_str(&ch, &mut idx)?;
        skip_ws(&ch, &mut idx);
        if idx >= ch.len() || ch[idx] != ':' { return Err(()); }
        idx += 1; skip_ws(&ch, &mut idx);
        if idx >= ch.len() { return Err(()); }
        let v = if ch[idx] == '"' { JsonVal::Str(parse_str(&ch, &mut idx)?) }
        else if starts(&ch, idx, "true") { idx += 4; JsonVal::Bool(true) }
        else if starts(&ch, idx, "false") { idx += 5; JsonVal::Bool(false) }
        else if starts(&ch, idx, "null") { idx += 4; JsonVal::Null }
        else if ch[idx] == '-' || ch[idx].is_ascii_digit() {
            let st = idx;
            while idx < ch.len() && (ch[idx].is_ascii_digit() || matches!(ch[idx], '.'|'-'|'+'|'e'|'E')) { idx += 1; }
            JsonVal::Num(ch[st..idx].iter().collect())
        } else { return Err(()); };
        map.insert(k, v);
        skip_ws(&ch, &mut idx);
        if idx >= ch.len() { return Err(()); }
        if ch[idx] == ',' { idx += 1; continue; }
        if ch[idx] == '}' { idx += 1; skip_ws(&ch, &mut idx); return if idx == ch.len() { Ok(map) } else { Err(()) }; }
        return Err(());
    }
}

fn esc(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 2); o.push('"');
    for c in s.chars() { match c { '"' => o.push_str("\\\""), '\\' => o.push_str("\\\\"), '\n' => o.push_str("\\n"), '\r' => o.push_str("\\r"), '\t' => o.push_str("\\t"), x => o.push(x) } }
    o.push('"'); o
}

fn fmt_obj(m: &BTreeMap<String, JsonVal>) -> String {
    let ps: Vec<String> = m.iter().map(|(k, v)| {
        let vs = match v { JsonVal::Str(s) => esc(s), JsonVal::Num(n) => n.clone(), JsonVal::Bool(b) => b.to_string(), JsonVal::Null => "null".to_string() };
        format!("{}:{vs}", esc(k))
    }).collect();
    format!("{{{}}}", ps.join(","))
}

fn main() {
    let cfg = match parse_args() { Ok(c) => c, Err(e) => { eprintln!("error: {e}"); process::exit(2); } };
    let bytes = if cfg.file == "-" { let mut b = Vec::new(); if let Err(e) = io::stdin().read_to_end(&mut b) { eprintln!("error: {e}"); process::exit(2); } b }
    else { match fs::read(&cfg.file) { Ok(b) => b, Err(e) => { eprintln!("error: {e}"); process::exit(2); } } };
    let text = String::from_utf8_lossy(&bytes);
    let (mut total, mut matched, mut skipped) = (0usize, 0usize, 0usize);
    let mut by_level: BTreeMap<String, usize> = BTreeMap::new();
    let mut out = Vec::new();
    for raw in text.lines() {
        let s = raw.trim();
        if s.is_empty() { continue; }
        total += 1;
        let obj = match parse_obj(s) { Ok(m) => m, Err(()) => { skipped += 1; continue; } };
        let lvl = match obj.get("level") { Some(JsonVal::Str(v)) => v.to_uppercase(), _ => String::new() };
        if let Some(ref tl) = cfg.level { if lvl != tl.to_uppercase() { continue; } }
        if let Some(ref g) = cfg.grep { let msg = match obj.get("msg") { Some(JsonVal::Str(v)) => v.as_str(), _ => "" }; if !msg.contains(g.as_str()) { continue; } }
        if cfg.since.is_some() || cfg.until.is_some() {
            let ts = match obj.get("ts") { Some(JsonVal::Str(v)) => v.as_str(), _ => continue };
            let sec = match parse_iso8601(ts) { Ok(t) => t, Err(_) => { skipped += 1; continue; } };
            if let Some(smin) = cfg.since { if sec < smin { continue; } }
            if let Some(umax) = cfg.until { if sec > umax { continue; } }
        }
        matched += 1;
        *by_level.entry(if lvl.is_empty() { "UNKNOWN".to_string() } else { lvl }).or_insert(0) += 1;
        if cfg.limit.map_or(true, |l| out.len() < l) { out.push(fmt_obj(&obj)); }
    }
    if cfg.summary {
        let lv: Vec<String> = by_level.iter().map(|(k, v)| format!("{}:{v}", esc(k))).collect();
        println!("{{\"total\":{total},\"matched\":{matched},\"skipped_malformed\":{skipped},\"by_level\":{{{}}}}}", lv.join(","));
    } else { for l in out { println!("{l}"); } }
}
