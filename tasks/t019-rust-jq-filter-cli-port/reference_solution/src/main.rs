use std::cmp::Ordering;
use std::collections::BTreeMap;
use std::env;
use std::io::{self, Read, Write};
use std::process;

#[derive(Debug, Clone)]
enum JsonVal {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(String),
    Array(Vec<JsonVal>),
    Object(BTreeMap<String, JsonVal>),
}

impl JsonVal {
    fn type_name(&self) -> &'static str {
        match self {
            JsonVal::Null => "null",
            JsonVal::Bool(_) => "boolean",
            JsonVal::Int(_) | JsonVal::Float(_) => "number",
            JsonVal::Str(_) => "string",
            JsonVal::Array(_) => "array",
            JsonVal::Object(_) => "object",
        }
    }

    fn type_rank(&self) -> u8 {
        match self {
            JsonVal::Null => 0,
            JsonVal::Bool(false) => 1,
            JsonVal::Bool(true) => 2,
            JsonVal::Int(_) | JsonVal::Float(_) => 3,
            JsonVal::Str(_) => 4,
            JsonVal::Array(_) => 5,
            JsonVal::Object(_) => 6,
        }
    }

    fn is_truthy(&self) -> bool {
        !matches!(self, JsonVal::Null | JsonVal::Bool(false))
    }

    fn as_f64(&self) -> Option<f64> {
        match self {
            JsonVal::Int(i) => Some(*i as f64),
            JsonVal::Float(f) => Some(*f),
            _ => None,
        }
    }

    fn jq_cmp(&self, other: &JsonVal) -> Ordering {
        let ra = self.type_rank();
        let rb = other.type_rank();
        if ra != rb {
            return ra.cmp(&rb);
        }
        match (self, other) {
            (JsonVal::Null, JsonVal::Null) | (JsonVal::Bool(_), JsonVal::Bool(_)) => Ordering::Equal,
            (JsonVal::Int(a), JsonVal::Int(b)) => a.cmp(b),
            (a, b) if ra == 3 => {
                let fa = a.as_f64().unwrap_or(0.0);
                let fb = b.as_f64().unwrap_or(0.0);
                fa.partial_cmp(&fb).unwrap_or(Ordering::Equal)
            }
            (JsonVal::Str(a), JsonVal::Str(b)) => a.cmp(b),
            (JsonVal::Array(a), JsonVal::Array(b)) => {
                for (x, y) in a.iter().zip(b.iter()) {
                    let c = x.jq_cmp(y);
                    if c != Ordering::Equal {
                        return c;
                    }
                }
                a.len().cmp(&b.len())
            }
            (JsonVal::Object(a), JsonVal::Object(b)) => {
                let ka: Vec<&String> = a.keys().collect();
                let kb: Vec<&String> = b.keys().collect();
                let kc = ka.cmp(&kb);
                if kc != Ordering::Equal {
                    return kc;
                }
                for k in ka {
                    let c = a[k].jq_cmp(&b[k]);
                    if c != Ordering::Equal {
                        return c;
                    }
                }
                Ordering::Equal
            }
            _ => Ordering::Equal,
        }
    }

    fn format_compact(&self, out: &mut String) {
        match self {
            JsonVal::Null => out.push_str("null"),
            JsonVal::Bool(true) => out.push_str("true"),
            JsonVal::Bool(false) => out.push_str("false"),
            JsonVal::Int(i) => out.push_str(&i.to_string()),
            JsonVal::Float(f) => {
                if f.fract() == 0.0 && f.abs() < 1e16 {
                    out.push_str(&format!("{:.1}", f));
                } else {
                    out.push_str(&format!("{}", f));
                }
            }
            JsonVal::Str(s) => write_json_string(s, out),
            JsonVal::Array(arr) => {
                out.push('[');
                for (idx, item) in arr.iter().enumerate() {
                    if idx > 0 {
                        out.push(',');
                    }
                    item.format_compact(out);
                }
                out.push(']');
            }
            JsonVal::Object(map) => {
                out.push('{');
                for (idx, (k, v)) in map.iter().enumerate() {
                    if idx > 0 {
                        out.push(',');
                    }
                    write_json_string(k, out);
                    out.push(':');
                    v.format_compact(out);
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
            '\u{0008}' => out.push_str("\\b"),
            '\u{000C}' => out.push_str("\\f"),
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

// ---------- RFC 8259 JSON Parser ----------

struct JsonParser<'a> {
    bytes: &'a [u8],
    pos: usize,
}

impl<'a> JsonParser<'a> {
    fn new(src: &'a str) -> Self {
        Self {
            bytes: src.as_bytes(),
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

    fn parse_root(&mut self) -> Result<JsonVal, String> {
        self.skip_ws();
        let v = self.parse_value()?;
        self.skip_ws();
        if self.pos != self.bytes.len() {
            return Err(format!("trailing bytes at offset {}", self.pos));
        }
        Ok(v)
    }

    fn parse_value(&mut self) -> Result<JsonVal, String> {
        self.skip_ws();
        match self.peek() {
            Some(b'n') => self.parse_lit(b"null", JsonVal::Null),
            Some(b't') => self.parse_lit(b"true", JsonVal::Bool(true)),
            Some(b'f') => self.parse_lit(b"false", JsonVal::Bool(false)),
            Some(b'"') => self.parse_string().map(JsonVal::Str),
            Some(b'[') => self.parse_array(),
            Some(b'{') => self.parse_object(),
            Some(b'-') | Some(b'0'..=b'9') => self.parse_number(),
            Some(b) => Err(format!("unexpected byte '{}' at {}", b as char, self.pos)),
            None => Err("unexpected end of JSON input".to_string()),
        }
    }

    fn parse_lit(&mut self, expected: &[u8], val: JsonVal) -> Result<JsonVal, String> {
        if self.bytes[self.pos..].starts_with(expected) {
            self.pos += expected.len();
            Ok(val)
        } else {
            Err(format!("invalid literal at {}", self.pos))
        }
    }

    fn parse_hex4(&mut self) -> Result<u16, String> {
        if self.pos + 4 > self.bytes.len() {
            return Err("incomplete \\uXXXX escape".to_string());
        }
        let s = std::str::from_utf8(&self.bytes[self.pos..self.pos + 4])
            .map_err(|_| "invalid utf-8 in \\u escape".to_string())?;
        self.pos += 4;
        u16::from_str_radix(s, 16).map_err(|_| format!("invalid hex escape '{}'", s))
    }

    fn parse_string(&mut self) -> Result<String, String> {
        if self.peek() != Some(b'"') {
            return Err("expected '\"'".to_string());
        }
        self.pos += 1;
        let mut out = String::new();
        while self.pos < self.bytes.len() {
            let b = self.bytes[self.pos];
            if b == b'"' {
                self.pos += 1;
                return Ok(out);
            }
            if b < 0x20 {
                return Err(format!("unescaped control character 0x{:02x}", b));
            }
            if b == b'\\' {
                self.pos += 1;
                let esc = self.peek().ok_or_else(|| "unterminated escape".to_string())?;
                self.pos += 1;
                match esc {
                    b'"' => out.push('"'),
                    b'\\' => out.push('\\'),
                    b'/' => out.push('/'),
                    b'b' => out.push('\u{0008}'),
                    b'f' => out.push('\u{000C}'),
                    b'n' => out.push('\n'),
                    b'r' => out.push('\r'),
                    b't' => out.push('\t'),
                    b'u' => {
                        let code = self.parse_hex4()?;
                        if (0xD800..=0xDBFF).contains(&code) {
                            if self.pos + 2 <= self.bytes.len()
                                && self.bytes[self.pos] == b'\\'
                                && self.bytes[self.pos + 1] == b'u'
                            {
                                self.pos += 2;
                                let low = self.parse_hex4()?;
                                if (0xDC00..=0xDFFF).contains(&low) {
                                    let cp = 0x10000
                                        + (((code as u32 - 0xD800) << 10) | (low as u32 - 0xDC00));
                                    let ch = char::from_u32(cp)
                                        .ok_or_else(|| "invalid unicode scalar".to_string())?;
                                    out.push(ch);
                                } else {
                                    return Err("invalid low surrogate".to_string());
                                }
                            } else {
                                return Err("unpaired high surrogate".to_string());
                            }
                        } else if (0xDC00..=0xDFFF).contains(&code) {
                            return Err("unpaired low surrogate".to_string());
                        } else {
                            let ch = char::from_u32(code as u32)
                                .ok_or_else(|| "invalid unicode scalar".to_string())?;
                            out.push(ch);
                        }
                    }
                    _ => return Err(format!("invalid escape \\{}", esc as char)),
                }
            } else {
                let start = self.pos;
                while self.pos < self.bytes.len() {
                    let c = self.bytes[self.pos];
                    if c == b'"' || c == b'\\' || c < 0x20 {
                        break;
                    }
                    self.pos += 1;
                }
                let slice = std::str::from_utf8(&self.bytes[start..self.pos])
                    .map_err(|_| "invalid UTF-8 in string".to_string())?;
                out.push_str(slice);
            }
        }
        Err("unterminated string".to_string())
    }

    fn parse_number(&mut self) -> Result<JsonVal, String> {
        let start = self.pos;
        if self.peek() == Some(b'-') {
            self.pos += 1;
        }
        match self.peek() {
            Some(b'0') => {
                self.pos += 1;
            }
            Some(b'1'..=b'9') => {
                self.pos += 1;
                while matches!(self.peek(), Some(b'0'..=b'9')) {
                    self.pos += 1;
                }
            }
            _ => return Err(format!("invalid number at {}", start)),
        }
        let mut is_float = false;
        if self.peek() == Some(b'.') {
            is_float = true;
            self.pos += 1;
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err(format!("expected digit after decimal point at {}", self.pos));
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }
        if matches!(self.peek(), Some(b'e' | b'E')) {
            is_float = true;
            self.pos += 1;
            if matches!(self.peek(), Some(b'+' | b'-')) {
                self.pos += 1;
            }
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err(format!("expected exponent digit at {}", self.pos));
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }
        let raw = std::str::from_utf8(&self.bytes[start..self.pos])
            .map_err(|_| "invalid utf-8 number".to_string())?;
        if is_float {
            let f: f64 = raw.parse().map_err(|_| format!("invalid float '{}'", raw))?;
            if !f.is_finite() {
                return Err("non-finite float".to_string());
            }
            Ok(JsonVal::Float(f))
        } else if let Ok(i) = raw.parse::<i64>() {
            Ok(JsonVal::Int(i))
        } else {
            let f: f64 = raw.parse().map_err(|_| format!("invalid number '{}'", raw))?;
            Ok(JsonVal::Float(f))
        }
    }

    fn parse_array(&mut self) -> Result<JsonVal, String> {
        self.pos += 1;
        self.skip_ws();
        let mut items = Vec::new();
        if self.peek() == Some(b']') {
            self.pos += 1;
            return Ok(JsonVal::Array(items));
        }
        loop {
            items.push(self.parse_value()?);
            self.skip_ws();
            match self.peek() {
                Some(b',') => {
                    self.pos += 1;
                }
                Some(b']') => {
                    self.pos += 1;
                    return Ok(JsonVal::Array(items));
                }
                _ => return Err(format!("expected ',' or ']' at {}", self.pos)),
            }
        }
    }

    fn parse_object(&mut self) -> Result<JsonVal, String> {
        self.pos += 1;
        self.skip_ws();
        let mut map = BTreeMap::new();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            return Ok(JsonVal::Object(map));
        }
        loop {
            self.skip_ws();
            let key = self.parse_string()?;
            self.skip_ws();
            if self.peek() != Some(b':') {
                return Err(format!("expected ':' at {}", self.pos));
            }
            self.pos += 1;
            let val = self.parse_value()?;
            map.insert(key, val);
            self.skip_ws();
            match self.peek() {
                Some(b',') => {
                    self.pos += 1;
                }
                Some(b'}') => {
                    self.pos += 1;
                    return Ok(JsonVal::Object(map));
                }
                _ => return Err(format!("expected ',' or '}}' at {}", self.pos)),
            }
        }
    }
}

// ---------- Filter Lexer & AST ----------

#[derive(Debug, Clone, PartialEq)]
enum Tok {
    Pipe,
    Dot,
    Comma,
    Colon,
    QMark,
    LParen,
    RParen,
    LBracket,
    RBracket,
    LBrace,
    RBrace,
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
    Int(i64),
    Float(f64),
    Str(String),
    Ident(String),
    Eof,
}

fn tokenize_filter(src: &str) -> Result<Vec<Tok>, String> {
    let bytes = src.as_bytes();
    let mut i = 0;
    let n = bytes.len();
    let mut toks = Vec::new();
    while i < n {
        let b = bytes[i];
        if b.is_ascii_whitespace() {
            i += 1;
            continue;
        }
        if i + 1 < n {
            match &bytes[i..i + 2] {
                b"==" => {
                    toks.push(Tok::Eq);
                    i += 2;
                    continue;
                }
                b"!=" => {
                    toks.push(Tok::Ne);
                    i += 2;
                    continue;
                }
                b"<=" => {
                    toks.push(Tok::Le);
                    i += 2;
                    continue;
                }
                b">=" => {
                    toks.push(Tok::Ge);
                    i += 2;
                    continue;
                }
                _ => {}
            }
        }
        match b {
            b'|' => { toks.push(Tok::Pipe); i += 1; }
            b'.' => { toks.push(Tok::Dot); i += 1; }
            b',' => { toks.push(Tok::Comma); i += 1; }
            b':' => { toks.push(Tok::Colon); i += 1; }
            b'?' => { toks.push(Tok::QMark); i += 1; }
            b'(' => { toks.push(Tok::LParen); i += 1; }
            b')' => { toks.push(Tok::RParen); i += 1; }
            b'[' => { toks.push(Tok::LBracket); i += 1; }
            b']' => { toks.push(Tok::RBracket); i += 1; }
            b'{' => { toks.push(Tok::LBrace); i += 1; }
            b'}' => { toks.push(Tok::RBrace); i += 1; }
            b'<' => { toks.push(Tok::Lt); i += 1; }
            b'>' => { toks.push(Tok::Gt); i += 1; }
            b'"' => {
                let mut jp = JsonParser::new(&src[i..]);
                let s = jp.parse_string().map_err(|e| format!("invalid string literal: {}", e))?;
                toks.push(Tok::Str(s));
                i += jp.pos;
            }
            b'0'..=b'9' => {
                let start = i;
                while i < n && bytes[i].is_ascii_digit() {
                    i += 1;
                }
                let mut is_float = false;
                if i + 1 < n && bytes[i] == b'.' && bytes[i + 1].is_ascii_digit() {
                    is_float = true;
                    i += 1;
                    while i < n && bytes[i].is_ascii_digit() {
                        i += 1;
                    }
                }
                let raw = &src[start..i];
                if is_float {
                    let f: f64 = raw.parse().map_err(|_| format!("invalid float '{}'", raw))?;
                    toks.push(Tok::Float(f));
                } else {
                    let v: i64 = raw.parse().map_err(|_| format!("invalid int '{}'", raw))?;
                    toks.push(Tok::Int(v));
                }
            }
            b'-' if i + 1 < n && bytes[i + 1].is_ascii_digit() => {
                let start = i;
                i += 1;
                while i < n && bytes[i].is_ascii_digit() {
                    i += 1;
                }
                let mut is_float = false;
                if i + 1 < n && bytes[i] == b'.' && bytes[i + 1].is_ascii_digit() {
                    is_float = true;
                    i += 1;
                    while i < n && bytes[i].is_ascii_digit() {
                        i += 1;
                    }
                }
                let raw = &src[start..i];
                if is_float {
                    let f: f64 = raw.parse().map_err(|_| format!("invalid float '{}'", raw))?;
                    toks.push(Tok::Float(f));
                } else {
                    let v: i64 = raw.parse().map_err(|_| format!("invalid int '{}'", raw))?;
                    toks.push(Tok::Int(v));
                }
            }
            b'a'..=b'z' | b'A'..=b'Z' | b'_' => {
                let start = i;
                i += 1;
                while i < n && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_') {
                    i += 1;
                }
                toks.push(Tok::Ident(src[start..i].to_string()));
            }
            _ => return Err(format!("unexpected character '{}' at {}", b as char, i)),
        }
    }
    toks.push(Tok::Eof);
    Ok(toks)
}

#[derive(Debug, Clone, Copy)]
enum CmpOp {
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
}

#[derive(Debug, Clone)]
enum Expr {
    Id,
    Lit(JsonVal),
    Pipe(Box<Expr>, Box<Expr>),
    Field(Box<Expr>, String, bool),
    Index(Box<Expr>, i64, bool),
    Slice(Box<Expr>, Option<i64>, Option<i64>, bool),
    Iter(Box<Expr>, bool),
    Arr(Vec<Expr>),
    Obj(Vec<(String, Expr)>),
    Not(Box<Expr>),
    And(Box<Expr>, Box<Expr>),
    Or(Box<Expr>, Box<Expr>),
    Cmp(CmpOp, Box<Expr>, Box<Expr>),
    Builtin(String),
    Call(String, Box<Expr>),
}

struct FilterParser {
    toks: Vec<Tok>,
    pos: usize,
}

impl FilterParser {
    fn new(toks: Vec<Tok>) -> Self {
        Self { toks, pos: 0 }
    }

    fn peek(&self) -> &Tok {
        &self.toks[self.pos]
    }

    fn next(&mut self) -> Tok {
        let t = self.toks[self.pos].clone();
        if self.pos + 1 < self.toks.len() {
            self.pos += 1;
        }
        t
    }

    fn expect(&mut self, expected: &Tok) -> Result<(), String> {
        if self.peek() == expected {
            self.next();
            Ok(())
        } else {
            Err(format!("expected {:?}, got {:?}", expected, self.peek()))
        }
    }

    fn match_kw(&mut self, kw: &str) -> bool {
        if matches!(self.peek(), Tok::Ident(s) if s == kw) {
            self.next();
            true
        } else {
            false
        }
    }

    fn eat_opt(&mut self) -> bool {
        if matches!(self.peek(), Tok::QMark) {
            self.next();
            true
        } else {
            false
        }
    }

    fn parse(&mut self) -> Result<Expr, String> {
        let e = self.parse_pipe()?;
        if !matches!(self.peek(), Tok::Eof) {
            return Err(format!("unexpected trailing token {:?}", self.peek()));
        }
        Ok(e)
    }

    fn parse_pipe(&mut self) -> Result<Expr, String> {
        let mut left = self.parse_or()?;
        while matches!(self.peek(), Tok::Pipe) {
            self.next();
            let right = self.parse_or()?;
            left = Expr::Pipe(Box::new(left), Box::new(right));
        }
        Ok(left)
    }

    fn parse_or(&mut self) -> Result<Expr, String> {
        let mut left = self.parse_and()?;
        while self.match_kw("or") {
            let right = self.parse_and()?;
            left = Expr::Or(Box::new(left), Box::new(right));
        }
        Ok(left)
    }

    fn parse_and(&mut self) -> Result<Expr, String> {
        let mut left = self.parse_not()?;
        while self.match_kw("and") {
            let right = self.parse_not()?;
            left = Expr::And(Box::new(left), Box::new(right));
        }
        Ok(left)
    }

    fn parse_not(&mut self) -> Result<Expr, String> {
        if matches!(self.peek(), Tok::Ident(s) if s == "not") {
            let nxt = &self.toks[self.pos + 1];
            if !matches!(
                nxt,
                Tok::Eof | Tok::Pipe | Tok::RParen | Tok::RBracket | Tok::RBrace | Tok::Comma
            ) {
                self.next();
                return Ok(Expr::Not(Box::new(self.parse_not()?)));
            }
        }
        self.parse_cmp()
    }

    fn parse_cmp(&mut self) -> Result<Expr, String> {
        let left = self.parse_postfix()?;
        let op = match self.peek() {
            Tok::Eq => Some(CmpOp::Eq),
            Tok::Ne => Some(CmpOp::Ne),
            Tok::Lt => Some(CmpOp::Lt),
            Tok::Le => Some(CmpOp::Le),
            Tok::Gt => Some(CmpOp::Gt),
            Tok::Ge => Some(CmpOp::Ge),
            _ => None,
        };
        if let Some(op) = op {
            self.next();
            let right = self.parse_postfix()?;
            return Ok(Expr::Cmp(op, Box::new(left), Box::new(right)));
        }
        Ok(left)
    }

    fn parse_postfix(&mut self) -> Result<Expr, String> {
        let mut node = self.parse_primary()?;
        loop {
            match self.peek() {
                Tok::Dot => {
                    self.next();
                    let name = match self.next() {
                        Tok::Ident(s) => s,
                        t => return Err(format!("expected field name after '.', got {:?}", t)),
                    };
                    let opt = self.eat_opt();
                    node = Expr::Field(Box::new(node), name, opt);
                }
                Tok::LBracket => {
                    node = self.parse_bracket(node)?;
                }
                _ => break,
            }
        }
        Ok(node)
    }

    fn parse_bracket(&mut self, base: Expr) -> Result<Expr, String> {
        self.expect(&Tok::LBracket)?;
        if matches!(self.peek(), Tok::RBracket) {
            self.next();
            return Ok(Expr::Iter(Box::new(base), self.eat_opt()));
        }
        if let Tok::Str(key) = self.peek().clone() {
            self.next();
            self.expect(&Tok::RBracket)?;
            return Ok(Expr::Field(Box::new(base), key, self.eat_opt()));
        }
        if matches!(self.peek(), Tok::Colon) {
            self.next();
            let end = self.parse_opt_int()?;
            self.expect(&Tok::RBracket)?;
            return Ok(Expr::Slice(Box::new(base), None, end, self.eat_opt()));
        }
        if let Tok::Int(start) = *self.peek() {
            self.next();
            if matches!(self.peek(), Tok::Colon) {
                self.next();
                let end = self.parse_opt_int()?;
                self.expect(&Tok::RBracket)?;
                return Ok(Expr::Slice(Box::new(base), Some(start), end, self.eat_opt()));
            }
            self.expect(&Tok::RBracket)?;
            return Ok(Expr::Index(Box::new(base), start, self.eat_opt()));
        }
        Err(format!("invalid bracket expression near {:?}", self.peek()))
    }

    fn parse_opt_int(&mut self) -> Result<Option<i64>, String> {
        if matches!(self.peek(), Tok::RBracket) {
            return Ok(None);
        }
        match self.next() {
            Tok::Int(v) => Ok(Some(v)),
            t => Err(format!("slice bound must be integer, got {:?}", t)),
        }
    }

    fn parse_primary(&mut self) -> Result<Expr, String> {
        match self.peek().clone() {
            Tok::Dot => {
                self.next();
                if let Tok::Ident(name) = self.peek().clone() {
                    self.next();
                    let opt = self.eat_opt();
                    return Ok(Expr::Field(Box::new(Expr::Id), name, opt));
                }
                if matches!(self.peek(), Tok::QMark) {
                    self.next();
                }
                Ok(Expr::Id)
            }
            Tok::LParen => {
                self.next();
                let inner = self.parse_pipe()?;
                self.expect(&Tok::RParen)?;
                Ok(inner)
            }
            Tok::LBracket => {
                self.next();
                let mut items = Vec::new();
                if !matches!(self.peek(), Tok::RBracket) {
                    items.push(self.parse_pipe()?);
                    while matches!(self.peek(), Tok::Comma) {
                        self.next();
                        items.push(self.parse_pipe()?);
                    }
                }
                self.expect(&Tok::RBracket)?;
                Ok(Expr::Arr(items))
            }
            Tok::LBrace => {
                self.next();
                let mut pairs = Vec::new();
                if !matches!(self.peek(), Tok::RBrace) {
                    loop {
                        let key = match self.next() {
                            Tok::Ident(s) | Tok::Str(s) => s,
                            t => return Err(format!("expected object key, got {:?}", t)),
                        };
                        self.expect(&Tok::Colon)?;
                        let val_expr = self.parse_pipe()?;
                        pairs.push((key, val_expr));
                        if matches!(self.peek(), Tok::Comma) {
                            self.next();
                        } else {
                            break;
                        }
                    }
                }
                self.expect(&Tok::RBrace)?;
                Ok(Expr::Obj(pairs))
            }
            Tok::Int(v) => {
                self.next();
                Ok(Expr::Lit(JsonVal::Int(v)))
            }
            Tok::Float(v) => {
                self.next();
                Ok(Expr::Lit(JsonVal::Float(v)))
            }
            Tok::Str(s) => {
                self.next();
                Ok(Expr::Lit(JsonVal::Str(s)))
            }
            Tok::Ident(name) => {
                self.next();
                match name.as_str() {
                    "null" => Ok(Expr::Lit(JsonVal::Null)),
                    "true" => Ok(Expr::Lit(JsonVal::Bool(true))),
                    "false" => Ok(Expr::Lit(JsonVal::Bool(false))),
                    "length" | "keys" | "type" | "add" | "not" => Ok(Expr::Builtin(name)),
                    "select" | "map" | "sort_by" => {
                        self.expect(&Tok::LParen)?;
                        let arg = self.parse_pipe()?;
                        self.expect(&Tok::RParen)?;
                        Ok(Expr::Call(name, Box::new(arg)))
                    }
                    _ => Err(format!("unknown identifier '{}'", name)),
                }
            }
            t => Err(format!("unexpected token {:?}", t)),
        }
    }
}

// ---------- Evaluator ----------

fn eval_single(expr: &Expr, val: &JsonVal) -> Result<JsonVal, String> {
    let mut res = evaluate(expr, val)?;
    if res.len() != 1 {
        return Err(format!("expected single value, got {}", res.len()));
    }
    Ok(res.remove(0))
}

fn clamp_slice_bound(bound: Option<i64>, len: usize, default_val: usize) -> usize {
    match bound {
        None => default_val,
        Some(v) => {
            let n = len as i64;
            let resolved = if v < 0 { n + v } else { v };
            if resolved < 0 {
                0
            } else if resolved > n {
                len
            } else {
                resolved as usize
            }
        }
    }
}

fn evaluate(expr: &Expr, val: &JsonVal) -> Result<Vec<JsonVal>, String> {
    match expr {
        Expr::Id => Ok(vec![val.clone()]),
        Expr::Lit(v) => Ok(vec![v.clone()]),
        Expr::Pipe(l, r) => {
            let mut out = Vec::new();
            for mid in evaluate(l, val)? {
                out.extend(evaluate(r, &mid)?);
            }
            Ok(out)
        }
        Expr::Field(base, key, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    JsonVal::Null => out.push(JsonVal::Null),
                    JsonVal::Object(ref map) => {
                        out.push(map.get(key).cloned().unwrap_or(JsonVal::Null));
                    }
                    _ if *opt => out.push(JsonVal::Null),
                    other => {
                        return Err(format!(
                            "cannot index {} with string '{}'",
                            other.type_name(),
                            key
                        ));
                    }
                }
            }
            Ok(out)
        }
        Expr::Index(base, idx, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    JsonVal::Null => out.push(JsonVal::Null),
                    JsonVal::Array(ref arr) => {
                        let pos = if *idx < 0 {
                            arr.len() as i64 + *idx
                        } else {
                            *idx
                        };
                        if pos >= 0 && (pos as usize) < arr.len() {
                            out.push(arr[pos as usize].clone());
                        } else {
                            out.push(JsonVal::Null);
                        }
                    }
                    _ if *opt => out.push(JsonVal::Null),
                    other => {
                        return Err(format!(
                            "cannot index {} with number {}",
                            other.type_name(),
                            idx
                        ));
                    }
                }
            }
            Ok(out)
        }
        Expr::Slice(base, start, end, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    JsonVal::Null => out.push(JsonVal::Null),
                    JsonVal::Array(ref arr) => {
                        let s = clamp_slice_bound(*start, arr.len(), 0);
                        let e = clamp_slice_bound(*end, arr.len(), arr.len());
                        if s >= e {
                            out.push(JsonVal::Array(Vec::new()));
                        } else {
                            out.push(JsonVal::Array(arr[s..e].to_vec()));
                        }
                    }
                    JsonVal::Str(ref st) => {
                        let chars: Vec<char> = st.chars().collect();
                        let s = clamp_slice_bound(*start, chars.len(), 0);
                        let e = clamp_slice_bound(*end, chars.len(), chars.len());
                        if s >= e {
                            out.push(JsonVal::Str(String::new()));
                        } else {
                            out.push(JsonVal::Str(chars[s..e].iter().collect()));
                        }
                    }
                    _ if *opt => out.push(JsonVal::Null),
                    other => return Err(format!("cannot slice {}", other.type_name())),
                }
            }
            Ok(out)
        }
        Expr::Iter(base, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    JsonVal::Array(arr) => out.extend(arr),
                    JsonVal::Object(map) => out.extend(map.into_values()),
                    _ if *opt => {}
                    other => return Err(format!("cannot iterate over {}", other.type_name())),
                }
            }
            Ok(out)
        }
        Expr::Arr(items) => {
            let mut arr = Vec::new();
            for item in items {
                arr.extend(evaluate(item, val)?);
            }
            Ok(vec![JsonVal::Array(arr)])
        }
        Expr::Obj(pairs) => {
            let mut map = BTreeMap::new();
            for (k, vexpr) in pairs {
                map.insert(k.clone(), eval_single(vexpr, val)?);
            }
            Ok(vec![JsonVal::Object(map)])
        }
        Expr::Not(inner) => {
            let v = eval_single(inner, val)?;
            Ok(vec![JsonVal::Bool(!v.is_truthy())])
        }
        Expr::And(l, r) => {
            let lv = eval_single(l, val)?.is_truthy();
            let rv = if lv { eval_single(r, val)?.is_truthy() } else { false };
            Ok(vec![JsonVal::Bool(rv)])
        }
        Expr::Or(l, r) => {
            let lv = eval_single(l, val)?.is_truthy();
            let rv = if lv { true } else { eval_single(r, val)?.is_truthy() };
            Ok(vec![JsonVal::Bool(rv)])
        }
        Expr::Cmp(op, l, r) => {
            let lv = eval_single(l, val)?;
            let rv = eval_single(r, val)?;
            let c = lv.jq_cmp(&rv);
            let res = match op {
                CmpOp::Eq => c == Ordering::Equal,
                CmpOp::Ne => c != Ordering::Equal,
                CmpOp::Lt => c == Ordering::Less,
                CmpOp::Le => c != Ordering::Greater,
                CmpOp::Gt => c == Ordering::Greater,
                CmpOp::Ge => c != Ordering::Less,
            };
            Ok(vec![JsonVal::Bool(res)])
        }
        Expr::Builtin(name) => eval_builtin(name, val),
        Expr::Call(name, arg) => match name.as_str() {
            "select" => {
                let conds = evaluate(arg, val)?;
                if conds.iter().any(|x| x.is_truthy()) {
                    Ok(vec![val.clone()])
                } else {
                    Ok(Vec::new())
                }
            }
            "map" => match val {
                JsonVal::Array(arr) => {
                    let mut out = Vec::new();
                    for elem in arr {
                        out.extend(evaluate(arg, elem)?);
                    }
                    Ok(vec![JsonVal::Array(out)])
                }
                other => Err(format!("map requires array, got {}", other.type_name())),
            },
            "sort_by" => match val {
                JsonVal::Array(arr) => {
                    let mut keyed: Vec<(JsonVal, usize, JsonVal)> = Vec::with_capacity(arr.len());
                    for (idx, elem) in arr.iter().enumerate() {
                        keyed.push((eval_single(arg, elem)?, idx, elem.clone()));
                    }
                    keyed.sort_by(|a, b| a.0.jq_cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
                    Ok(vec![JsonVal::Array(
                        keyed.into_iter().map(|(_, _, elem)| elem).collect(),
                    )])
                }
                other => Err(format!("sort_by requires array, got {}", other.type_name())),
            },
            _ => Err(format!("unknown call '{}'", name)),
        },
    }
}

fn eval_builtin(name: &str, val: &JsonVal) -> Result<Vec<JsonVal>, String> {
    match name {
        "type" => Ok(vec![JsonVal::Str(val.type_name().to_string())]),
        "not" => Ok(vec![JsonVal::Bool(!val.is_truthy())]),
        "length" => match val {
            JsonVal::Null => Ok(vec![JsonVal::Int(0)]),
            JsonVal::Str(s) => Ok(vec![JsonVal::Int(s.chars().count() as i64)]),
            JsonVal::Array(a) => Ok(vec![JsonVal::Int(a.len() as i64)]),
            JsonVal::Object(m) => Ok(vec![JsonVal::Int(m.len() as i64)]),
            JsonVal::Int(i) => Ok(vec![JsonVal::Int(i.abs())]),
            JsonVal::Float(f) => Ok(vec![JsonVal::Float(f.abs())]),
            JsonVal::Bool(_) => Err("length not supported on boolean".to_string()),
        },
        "keys" => match val {
            JsonVal::Object(m) => Ok(vec![JsonVal::Array(
                m.keys().map(|k| JsonVal::Str(k.clone())).collect(),
            )]),
            JsonVal::Array(a) => Ok(vec![JsonVal::Array(
                (0..a.len() as i64).map(JsonVal::Int).collect(),
            )]),
            other => Err(format!("keys not supported on {}", other.type_name())),
        },
        "add" => {
            let arr = match val {
                JsonVal::Array(a) => a,
                other => return Err(format!("add requires array, got {}", other.type_name())),
            };
            let items: Vec<&JsonVal> = arr.iter().filter(|x| !matches!(x, JsonVal::Null)).collect();
            if items.is_empty() {
                return Ok(vec![JsonVal::Null]);
            }
            match items[0] {
                JsonVal::Int(_) | JsonVal::Float(_) => {
                    let mut all_int = true;
                    let mut sum_i: i64 = 0;
                    let mut sum_f: f64 = 0.0;
                    for it in &items {
                        match it {
                            JsonVal::Int(i) => {
                                sum_i = sum_i.wrapping_add(*i);
                                sum_f += *i as f64;
                            }
                            JsonVal::Float(f) => {
                                all_int = false;
                                sum_f += *f;
                            }
                            _ => return Err("cannot add mixed types".to_string()),
                        }
                    }
                    if all_int {
                        Ok(vec![JsonVal::Int(sum_i)])
                    } else {
                        Ok(vec![JsonVal::Float(sum_f)])
                    }
                }
                JsonVal::Str(_) => {
                    let mut out = String::new();
                    for it in &items {
                        match it {
                            JsonVal::Str(s) => out.push_str(s),
                            _ => return Err("cannot add mixed types".to_string()),
                        }
                    }
                    Ok(vec![JsonVal::Str(out)])
                }
                JsonVal::Array(_) => {
                    let mut out = Vec::new();
                    for it in &items {
                        match it {
                            JsonVal::Array(a) => out.extend(a.iter().cloned()),
                            _ => return Err("cannot add mixed types".to_string()),
                        }
                    }
                    Ok(vec![JsonVal::Array(out)])
                }
                JsonVal::Object(_) => {
                    let mut out = BTreeMap::new();
                    for it in &items {
                        match it {
                            JsonVal::Object(m) => {
                                for (k, v) in m {
                                    out.insert(k.clone(), v.clone());
                                }
                            }
                            _ => return Err("cannot add mixed types".to_string()),
                        }
                    }
                    Ok(vec![JsonVal::Object(out)])
                }
                other => Err(format!("cannot add elements of type {}", other.type_name())),
            }
        }
        _ => Err(format!("unknown builtin '{}'", name)),
    }
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let mut raw_output = false;
    let mut pos_args = Vec::new();
    for arg in args {
        if arg.starts_with('-') && arg.len() > 1 {
            for ch in arg[1..].chars() {
                match ch {
                    'r' => raw_output = true,
                    'c' => {}
                    _ => {
                        eprintln!("minijq: unknown flag -{}", ch);
                        process::exit(2);
                    }
                }
            }
        } else {
            pos_args.push(arg);
        }
    }
    if pos_args.len() != 1 {
        eprintln!("usage: minijq [-r] [-c] <filter>");
        process::exit(2);
    }

    let toks = match tokenize_filter(&pos_args[0]) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("minijq: filter syntax error: {}", e);
            process::exit(2);
        }
    };
    let ast = match FilterParser::new(toks).parse() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("minijq: filter syntax error: {}", e);
            process::exit(2);
        }
    };

    let mut input = String::new();
    if let Err(e) = io::stdin().read_to_string(&mut input) {
        eprintln!("minijq: failed to read stdin: {}", e);
        process::exit(3);
    }
    let data = match JsonParser::new(&input).parse_root() {
        Ok(v) => v,
        Err(e) => {
            eprintln!("minijq: invalid input JSON: {}", e);
            process::exit(3);
        }
    };

    let results = match evaluate(&ast, &data) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("minijq: runtime type error: {}", e);
            process::exit(4);
        }
    };

    let stdout = io::stdout();
    let mut handle = stdout.lock();
    for item in results {
        if raw_output {
            if let JsonVal::Str(ref s) = item {
                let _ = writeln!(handle, "{}", s);
                continue;
            }
        }
        let mut buf = String::new();
        item.format_compact(&mut buf);
        let _ = writeln!(handle, "{}", buf);
    }
}
