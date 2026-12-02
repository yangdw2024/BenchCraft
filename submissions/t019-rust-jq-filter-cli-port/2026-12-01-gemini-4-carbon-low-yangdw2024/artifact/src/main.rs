use std::cmp::Ordering;
use std::collections::BTreeMap;
use std::env;
use std::io::{self, Read, Write};
use std::process;

#[derive(Clone, Debug)]
enum Num {
    Int(i128),
    Float(f64),
}

impl Num {
    fn as_f64(&self) -> f64 {
        match self {
            Num::Int(i) => *i as f64,
            Num::Float(f) => *f,
        }
    }

    fn abs(&self) -> Num {
        match self {
            Num::Int(i) => Num::Int(i.abs()),
            Num::Float(f) => Num::Float(f.abs()),
        }
    }
}

fn cmp_num(a: &Num, b: &Num) -> Ordering {
    match (a, b) {
        (Num::Int(ia), Num::Int(ib)) => ia.cmp(ib),
        (Num::Float(fa), Num::Float(fb)) => fa.partial_cmp(fb).unwrap_or(Ordering::Equal),
        (Num::Int(ia), Num::Float(fb)) => cmp_int_float(*ia, *fb),
        (Num::Float(fa), Num::Int(ib)) => cmp_int_float(*ib, *fa).reverse(),
    }
}

fn cmp_int_float(i: i128, f: f64) -> Ordering {
    if f.is_nan() {
        return Ordering::Equal;
    }
    if f == f64::INFINITY {
        return Ordering::Less;
    }
    if f == f64::NEG_INFINITY {
        return Ordering::Greater;
    }
    if i.abs() < (1i128 << 53) {
        let fi = i as f64;
        return fi.partial_cmp(&f).unwrap_or(Ordering::Equal);
    }
    if f > (i128::MAX as f64) {
        return Ordering::Less;
    }
    if f < (i128::MIN as f64) {
        return Ordering::Greater;
    }
    let trunc = f.trunc() as i128;
    match i.cmp(&trunc) {
        Ordering::Less => Ordering::Less,
        Ordering::Greater => Ordering::Greater,
        Ordering::Equal => {
            let frac = f - f.trunc();
            if frac > 0.0 {
                Ordering::Less
            } else if frac < 0.0 {
                Ordering::Greater
            } else {
                Ordering::Equal
            }
        }
    }
}

fn add_nums(a: &Num, b: &Num) -> Num {
    match (a, b) {
        (Num::Int(ia), Num::Int(ib)) => match ia.checked_add(*ib) {
            Some(sum) => Num::Int(sum),
            None => Num::Float(*ia as f64 + *ib as f64),
        },
        _ => Num::Float(a.as_f64() + b.as_f64()),
    }
}

#[derive(Clone, Debug)]
enum Value {
    Null,
    Bool(bool),
    Number(Num),
    String(String),
    Array(Vec<Value>),
    Object(BTreeMap<String, Value>),
}

impl Value {
    fn is_truthy(&self) -> bool {
        !matches!(self, Value::Null | Value::Bool(false))
    }

    fn type_name(&self) -> &'static str {
        match self {
            Value::Null => "null",
            Value::Bool(_) => "boolean",
            Value::Number(_) => "number",
            Value::String(_) => "string",
            Value::Array(_) => "array",
            Value::Object(_) => "object",
        }
    }

    fn type_rank(&self) -> u8 {
        match self {
            Value::Null => 0,
            Value::Bool(false) => 1,
            Value::Bool(true) => 2,
            Value::Number(_) => 3,
            Value::String(_) => 4,
            Value::Array(_) => 5,
            Value::Object(_) => 6,
        }
    }
}

fn jq_cmp(a: &Value, b: &Value) -> Ordering {
    let ra = a.type_rank();
    let rb = b.type_rank();
    if ra != rb {
        return ra.cmp(&rb);
    }
    match (a, b) {
        (Value::Null, Value::Null) | (Value::Bool(_), Value::Bool(_)) => Ordering::Equal,
        (Value::Number(na), Value::Number(nb)) => cmp_num(na, nb),
        (Value::String(sa), Value::String(sb)) => sa.cmp(sb),
        (Value::Array(aa), Value::Array(ab)) => {
            for (x, y) in aa.iter().zip(ab.iter()) {
                let c = jq_cmp(x, y);
                if c != Ordering::Equal {
                    return c;
                }
            }
            aa.len().cmp(&ab.len())
        }
        (Value::Object(oa), Value::Object(ob)) => {
            let mut ka = oa.keys();
            let mut kb = ob.keys();
            loop {
                match (ka.next(), kb.next()) {
                    (Some(k1), Some(k2)) => {
                        let c = k1.cmp(k2);
                        if c != Ordering::Equal {
                            return c;
                        }
                    }
                    (None, Some(_)) => return Ordering::Less,
                    (Some(_), None) => return Ordering::Greater,
                    (None, None) => break,
                }
            }
            for (va, vb) in oa.values().zip(ob.values()) {
                let c = jq_cmp(va, vb);
                if c != Ordering::Equal {
                    return c;
                }
            }
            Ordering::Equal
        }
        _ => unreachable!(),
    }
}

// ============================================================================
// RFC 8259 JSON Parser & Serializer
// ============================================================================

struct JsonParser<'a> {
    bytes: &'a [u8],
    src: &'a str,
    pos: usize,
}

impl<'a> JsonParser<'a> {
    fn new(src: &'a str) -> Self {
        Self {
            bytes: src.as_bytes(),
            src,
            pos: 0,
        }
    }

    fn skip_ws(&mut self) {
        while self.pos < self.bytes.len() {
            match self.bytes[self.pos] {
                b' ' | b'\t' | b'\r' | b'\n' => self.pos += 1,
                _ => break,
            }
        }
    }

    fn parse_document(&mut self) -> Result<Value, String> {
        self.skip_ws();
        let val = self.parse_value(0)?;
        self.skip_ws();
        if self.pos != self.bytes.len() {
            return Err(format!("Trailing characters at byte {}", self.pos));
        }
        Ok(val)
    }

    fn parse_value(&mut self, depth: usize) -> Result<Value, String> {
        if depth > 2048 {
            return Err("Recursion limit exceeded".to_string());
        }
        self.skip_ws();
        if self.pos >= self.bytes.len() {
            return Err("Unexpected EOF".to_string());
        }
        match self.bytes[self.pos] {
            b'n' => {
                if self.bytes[self.pos..].starts_with(b"null") {
                    self.pos += 4;
                    Ok(Value::Null)
                } else {
                    Err("Invalid literal".to_string())
                }
            }
            b't' => {
                if self.bytes[self.pos..].starts_with(b"true") {
                    self.pos += 4;
                    Ok(Value::Bool(true))
                } else {
                    Err("Invalid literal".to_string())
                }
            }
            b'f' => {
                if self.bytes[self.pos..].starts_with(b"false") {
                    self.pos += 5;
                    Ok(Value::Bool(false))
                } else {
                    Err("Invalid literal".to_string())
                }
            }
            b'"' => self.parse_string().map(Value::String),
            b'[' => self.parse_array(depth + 1),
            b'{' => self.parse_object(depth + 1),
            b'-' | b'0'..=b'9' => self.parse_number().map(Value::Number),
            c => Err(format!("Unexpected byte 0x{:02x}", c)),
        }
    }

    fn parse_string(&mut self) -> Result<String, String> {
        if self.pos >= self.bytes.len() || self.bytes[self.pos] != b'"' {
            return Err("Expected '\"'".to_string());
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
                if self.pos >= self.bytes.len() {
                    return Err("Unterminated escape sequence".to_string());
                }
                match self.bytes[self.pos] {
                    b'"' => {
                        out.push('"');
                        self.pos += 1;
                    }
                    b'\\' => {
                        out.push('\\');
                        self.pos += 1;
                    }
                    b'/' => {
                        out.push('/');
                        self.pos += 1;
                    }
                    b'b' => {
                        out.push('\u{0008}');
                        self.pos += 1;
                    }
                    b'f' => {
                        out.push('\u{000c}');
                        self.pos += 1;
                    }
                    b'n' => {
                        out.push('\n');
                        self.pos += 1;
                    }
                    b'r' => {
                        out.push('\r');
                        self.pos += 1;
                    }
                    b't' => {
                        out.push('\t');
                        self.pos += 1;
                    }
                    b'u' => {
                        self.pos += 1;
                        let code1 = self.parse_hex4()?;
                        if (0xD800..=0xDBFF).contains(&code1) {
                            if self.pos + 2 <= self.bytes.len()
                                && self.bytes[self.pos] == b'\\'
                                && self.bytes[self.pos + 1] == b'u'
                            {
                                self.pos += 2;
                                let code2 = self.parse_hex4()?;
                                if (0xDC00..=0xDFFF).contains(&code2) {
                                    let combined = 0x10000
                                        + (((code1 as u32 - 0xD800) << 10)
                                            | (code2 as u32 - 0xDC00));
                                    if let Some(ch) = char::from_u32(combined) {
                                        out.push(ch);
                                    } else {
                                        return Err("Invalid Unicode codepoint".to_string());
                                    }
                                } else {
                                    return Err("Invalid low surrogate".to_string());
                                }
                            } else {
                                return Err("Unpaired high surrogate".to_string());
                            }
                        } else if (0xDC00..=0xDFFF).contains(&code1) {
                            return Err("Unpaired low surrogate".to_string());
                        } else if let Some(ch) = char::from_u32(code1 as u32) {
                            out.push(ch);
                        } else {
                            return Err("Invalid Unicode escape".to_string());
                        }
                    }
                    other => {
                        return Err(format!("Invalid escape character 0x{:02x}", other));
                    }
                }
            } else if b < 0x20 {
                return Err("Unescaped control character in string".to_string());
            } else {
                let ch = self.src[self.pos..].chars().next().unwrap();
                out.push(ch);
                self.pos += ch.len_utf8();
            }
        }
        Err("Unterminated string".to_string())
    }

    fn parse_hex4(&mut self) -> Result<u16, String> {
        if self.pos + 4 > self.bytes.len() {
            return Err("Incomplete \\uXXXX escape".to_string());
        }
        let mut val: u16 = 0;
        for _ in 0..4 {
            let b = self.bytes[self.pos];
            let digit = match b {
                b'0'..=b'9' => (b - b'0') as u16,
                b'a'..=b'f' => (b - b'a' + 10) as u16,
                b'A'..=b'F' => (b - b'A' + 10) as u16,
                _ => return Err("Invalid hex digit in \\uXXXX".to_string()),
            };
            val = (val << 4) | digit;
            self.pos += 1;
        }
        Ok(val)
    }

    fn parse_number(&mut self) -> Result<Num, String> {
        let start = self.pos;
        if self.pos < self.bytes.len() && self.bytes[self.pos] == b'-' {
            self.pos += 1;
        }
        if self.pos >= self.bytes.len() {
            return Err("Unexpected end of number".to_string());
        }
        match self.bytes[self.pos] {
            b'0' => {
                self.pos += 1;
                if self.pos < self.bytes.len() && self.bytes[self.pos].is_ascii_digit() {
                    return Err("Leading zero in number".to_string());
                }
            }
            b'1'..=b'9' => {
                self.pos += 1;
                while self.pos < self.bytes.len() && self.bytes[self.pos].is_ascii_digit() {
                    self.pos += 1;
                }
            }
            _ => return Err("Invalid number".to_string()),
        }

        let mut is_float = false;
        if self.pos < self.bytes.len() && self.bytes[self.pos] == b'.' {
            is_float = true;
            self.pos += 1;
            if self.pos >= self.bytes.len() || !self.bytes[self.pos].is_ascii_digit() {
                return Err("Expected digit after decimal point".to_string());
            }
            while self.pos < self.bytes.len() && self.bytes[self.pos].is_ascii_digit() {
                self.pos += 1;
            }
        }

        if self.pos < self.bytes.len()
            && (self.bytes[self.pos] == b'e' || self.bytes[self.pos] == b'E')
        {
            is_float = true;
            self.pos += 1;
            if self.pos < self.bytes.len()
                && (self.bytes[self.pos] == b'+' || self.bytes[self.pos] == b'-')
            {
                self.pos += 1;
            }
            if self.pos >= self.bytes.len() || !self.bytes[self.pos].is_ascii_digit() {
                return Err("Expected digit in exponent".to_string());
            }
            while self.pos < self.bytes.len() && self.bytes[self.pos].is_ascii_digit() {
                self.pos += 1;
            }
        }

        let raw = &self.src[start..self.pos];
        if !is_float {
            if let Ok(i) = raw.parse::<i128>() {
                return Ok(Num::Int(i));
            }
        }
        let f = raw
            .parse::<f64>()
            .map_err(|_| "Invalid float".to_string())?;
        if !f.is_finite() {
            return Err("Number out of range".to_string());
        }
        Ok(Num::Float(f))
    }

    fn parse_array(&mut self, depth: usize) -> Result<Value, String> {
        self.pos += 1; // '['
        self.skip_ws();
        let mut items = Vec::new();
        if self.pos < self.bytes.len() && self.bytes[self.pos] == b']' {
            self.pos += 1;
            return Ok(Value::Array(items));
        }
        loop {
            items.push(self.parse_value(depth)?);
            self.skip_ws();
            if self.pos >= self.bytes.len() {
                return Err("Unterminated array".to_string());
            }
            match self.bytes[self.pos] {
                b',' => {
                    self.pos += 1;
                    self.skip_ws();
                }
                b']' => {
                    self.pos += 1;
                    return Ok(Value::Array(items));
                }
                _ => return Err("Expected ',' or ']' in array".to_string()),
            }
        }
    }

    fn parse_object(&mut self, depth: usize) -> Result<Value, String> {
        self.pos += 1; // '{'
        self.skip_ws();
        let mut map = BTreeMap::new();
        if self.pos < self.bytes.len() && self.bytes[self.pos] == b'}' {
            self.pos += 1;
            return Ok(Value::Object(map));
        }
        loop {
            self.skip_ws();
            if self.pos >= self.bytes.len() || self.bytes[self.pos] != b'"' {
                return Err("Expected string key in object".to_string());
            }
            let key = self.parse_string()?;
            self.skip_ws();
            if self.pos >= self.bytes.len() || self.bytes[self.pos] != b':' {
                return Err("Expected ':' after object key".to_string());
            }
            self.pos += 1;
            let val = self.parse_value(depth)?;
            map.insert(key, val);
            self.skip_ws();
            if self.pos >= self.bytes.len() {
                return Err("Unterminated object".to_string());
            }
            match self.bytes[self.pos] {
                b',' => {
                    self.pos += 1;
                }
                b'}' => {
                    self.pos += 1;
                    return Ok(Value::Object(map));
                }
                _ => return Err("Expected ',' or '}' in object".to_string()),
            }
        }
    }
}

fn write_escaped_str(s: &str, out: &mut String) {
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{0008}' => out.push_str("\\b"),
            '\u{000c}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                let code = c as u32;
                let hex = b"0123456789abcdef";
                out.push_str("\\u00");
                out.push(hex[((code >> 4) & 0xf) as usize] as char);
                out.push(hex[(code & 0xf) as usize] as char);
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

fn format_float_python_style(f: f64, out: &mut String) {
    if f == 0.0 {
        if f.is_sign_negative() {
            out.push_str("-0.0");
        } else {
            out.push_str("0.0");
        }
        return;
    }
    let abs_f = f.abs();
    if !(1e-4..1e16).contains(&abs_f) {
        let s = format!("{:e}", f);
        if let Some(e_idx) = s.find('e') {
            let mantissa = &s[..e_idx];
            let exp_part = &s[e_idx + 1..];
            let exp_num: i32 = exp_part.parse().unwrap_or(0);
            out.push_str(mantissa);
            if exp_num >= 0 {
                out.push_str(&format!("e+{:02}", exp_num));
            } else {
                out.push_str(&format!("e-{:02}", -exp_num));
            }
            return;
        }
    }
    let s = format!("{}", f);
    out.push_str(&s);
    if !s.contains('.') && !s.contains('e') && !s.contains('E') {
        out.push_str(".0");
    }
}

fn serialize_json(val: &Value, out: &mut String) {
    match val {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Number(Num::Int(i)) => out.push_str(&i.to_string()),
        Value::Number(Num::Float(f)) => format_float_python_style(*f, out),
        Value::String(s) => write_escaped_str(s, out),
        Value::Array(arr) => {
            out.push('[');
            for (i, item) in arr.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                serialize_json(item, out);
            }
            out.push(']');
        }
        Value::Object(map) => {
            out.push('{');
            for (i, (k, v)) in map.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_escaped_str(k, out);
                out.push(':');
                serialize_json(v, out);
            }
            out.push('}');
        }
    }
}

// ============================================================================
// Filter Lexer & Parser
// ============================================================================

#[derive(Clone, Debug)]
enum Token {
    EqEq,
    NotEq,
    LtEq,
    GtEq,
    Lt,
    Gt,
    Pipe,
    Dot,
    Comma,
    Colon,
    Question,
    LParen,
    RParen,
    LBracket,
    RBracket,
    LBrace,
    RBrace,
    Str(String),
    Num(Num),
    Ident(String),
    Eof,
}

fn tokenize(src: &str) -> Result<Vec<Token>, String> {
    let mut tokens = Vec::new();
    let chars: Vec<(usize, char)> = src.char_indices().collect();
    let n = chars.len();
    let mut idx = 0;

    while idx < n {
        let (byte_pos, ch) = chars[idx];
        if ch.is_whitespace() {
            idx += 1;
            continue;
        }
        if idx + 1 < n {
            let next_ch = chars[idx + 1].1;
            match (ch, next_ch) {
                ('=', '=') => {
                    tokens.push(Token::EqEq);
                    idx += 2;
                    continue;
                }
                ('!', '=') => {
                    tokens.push(Token::NotEq);
                    idx += 2;
                    continue;
                }
                ('<', '=') => {
                    tokens.push(Token::LtEq);
                    idx += 2;
                    continue;
                }
                ('>', '=') => {
                    tokens.push(Token::GtEq);
                    idx += 2;
                    continue;
                }
                _ => {}
            }
        }
        match ch {
            '|' => {
                tokens.push(Token::Pipe);
                idx += 1;
                continue;
            }
            '.' => {
                tokens.push(Token::Dot);
                idx += 1;
                continue;
            }
            ',' => {
                tokens.push(Token::Comma);
                idx += 1;
                continue;
            }
            ':' => {
                tokens.push(Token::Colon);
                idx += 1;
                continue;
            }
            '?' => {
                tokens.push(Token::Question);
                idx += 1;
                continue;
            }
            '(' => {
                tokens.push(Token::LParen);
                idx += 1;
                continue;
            }
            ')' => {
                tokens.push(Token::RParen);
                idx += 1;
                continue;
            }
            '[' => {
                tokens.push(Token::LBracket);
                idx += 1;
                continue;
            }
            ']' => {
                tokens.push(Token::RBracket);
                idx += 1;
                continue;
            }
            '{' => {
                tokens.push(Token::LBrace);
                idx += 1;
                continue;
            }
            '}' => {
                tokens.push(Token::RBrace);
                idx += 1;
                continue;
            }
            '<' => {
                tokens.push(Token::Lt);
                idx += 1;
                continue;
            }
            '>' => {
                tokens.push(Token::Gt);
                idx += 1;
                continue;
            }
            '"' => {
                let mut jp = JsonParser::new(&src[byte_pos..]);
                let parsed = jp.parse_string()?;
                let end_byte = byte_pos + jp.pos;
                while idx < n && chars[idx].0 < end_byte {
                    idx += 1;
                }
                tokens.push(Token::Str(parsed));
                continue;
            }
            _ => {}
        }

        if ch.is_ascii_digit() || (ch == '-' && idx + 1 < n && chars[idx + 1].1.is_ascii_digit()) {
            let mut j = idx + if ch == '-' { 1 } else { 0 };
            while j < n && chars[j].1.is_ascii_digit() {
                j += 1;
            }
            let mut is_float = false;
            if j < n && chars[j].1 == '.' && j + 1 < n && chars[j + 1].1.is_ascii_digit() {
                is_float = true;
                j += 1;
                while j < n && chars[j].1.is_ascii_digit() {
                    j += 1;
                }
            }
            let end_byte = if j < n { chars[j].0 } else { src.len() };
            let raw = &src[byte_pos..end_byte];
            let num = if is_float {
                let f = raw
                    .parse::<f64>()
                    .map_err(|_| format!("Invalid float literal {}", raw))?;
                if !f.is_finite() {
                    return Err("Number literal out of range".to_string());
                }
                Num::Float(f)
            } else if let Ok(i) = raw.parse::<i128>() {
                Num::Int(i)
            } else {
                let f = raw
                    .parse::<f64>()
                    .map_err(|_| format!("Invalid number literal {}", raw))?;
                Num::Float(f)
            };
            tokens.push(Token::Num(num));
            idx = j;
            continue;
        }

        if ch.is_alphabetic() || ch == '_' {
            let mut j = idx + 1;
            while j < n && (chars[j].1.is_alphanumeric() || chars[j].1 == '_') {
                j += 1;
            }
            let end_byte = if j < n { chars[j].0 } else { src.len() };
            tokens.push(Token::Ident(src[byte_pos..end_byte].to_string()));
            idx = j;
            continue;
        }

        return Err(format!("Unexpected character {:?} at position {}", ch, idx));
    }

    tokens.push(Token::Eof);
    Ok(tokens)
}

#[derive(Clone, Copy, Debug)]
enum CmpOp {
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
}

#[derive(Clone, Copy, Debug)]
enum BuiltinFn {
    Length,
    Keys,
    Type,
    Add,
    Not,
}

#[derive(Clone, Copy, Debug)]
enum CallFn {
    Select,
    Map,
    SortBy,
}

#[derive(Clone, Debug)]
enum Expr {
    Id,
    Lit(Value),
    Pipe(Box<Expr>, Box<Expr>),
    Field(Box<Expr>, String, bool),
    Index(Box<Expr>, isize, bool),
    Slice(Box<Expr>, Option<isize>, Option<isize>, bool),
    Iter(Box<Expr>, bool),
    Arr(Vec<Expr>),
    Obj(Vec<(String, Expr)>),
    Not(Box<Expr>),
    And(Box<Expr>, Box<Expr>),
    Or(Box<Expr>, Box<Expr>),
    Cmp(CmpOp, Box<Expr>, Box<Expr>),
    Builtin(BuiltinFn),
    Call(CallFn, Box<Expr>),
}

struct Parser {
    tokens: Vec<Token>,
    pos: usize,
}

impl Parser {
    fn new(tokens: Vec<Token>) -> Self {
        Self { tokens, pos: 0 }
    }

    fn peek(&self) -> &Token {
        &self.tokens[self.pos]
    }

    fn match_kw(&mut self, kw: &str) -> bool {
        if let Token::Ident(s) = self.peek() {
            if s == kw {
                self.pos += 1;
                return true;
            }
        }
        false
    }

    fn eat_opt(&mut self) -> bool {
        if matches!(self.peek(), Token::Question) {
            self.pos += 1;
            true
        } else {
            false
        }
    }

    fn parse(&mut self) -> Result<Expr, String> {
        let node = self.parse_pipe()?;
        if !matches!(self.peek(), Token::Eof) {
            return Err(format!("Unexpected trailing token {:?}", self.peek()));
        }
        Ok(node)
    }

    fn parse_pipe(&mut self) -> Result<Expr, String> {
        let mut left = self.parse_or()?;
        while matches!(self.peek(), Token::Pipe) {
            self.pos += 1;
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
        if let Token::Ident(s) = self.peek() {
            if s == "not" {
                let nxt = &self.tokens[self.pos + 1];
                let is_terminator = matches!(
                    nxt,
                    Token::Eof
                        | Token::Pipe
                        | Token::RParen
                        | Token::RBracket
                        | Token::RBrace
                        | Token::Comma
                );
                if !is_terminator {
                    self.pos += 1;
                    return Ok(Expr::Not(Box::new(self.parse_not()?)));
                }
            }
        }
        self.parse_cmp()
    }

    fn parse_cmp(&mut self) -> Result<Expr, String> {
        let left = self.parse_postfix()?;
        let op = match self.peek() {
            Token::EqEq => Some(CmpOp::Eq),
            Token::NotEq => Some(CmpOp::Ne),
            Token::Lt => Some(CmpOp::Lt),
            Token::LtEq => Some(CmpOp::Le),
            Token::Gt => Some(CmpOp::Gt),
            Token::GtEq => Some(CmpOp::Ge),
            _ => None,
        };
        if let Some(cmp_op) = op {
            self.pos += 1;
            let right = self.parse_postfix()?;
            return Ok(Expr::Cmp(cmp_op, Box::new(left), Box::new(right)));
        }
        Ok(left)
    }

    fn parse_postfix(&mut self) -> Result<Expr, String> {
        let mut node = self.parse_primary()?;
        loop {
            match self.peek() {
                Token::Dot => {
                    self.pos += 1;
                    let name = match self.peek().clone() {
                        Token::Ident(s) => {
                            self.pos += 1;
                            s
                        }
                        other => return Err(format!("Expected IDENT after '.', got {:?}", other)),
                    };
                    let opt = self.eat_opt();
                    node = Expr::Field(Box::new(node), name, opt);
                }
                Token::LBracket => {
                    node = self.parse_bracket(node)?;
                }
                _ => break,
            }
        }
        Ok(node)
    }

    fn parse_bracket(&mut self, base: Expr) -> Result<Expr, String> {
        if !matches!(self.peek(), Token::LBracket) {
            return Err("Expected '['".to_string());
        }
        self.pos += 1;
        if matches!(self.peek(), Token::RBracket) {
            self.pos += 1;
            let opt = self.eat_opt();
            return Ok(Expr::Iter(Box::new(base), opt));
        }
        if let Token::Str(key) = self.peek().clone() {
            self.pos += 1;
            if !matches!(self.peek(), Token::RBracket) {
                return Err("Expected ']'".to_string());
            }
            self.pos += 1;
            let opt = self.eat_opt();
            return Ok(Expr::Field(Box::new(base), key, opt));
        }
        if matches!(self.peek(), Token::Colon) {
            self.pos += 1;
            let end = self.parse_opt_int()?;
            if !matches!(self.peek(), Token::RBracket) {
                return Err("Expected ']'".to_string());
            }
            self.pos += 1;
            let opt = self.eat_opt();
            return Ok(Expr::Slice(Box::new(base), None, end, opt));
        }
        if let Token::Num(Num::Int(i)) = self.peek().clone() {
            self.pos += 1;
            let start = clamp_to_isize(i);
            if matches!(self.peek(), Token::Colon) {
                self.pos += 1;
                let end = self.parse_opt_int()?;
                if !matches!(self.peek(), Token::RBracket) {
                    return Err("Expected ']'".to_string());
                }
                self.pos += 1;
                let opt = self.eat_opt();
                return Ok(Expr::Slice(Box::new(base), Some(start), end, opt));
            }
            if !matches!(self.peek(), Token::RBracket) {
                return Err("Expected ']'".to_string());
            }
            self.pos += 1;
            let opt = self.eat_opt();
            return Ok(Expr::Index(Box::new(base), start, opt));
        }
        Err(format!("Invalid bracket expression near {:?}", self.peek()))
    }

    fn parse_opt_int(&mut self) -> Result<Option<isize>, String> {
        if matches!(self.peek(), Token::RBracket) {
            return Ok(None);
        }
        match self.peek().clone() {
            Token::Num(Num::Int(i)) => {
                self.pos += 1;
                Ok(Some(clamp_to_isize(i)))
            }
            Token::Num(Num::Float(_)) => Err("Slice bound must be an integer".to_string()),
            other => Err(format!("Expected integer slice bound, got {:?}", other)),
        }
    }

    fn parse_primary(&mut self) -> Result<Expr, String> {
        match self.peek().clone() {
            Token::Dot => {
                self.pos += 1;
                if let Token::Ident(name) = self.peek().clone() {
                    self.pos += 1;
                    let opt = self.eat_opt();
                    return Ok(Expr::Field(Box::new(Expr::Id), name, opt));
                }
                if matches!(self.peek(), Token::Question) {
                    self.pos += 1;
                }
                Ok(Expr::Id)
            }
            Token::LParen => {
                self.pos += 1;
                let inner = self.parse_pipe()?;
                if !matches!(self.peek(), Token::RParen) {
                    return Err(format!("Expected ')', got {:?}", self.peek()));
                }
                self.pos += 1;
                Ok(inner)
            }
            Token::LBracket => {
                self.pos += 1;
                let mut items = Vec::new();
                if !matches!(self.peek(), Token::RBracket) {
                    items.push(self.parse_pipe()?);
                    while matches!(self.peek(), Token::Comma) {
                        self.pos += 1;
                        items.push(self.parse_pipe()?);
                    }
                }
                if !matches!(self.peek(), Token::RBracket) {
                    return Err(format!("Expected ']', got {:?}", self.peek()));
                }
                self.pos += 1;
                Ok(Expr::Arr(items))
            }
            Token::LBrace => {
                self.pos += 1;
                let mut pairs = Vec::new();
                if !matches!(self.peek(), Token::RBrace) {
                    loop {
                        let key = match self.peek().clone() {
                            Token::Ident(s) | Token::Str(s) => {
                                self.pos += 1;
                                s
                            }
                            other => return Err(format!("Expected object key, got {:?}", other)),
                        };
                        if !matches!(self.peek(), Token::Colon) {
                            return Err(format!("Expected ':', got {:?}", self.peek()));
                        }
                        self.pos += 1;
                        let val_expr = self.parse_pipe()?;
                        pairs.push((key, val_expr));
                        if matches!(self.peek(), Token::Comma) {
                            self.pos += 1;
                        } else {
                            break;
                        }
                    }
                }
                if !matches!(self.peek(), Token::RBrace) {
                    return Err(format!("Expected '}}', got {:?}", self.peek()));
                }
                self.pos += 1;
                Ok(Expr::Obj(pairs))
            }
            Token::Num(n) => {
                self.pos += 1;
                Ok(Expr::Lit(Value::Number(n)))
            }
            Token::Str(s) => {
                self.pos += 1;
                Ok(Expr::Lit(Value::String(s)))
            }
            Token::Ident(ident) => {
                self.pos += 1;
                match ident.as_str() {
                    "null" => Ok(Expr::Lit(Value::Null)),
                    "true" => Ok(Expr::Lit(Value::Bool(true))),
                    "false" => Ok(Expr::Lit(Value::Bool(false))),
                    "length" => Ok(Expr::Builtin(BuiltinFn::Length)),
                    "keys" => Ok(Expr::Builtin(BuiltinFn::Keys)),
                    "type" => Ok(Expr::Builtin(BuiltinFn::Type)),
                    "add" => Ok(Expr::Builtin(BuiltinFn::Add)),
                    "not" => Ok(Expr::Builtin(BuiltinFn::Not)),
                    "select" | "map" | "sort_by" => {
                        if !matches!(self.peek(), Token::LParen) {
                            return Err(format!("Expected '(' after {}", ident));
                        }
                        self.pos += 1;
                        let arg = self.parse_pipe()?;
                        if !matches!(self.peek(), Token::RParen) {
                            return Err(format!("Expected ')' after {} argument", ident));
                        }
                        self.pos += 1;
                        let fn_kind = match ident.as_str() {
                            "select" => CallFn::Select,
                            "map" => CallFn::Map,
                            _ => CallFn::SortBy,
                        };
                        Ok(Expr::Call(fn_kind, Box::new(arg)))
                    }
                    _ => Err(format!("Unknown identifier {:?}", ident)),
                }
            }
            other => Err(format!("Unexpected token {:?}", other)),
        }
    }
}

fn clamp_to_isize(i: i128) -> isize {
    if i > isize::MAX as i128 {
        isize::MAX
    } else if i < isize::MIN as i128 {
        isize::MIN
    } else {
        i as isize
    }
}

// ============================================================================
// Evaluator
// ============================================================================

fn resolve_slice_bounds(len: usize, start: Option<isize>, end: Option<isize>) -> (usize, usize) {
    let n = len as isize;
    let s = match start {
        None => 0,
        Some(idx) => {
            let p = if idx < 0 { n.saturating_add(idx) } else { idx };
            p.clamp(0, n) as usize
        }
    };
    let e = match end {
        None => len,
        Some(idx) => {
            let p = if idx < 0 { n.saturating_add(idx) } else { idx };
            p.clamp(0, n) as usize
        }
    };
    if e < s {
        (s, s)
    } else {
        (s, e)
    }
}

fn eval_single(expr: &Expr, val: &Value) -> Result<Value, String> {
    let mut res = evaluate(expr, val)?;
    if res.len() != 1 {
        return Err(format!("Expected single value, got {}", res.len()));
    }
    Ok(res.pop().unwrap())
}

fn evaluate(expr: &Expr, val: &Value) -> Result<Vec<Value>, String> {
    match expr {
        Expr::Id => Ok(vec![val.clone()]),
        Expr::Lit(v) => Ok(vec![v.clone()]),
        Expr::Pipe(left, right) => {
            let mut out = Vec::new();
            for mid in evaluate(left, val)? {
                out.extend(evaluate(right, &mid)?);
            }
            Ok(out)
        }
        Expr::Field(base, key, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    Value::Null => out.push(Value::Null),
                    Value::Object(mut map) => {
                        out.push(map.remove(key).unwrap_or(Value::Null));
                    }
                    _ if *opt => out.push(Value::Null),
                    other => {
                        return Err(format!(
                            "Cannot index {} with string {:?}",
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
                    Value::Null => out.push(Value::Null),
                    Value::Array(arr) => {
                        let len = arr.len() as isize;
                        let pos = if *idx >= 0 {
                            *idx
                        } else {
                            len.saturating_add(*idx)
                        };
                        if pos >= 0 && (pos as usize) < arr.len() {
                            out.push(arr[pos as usize].clone());
                        } else {
                            out.push(Value::Null);
                        }
                    }
                    _ if *opt => out.push(Value::Null),
                    other => {
                        return Err(format!(
                            "Cannot index {} with number {}",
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
                    Value::Null => out.push(Value::Null),
                    Value::Array(arr) => {
                        let (s, e) = resolve_slice_bounds(arr.len(), *start, *end);
                        out.push(Value::Array(arr[s..e].to_vec()));
                    }
                    Value::String(st) => {
                        let chars: Vec<char> = st.chars().collect();
                        let (s, e) = resolve_slice_bounds(chars.len(), *start, *end);
                        let sliced: String = chars[s..e].iter().collect();
                        out.push(Value::String(sliced));
                    }
                    _ if *opt => out.push(Value::Null),
                    other => {
                        return Err(format!("Cannot slice {}", other.type_name()));
                    }
                }
            }
            Ok(out)
        }
        Expr::Iter(base, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    Value::Array(arr) => out.extend(arr),
                    Value::Object(map) => {
                        for (_, v) in map {
                            out.push(v);
                        }
                    }
                    _ if *opt => continue,
                    other => {
                        return Err(format!("Cannot iterate over {}", other.type_name()));
                    }
                }
            }
            Ok(out)
        }
        Expr::Arr(items) => {
            let mut arr = Vec::new();
            for item in items {
                arr.extend(evaluate(item, val)?);
            }
            Ok(vec![Value::Array(arr)])
        }
        Expr::Obj(pairs) => {
            let mut obj = BTreeMap::new();
            for (k, vnode) in pairs {
                let v = eval_single(vnode, val)?;
                obj.insert(k.clone(), v);
            }
            Ok(vec![Value::Object(obj)])
        }
        Expr::Not(inner) => {
            let v = eval_single(inner, val)?;
            Ok(vec![Value::Bool(!v.is_truthy())])
        }
        Expr::And(left, right) => {
            let lv = eval_single(left, val)?.is_truthy();
            if !lv {
                Ok(vec![Value::Bool(false)])
            } else {
                let rv = eval_single(right, val)?.is_truthy();
                Ok(vec![Value::Bool(rv)])
            }
        }
        Expr::Or(left, right) => {
            let lv = eval_single(left, val)?.is_truthy();
            if lv {
                Ok(vec![Value::Bool(true)])
            } else {
                let rv = eval_single(right, val)?.is_truthy();
                Ok(vec![Value::Bool(rv)])
            }
        }
        Expr::Cmp(op, left, right) => {
            let lv = eval_single(left, val)?;
            let rv = eval_single(right, val)?;
            let ord = jq_cmp(&lv, &rv);
            let res = match op {
                CmpOp::Eq => ord == Ordering::Equal,
                CmpOp::Ne => ord != Ordering::Equal,
                CmpOp::Lt => ord == Ordering::Less,
                CmpOp::Le => ord != Ordering::Greater,
                CmpOp::Gt => ord == Ordering::Greater,
                CmpOp::Ge => ord != Ordering::Less,
            };
            Ok(vec![Value::Bool(res)])
        }
        Expr::Builtin(bfn) => match bfn {
            BuiltinFn::Type => Ok(vec![Value::String(val.type_name().to_string())]),
            BuiltinFn::Not => Ok(vec![Value::Bool(!val.is_truthy())]),
            BuiltinFn::Length => match val {
                Value::Null => Ok(vec![Value::Number(Num::Int(0))]),
                Value::String(s) => Ok(vec![Value::Number(Num::Int(s.chars().count() as i128))]),
                Value::Array(a) => Ok(vec![Value::Number(Num::Int(a.len() as i128))]),
                Value::Object(o) => Ok(vec![Value::Number(Num::Int(o.len() as i128))]),
                Value::Number(n) => Ok(vec![Value::Number(n.abs())]),
                Value::Bool(_) => Err(format!("length not supported on {}", val.type_name())),
            },
            BuiltinFn::Keys => match val {
                Value::Object(o) => {
                    let keys = o.keys().cloned().map(Value::String).collect();
                    Ok(vec![Value::Array(keys)])
                }
                Value::Array(a) => {
                    let keys = (0..a.len())
                        .map(|i| Value::Number(Num::Int(i as i128)))
                        .collect();
                    Ok(vec![Value::Array(keys)])
                }
                _ => Err(format!("keys not supported on {}", val.type_name())),
            },
            BuiltinFn::Add => {
                let arr = match val {
                    Value::Array(a) => a,
                    _ => return Err(format!("add requires array, got {}", val.type_name())),
                };
                let items: Vec<&Value> =
                    arr.iter().filter(|x| !matches!(x, Value::Null)).collect();
                if items.is_empty() {
                    return Ok(vec![Value::Null]);
                }
                match items[0] {
                    Value::Number(first_n) => {
                        let mut acc = first_n.clone();
                        for item in &items[1..] {
                            match item {
                                Value::Number(n) => acc = add_nums(&acc, n),
                                _ => return Err("Cannot add mixed types".to_string()),
                            }
                        }
                        Ok(vec![Value::Number(acc)])
                    }
                    Value::String(_) => {
                        let mut acc = String::new();
                        for item in items {
                            match item {
                                Value::String(s) => acc.push_str(s),
                                _ => return Err("Cannot add mixed types".to_string()),
                            }
                        }
                        Ok(vec![Value::String(acc)])
                    }
                    Value::Array(_) => {
                        let mut acc = Vec::new();
                        for item in items {
                            match item {
                                Value::Array(a) => acc.extend(a.iter().cloned()),
                                _ => return Err("Cannot add mixed types".to_string()),
                            }
                        }
                        Ok(vec![Value::Array(acc)])
                    }
                    Value::Object(_) => {
                        let mut acc = BTreeMap::new();
                        for item in items {
                            match item {
                                Value::Object(o) => {
                                    for (k, v) in o {
                                        acc.insert(k.clone(), v.clone());
                                    }
                                }
                                _ => return Err("Cannot add mixed types".to_string()),
                            }
                        }
                        Ok(vec![Value::Object(acc)])
                    }
                    other => Err(format!("Cannot add elements of type {}", other.type_name())),
                }
            }
        },
        Expr::Call(cfn, arg) => match cfn {
            CallFn::Select => {
                let cond_vals = evaluate(arg, val)?;
                if cond_vals.iter().any(|x| x.is_truthy()) {
                    Ok(vec![val.clone()])
                } else {
                    Ok(vec![])
                }
            }
            CallFn::Map => {
                let arr = match val {
                    Value::Array(a) => a,
                    _ => return Err(format!("map requires array, got {}", val.type_name())),
                };
                let mut out = Vec::new();
                for elem in arr {
                    out.extend(evaluate(arg, elem)?);
                }
                Ok(vec![Value::Array(out)])
            }
            CallFn::SortBy => {
                let arr = match val {
                    Value::Array(a) => a,
                    _ => return Err(format!("sort_by requires array, got {}", val.type_name())),
                };
                let mut keyed: Vec<(Value, usize, Value)> = Vec::with_capacity(arr.len());
                for (idx, elem) in arr.iter().enumerate() {
                    let key = eval_single(arg, elem)?;
                    keyed.push((key, idx, elem.clone()));
                }
                keyed.sort_by(|a, b| jq_cmp(&a.0, &b.0).then_with(|| a.1.cmp(&b.1)));
                let sorted = keyed.into_iter().map(|(_, _, elem)| elem).collect();
                Ok(vec![Value::Array(sorted)])
            }
        },
    }
}

// ============================================================================
// CLI Entrypoint
// ============================================================================

fn run() -> i32 {
    let mut raw_output = false;
    let mut _compact = true;
    let mut pos_args: Vec<String> = Vec::new();

    for arg in env::args().skip(1) {
        if arg.starts_with('-') && arg.len() > 1 {
            for flag in arg[1..].chars() {
                match flag {
                    'r' => raw_output = true,
                    'c' => _compact = true,
                    _ => {
                        eprintln!("minijq: unknown flag -{}", flag);
                        return 2;
                    }
                }
            }
        } else {
            pos_args.push(arg);
        }
    }

    if pos_args.len() != 1 {
        eprintln!("usage: minijq [-r] [-c] <filter>");
        return 2;
    }

    let tokens = match tokenize(&pos_args[0]) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("minijq: filter syntax error: {}", e);
            return 2;
        }
    };

    let ast = match Parser::new(tokens).parse() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("minijq: filter syntax error: {}", e);
            return 2;
        }
    };

    let mut raw_stdin = Vec::new();
    if let Err(e) = io::stdin().read_to_end(&mut raw_stdin) {
        eprintln!("minijq: invalid input JSON: {}", e);
        return 3;
    }

    let stdin_str = match std::str::from_utf8(&raw_stdin) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("minijq: invalid input JSON: {}", e);
            return 3;
        }
    };

    let data = match JsonParser::new(stdin_str).parse_document() {
        Ok(d) => d,
        Err(e) => {
            eprintln!("minijq: invalid input JSON: {}", e);
            return 3;
        }
    };

    let results = match evaluate(&ast, &data) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("minijq: runtime type error: {}", e);
            return 4;
        }
    };

    let stdout = io::stdout();
    let mut handle = stdout.lock();
    let mut line_buf = String::new();

    for item in &results {
        line_buf.clear();
        if raw_output {
            if let Value::String(s) = item {
                line_buf.push_str(s);
            } else {
                serialize_json(item, &mut line_buf);
            }
        } else {
            serialize_json(item, &mut line_buf);
        }
        line_buf.push('\n');
        if handle.write_all(line_buf.as_bytes()).is_err() {
            break;
        }
    }
    let _ = handle.flush();
    0
}

fn main() {
    process::exit(run());
}
