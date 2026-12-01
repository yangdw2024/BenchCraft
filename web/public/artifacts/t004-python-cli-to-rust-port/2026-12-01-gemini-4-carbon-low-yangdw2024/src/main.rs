use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::{self, Read, Write};
use std::process;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Timestamp {
    secs: i64,
    nanos: u32,
}

fn is_leap_year(year: i64) -> bool {
    (year % 4 == 0 && year % 100 != 0) || (year % 400 == 0)
}

fn days_in_month(year: i64, month: u32) -> u32 {
    match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            if is_leap_year(year) {
                29
            } else {
                28
            }
        }
        _ => 0,
    }
}

fn days_from_civil(y: i64, m: u32, d: u32) -> i64 {
    let y = y - if m <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = (y - era * 400) as u64;
    let m = m as u64;
    let d = d as u64;
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + (doe as i64) - 719468
}

fn parse_digits(s: &[u8]) -> Option<u64> {
    if s.is_empty() {
        return None;
    }
    let mut acc: u64 = 0;
    for &b in s {
        if !b.is_ascii_digit() {
            return None;
        }
        acc = acc.checked_mul(10)?.checked_add((b - b'0') as u64)?;
    }
    Some(acc)
}

fn parse_iso(val: &str) -> Result<Timestamp, String> {
    let err = || format!("Invalid ISO timestamp: {}", val);
    // Replicate `val.replace("Z", "+00:00")` from Python reference
    let replaced = val.replace('Z', "+00:00");
    let b = replaced.as_bytes();

    // Format supported by Python datetime.fromisoformat with timezone:
    // YYYY-MM-DD[T| ]HH:MM[:SS[.ffffff]][+|-]HH:MM[:SS[.ffffff]]
    // Also basic compact forms if needed, though standard ISO8601 has YYYY-MM-DD...
    if b.len() < 16 {
        return Err(err());
    }

    let (year, month, day, mut pos) = if b.len() >= 10 && b[4] == b'-' && b[7] == b'-' {
        let y = parse_digits(&b[0..4]).ok_or_else(err)? as i64;
        let m = parse_digits(&b[5..7]).ok_or_else(err)? as u32;
        let d = parse_digits(&b[8..10]).ok_or_else(err)? as u32;
        (y, m, d, 10usize)
    } else if b.len() >= 8 && b[0..8].iter().all(|c| c.is_ascii_digit()) {
        let y = parse_digits(&b[0..4]).ok_or_else(err)? as i64;
        let m = parse_digits(&b[4..6]).ok_or_else(err)? as u32;
        let d = parse_digits(&b[6..8]).ok_or_else(err)? as u32;
        (y, m, d, 8usize)
    } else {
        return Err(err());
    };

    if !(1..=9999).contains(&year) || !(1..=12).contains(&month) {
        return Err(err());
    }
    let max_d = days_in_month(year, month);
    if day < 1 || day > max_d {
        return Err(err());
    }

    if pos >= b.len() {
        return Err(err());
    }
    // Python's fromisoformat accepts any single ASCII char separator, commonly 'T', 't', or ' '
    let sep = b[pos];
    if sep.is_ascii_digit() || sep == b'+' || sep == b'-' || sep >= 0x80 {
        return Err(err());
    }
    pos += 1;

    // Parse HH
    if pos + 2 > b.len() {
        return Err(err());
    }
    let hour = parse_digits(&b[pos..pos + 2]).ok_or_else(err)? as u32;
    if hour > 23 {
        return Err(err());
    }
    pos += 2;

    let mut minute = 0u32;
    let mut second = 0u32;
    let mut nanos = 0u32;

    if pos < b.len() && b[pos] == b':' {
        pos += 1;
        if pos + 2 > b.len() {
            return Err(err());
        }
        minute = parse_digits(&b[pos..pos + 2]).ok_or_else(err)? as u32;
        if minute > 59 {
            return Err(err());
        }
        pos += 2;

        if pos < b.len() && b[pos] == b':' {
            pos += 1;
            if pos + 2 > b.len() {
                return Err(err());
            }
            second = parse_digits(&b[pos..pos + 2]).ok_or_else(err)? as u32;
            if second > 59 {
                return Err(err());
            }
            pos += 2;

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
                let mut frac_ns: u32 = 0;
                let take = frac_len.min(9);
                for i in 0..9 {
                    frac_ns *= 10;
                    if i < take {
                        frac_ns += (b[frac_start + i] - b'0') as u32;
                    }
                }
                nanos = frac_ns;
            }
        }
    } else if pos + 2 <= b.len() && b[pos].is_ascii_digit() && b[pos + 1].is_ascii_digit() {
        minute = parse_digits(&b[pos..pos + 2]).ok_or_else(err)? as u32;
        if minute > 59 {
            return Err(err());
        }
        pos += 2;
        if pos + 2 <= b.len() && b[pos].is_ascii_digit() && b[pos + 1].is_ascii_digit() {
            second = parse_digits(&b[pos..pos + 2]).ok_or_else(err)? as u32;
            if second > 59 {
                return Err(err());
            }
            pos += 2;
            if pos < b.len() && (b[pos] == b'.' || b[pos] == b',') {
                pos += 1;
                let frac_start = pos;
                while pos < b.len() && b[pos].is_ascii_digit() {
                    pos += 1;
                }
                if pos == frac_start {
                    return Err(err());
                }
                let take = (pos - frac_start).min(9);
                let mut frac_ns: u32 = 0;
                for i in 0..9 {
                    frac_ns *= 10;
                    if i < take {
                        frac_ns += (b[frac_start + i] - b'0') as u32;
                    }
                }
                nanos = frac_ns;
            }
        }
    }

    // Timezone is mandatory
    if pos >= b.len() {
        return Err(err());
    }
    let tz_sign: i64 = match b[pos] {
        b'+' => 1,
        b'-' => -1,
        b'z' => {
            if pos + 1 == b.len() {
                let days = days_from_civil(year, month, day);
                let total_secs =
                    days * 86400 + (hour as i64) * 3600 + (minute as i64) * 60 + (second as i64);
                return Ok(Timestamp {
                    secs: total_secs,
                    nanos,
                });
            } else {
                return Err(err());
            }
        }
        _ => return Err(err()),
    };
    pos += 1;

    if pos + 2 > b.len() {
        return Err(err());
    }
    let tz_hour = parse_digits(&b[pos..pos + 2]).ok_or_else(err)? as u32;
    pos += 2;

    let mut tz_min = 0u32;
    let mut tz_sec = 0u32;
    let mut tz_nanos = 0u32;

    if pos < b.len() {
        if b[pos] == b':' {
            pos += 1;
            if pos + 2 > b.len() {
                return Err(err());
            }
            tz_min = parse_digits(&b[pos..pos + 2]).ok_or_else(err)? as u32;
            pos += 2;
            if pos < b.len() && b[pos] == b':' {
                pos += 1;
                if pos + 2 > b.len() {
                    return Err(err());
                }
                tz_sec = parse_digits(&b[pos..pos + 2]).ok_or_else(err)? as u32;
                pos += 2;
                if pos < b.len() && b[pos] == b'.' {
                    pos += 1;
                    let fs = pos;
                    while pos < b.len() && b[pos].is_ascii_digit() {
                        pos += 1;
                    }
                    if pos - fs != 6 {
                        return Err(err());
                    }
                    let us = parse_digits(&b[fs..pos]).ok_or_else(err)? as u32;
                    tz_nanos = us * 1000;
                }
            }
        } else if pos + 2 <= b.len() {
            tz_min = parse_digits(&b[pos..pos + 2]).ok_or_else(err)? as u32;
            pos += 2;
            if pos + 2 <= b.len() {
                tz_sec = parse_digits(&b[pos..pos + 2]).ok_or_else(err)? as u32;
                pos += 2;
                if pos < b.len() && b[pos] == b'.' {
                    pos += 1;
                    let fs = pos;
                    while pos < b.len() && b[pos].is_ascii_digit() {
                        pos += 1;
                    }
                    if pos - fs != 6 {
                        return Err(err());
                    }
                    let us = parse_digits(&b[fs..pos]).ok_or_else(err)? as u32;
                    tz_nanos = us * 1000;
                }
            }
        } else {
            return Err(err());
        }
    }

    if pos != b.len() {
        return Err(err());
    }
    if tz_hour > 23 || tz_min > 59 || tz_sec > 59 {
        return Err(err());
    }

    let offset_secs = (tz_hour as i64) * 3600 + (tz_min as i64) * 60 + (tz_sec as i64);
    if offset_secs >= 86400 && (offset_secs > 86400 || tz_nanos > 0) {
        return Err(err());
    }

    let days = days_from_civil(year, month, day);
    let local_secs = days * 86400 + (hour as i64) * 3600 + (minute as i64) * 60 + (second as i64);

    // UTC = local - tz_sign * offset
    let mut utc_secs = local_secs - tz_sign * offset_secs;
    let mut utc_nanos = nanos as i64 - tz_sign * (tz_nanos as i64);
    if utc_nanos < 0 {
        utc_secs -= 1;
        utc_nanos += 1_000_000_000;
    } else if utc_nanos >= 1_000_000_000 {
        utc_secs += 1;
        utc_nanos -= 1_000_000_000;
    }

    Ok(Timestamp {
        secs: utc_secs,
        nanos: utc_nanos as u32,
    })
}

#[derive(Debug, Clone)]
enum JsonVal {
    Null,
    Bool(bool),
    Number(String),
    Str(String),
    Array(Vec<JsonVal>),
    Object(Vec<(String, JsonVal)>),
}

struct JsonParser<'a> {
    chars: &'a [u8],
    pos: usize,
}

impl<'a> JsonParser<'a> {
    fn new(s: &'a str) -> Self {
        Self {
            chars: s.as_bytes(),
            pos: 0,
        }
    }

    fn skip_ws(&mut self) {
        while self.pos < self.chars.len() {
            match self.chars[self.pos] {
                b' ' | b'\t' | b'\n' | b'\r' => self.pos += 1,
                _ => break,
            }
        }
    }

    fn parse(&mut self) -> Result<JsonVal, ()> {
        self.skip_ws();
        let val = self.parse_value(0)?;
        self.skip_ws();
        if self.pos != self.chars.len() {
            return Err(());
        }
        Ok(val)
    }

    fn parse_value(&mut self, depth: usize) -> Result<JsonVal, ()> {
        if depth > 512 || self.pos >= self.chars.len() {
            return Err(());
        }
        match self.chars[self.pos] {
            b'n' => {
                if self.chars[self.pos..].starts_with(b"null") {
                    self.pos += 4;
                    Ok(JsonVal::Null)
                } else {
                    Err(())
                }
            }
            b't' => {
                if self.chars[self.pos..].starts_with(b"true") {
                    self.pos += 4;
                    Ok(JsonVal::Bool(true))
                } else {
                    Err(())
                }
            }
            b'f' => {
                if self.chars[self.pos..].starts_with(b"false") {
                    self.pos += 5;
                    Ok(JsonVal::Bool(false))
                } else {
                    Err(())
                }
            }
            b'"' => self.parse_string().map(JsonVal::Str),
            b'[' => self.parse_array(depth + 1),
            b'{' => self.parse_object(depth + 1),
            b'-' | b'0'..=b'9' => self.parse_number(),
            _ => Err(()),
        }
    }

    fn parse_hex4(&mut self) -> Result<u16, ()> {
        if self.pos + 4 > self.chars.len() {
            return Err(());
        }
        let mut val: u16 = 0;
        for _ in 0..4 {
            let b = self.chars[self.pos];
            self.pos += 1;
            let d = match b {
                b'0'..=b'9' => (b - b'0') as u16,
                b'a'..=b'f' => (b - b'a' + 10) as u16,
                b'A'..=b'F' => (b - b'A' + 10) as u16,
                _ => return Err(()),
            };
            val = (val << 4) | d;
        }
        Ok(val)
    }

    fn parse_string(&mut self) -> Result<String, ()> {
        if self.pos >= self.chars.len() || self.chars[self.pos] != b'"' {
            return Err(());
        }
        self.pos += 1;
        let mut out = String::new();
        while self.pos < self.chars.len() {
            let b = self.chars[self.pos];
            if b == b'"' {
                self.pos += 1;
                return Ok(out);
            }
            if b < 0x20 {
                return Err(());
            }
            if b == b'\\' {
                self.pos += 1;
                if self.pos >= self.chars.len() {
                    return Err(());
                }
                let esc = self.chars[self.pos];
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
                        let u1 = self.parse_hex4()?;
                        if (0xD800..=0xDBFF).contains(&u1) {
                            if self.pos + 2 <= self.chars.len()
                                && self.chars[self.pos] == b'\\'
                                && self.chars[self.pos + 1] == b'u'
                            {
                                let saved = self.pos;
                                self.pos += 2;
                                let u2 = self.parse_hex4()?;
                                if (0xDC00..=0xDFFF).contains(&u2) {
                                    let cp = 0x10000
                                        + (((u1 as u32 - 0xD800) << 10) | (u2 as u32 - 0xDC00));
                                    if let Some(ch) = char::from_u32(cp) {
                                        out.push(ch);
                                    } else {
                                        return Err(());
                                    }
                                } else {
                                    self.pos = saved;
                                    return Err(());
                                }
                            } else {
                                return Err(());
                            }
                        } else if (0xDC00..=0xDFFF).contains(&u1) {
                            return Err(());
                        } else if let Some(ch) = char::from_u32(u1 as u32) {
                            out.push(ch);
                        } else {
                            return Err(());
                        }
                    }
                    _ => return Err(()),
                }
            } else {
                // Valid UTF-8 sequence from &str
                let rest = std::str::from_utf8(&self.chars[self.pos..]).map_err(|_| ())?;
                let ch = rest.chars().next().ok_or(())?;
                out.push(ch);
                self.pos += ch.len_utf8();
            }
        }
        Err(())
    }

    fn parse_number(&mut self) -> Result<JsonVal, ()> {
        let start = self.pos;
        if self.chars[self.pos] == b'-' {
            self.pos += 1;
        }
        if self.pos >= self.chars.len() {
            return Err(());
        }
        let mut is_float = false;
        if self.chars[self.pos] == b'0' {
            self.pos += 1;
            if self.pos < self.chars.len() && self.chars[self.pos].is_ascii_digit() {
                return Err(());
            }
        } else if self.chars[self.pos].is_ascii_digit() {
            while self.pos < self.chars.len() && self.chars[self.pos].is_ascii_digit() {
                self.pos += 1;
            }
        } else {
            return Err(());
        }

        if self.pos < self.chars.len() && self.chars[self.pos] == b'.' {
            is_float = true;
            self.pos += 1;
            if self.pos >= self.chars.len() || !self.chars[self.pos].is_ascii_digit() {
                return Err(());
            }
            while self.pos < self.chars.len() && self.chars[self.pos].is_ascii_digit() {
                self.pos += 1;
            }
        }

        if self.pos < self.chars.len()
            && (self.chars[self.pos] == b'e' || self.chars[self.pos] == b'E')
        {
            is_float = true;
            self.pos += 1;
            if self.pos < self.chars.len()
                && (self.chars[self.pos] == b'+' || self.chars[self.pos] == b'-')
            {
                self.pos += 1;
            }
            if self.pos >= self.chars.len() || !self.chars[self.pos].is_ascii_digit() {
                return Err(());
            }
            while self.pos < self.chars.len() && self.chars[self.pos].is_ascii_digit() {
                self.pos += 1;
            }
        }

        let raw = std::str::from_utf8(&self.chars[start..self.pos]).map_err(|_| ())?;
        let normalized = if is_float {
            if let Ok(f) = raw.parse::<f64>() {
                if f.is_finite() {
                    format_python_float(f)
                } else {
                    raw.to_string()
                }
            } else {
                raw.to_string()
            }
        } else if raw == "-0" {
            "0".to_string()
        } else {
            raw.to_string()
        };

        Ok(JsonVal::Number(normalized))
    }

    fn parse_array(&mut self, depth: usize) -> Result<JsonVal, ()> {
        self.pos += 1; // '['
        self.skip_ws();
        let mut items = Vec::new();
        if self.pos < self.chars.len() && self.chars[self.pos] == b']' {
            self.pos += 1;
            return Ok(JsonVal::Array(items));
        }
        loop {
            self.skip_ws();
            let val = self.parse_value(depth)?;
            items.push(val);
            self.skip_ws();
            if self.pos >= self.chars.len() {
                return Err(());
            }
            match self.chars[self.pos] {
                b',' => self.pos += 1,
                b']' => {
                    self.pos += 1;
                    return Ok(JsonVal::Array(items));
                }
                _ => return Err(()),
            }
        }
    }

    fn parse_object(&mut self, depth: usize) -> Result<JsonVal, ()> {
        self.pos += 1; // '{'
        self.skip_ws();
        let mut entries: Vec<(String, JsonVal)> = Vec::new();
        if self.pos < self.chars.len() && self.chars[self.pos] == b'}' {
            self.pos += 1;
            return Ok(JsonVal::Object(entries));
        }
        loop {
            self.skip_ws();
            let key = self.parse_string()?;
            self.skip_ws();
            if self.pos >= self.chars.len() || self.chars[self.pos] != b':' {
                return Err(());
            }
            self.pos += 1;
            self.skip_ws();
            let val = self.parse_value(depth)?;
            // Like Python dict: overwrite value in-place if duplicate key exists, preserving insertion order
            if let Some(existing) = entries.iter_mut().find(|(k, _)| k == &key) {
                existing.1 = val;
            } else {
                entries.push((key, val));
            }
            self.skip_ws();
            if self.pos >= self.chars.len() {
                return Err(());
            }
            match self.chars[self.pos] {
                b',' => self.pos += 1,
                b'}' => {
                    self.pos += 1;
                    return Ok(JsonVal::Object(entries));
                }
                _ => return Err(()),
            }
        }
    }
}

fn format_python_float(f: f64) -> String {
    if f == 0.0 {
        return if f.is_sign_negative() {
            "-0.0".to_string()
        } else {
            "0.0".to_string()
        };
    }
    let abs = f.abs();
    if !(1e-4..1e16).contains(&abs) {
        let s = format!("{:e}", f);
        if let Some((mant, exp_str)) = s.split_once('e') {
            if let Ok(exp) = exp_str.parse::<i32>() {
                let sign = if exp < 0 { '-' } else { '+' };
                let abs_exp = exp.unsigned_abs();
                if abs_exp < 10 {
                    return format!("{}e{}0{}", mant, sign, abs_exp);
                } else {
                    return format!("{}e{}{}", mant, sign, abs_exp);
                }
            }
        }
        return s;
    }
    let s = format!("{}", f);
    if !s.contains('.') && !s.contains('e') && !s.contains('E') {
        format!("{}.0", s)
    } else {
        s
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
            // Python json.dumps default ensure_ascii=True escapes non-ASCII characters
            c if (c as u32) > 0x7F => {
                let code = c as u32;
                if code <= 0xFFFF {
                    out.push_str(&format!("\\u{:04x}", code));
                } else {
                    let u = code - 0x10000;
                    let high = 0xD800 + ((u >> 10) & 0x3FF);
                    let low = 0xDC00 + (u & 0x3FF);
                    out.push_str(&format!("\\u{:04x}\\u{:04x}", high, low));
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

fn dump_json_compact(val: &JsonVal, out: &mut String) {
    match val {
        JsonVal::Null => out.push_str("null"),
        JsonVal::Bool(true) => out.push_str("true"),
        JsonVal::Bool(false) => out.push_str("false"),
        JsonVal::Number(n) => out.push_str(n),
        JsonVal::Str(s) => write_json_string(s, out),
        JsonVal::Array(arr) => {
            out.push('[');
            for (i, item) in arr.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                dump_json_compact(item, out);
            }
            out.push(']');
        }
        JsonVal::Object(entries) => {
            out.push('{');
            for (i, (k, v)) in entries.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_json_string(k, out);
                out.push(':');
                dump_json_compact(v, out);
            }
            out.push('}');
        }
    }
}

// Replicate Python `str(val)` on decoded JSON values (used for `level` and `msg` in logslice.py)
fn python_str(val: Option<&JsonVal>) -> String {
    match val {
        None => String::new(),
        Some(JsonVal::Str(s)) => s.clone(),
        Some(JsonVal::Null) => "None".to_string(),
        Some(JsonVal::Bool(true)) => "True".to_string(),
        Some(JsonVal::Bool(false)) => "False".to_string(),
        Some(JsonVal::Number(n)) => n.clone(),
        Some(other) => {
            let mut s = String::new();
            dump_json_compact(other, &mut s);
            s
        }
    }
}

fn obj_get<'a>(entries: &'a [(String, JsonVal)], key: &str) -> Option<&'a JsonVal> {
    entries.iter().find(|(k, _)| k == key).map(|(_, v)| v)
}

// Replicate Python's str.splitlines()
fn python_splitlines(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let chars: Vec<(usize, char)> = text.char_indices().collect();
    let mut line_start = 0usize;
    let mut i = 0usize;
    while i < chars.len() {
        let (idx, ch) = chars[i];
        let is_break = matches!(
            ch,
            '\n' | '\r'
                | '\x0b'
                | '\x0c'
                | '\x1c'
                | '\x1d'
                | '\x1e'
                | '\u{0085}'
                | '\u{2028}'
                | '\u{2029}'
        );
        if is_break {
            lines.push(&text[line_start..idx]);
            if ch == '\r' && i + 1 < chars.len() && chars[i + 1].1 == '\n' {
                i += 1;
            }
            let (_, end_ch) = chars[i];
            line_start = chars[i].0 + end_ch.len_utf8();
        }
        i += 1;
    }
    if line_start < text.len() {
        lines.push(&text[line_start..]);
    }
    lines
}

struct CliArgs {
    file: String,
    level: Option<String>,
    since: Option<String>,
    until: Option<String>,
    grep: Option<String>,
    limit: Option<usize>,
    summary: bool,
    help: bool,
}

fn print_help() {
    println!(
        "usage: logslice [-h] [--file FILE] [--level LEVEL] [--since SINCE] [--until UNTIL] [--grep GREP] [--limit LIMIT] [--summary]"
    );
}

fn parse_cli_args(args: &[String]) -> Result<CliArgs, String> {
    let mut cli = CliArgs {
        file: "-".to_string(),
        level: None,
        since: None,
        until: None,
        grep: None,
        limit: None,
        summary: false,
        help: false,
    };

    let mut i = 0;
    while i < args.len() {
        let arg = &args[i];
        if arg == "-h" || arg == "--help" {
            cli.help = true;
            return Ok(cli);
        }

        let (flag, inline_val) = if let Some((f, v)) = arg.split_once('=') {
            if f.starts_with('-') {
                (f, Some(v.to_string()))
            } else {
                return Err(format!("unrecognized arguments: {}", arg));
            }
        } else {
            (arg.as_str(), None)
        };

        let mut next_val = |flag_name: &str| -> Result<String, String> {
            if let Some(v) = inline_val.clone() {
                Ok(v)
            } else {
                i += 1;
                if i >= args.len() {
                    Err(format!("argument {}: expected one argument", flag_name))
                } else {
                    Ok(args[i].clone())
                }
            }
        };

        match flag {
            "--file" => {
                cli.file = next_val("--file")?;
            }
            "--level" => {
                cli.level = Some(next_val("--level")?);
            }
            "--since" => {
                cli.since = Some(next_val("--since")?);
            }
            "--until" => {
                cli.until = Some(next_val("--until")?);
            }
            "--grep" => {
                cli.grep = Some(next_val("--grep")?);
            }
            "--limit" => {
                let raw_limit = next_val("--limit")?;
                let parsed: i64 = raw_limit
                    .trim()
                    .parse::<i64>()
                    .map_err(|_| format!("argument --limit: invalid int value: '{}'", raw_limit))?;
                if parsed <= 0 {
                    return Err("--limit must be positive".to_string());
                }
                cli.limit = Some(parsed as usize);
            }
            "--summary" => {
                if inline_val.is_some() {
                    return Err(format!("argument --summary: ignored explicit argument"));
                }
                cli.summary = true;
            }
            _ => {
                return Err(format!("unrecognized arguments: {}", arg));
            }
        }

        i += 1;
    }

    Ok(cli)
}

fn run() -> i32 {
    let raw_args: Vec<String> = env::args().skip(1).collect();

    let args = match parse_cli_args(&raw_args) {
        Ok(a) => a,
        Err(msg) => {
            eprintln!("error: {}", msg);
            return 2;
        }
    };

    if args.help {
        print_help();
        return 0;
    }

    let since_dt = match &args.since {
        Some(s) => match parse_iso(s) {
            Ok(dt) => Some(dt),
            Err(msg) => {
                eprintln!("error: {}", msg);
                return 2;
            }
        },
        None => None,
    };

    let until_dt = match &args.until {
        Some(s) => match parse_iso(s) {
            Ok(dt) => Some(dt),
            Err(msg) => {
                eprintln!("error: {}", msg);
                return 2;
            }
        },
        None => None,
    };

    let raw_bytes = if args.file == "-" {
        let mut buf = Vec::new();
        if let Err(e) = io::stdin().read_to_end(&mut buf) {
            eprintln!("error: failed to read stdin: {}", e);
            return 2;
        }
        buf
    } else {
        match fs::read(&args.file) {
            Ok(buf) => buf,
            Err(e) => {
                eprintln!("error: failed to read '{}': {}", args.file, e);
                return 2;
            }
        }
    };

    let text = String::from_utf8_lossy(&raw_bytes);
    let filter_level_upper = args.level.as_ref().map(|l| l.to_uppercase());

    let mut total: u64 = 0;
    let mut matched: u64 = 0;
    let mut skipped: u64 = 0;
    let mut by_level: BTreeMap<String, u64> = BTreeMap::new();
    let mut out_lines: Vec<String> = Vec::new();

    for raw in python_splitlines(&text) {
        let s = raw.trim();
        if s.is_empty() {
            continue;
        }
        total += 1;

        let mut parser = JsonParser::new(s);
        let entries = match parser.parse() {
            Ok(JsonVal::Object(entries)) => entries,
            _ => {
                skipped += 1;
                continue;
            }
        };

        let lvl = python_str(obj_get(&entries, "level")).to_uppercase();
        if let Some(ref want_lvl) = filter_level_upper {
            if &lvl != want_lvl {
                continue;
            }
        }

        if let Some(ref grep_sub) = args.grep {
            if !grep_sub.is_empty() {
                let msg_str = python_str(obj_get(&entries, "msg"));
                if !msg_str.contains(grep_sub.as_str()) {
                    continue;
                }
            }
        }

        if since_dt.is_some() || until_dt.is_some() {
            let ts_raw = match obj_get(&entries, "ts") {
                Some(JsonVal::Str(ts)) => ts.as_str(),
                _ => continue,
            };
            let ts_dt = match parse_iso(ts_raw) {
                Ok(dt) => dt,
                Err(_) => {
                    skipped += 1;
                    continue;
                }
            };
            if let Some(since) = since_dt {
                if ts_dt < since {
                    continue;
                }
            }
            if let Some(until) = until_dt {
                if ts_dt > until {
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

        if !args.summary && (args.limit.is_none() || out_lines.len() < args.limit.unwrap()) {
            let mut dumped = String::new();
            dump_json_compact(&JsonVal::Object(entries), &mut dumped);
            out_lines.push(dumped);
        }
    }

    let stdout = io::stdout();
    let mut handle = io::BufWriter::new(stdout.lock());

    if args.summary {
        let mut by_level_str = String::from("{");
        for (idx, (k, v)) in by_level.iter().enumerate() {
            if idx > 0 {
                by_level_str.push_str(", ");
            }
            write_json_string(k, &mut by_level_str);
            by_level_str.push_str(": ");
            by_level_str.push_str(&v.to_string());
        }
        by_level_str.push('}');

        let _ = writeln!(
            handle,
            "{{\"total\": {}, \"matched\": {}, \"skipped_malformed\": {}, \"by_level\": {}}}",
            total, matched, skipped, by_level_str
        );
    } else {
        for line in out_lines {
            let _ = writeln!(handle, "{}", line);
        }
    }
    let _ = handle.flush();

    0
}

fn main() {
    process::exit(run());
}
