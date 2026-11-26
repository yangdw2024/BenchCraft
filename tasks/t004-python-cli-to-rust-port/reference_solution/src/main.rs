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
    let bytes = s.as_bytes();
    if bytes.len() < 20 {
        return Err(format!("Invalid ISO timestamp: {s}"));
    }
    let y: i64 = s[0..4].parse().map_err(|_| format!("Invalid year: {s}"))?;
    if bytes[4] != b'-' || bytes[7] != b'-' || (bytes[10] != b'T' && bytes[10] != b' ') {
        return Err(format!("Invalid ISO separator: {s}"));
    }
    let m: i64 = s[5..7].parse().map_err(|_| format!("Invalid month: {s}"))?;
    let d: i64 = s[8..10].parse().map_err(|_| format!("Invalid day: {s}"))?;
    let hh: i64 = s[11..13].parse().map_err(|_| format!("Invalid hour: {s}"))?;
    if bytes[13] != b':' || bytes[16] != b':' {
        return Err(format!("Invalid time separator: {s}"));
    }
    let mm: i64 = s[14..16].parse().map_err(|_| format!("Invalid minute: {s}"))?;
    let ss: i64 = s[17..19].parse().map_err(|_| format!("Invalid second: {s}"))?;
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) || hh > 23 || mm > 59 || ss > 59 {
        return Err(format!("Out-of-range datetime: {s}"));
    }
    let mut rest = &s[19..];
    if rest.starts_with('.') {
        let end = rest[1..]
            .find(|c: char| !c.is_ascii_digit())
            .map(|i| i + 1)
            .unwrap_or(rest.len());
        rest = &rest[end..];
    }
    let tz_offset_secs: i64 = if rest == "Z" || rest == "z" {
        0
    } else if rest.len() == 6 && (rest.starts_with('+') || rest.starts_with('-')) && rest.as_bytes()[3] == b':' {
        let sign: i64 = if rest.starts_with('+') { 1 } else { -1 };
        let oh: i64 = rest[1..3].parse().map_err(|_| format!("Invalid tz hour: {s}"))?;
        let om: i64 = rest[4..6].parse().map_err(|_| format!("Invalid tz min: {s}"))?;
        sign * (oh * 3600 + om * 60)
    } else {
        return Err(format!("Missing or invalid timezone: {s}"));
    };
    let days = days_from_civil(y, m, d);
    Ok(days * 86400 + hh * 3600 + mm * 60 + ss - tz_offset_secs)
}

fn parse_args() -> Result<Config, String> {
    let args: Vec<String> = env::args().skip(1).collect();
    let mut cfg = Config { file: "-".to_string(), ..Config::default() };
    let mut i = 0;
    while i < args.len() {
        let flag = &args[i];
        let next_val = |idx: &mut usize| -> Result<String, String> {
            *idx += 1;
            args.get(*idx).cloned().ok_or_else(|| format!("Missing value for {flag}"))
        };
        match flag.as_str() {
            "--file" => cfg.file = next_val(&mut i)?,
            "--level" => cfg.level = Some(next_val(&mut i)?),
            "--since" => cfg.since = Some(parse_iso8601(&next_val(&mut i)?)?),
            "--until" => cfg.until = Some(parse_iso8601(&next_val(&mut i)?)?),
            "--grep" => cfg.grep = Some(next_val(&mut i)?),
            "--limit" => {
                let v: i64 = next_val(&mut i)?.parse().map_err(|_| "--limit must be integer".to_string())?;
                if v <= 0 {
                    return Err("--limit must be positive".to_string());
                }
                cfg.limit = Some(v as usize);
            }
            "--summary" => cfg.summary = true,
            other => return Err(format!("Unknown flag: {other}")),
        }
        i += 1;
    }
    Ok(cfg)
}

#[derive(Clone)]
enum JsonVal {
    Str(String),
    Num(String),
    Bool(bool),
    Null,
}

fn parse_json_str(chars: &[char], idx: &mut usize) -> Result<String, ()> {
    if *idx >= chars.len() || chars[*idx] != '"' {
        return Err(());
    }
    *idx += 1;
    let mut out = String::new();
    while *idx < chars.len() {
        let c = chars[*idx];
        *idx += 1;
        if c == '"' {
            return Ok(out);
        }
        if c == '\\' {
            if *idx >= chars.len() {
                return Err(());
            }
            let esc = chars[*idx];
            *idx += 1;
            match esc {
                '"' => out.push('"'),
                '\\' => out.push('\\'),
                '/' => out.push('/'),
                'n' => out.push('\n'),
                'r' => out.push('\r'),
                't' => out.push('\t'),
                _ => out.push(esc),
            }
        } else {
            out.push(c);
        }
    }
    Err(())
}

fn skip_ws(chars: &[char], idx: &mut usize) {
    while *idx < chars.len() && chars[*idx].is_whitespace() {
        *idx += 1;
    }
}

fn parse_json_object(line: &str) -> Result<BTreeMap<String, JsonVal>, ()> {
    let chars: Vec<char> = line.chars().collect();
    let mut idx = 0;
    skip_ws(&chars, &mut idx);
    if idx >= chars.len() || chars[idx] != '{' {
        return Err(());
    }
    idx += 1;
    skip_ws(&chars, &mut idx);
    let mut map = BTreeMap::new();
    if idx < chars.len() && chars[idx] == '}' {
        idx += 1;
        skip_ws(&chars, &mut idx);
        return if idx == chars.len() { Ok(map) } else { Err(()) };
    }
    loop {
        skip_ws(&chars, &mut idx);
        let key = parse_json_str(&chars, &mut idx)?;
        skip_ws(&chars, &mut idx);
        if idx >= chars.len() || chars[idx] != ':' {
            return Err(());
        }
        idx += 1;
        skip_ws(&chars, &mut idx);
        if idx >= chars.len() {
            return Err(());
        }
        let val = if chars[idx] == '"' {
            JsonVal::Str(parse_json_str(&chars, &mut idx)?)
        } else if line_starts_with(&chars, idx, "true") {
            idx += 4;
            JsonVal::Bool(true)
        } else if line_starts_with(&chars, idx, "false") {
            idx += 5;
            JsonVal::Bool(false)
        } else if line_starts_with(&chars, idx, "null") {
            idx += 4;
            JsonVal::Null
        } else if chars[idx] == '-' || chars[idx].is_ascii_digit() {
            let start = idx;
            while idx < chars.len() && (chars[idx].is_ascii_digit() || matches!(chars[idx], '.' | '-' | '+' | 'e' | 'E')) {
                idx += 1;
            }
            JsonVal::Num(chars[start..idx].iter().collect())
        } else {
            return Err(());
        };
        map.insert(key, val);
        skip_ws(&chars, &mut idx);
        if idx >= chars.len() {
            return Err(());
        }
        if chars[idx] == ',' {
            idx += 1;
            continue;
        }
        if chars[idx] == '}' {
            idx += 1;
            skip_ws(&chars, &mut idx);
            return if idx == chars.len() { Ok(map) } else { Err(()) };
        }
        return Err(());
    }
}

fn line_starts_with(chars: &[char], idx: usize, kw: &str) -> bool {
    let kw_chars: Vec<char> = kw.chars().collect();
    idx + kw_chars.len() <= chars.len() && chars[idx..idx + kw_chars.len()] == kw_chars[..]
}

fn escape_json_str(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            other => out.push(other),
        }
    }
    out.push('"');
    out
}

fn format_json_object(map: &BTreeMap<String, JsonVal>) -> String {
    let parts: Vec<String> = map
        .iter()
        .map(|(k, v)| {
            let v_str = match v {
                JsonVal::Str(s) => escape_json_str(s),
                JsonVal::Num(n) => n.clone(),
                JsonVal::Bool(b) => b.to_string(),
                JsonVal::Null => "null".to_string(),
            };
            format!("{}:{v_str}", escape_json_str(k))
        })
        .collect();
    format!("{{{}}}", parts.join(","))
}

fn main() {
    let cfg = match parse_args() {
        Ok(c) => c,
        Err(e) => {
            eprintln!("error: {e}");
            process::exit(2);
        }
    };

    let bytes = if cfg.file == "-" {
        let mut buf = Vec::new();
        if let Err(e) = io::stdin().read_to_end(&mut buf) {
            eprintln!("error: {e}");
            process::exit(2);
        }
        buf
    } else {
        match fs::read(&cfg.file) {
            Ok(b) => b,
            Err(e) => {
                eprintln!("error: {e}");
                process::exit(2);
            }
        }
    };

    let text = String::from_utf8_lossy(&bytes);
    let mut total: usize = 0;
    let mut matched: usize = 0;
    let mut skipped_malformed: usize = 0;
    let mut by_level: BTreeMap<String, usize> = BTreeMap::new();
    let mut out_lines: Vec<String> = Vec::new();

    for raw in text.lines() {
        let s = raw.trim();
        if s.is_empty() {
            continue;
        }
        total += 1;
        let obj = match parse_json_object(s) {
            Ok(m) => m,
            Err(()) => {
                skipped_malformed += 1;
                continue;
            }
        };

        let lvl = match obj.get("level") {
            Some(JsonVal::Str(v)) => v.to_uppercase(),
            _ => String::new(),
        };
        if let Some(ref target_lvl) = cfg.level {
            if lvl != target_lvl.to_uppercase() {
                continue;
            }
        }
        if let Some(ref needle) = cfg.grep {
            let msg = match obj.get("msg") {
                Some(JsonVal::Str(v)) => v.as_str(),
                _ => "",
            };
            if !msg.contains(needle.as_str()) {
                continue;
            }
        }
        if cfg.since.is_some() || cfg.until.is_some() {
            let ts_str = match obj.get("ts") {
                Some(JsonVal::Str(v)) => v.as_str(),
                _ => continue,
            };
            let ts_sec = match parse_iso8601(ts_str) {
                Ok(t) => t,
                Err(_) => {
                    skipped_malformed += 1;
                    continue;
                }
            };
            if let Some(s_min) = cfg.since {
                if ts_sec < s_min {
                    continue;
                }
            }
            if let Some(u_max) = cfg.until {
                if ts_sec > u_max {
                    continue;
                }
            }
        }

        matched += 1;
        let bucket = if lvl.is_empty() { "UNKNOWN".to_string() } else { lvl };
        *by_level.entry(bucket).or_insert(0) += 1;
        if cfg.limit.map_or(true, |lim| out_lines.len() < lim) {
            out_lines.push(format_json_object(&obj));
        }
    }

    if cfg.summary {
        let levels_json: Vec<String> = by_level
            .iter()
            .map(|(k, v)| format!("{}:{v}", escape_json_str(k)))
            .collect();
        println!(
            "{{\"total\":{total},\"matched\":{matched},\"skipped_malformed\":{skipped_malformed},\"by_level\":{{{}}}}}",
            levels_json.join(",")
        );
    } else {
        for line in out_lines {
            println!("{line}");
        }
    }
}
