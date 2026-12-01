use std::env;
import std::fs;
import std::io::{self, Read};
import std::process;

// Since no external dependencies are allowed, we implement a lightweight JSON parser/serializer,
// datetime parser, and CLI argument parser matching the exact behavior of logslice.py.

#[derive(Debug, Clone, PartialEq)]
enum JsonValue {
    Null,
    Bool(bool),
    Number(f64),
    String(String),
    Array(Vec<JsonValue>),
    Object(Vec<(String, JsonValue)>),
}

impl JsonValue {
    fn get_key(&self, key: &str) -> Option<&JsonValue> {
        if let JsonValue::Object(fields) = self {
            for (k, v) in fields {
                if k == key {
                    return Some(v);
                }
            }
        }
        None
    }

    fn as_str(&self) -> Option<&str> {
        if let JsonValue::String(s) = self {
            Some(s)
        } else {
            None
        }
    }

    fn to_compact_string(&self) -> String {
        match self {
            JsonValue::Null => "null".to_string(),
            JsonValue::Bool(b) => b.to_string(),
            JsonValue::Number(n) => {
                if n.fract() == 0.0 && !n.is_infinite() && !n.is_nan() {
                    (*n as i64).to_string()
                } else {
                    n.to_string()
                }
            }
            JsonValue::String(s) => {
                let mut res = String::new();
                res.push('"');
                for c in s.chars() {
                    match c {
                        '"' => res.push_str("\\\""),
                        '\\' => res.push_str("\\\\"),
                        '\n' => res.push_str("\\n"),
                        '\r' => res.push_str("\\r"),
                        '\t' => res.push_str("\\t"),
                        _ => res.push(c),
                    }
                }
                res.push('"');
                res
            }
            JsonValue::Array(arr) => {
                let mut res = String::new();
                res.push('[');
                for (i, v) in arr.iter().enumerate() {
                    if i > 0 {
                        res.push(',');
                    }
                    res.push_str(&v.to_compact_string());
                }
                res.push(']');
                res
            }
            JsonValue::Object(obj) => {
                let mut res = String::new();
                res.push('{');
                for (i, (k, v)) in obj.iter().enumerate() {
                    if i > 0 {
                        res.push(',');
                    }
                    // Serialize key as string
                    res.push('"');
                    res.push_str(k);
                    res.push_str("\":");
                    res.push_str(&v.to_compact_string());
                }
                res.push('}');
                res
            }
        }
    }
}

struct JsonParser<'a> {
    chars: std::iter::Peekable<std::str::CharIndices<'a>>,
    input: &'a str,
}

impl<'a> JsonParser<'a> {
    fn new(input: &'a str) -> Self {
        Self {
            chars: input.char_indices().peekable(),
            input,
        }
    }

    fn skip_whitespace(&mut self) {
        while let Some(&(_, c)) = self.chars.peek() {
            if c.is_whitespace() {
                self.chars.next();
            } else {
                break;
            }
        }
    }

    fn parse_value(&mut self) -> Result<JsonValue, String> {
        self.skip_whitespace();
        let (_, c) = self.chars.peek().ok_or("Unexpected end of input")?;
        match c {
            'n' => {
                self.expect_literal("null")?;
                Ok(JsonValue::Null)
            }
            't' => {
                self.expect_literal("true")?;
                Ok(JsonValue::Bool(true))
            }
            'f' => {
                self.expect_literal("false")?;
                Ok(JsonValue::Bool(false))
            }
            '"' => Ok(JsonValue::String(self.parse_string()?)),
            '[' => Ok(JsonValue::Array(self.parse_array()?)),
            '{' => Ok(JsonValue::Object(self.parse_object()?)),
            '-' | '0'..='9' => Ok(JsonValue::Number(self.parse_number()?)),
            _ => Err(format!("Invalid character: {}", c)),
        }
    }

    fn expect_literal(&mut self, lit: &str) -> Result<(), String> {
        for expected in lit.chars() {
            let (_, c) = self.chars.next().ok_or("Unexpected end of input")?;
            if c != expected {
                return Err(format!("Expected {}, found {}", expected, c));
            }
        }
        Ok(())
    }

    fn parse_string(&mut self) -> Result<String, String> {
        let (start_idx, _) = self.chars.next().unwrap(); // consume opening quote
        assert_eq!(self.input[start_idx..].chars().next().unwrap(), '"');
        let mut s = String::new();
        loop {
            let (_, c) = self.chars.next().ok_or("Unterminated string")?;
            if c == '"' {
                break;
            }
            if c == '\\' {
                let (_, esc) = self.chars.next().ok_or("Unterminated escape sequence")?;
                match esc {
                    '"' => s.push('"'),
                    '\\' => s.push('\\'),
                    '/' => s.push('/'),
                    'b' => s.push('\x08'),
                    'f' => s.push('\x0C'),
                    'n' => s.push('\n'),
                    'r' => s.push('\r'),
                    't' => s.push('\t'),
                    _ => s.push(esc),
                }
            } else {
                s.push(c);
            }
        }
        Ok(s)
    }

    fn parse_array(&mut self) -> Result<Vec<JsonValue>, String> {
        self.chars.next(); // consume '['
        let mut arr = Vec::new();
        self.skip_whitespace();
        if let Some(&(_, ']')) = self.chars.peek() {
            self.chars.next();
            return Ok(arr);
        }
        loop {
            arr.push(self.parse_value()?);
            self.skip_whitespace();
            let (_, c) = self.chars.next().ok_or("Unterminated array")?;
            if c == ']' {
                break;
            } else if c == ',' {
                self.skip_whitespace();
            } else {
                return Err(format!("Expected ',' or ']', found {}", c));
            }
        }
        Ok(arr)
    }

    fn parse_object(&mut self) -> Result<Vec<(String, JsonValue)>, String> {
        self.chars.next(); // consume '{'
        let mut obj = Vec::new();
        self.skip_whitespace();
        if let Some(&(_, '}')) = self.chars.peek() {
            self.chars.next();
            return Ok(obj);
        }
        loop {
            self.skip_whitespace();
            let (_, c) = self.chars.peek().ok_or("Unterminated object")?;
            if *c != '"' {
                return Err(format!("Expected string key, found {}", c));
            }
            let key = self.parse_string()?;
            self.skip_whitespace();
            let (_, colon) = self.chars.next().ok_or("Unterminated object")?;
            if colon != ':' {
                return Err(format!("Expected ':', found {}", colon));
            }
            let val = self.parse_value()?;
            obj.push((key, val));
            self.skip_whitespace();
            let (_, c) = self.chars.next().ok_or("Unterminated object")?;
            if c == '}' {
                break;
            } else if c == ',' {
                self.skip_whitespace();
            } else {
                return Err(format!("Expected ',' or '}}', found {}", c));
            }
        }
        Ok(obj)
    }

    fn parse_number(&mut self) -> Result<f64, String> {
        let start = self.chars.peek().unwrap().0;
        // Consume valid number characters
        while let Some(&(_, c)) = self.chars.peek() {
            if c.is_ascii_digit() || c == '.' || c == '-' || c == '+' || c == 'e' || c == 'E' {
                self.chars.next();
            } else {
                break;
            }
        }
        let s = &self.input[start..self.chars.peek().map(|x| x.0).unwrap_or(self.input.len())];
        s.parse::<f64>().map_err(|e| format!("Invalid number {}: {}", s, e))
    }
}

fn parse_json(s: &str) -> Result<JsonValue, String> {
    let mut parser = JsonParser::new(s);
    let val = parser.parse_value()?;
    parser.skip_whitespace();
    if parser.chars.peek().is_some() {
        return Err("Extra characters after JSON".to_string());
    }
    Ok(val)
}

// Minimal DateTime representation for ISO8601 parsing (UTC epoch seconds + nanoseconds)
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct DateTimeUtc {
    epoch_seconds: i64,
}

fn parse_iso(val: &str) -> Result<DateTimeUtc, String> {
    let normalized = val.replace('Z', "+00:00");
    // Format expected: YYYY-MM-DDTHH:MM:SS[.ffffff][+/-HH:MM]
    if normalized.len() < 19 {
        return Err(format!("Invalid ISO timestamp: {}", val));
    }
    let date_part = &normalized[0..10];
    let time_part = &normalized[11..19];

    let year: i64 = date_part[0..4].parse().map_err(|_| format!("Invalid ISO timestamp: {}", val))?;
    let month: i64 = date_part[5..7].parse().map_err(|_| format!("Invalid ISO timestamp: {}", val))?;
    let day: i64 = date_part[8..10].parse().map_err(|_| format!("Invalid ISO timestamp: {}", val))?;

    let hour: i64 = time_part[0..2].parse().map_err(|_| format!("Invalid ISO timestamp: {}", val))?;
    let minute: i64 = time_part[3..5].parse().map_err(|_| format!("Invalid ISO timestamp: {}", val))?;
    let second: i64 = time_part[6..8].parse().map_err(|_| format!("Invalid ISO timestamp: {}", val))?;

    let mut idx = 19;
    let bytes = normalized.as_bytes();

    // Optional fractional seconds
    if idx < bytes.len() && bytes[idx] == b'.' {
        idx += 1;
        while idx < bytes.len() && bytes[idx].is_ascii_digit() {
            idx += 1;
        }
    }

    // Timezone offset
    if idx >= bytes.len() {
        return Err(format!("Invalid ISO timestamp: missing timezone: {}", val));
    }

    let tz_str = &normalized[idx..];
    if tz_str.len() != 6 || (tz_str.starts_with('+') || tz_str.starts_with('-')) == false {
        return Err(format!("Invalid ISO timestamp: {}", val));
    }

    let tz_sign = if tz_str.starts_with('+') { 1 } else { -1 };
    let tz_h: i64 = tz_str[1..3].parse().map_err(|_| format!("Invalid ISO timestamp: {}", val))?;
    let tz_m: i64 = tz_str[4..6].parse().map_err(|_| format!("Invalid ISO timestamp: {}", val))?;
    let tz_offset_secs = tz_sign * (tz_h * 3600 + tz_m * 60);

    // Convert Gregorian date to epoch seconds
    let epoch_days = days_from_civil(year, month, day).ok_or_else(|| format!("Invalid ISO timestamp: {}", val))?;
    let local_seconds = epoch_days * 86400 + hour * 3600 + minute * 60 + second;
    let utc_seconds = local_seconds - tz_offset_secs;

    Ok(DateTimeUtc { epoch_seconds: utc_seconds })
}

fn days_from_civil(y: i64, m: i64, d: i64) -> Option<i64> {
    if m < 1 || m > 12 || d < 1 || d > 31 {
        return None;
    }
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = (y - era * 400) as u64;
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy as u64;
    Some(era * 146097 + doe as i64 - 719468)
}

struct Args {
    file: String,
    level: Option<String>,
    since: Option<String>,
    until: Option<String>,
    grep: Option<String>,
    limit: Option<usize>,
    summary: bool,
}

fn parse_args() -> Result<Args, String> {
    let args: Vec<String> = env::args().collect();
    let mut file = "-".to_string();
    let mut level = None;
    let mut since = None;
    let mut until = None;
    let mut grep = None;
    let mut limit = None;
    let mut summary = false;

    let mut i = 1;
    while i < args.len() {
        match args[i].as_str() {
            "--file" => {
                if i + 1 >= args.len() {
                    return Err("--file requires an argument".to_string());
                }
                file = args[i + 1].clone();
                i += 2;
            }
            "--level" => {
                if i + 1 >= args.len() {
                    return Err("--level requires an argument".to_string());
                }
                level = Some(args[i + 1].clone());
                i += 2;
            }
            "--since" => {
                if i + 1 >= args.len() {
                    return Err("--since requires an argument".to_string());
                }
                since = Some(args[i + 1].clone());
                i += 2;
            }
            "--until" => {
                if i + 1 >= args.len() {
                    return Err("--until requires an argument".to_string());
                }
                until = Some(args[i + 1].clone());
                i += 2;
            }
            "--grep" => {
                if i + 1 >= args.len() {
                    return Err("--grep requires an argument".to_string());
                }
                grep = Some(args[i + 1].clone());
                i += 2;
            }
            "--limit" => {
                if i + 1 >= args.len() {
                    return Err("--limit requires an argument".to_string());
                }
                let val = args[i + 1]
                    .parse::<isize>()
                    .map_err(|_| "--limit must be an integer".to_string())?;
                if val <= 0 {
                    return Err("--limit must be positive".to_string());
                }
                limit = Some(val as usize);
                i += 2;
            }
            "--summary" => {
                summary = true;
                i += 1;
            }
            other => {
                return Err(format!("unrecognized arguments: {}", other));
            }
        }
    }

    Ok(Args {
        file,
        level,
        since,
        until,
        grep,
        limit,
        summary,
    })
}

fn real_main() -> Result<(), String> {
    let args = match parse_args() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("error: {}", e);
            process::exit(2);
        }
    };

    let since_dt = match args.since {
        Some(ref s) => Some(parse_iso(s).map_err(|e| {
            eprintln!("error: {}", e);
            process::exit(2);
        })?),
        None => None,
    };

    let until_dt = match args.until {
        Some(ref s) => Some(parse_iso(s).map_err(|e| {
            eprintln!("error: {}", e);
            process::exit(2);
        })?),
        None => None,
    };

    let raw_bytes = if args.file == "-" {
        let mut buf = Vec::new();
        io::stdin().read_to_end(&mut buf).map_err(|e| e.to_string())?;
        buf
    } else {
        fs::read(&args.file).map_err(|e| e.to_string())?
    };

    let text = String::from_utf8_lossy(&raw_bytes);

    let mut total = 0;
    let mut matched = 0;
    let mut skipped = 0;
    let mut by_level: Vec<(String, usize)> = Vec::new();
    let mut out_lines = Vec::new();

    for line in text.lines() {
        let s = line.trim();
        if s.is_empty() {
            continue;
        }
        total += 1;

        let rec = match parse_json(s) {
            Ok(JsonValue::Object(obj)) => JsonValue::Object(obj),
            _ => {
                skipped += 1;
                continue;
            }
        };

        let lvl = match rec.get_key("level") {
            Some(v) => match v.as_str() {
                Some(st) => st.to_uppercase(),
                None => format!("{:?}", v).to_uppercase(),
            },
            None => "".to_string(),
        };

        if let Some(ref req_level) = args.level {
            if lvl != req_level.to_uppercase() {
                continue;
            }
        }

        if let Some(ref grep_str) = args.grep {
            let msg_str = match rec.get_key("msg") {
                Some(v) => match v.as_str() {
                    Some(st) => st.to_string(),
                    None => v.to_compact_string(),
                },
                None => "".to_string(),
            };
            if !msg_str.contains(grep_str) {
                continue;
            }
        }

        if since_dt.is_some() || until_dt.is_some() {
            let ts_raw = match rec.get_key("ts") {
                Some(v) => match v.as_str() {
                    Some(st) => st,
                    None => {
                        continue;
                    }
                },
                None => {
                    continue;
                }
            };

            let ts_dt = match parse_iso(ts_raw) {
                Ok(dt) => dt,
                Err(_) => {
                    skipped += 1;
                    continue;
                }
            };

            if let Some(s_dt) = since_dt {
                if ts_dt < s_dt {
                    continue;
                }
            }
            if let Some(u_dt) = until_dt {
                if ts_dt > u_dt {
                    continue;
                }
            }
        }

        matched += 1;
        let effective_lvl = if lvl.is_empty() { "UNKNOWN".to_string() } else { lvl };
        if let Some(pos) = by_level.iter().position(|(l, _)| l == &effective_lvl) {
            by_level[pos].1 += 1;
        } else {
            by_level.push((effective_lvl, 1));
        }

        if args.limit.is_none() || out_lines.len() < args.limit.unwrap() {
            out_lines.push(rec.to_compact_string());
        }
    }

    if args.summary {
        by_level.sort_by(|a, b| a.0.cmp(&b.0));
        let mut by_level_json = String::new();
        by_level_json.push('{');
        for (i, (l, count)) in by_level.iter().enumerate() {
            if i > 0 {
                by_level_json.push(',');
            }
            by_level_json.push('"');
            by_level_json.push_str(l);
            by_level_json.push_str("\":");
            by_level_json.push_str(&count.to_string());
        }
        by_level_json.push('}');

        println!(
            "{{\"total\":{},\"matched\":{},\"skipped_malformed\":{},\"by_level\":{}}}",
            total, matched, skipped, by_level_json
        );
    } else {
        for line in out_lines {
            println!("{}", line);
        }
    }

    Ok(())
}

fn main() {
    if let Err(e) = real_main() {
        eprintln!("error: {}", e);
        process::exit(2);
    }
}
