use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::{self, BufWriter, Read, Write};
use std::process;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Timestamp {
    secs: i64,
    nanos: u32,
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

fn days_from_civil(y: i64, m: u32, d: u32) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = (y - era * 400) as u64;
    let m_adj = if m > 2 { m - 3 } else { m + 9 } as u64;
    let doy = (153 * m_adj + 2) / 5 + (d as u64) - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + (doe as i64) - 719468
}

fn parse_digits(b: &[u8]) -> Option<u32> {
    if b.is_empty() {
        return None;
    }
    let mut val: u32 = 0;
    for &ch in b {
        if !ch.is_ascii_digit() {
            return None;
        }
        val = val.checked_mul(10)?.checked_add((ch - b'0') as u32)?;
    }
    Some(val)
}

fn parse_iso(val: &str) -> Result<Timestamp, String> {
    let err = || format!("Invalid ISO timestamp: {}", val);
    let b = val.as_bytes();
    // Minimum: YYYY-MM-DDTHH:MMZ (17 bytes)
    if b.len() < 17 {
        return Err(err());
    }
    if b[4] != b'-' || b[7] != b'-' {
        return Err(err());
    }
    let year = parse_digits(&b[0..4]).ok_or_else(err)? as i64;
    let month = parse_digits(&b[5..7]).ok_or_else(err)?;
    let day = parse_digits(&b[8..10]).ok_or_else(err)?;
    if year < 1 || !(1..=12).contains(&month) || day < 1 || day > days_in_month(year, month) {
        return Err(err());
    }
    if b[10] != b'T' && b[10] != b't' && b[10] != b' ' {
        return Err(err());
    }
    if b.len() < 16 || b[13] != b':' {
        return Err(err());
    }
    let hour = parse_digits(&b[11..13]).ok_or_else(err)?;
    let minute = parse_digits(&b[14..16]).ok_or_else(err)?;
    if hour > 23 || minute > 59 {
        return Err(err());
    }

    let mut pos = 16;
    let mut second = 0u32;
    let mut nanos = 0u32;

    if pos < b.len() && b[pos] == b':' {
        if pos + 3 > b.len() {
            return Err(err());
        }
        second = parse_digits(&b[pos + 1..pos + 3]).ok_or_else(err)?;
        if second > 59 {
            return Err(err());
        }
        pos += 3;

        if pos < b.len() && (b[pos] == b'.' || b[pos] == b',') {
            pos += 1;
            let frac_start = pos;
            while pos < b.len() && b[pos].is_ascii_digit() {
                pos += 1;
            }
            let frac_len = pos - frac_start;
            if frac_len == 0 {
                return Err(err());
            }
            let mut scale = 100_000_000u32;
            for &ch in &b[frac_start..pos.min(frac_start + 9)] {
                nanos += ((ch - b'0') as u32) * scale;
                scale /= 10;
            }
        }
    }

    if pos >= b.len() {
        return Err(err());
    }

    let offset_secs: i64 = match b[pos] {
        b'Z' | b'z' => {
            pos += 1;
            0
        }
        b'+' | b'-' => {
            let sign: i64 = if b[pos] == b'+' { 1 } else { -1 };
            pos += 1;
            let rem = &b[pos..];
            if rem.len() == 5 && rem[2] == b':' {
                let oh = parse_digits(&rem[0..2]).ok_or_else(err)?;
                let om = parse_digits(&rem[3..5]).ok_or_else(err)?;
                if oh > 23 || om > 59 {
                    return Err(err());
                }
                pos += 5;
                sign * ((oh as i64) * 3600 + (om as i64) * 60)
            } else if rem.len() == 8 && rem[2] == b':' && rem[5] == b':' {
                let oh = parse_digits(&rem[0..2]).ok_or_else(err)?;
                let om = parse_digits(&rem[3..5]).ok_or_else(err)?;
                let os = parse_digits(&rem[6..8]).ok_or_else(err)?;
                if oh > 23 || om > 59 || os > 59 {
                    return Err(err());
                }
                pos += 8;
                sign * ((oh as i64) * 3600 + (om as i64) * 60 + (os as i64))
            } else {
                return Err(err());
            }
        }
        _ => return Err(err()),
    };

    if pos != b.len() {
        return Err(err());
    }

    let days = days_from_civil(year, month, day);
    let secs = days * 86400 + (hour as i64) * 3600 + (minute as i64) * 60 + (second as i64)
        - offset_secs;
    Ok(Timestamp { secs, nanos })
}

#[derive(Debug, Clone)]
enum JsonValue {
    Null,
    Bool(bool),
    Number(String),
    String(String),
    Array(Vec<JsonValue>),
    Object(Vec<(String, JsonValue)>),
}

impl JsonValue {
    fn to_py_str(&self) -> String {
        match self {
            JsonValue::Null => "None".to_string(),
            JsonValue::Bool(true) => "True".to_string(),
            JsonValue::Bool(false) => "False".to_string(),
            JsonValue::Number(s) => s.clone(),
            JsonValue::String(s) => s.clone(),
            JsonValue::Array(_) | JsonValue::Object(_) => self.to_compact_json(),
        }
    }

    fn write_json(&self, out: &mut String) {
        match self {
            JsonValue::Null => out.push_str("null"),
            JsonValue::Bool(true) => out.push_str("true"),
            JsonValue::Bool(false) => out.push_str("false"),
            JsonValue::Number(s) => out.push_str(s),
            JsonValue::String(s) => write_json_string(s, out),
            JsonValue::Array(arr) => {
                out.push('[');
                for (i, item) in arr.iter().enumerate() {
                    if i > 0 {
                        out.push(',');
                    }
                    item.write_json(out);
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
                    v.write_json(out);
                }
                out.push('}');
            }
        }
    }

    fn to_compact_json(&self) -> String {
        let mut out = String::new();
        self.write_json(&mut out);
        out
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
                let code = c as u32;
                out.push_str(&format!("\\u{:04x}", code));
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
            b't' => self.parse_true(),
            b'f' => self.parse_false(),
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

    fn parse_true(&mut self) -> Result<JsonValue, ()> {
        if self.bytes[self.pos..].starts_with(b"true") {
            self.pos += 4;
            Ok(JsonValue::Bool(true))
        } else {
            Err(())
        }
    }

    fn parse_false(&mut self) -> Result<JsonValue, ()> {
        if self.bytes[self.pos..].starts_with(b"false") {
            self.pos += 5;
            Ok(JsonValue::Bool(false))
        } else {
            Err(())
        }
    }

    fn parse_hex4(&mut self) -> Result<u16, ()> {
        if self.pos + 4 > self.bytes.len() {
            return Err(());
        }
        let mut val: u16 = 0;
        for i in 0..4 {
            let b = self.bytes[self.pos + i];
            let digit = match b {
                b'0'..=b'9' => (b - b'0') as u16,
                b'a'..=b'f' => (b - b'a' + 10) as u16,
                b'A'..=b'F' => (b - b'A' + 10) as u16,
                _ => return Err(()),
            };
            val = (val << 4) | digit;
        }
        self.pos += 4;
        Ok(val)
    }

    fn parse_string(&mut self) -> Result<String, ()> {
        if self.peek() != Some(b'"') {
            return Err(());
        }
        self.pos += 1;
        let mut out = String::new();
        while self.pos < self.bytes.len() {
            let b = self.bytes[self.pos];
            if b == b'"' {
                self.pos += 1;
                return Ok(out);
            }
            if b == b'\\' {
                self.pos += 1;
                let esc = *self.bytes.get(self.pos).ok_or(())?;
                self.pos += 1;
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
                        let code = self.parse_hex4()?;
                        if (0xD800..=0xDBFF).contains(&code) {
                            if self.pos + 2 > self.bytes.len()
                                || self.bytes[self.pos] != b'\\'
                                || self.bytes[self.pos + 1] != b'u'
                            {
                                return Err(());
                            }
                            self.pos += 2;
                            let low = self.parse_hex4()?;
                            if !(0xDC00..=0xDFFF).contains(&low) {
                                return Err(());
                            }
                            let cp = 0x10000
                                + (((code as u32) - 0xD800) << 10)
                                + ((low as u32) - 0xDC00);
                            out.push(char::from_u32(cp).ok_or(())?);
                        } else if (0xDC00..=0xDFFF).contains(&code) {
                            return Err(());
                        } else {
                            out.push(char::from_u32(code as u32).ok_or(())?);
                        }
                    }
                    _ => return Err(()),
                }
            } else if b < 0x20 {
                return Err(());
            } else {
                let s = std::str::from_utf8(&self.bytes[self.pos..]).map_err(|_| ())?;
                let ch = s.chars().next().ok_or(())?;
                out.push(ch);
                self.pos += ch.len_utf8();
            }
        }
        Err(())
    }

    fn parse_number(&mut self) -> Result<JsonValue, ()> {
        let start = self.pos;
        if self.peek() == Some(b'-') {
            self.pos += 1;
        }
        match self.peek().ok_or(())? {
            b'0' => self.pos += 1,
            b'1'..=b'9' => {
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

    fn parse_array(&mut self) -> Result<JsonValue, ()> {
        self.pos += 1; // '['
        let mut items = Vec::new();
        self.skip_ws();
        if self.peek() == Some(b']') {
            self.pos += 1;
            return Ok(JsonValue::Array(items));
        }
        loop {
            items.push(self.parse_value()?);
            self.skip_ws();
            match self.peek().ok_or(())? {
                b',' => {
                    self.pos += 1;
                }
                b']' => {
                    self.pos += 1;
                    return Ok(JsonValue::Array(items));
                }
                _ => return Err(()),
            }
        }
    }

    fn parse_object(&mut self) -> Result<JsonValue, ()> {
        self.pos += 1; // '{'
        let mut entries: Vec<(String, JsonValue)> = Vec::new();
        self.skip_ws();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            return Ok(JsonValue::Object(entries));
        }
        loop {
            self.skip_ws();
            let key = self.parse_string()?;
            self.skip_ws();
            if self.peek() != Some(b':') {
                return Err(());
            }
            self.pos += 1;
            let val = self.parse_value()?;
            if let Some(existing) = entries.iter_mut().find(|(k, _)| k == &key) {
                existing.1 = val;
            } else {
                entries.push((key, val));
            }
            self.skip_ws();
            match self.peek().ok_or(())? {
                b',' => {
                    self.pos += 1;
                }
                b'}' => {
                    self.pos += 1;
                    return Ok(JsonValue::Object(entries));
                }
                _ => return Err(()),
            }
        }
    }
}

struct Args {
    file: String,
    level: Option<String>,
    since: Option<Timestamp>,
    until: Option<Timestamp>,
    grep: Option<String>,
    limit: Option<usize>,
    summary: bool,
}

fn parse_args() -> Result<Args, String> {
    let mut file = "-".to_string();
    let mut level: Option<String> = None;
    let mut since_raw: Option<String> = None;
    let mut until_raw: Option<String> = None;
    let mut grep: Option<String> = None;
    let mut limit_raw: Option<String> = None;
    let mut summary = false;

    let raw_args: Vec<String> = env::args().skip(1).collect();
    let mut i = 0;
    while i < raw_args.len() {
        let arg = &raw_args[i];
        if arg == "-h" || arg == "--help" {
            println!("usage: logslice [--file FILE] [--level LEVEL] [--since ISO8601] [--until ISO8601] [--grep SUBSTR] [--limit N] [--summary]");
            process::exit(0);
        } else if arg == "--summary" {
            summary = true;
            i += 1;
        } else if let Some(val) = arg.strip_prefix("--file=") {
            file = val.to_string();
            i += 1;
        } else if arg == "--file" {
            i += 1;
            file = raw_args
                .get(i)
                .ok_or_else(|| "missing value for --file".to_string())?
                .clone();
            i += 1;
        } else if let Some(val) = arg.strip_prefix("--level=") {
            level = Some(val.to_string());
            i += 1;
        } else if arg == "--level" {
            i += 1;
            level = Some(
                raw_args
                    .get(i)
                    .ok_or_else(|| "missing value for --level".to_string())?
                    .clone(),
            );
            i += 1;
        } else if let Some(val) = arg.strip_prefix("--since=") {
            since_raw = Some(val.to_string());
            i += 1;
        } else if arg == "--since" {
            i += 1;
            since_raw = Some(
                raw_args
                    .get(i)
                    .ok_or_else(|| "missing value for --since".to_string())?
                    .clone(),
            );
            i += 1;
        } else if let Some(val) = arg.strip_prefix("--until=") {
            until_raw = Some(val.to_string());
            i += 1;
        } else if arg == "--until" {
            i += 1;
            until_raw = Some(
                raw_args
                    .get(i)
                    .ok_or_else(|| "missing value for --until".to_string())?
                    .clone(),
            );
            i += 1;
        } else if let Some(val) = arg.strip_prefix("--grep=") {
            grep = Some(val.to_string());
            i += 1;
        } else if arg == "--grep" {
            i += 1;
            grep = Some(
                raw_args
                    .get(i)
                    .ok_or_else(|| "missing value for --grep".to_string())?
                    .clone(),
            );
            i += 1;
        } else if let Some(val) = arg.strip_prefix("--limit=") {
            limit_raw = Some(val.to_string());
            i += 1;
        } else if arg == "--limit" {
            i += 1;
            limit_raw = Some(
                raw_args
                    .get(i)
                    .ok_or_else(|| "missing value for --limit".to_string())?
                    .clone(),
            );
            i += 1;
        } else {
            return Err(format!("unrecognized argument: {}", arg));
        }
    }

    let since = match since_raw {
        Some(ref s) if !s.is_empty() => Some(parse_iso(s)?),
        _ => None,
    };
    let until = match until_raw {
        Some(ref s) if !s.is_empty() => Some(parse_iso(s)?),
        _ => None,
    };
    let limit = match limit_raw {
        Some(ref s) => {
            let n: i64 = s
                .parse()
                .map_err(|_| format!("invalid --limit value: {}", s))?;
            if n <= 0 {
                return Err("--limit must be positive".to_string());
            }
            Some(n as usize)
        }
        None => None,
    };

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

fn main() {
    let args = match parse_args() {
        Ok(a) => a,
        Err(msg) => {
            eprintln!("error: {}", msg);
            process::exit(2);
        }
    };

    let raw_bytes = if args.file == "-" {
        let mut buf = Vec::new();
        if let Err(e) = io::stdin().lock().read_to_end(&mut buf) {
            eprintln!("error: failed to read stdin: {}", e);
            process::exit(1);
        }
        buf
    } else {
        match fs::read(&args.file) {
            Ok(b) => b,
            Err(e) => {
                eprintln!("error: failed to read '{}': {}", args.file, e);
                process::exit(1);
            }
        }
    };

    let text = String::from_utf8_lossy(&raw_bytes);
    let level_filter = args
        .level
        .as_deref()
        .filter(|s| !s.is_empty())
        .map(|s| s.to_uppercase());
    let grep_filter = args.grep.as_deref().filter(|s| !s.is_empty());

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

        let mut parser = JsonParser::new(s);
        let rec = match parser.parse() {
            Ok(v @ JsonValue::Object(_)) => v,
            _ => {
                skipped += 1;
                continue;
            }
        };

        let entries = match &rec {
            JsonValue::Object(e) => e,
            _ => unreachable!(),
        };

        let lvl = entries
            .iter()
            .find(|(k, _)| k == "level")
            .map(|(_, v)| v.to_py_str().to_uppercase())
            .unwrap_or_default();

        if let Some(ref lf) = level_filter {
            if &lvl != lf {
                continue;
            }
        }

        if let Some(gf) = grep_filter {
            let msg = entries
                .iter()
                .find(|(k, _)| k == "msg")
                .map(|(_, v)| v.to_py_str())
                .unwrap_or_default();
            if !msg.contains(gf) {
                continue;
            }
        }

        if args.since.is_some() || args.until.is_some() {
            let ts_raw = entries
                .iter()
                .find(|(k, _)| k == "ts")
                .and_then(|(_, v)| match v {
                    JsonValue::String(s) => Some(s.as_str()),
                    _ => None,
                });
            let ts_str = match ts_raw {
                Some(s) => s,
                None => continue,
            };
            let ts_dt = match parse_iso(ts_str) {
                Ok(t) => t,
                Err(_) => {
                    skipped += 1;
                    continue;
                }
            };
            if let Some(since_dt) = args.since {
                if ts_dt < since_dt {
                    continue;
                }
            }
            if let Some(until_dt) = args.until {
                if ts_dt > until_dt {
                    continue;
                }
            }
        }

        matched += 1;
        let lvl_key = if lvl.is_empty() {
            "UNKNOWN".to_string()
        } else {
            lvl
        };
        *by_level.entry(lvl_key).or_insert(0) += 1;

        if args.limit.map_or(true, |lim| out_lines.len() < lim) {
            out_lines.push(rec.to_compact_json());
        }
    }

    let stdout = io::stdout();
    let mut out = BufWriter::new(stdout.lock());

    if args.summary {
        let mut by_level_entries = Vec::with_capacity(by_level.len());
        for (k, v) in by_level {
            by_level_entries.push((k, JsonValue::Number(v.to_string())));
        }
        let summary_obj = JsonValue::Object(vec![
            ("total".to_string(), JsonValue::Number(total.to_string())),
            (
                "matched".to_string(),
                JsonValue::Number(matched.to_string()),
            ),
            (
                "skipped_malformed".to_string(),
                JsonValue::Number(skipped.to_string()),
            ),
            ("by_level".to_string(), JsonValue::Object(by_level_entries)),
        ]);
        let _ = writeln!(out, "{}", summary_obj.to_compact_json());
    } else {
        for line in out_lines {
            let _ = writeln!(out, "{}", line);
        }
    }
}
