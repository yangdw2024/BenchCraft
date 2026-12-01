use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::{self, Read};
use std::process;

#[derive(Clone, Debug)]
enum JsonValue {
    Null,
    Bool(bool),
    Number(String),
    String(String),
    Array(Vec<JsonValue>),
    Object(Vec<(String, JsonValue)>),
}

impl JsonValue {
    fn get(&self, key: &str) -> Option<&JsonValue> {
        if let JsonValue::Object(entries) = self {
            for (k, v) in entries {
                if k == key {
                    return Some(v);
                }
            }
        }
        None
    }

    fn as_py_str(&self) -> String {
        match self {
            JsonValue::Null => "None".to_string(),
            JsonValue::Bool(true) => "True".to_string(),
            JsonValue::Bool(false) => "False".to_string(),
            JsonValue::Number(s) => s.clone(),
            JsonValue::String(s) => s.clone(),
            JsonValue::Array(_) | JsonValue::Object(_) => String::new(),
        }
    }

    fn to_compact_json(&self) -> String {
        let mut out = String::new();
        self.write_compact(&mut out);
        out
    }

    fn write_compact(&self, out: &mut String) {
        match self {
            JsonValue::Null => out.push_str("null"),
            JsonValue::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
            JsonValue::Number(n) => out.push_str(n),
            JsonValue::String(s) => write_json_string(s, out),
            JsonValue::Array(arr) => {
                out.push('[');
                for (i, v) in arr.iter().enumerate() {
                    if i > 0 {
                        out.push(',');
                    }
                    v.write_compact(out);
                }
                out.push(']');
            }
            JsonValue::Object(entries) => {
                out.push('{');
                for (i, (k, v)) in entries.iter().enumerate() {
                    if i > 0 {
                        out.push(',');
                    }
                    write_json_string(k, out);
                    out.push(':');
                    v.write_compact(out);
                }
                out.push('}');
            }
        }
    }
}

fn write_json_string(s: &str, out: &mut String) {
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\x08' => out.push_str("\\b"),
            '\x0c' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

struct JsonParser<'a> {
    bytes: &'a [u8],
    pos: usize,
}

impl<'a> JsonParser<'a> {
    fn new(input: &'a str) -> Self {
        Self {
            bytes: input.as_bytes(),
            pos: 0,
        }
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

    fn next_byte(&mut self) -> Option<u8> {
        let b = self.bytes.get(self.pos).copied()?;
        self.pos += 1;
        Some(b)
    }

    fn parse(&mut self) -> Result<JsonValue, ()> {
        self.skip_ws();
        let val = self.parse_value()?;
        self.skip_ws();
        if self.pos != self.bytes.len() {
            return Err(());
        }
        Ok(val)
    }

    fn parse_value(&mut self) -> Result<JsonValue, ()> {
        self.skip_ws();
        match self.peek().ok_or(())? {
            b'n' => self.parse_null(),
            b't' | b'f' => self.parse_bool(),
            b'"' => self.parse_string().map(JsonValue::String),
            b'[' => self.parse_array(),
            b'{' => self.parse_object(),
            b'-' | b'0'..=b'9' => self.parse_number(),
            _ => Err(()),
        }
    }

    fn parse_null(&mut self) -> Result<JsonValue, ()> {
        if self.bytes[self.pos..].starts_with(b"null") {
            self.pos += 4;
            Ok(JsonValue::Null)
        } else {
            Err(())
        }
    }

    fn parse_bool(&mut self) -> Result<JsonValue, ()> {
        if self.bytes[self.pos..].starts_with(b"true") {
            self.pos += 4;
            Ok(JsonValue::Bool(true))
        } else if self.bytes[self.pos..].starts_with(b"false") {
            self.pos += 5;
            Ok(JsonValue::Bool(false))
        } else {
            Err(())
        }
    }

    fn parse_number(&mut self) -> Result<JsonValue, ()> {
        let start = self.pos;
        if self.peek() == Some(b'-') {
            self.pos += 1;
        }
        match self.peek() {
            Some(b'0') => self.pos += 1,
            Some(b'1'..=b'9') => {
                self.pos += 1;
                while matches!(self.peek(), Some(b'0'..=b'9')) {
                    self.pos += 1;
                }
            }
            _ => return Err(()),
        }
        if self.peek() == Some(b'.') {
            self.pos += 1;
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err(());
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }
        if matches!(self.peek(), Some(b'e' | b'E')) {
            self.pos += 1;
            if matches!(self.peek(), Some(b'+' | b'-')) {
                self.pos += 1;
            }
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err(());
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }
        let s = std::str::from_utf8(&self.bytes[start..self.pos]).map_err(|_| ())?;
        Ok(JsonValue::Number(s.to_string()))
    }

    fn parse_hex4(&mut self) -> Result<u16, ()> {
        if self.pos + 4 > self.bytes.len() {
            return Err(());
        }
        let hex = std::str::from_utf8(&self.bytes[self.pos..self.pos + 4]).map_err(|_| ())?;
        self.pos += 4;
        u16::from_str_radix(hex, 16).map_err(|_| ())
    }

    fn parse_string(&mut self) -> Result<String, ()> {
        if self.next_byte() != Some(b'"') {
            return Err(());
        }
        let mut out = String::new();
        loop {
            let b = self.next_byte().ok_or(())?;
            match b {
                b'"' => return Ok(out),
                b'\\' => {
                    let esc = self.next_byte().ok_or(())?;
                    match esc {
                        b'"' => out.push('"'),
                        b'\\' => out.push('\\'),
                        b'/' => out.push('/'),
                        b'b' => out.push('\x08'),
                        b'f' => out.push('\x0c'),
                        b'n' => out.push('\n'),
                        b'r' => out.push('\r'),
                        b't' => out.push('\t'),
                        b'u' => {
                            let code1 = self.parse_hex4()?;
                            if (0xD800..=0xDBFF).contains(&code1) {
                                if self.next_byte() != Some(b'\\') || self.next_byte() != Some(b'u') {
                                    return Err(());
                                }
                                let code2 = self.parse_hex4()?;
                                if !(0xDC00..=0xDFFF).contains(&code2) {
                                    return Err(());
                                }
                                let cp = 0x10000
                                    + (((code1 as u32 - 0xD800) << 10) | (code2 as u32 - 0xDC00));
                                let ch = char::from_u32(cp).ok_or(())?;
                                out.push(ch);
                            } else {
                                let ch = char::from_u32(code1 as u32).ok_or(())?;
                                out.push(ch);
                            }
                        }
                        _ => return Err(()),
                    }
                }
                0x00..=0x1F => return Err(()),
                _ => {
                    let start = self.pos - 1;
                    let width = if b < 0x80 {
                        1
                    } else if b & 0xE0 == 0xC0 {
                        2
                    } else if b & 0xF0 == 0xE0 {
                        3
                    } else if b & 0xF8 == 0xF0 {
                        4
                    } else {
                        return Err(());
                    };
                    if start + width > self.bytes.len() {
                        return Err(());
                    }
                    self.pos = start + width;
                    let s = std::str::from_utf8(&self.bytes[start..self.pos]).map_err(|_| ())?;
                    out.push_str(s);
                }
            }
        }
    }

    fn parse_array(&mut self) -> Result<JsonValue, ()> {
        self.next_byte(); // '['
        self.skip_ws();
        let mut items = Vec::new();
        if self.peek() == Some(b']') {
            self.pos += 1;
            return Ok(JsonValue::Array(items));
        }
        loop {
            items.push(self.parse_value()?);
            self.skip_ws();
            match self.next_byte() {
                Some(b',') => continue,
                Some(b']') => return Ok(JsonValue::Array(items)),
                _ => return Err(()),
            }
        }
    }

    fn parse_object(&mut self) -> Result<JsonValue, ()> {
        self.next_byte(); // '{'
        self.skip_ws();
        let mut entries = Vec::new();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            return Ok(JsonValue::Object(entries));
        }
        loop {
            self.skip_ws();
            let key = self.parse_string()?;
            self.skip_ws();
            if self.next_byte() != Some(b':') {
                return Err(());
            }
            let val = self.parse_value()?;
            entries.push((key, val));
            self.skip_ws();
            match self.next_byte() {
                Some(b',') => continue,
                Some(b'}') => return Ok(JsonValue::Object(entries)),
                _ => return Err(()),
            }
        }
    }
}

fn is_leap_year(y: i64) -> bool {
    (y % 4 == 0 && y % 100 != 0) || (y % 400 == 0)
}

fn days_in_month(y: i64, m: u32) -> u32 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            if is_leap_year(y) {
                29
            } else {
                28
            }
        }
        _ => 0,
    }
}

fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = y - if m <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let doy = (153 * (m + if m > 2 { -3 } else { 9 }) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

fn parse_digits(s: &str) -> Result<i64, String> {
    if s.is_empty() || !s.bytes().all(|b| b.is_ascii_digit()) {
        return Err("invalid digits".to_string());
    }
    s.parse::<i64>().map_err(|_| "invalid number".to_string())
}

fn parse_iso(val: &str) -> Result<i128, String> {
    let err = || format!("Invalid ISO timestamp: {}", val);
    if val.len() < 20 {
        return Err(err());
    }
    let b = val.as_bytes();
    if b[4] != b'-' || b[7] != b'-' || (b[10] != b'T' && b[10] != b't' && b[10] != b' ') {
        return Err(err());
    }
    if b[13] != b':' || b[16] != b':' {
        return Err(err());
    }
    let year = parse_digits(&val[0..4]).map_err(|_| err())?;
    let month = parse_digits(&val[5..7]).map_err(|_| err())? as u32;
    let day = parse_digits(&val[8..10]).map_err(|_| err())? as u32;
    let hour = parse_digits(&val[11..13]).map_err(|_| err())?;
    let minute = parse_digits(&val[14..16]).map_err(|_| err())?;
    let second = parse_digits(&val[17..19]).map_err(|_| err())?;

    if !(1..=12).contains(&month) {
        return Err(err());
    }
    let dim = days_in_month(year, month);
    if day < 1 || day > dim {
        return Err(err());
    }
    if !(0..=23).contains(&hour) || !(0..=59).contains(&minute) || !(0..=59).contains(&second) {
        return Err(err());
    }

    let mut rest = &val[19..];
    let mut nanos: i128 = 0;
    if let Some(after_dot) = rest.strip_prefix('.') {
        let frac_len = after_dot
            .bytes()
            .take_while(|c| c.is_ascii_digit())
            .count();
        if frac_len == 0 {
            return Err(err());
        }
        let frac_str = &after_dot[..frac_len];
        let mut mul: i128 = 100_000_000;
        for ch in frac_str.bytes().take(9) {
            nanos += ((ch - b'0') as i128) * mul;
            mul /= 10;
        }
        rest = &after_dot[frac_len..];
    }

    let tz_offset_secs: i64 = if rest == "Z" {
        0
    } else if rest.len() == 6 && (rest.starts_with('+') || rest.starts_with('-')) {
        let sign: i64 = if rest.starts_with('+') { 1 } else { -1 };
        if rest.as_bytes()[3] != b':' {
            return Err(err());
        }
        let tz_h = parse_digits(&rest[1..3]).map_err(|_| err())?;
        let tz_m = parse_digits(&rest[4..6]).map_err(|_| err())?;
        if !(0..=23).contains(&tz_h) || !(0..=59).contains(&tz_m) {
            return Err(err());
        }
        sign * (tz_h * 3600 + tz_m * 60)
    } else {
        return Err(err());
    };

    let days = days_from_civil(year, month as i64, day as i64);
    let utc_secs = days * 86400 + hour * 3600 + minute * 60 + second - tz_offset_secs;
    Ok((utc_secs as i128) * 1_000_000_000 + nanos)
}

struct Config {
    file: String,
    level: Option<String>,
    since: Option<i128>,
    until: Option<i128>,
    grep: Option<String>,
    limit: Option<usize>,
    summary: bool,
}

fn parse_args() -> Result<Config, String> {
    let args: Vec<String> = env::args().skip(1).collect();
    let mut file = "-".to_string();
    let mut level: Option<String> = None;
    let mut since_str: Option<String> = None;
    let mut until_str: Option<String> = None;
    let mut grep: Option<String> = None;
    let mut limit_str: Option<String> = None;
    let mut summary = false;

    let mut i = 0;
    while i < args.len() {
        let arg = &args[i];
        let (flag, inline_val) = if let Some(eq_idx) = arg.find('=') {
            (&arg[..eq_idx], Some(&arg[eq_idx + 1..]))
        } else {
            (arg.as_str(), None)
        };

        let mut take_val = |flag_name: &str| -> Result<String, String> {
            if let Some(v) = inline_val {
                Ok(v.to_string())
            } else {
                i += 1;
                if i >= args.len() {
                    Err(format!("argument {} expected one argument", flag_name))
                } else {
                    Ok(args[i].clone())
                }
            }
        };

        match flag {
            "--file" => file = take_val("--file")?,
            "--level" => level = Some(take_val("--level")?),
            "--since" => since_str = Some(take_val("--since")?),
            "--until" => until_str = Some(take_val("--until")?),
            "--grep" => grep = Some(take_val("--grep")?),
            "--limit" => limit_str = Some(take_val("--limit")?),
            "--summary" => {
                if inline_val.is_some() {
                    return Err("argument --summary does not take a value".to_string());
                }
                summary = true;
            }
            _ => return Err(format!("unrecognized arguments: {}", arg)),
        }
        i += 1;
    }

    let since = match since_str {
        Some(s) => Some(parse_iso(&s)?),
        None => None,
    };
    let until = match until_str {
        Some(s) => Some(parse_iso(&s)?),
        None => None,
    };
    let limit = match limit_str {
        Some(s) => {
            let n: i64 = s
                .parse()
                .map_err(|_| format!("invalid int value for --limit: {}", s))?;
            if n <= 0 {
                return Err("--limit must be positive".to_string());
            }
            Some(n as usize)
        }
        None => None,
    };

    Ok(Config {
        file,
        level: level.map(|l| l.to_uppercase()),
        since,
        until,
        grep,
        limit,
        summary,
    })
}

fn main() {
    let cfg = match parse_args() {
        Ok(c) => c,
        Err(e) => {
            eprintln!("error: {}", e);
            process::exit(2);
        }
    };

    let raw_bytes = if cfg.file == "-" {
        let mut buf = Vec::new();
        if let Err(e) = io::stdin().read_to_end(&mut buf) {
            eprintln!("error: failed to read stdin: {}", e);
            process::exit(1);
        }
        buf
    } else {
        match fs::read(&cfg.file) {
            Ok(b) => b,
            Err(e) => {
                eprintln!("error: failed to read {}: {}", cfg.file, e);
                process::exit(1);
            }
        }
    };

    let text = String::from_utf8_lossy(&raw_bytes);

    let mut total: usize = 0;
    let mut matched: usize = 0;
    let mut skipped: usize = 0;
    let mut by_level: BTreeMap<String, usize> = BTreeMap::new();
    let mut out_lines: Vec<String> = Vec::new();

    for raw in text.lines() {
        let s = raw.trim();
        if s.is_empty() {
            continue;
        }
        total += 1;

        let rec = match JsonParser::new(s).parse() {
            Ok(val @ JsonValue::Object(_)) => val,
            _ => {
                skipped += 1;
                continue;
            }
        };

        let lvl = rec
            .get("level")
            .map(|v| v.as_py_str().to_uppercase())
            .unwrap_or_default();

        if let Some(ref target_lvl) = cfg.level {
            if &lvl != target_lvl {
                continue;
            }
        }

        if let Some(ref pat) = cfg.grep {
            let msg = rec.get("msg").map(|v| v.as_py_str()).unwrap_or_default();
            if !msg.contains(pat.as_str()) {
                continue;
            }
        }

        if cfg.since.is_some() || cfg.until.is_some() {
            let ts_raw = match rec.get("ts") {
                Some(JsonValue::String(ts)) => ts,
                _ => continue,
            };
            let ts_dt = match parse_iso(ts_raw) {
                Ok(dt) => dt,
                Err(_) => {
                    skipped += 1;
                    continue;
                }
            };
            if let Some(since_dt) = cfg.since {
                if ts_dt < since_dt {
                    continue;
                }
            }
            if let Some(until_dt) = cfg.until {
                if ts_dt > until_dt {
                    continue;
                }
            }
        }

        matched += 1;
        let key = if lvl.is_empty() {
            "UNKNOWN".to_string()
        } else {
            lvl
        };
        *by_level.entry(key).or_insert(0) += 1;

        if cfg.limit.map_or(true, |lim| out_lines.len() < lim) {
            out_lines.push(rec.to_compact_json());
        }
    }

    if cfg.summary {
        let mut by_level_entries = Vec::with_capacity(by_level.len());
        for (k, v) in by_level {
            by_level_entries.push((k, JsonValue::Number(v.to_string())));
        }
        let summary_obj = JsonValue::Object(vec![
            ("total".to_string(), JsonValue::Number(total.to_string())),
            ("matched".to_string(), JsonValue::Number(matched.to_string())),
            (
                "skipped_malformed".to_string(),
                JsonValue::Number(skipped.to_string()),
            ),
            (
                "by_level".to_string(),
                JsonValue::Object(by_level_entries),
            ),
        ]);
        println!("{}", summary_obj.to_compact_json());
    } else {
        for line in out_lines {
            println!("{}", line);
        }
    }
}
