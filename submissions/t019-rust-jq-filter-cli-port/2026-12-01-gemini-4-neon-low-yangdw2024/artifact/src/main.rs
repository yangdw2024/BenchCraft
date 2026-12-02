use std::cmp::Ordering;
use std::collections::BTreeMap;
use std::env;
use std::io::{self, Read, Write};
use std::process;

#[derive(Debug, Clone)]
enum Value {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(String),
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
            Value::Int(_) | Value::Float(_) => "number",
            Value::Str(_) => "string",
            Value::Array(_) => "array",
            Value::Object(_) => "object",
        }
    }

    fn type_rank(&self) -> u8 {
        match self {
            Value::Null => 0,
            Value::Bool(false) => 1,
            Value::Bool(true) => 2,
            Value::Int(_) | Value::Float(_) => 3,
            Value::Str(_) => 4,
            Value::Array(_) => 5,
            Value::Object(_) => 6,
        }
    }

    fn as_f64(&self) -> Option<f64> {
        match self {
            Value::Int(n) => Some(*n as f64),
            Value::Float(f) => Some(*f),
            _ => None,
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
        (Value::Null, Value::Null) => Ordering::Equal,
        (Value::Bool(x), Value::Bool(y)) => x.cmp(y),
        (Value::Int(x), Value::Int(y)) => x.cmp(y),
        (Value::Int(x), Value::Float(y)) => (*x as f64).partial_cmp(y).unwrap_or(Ordering::Equal),
        (Value::Float(x), Value::Int(y)) => x.partial_cmp(&(*y as f64)).unwrap_or(Ordering::Equal),
        (Value::Float(x), Value::Float(y)) => x.partial_cmp(y).unwrap_or(Ordering::Equal),
        (Value::Str(x), Value::Str(y)) => x.cmp(y),
        (Value::Array(x), Value::Array(y)) => {
            for (ex, ey) in x.iter().zip(y.iter()) {
                let c = jq_cmp(ex, ey);
                if c != Ordering::Equal {
                    return c;
                }
            }
            x.len().cmp(&y.len())
        }
        (Value::Object(x), Value::Object(y)) => {
            for (kx, ky) in x.keys().zip(y.keys()) {
                let c = kx.cmp(ky);
                if c != Ordering::Equal {
                    return c;
                }
            }
            let kc = x.len().cmp(&y.len());
            if kc != Ordering::Equal {
                return kc;
            }
            for (k, vx) in x.iter() {
                if let Some(vy) = y.get(k) {
                    let c = jq_cmp(vx, vy);
                    if c != Ordering::Equal {
                        return c;
                    }
                }
            }
            Ordering::Equal
        }
        _ => Ordering::Equal,
    }
}

// ============================================================================
// RFC 8259 JSON Parser & Serializer
// ============================================================================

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

    fn parse_document(&mut self) -> Result<Value, String> {
        self.skip_ws();
        let val = self.parse_value()?;
        self.skip_ws();
        if self.pos != self.bytes.len() {
            return Err(format!("Trailing characters at byte {}", self.pos));
        }
        Ok(val)
    }

    fn parse_value(&mut self) -> Result<Value, String> {
        self.skip_ws();
        match self.peek() {
            Some(b'n') => self.parse_null(),
            Some(b't') => self.parse_true(),
            Some(b'f') => self.parse_false(),
            Some(b'"') => self.parse_string().map(Value::Str),
            Some(b'[') => self.parse_array(),
            Some(b'{') => self.parse_object(),
            Some(b'-') | Some(b'0'..=b'9') => self.parse_number(),
            Some(c) => Err(format!("Unexpected character '{}' at byte {}", c as char, self.pos)),
            None => Err("Unexpected end of JSON input".to_string()),
        }
    }

    fn parse_null(&mut self) -> Result<Value, String> {
        if self.bytes[self.pos..].starts_with(b"null") {
            self.pos += 4;
            Ok(Value::Null)
        } else {
            Err(format!("Invalid literal at byte {}", self.pos))
        }
    }

    fn parse_true(&mut self) -> Result<Value, String> {
        if self.bytes[self.pos..].starts_with(b"true") {
            self.pos += 4;
            Ok(Value::Bool(true))
        } else {
            Err(format!("Invalid literal at byte {}", self.pos))
        }
    }

    fn parse_false(&mut self) -> Result<Value, String> {
        if self.bytes[self.pos..].starts_with(b"false") {
            self.pos += 5;
            Ok(Value::Bool(false))
        } else {
            Err(format!("Invalid literal at byte {}", self.pos))
        }
    }

    fn parse_hex4(&mut self) -> Result<u16, String> {
        if self.pos + 4 > self.bytes.len() {
            return Err("Incomplete \\uXXXX escape".to_string());
        }
        let mut val: u16 = 0;
        for _ in 0..4 {
            let b = self.bytes[self.pos];
            self.pos += 1;
            let digit = match b {
                b'0'..=b'9' => (b - b'0') as u16,
                b'a'..=b'f' => (b - b'a' + 10) as u16,
                b'A'..=b'F' => (b - b'A' + 10) as u16,
                _ => return Err(format!("Invalid hex digit '{}' in \\u escape", b as char)),
            };
            val = (val << 4) | digit;
        }
        Ok(val)
    }

    fn parse_string(&mut self) -> Result<String, String> {
        if self.peek() != Some(b'"') {
            return Err(format!("Expected '\"' at byte {}", self.pos));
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
                return Err(format!("Unescaped control character 0x{:02x} in string", b));
            }
            if b == b'\\' {
                self.pos += 1;
                if self.pos >= self.bytes.len() {
                    return Err("Unterminated escape sequence".to_string());
                }
                let esc = self.bytes[self.pos];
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
                            if !self.bytes[self.pos..].starts_with(b"\\u") {
                                return Err("Lone high surrogate in string".to_string());
                            }
                            self.pos += 2;
                            let low = self.parse_hex4()?;
                            if !(0xDC00..=0xDFFF).contains(&low) {
                                return Err("Invalid low surrogate in string".to_string());
                            }
                            let cp = 0x10000
                                + (((code as u32) - 0xD800) << 10)
                                + ((low as u32) - 0xDC00);
                            let ch = char::from_u32(cp)
                                .ok_or_else(|| "Invalid Unicode codepoint".to_string())?;
                            out.push(ch);
                        } else if (0xDC00..=0xDFFF).contains(&code) {
                            return Err("Lone low surrogate in string".to_string());
                        } else {
                            let ch = char::from_u32(code as u32)
                                .ok_or_else(|| "Invalid Unicode codepoint".to_string())?;
                            out.push(ch);
                        }
                    }
                    _ => return Err(format!("Invalid escape '\\{}'", esc as char)),
                }
            } else {
                // Valid UTF-8 sequence starting at self.pos
                let rest = std::str::from_utf8(&self.bytes[self.pos..])
                    .map_err(|_| "Invalid UTF-8 in string".to_string())?;
                let ch = rest.chars().next().unwrap();
                out.push(ch);
                self.pos += ch.len_utf8();
            }
        }
        Err("Unterminated string".to_string())
    }

    fn parse_number(&mut self) -> Result<Value, String> {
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
            _ => return Err(format!("Invalid number at byte {}", start)),
        }

        let mut is_float = false;
        if self.peek() == Some(b'.') {
            is_float = true;
            self.pos += 1;
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err(format!("Invalid fraction in number at byte {}", start));
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }

        if matches!(self.peek(), Some(b'e') | Some(b'E')) {
            is_float = true;
            self.pos += 1;
            if matches!(self.peek(), Some(b'+') | Some(b'-')) {
                self.pos += 1;
            }
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err(format!("Invalid exponent in number at byte {}", start));
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }

        let raw = std::str::from_utf8(&self.bytes[start..self.pos])
            .map_err(|_| "Invalid UTF-8 in number".to_string())?;

        if !is_float {
            if let Ok(n) = raw.parse::<i64>() {
                return Ok(Value::Int(n));
            }
        }
        let f = raw
            .parse::<f64>()
            .map_err(|_| format!("Invalid float literal '{}'", raw))?;
        if !f.is_finite() {
            return Err(format!("Non-finite float literal '{}'", raw));
        }
        Ok(Value::Float(f))
    }

    fn parse_array(&mut self) -> Result<Value, String> {
        self.pos += 1; // '['
        self.skip_ws();
        let mut items = Vec::new();
        if self.peek() == Some(b']') {
            self.pos += 1;
            return Ok(Value::Array(items));
        }
        loop {
            items.push(self.parse_value()?);
            self.skip_ws();
            match self.peek() {
                Some(b',') => {
                    self.pos += 1;
                    self.skip_ws();
                }
                Some(b']') => {
                    self.pos += 1;
                    return Ok(Value::Array(items));
                }
                _ => return Err(format!("Expected ',' or ']' at byte {}", self.pos)),
            }
        }
    }

    fn parse_object(&mut self) -> Result<Value, String> {
        self.pos += 1; // '{'
        self.skip_ws();
        let mut map = BTreeMap::new();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            return Ok(Value::Object(map));
        }
        loop {
            self.skip_ws();
            if self.peek() != Some(b'"') {
                return Err(format!("Expected object key string at byte {}", self.pos));
            }
            let key = self.parse_string()?;
            self.skip_ws();
            if self.peek() != Some(b':') {
                return Err(format!("Expected ':' after object key at byte {}", self.pos));
            }
            self.pos += 1;
            let val = self.parse_value()?;
            map.insert(key, val);
            self.skip_ws();
            match self.peek() {
                Some(b',') => {
                    self.pos += 1;
                    self.skip_ws();
                }
                Some(b'}') => {
                    self.pos += 1;
                    return Ok(Value::Object(map));
                }
                _ => return Err(format!("Expected ',' or '}}' at byte {}", self.pos)),
            }
        }
    }
}

fn serialize_string(s: &str, out: &mut String) {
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

fn serialize_json(val: &Value, out: &mut String) {
    match val {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Int(n) => out.push_str(&n.to_string()),
        Value::Float(f) => {
            let s = f.to_string();
            out.push_str(&s);
            if !s.contains('.') && !s.contains('e') && !s.contains('E') {
                out.push_str(".0");
            }
        }
        Value::Str(s) => serialize_string(s, out),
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
                serialize_string(k, out);
                out.push(':');
                serialize_json(v, out);
            }
            out.push('}');
        }
    }
}

// ============================================================================
// Filter Tokenizer
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
enum Token {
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
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
    Str(String),
    Int(i64),
    Float(f64),
    Ident(String),
    Eof,
}

fn tokenize(src: &str) -> Result<Vec<Token>, String> {
    let mut tokens = Vec::new();
    let chars: Vec<(usize, char)> = src.char_indices().collect();
    let mut idx = 0;
    let n = chars.len();

    while idx < n {
        let (byte_pos, ch) = chars[idx];
        if ch.is_whitespace() {
            idx += 1;
            continue;
        }
        if idx + 1 < n {
            let two = &src[byte_pos..chars[idx + 1].0 + chars[idx + 1].1.len_utf8()];
            match two {
                "==" => {
                    tokens.push(Token::Eq);
                    idx += 2;
                    continue;
                }
                "!=" => {
                    tokens.push(Token::Ne);
                    idx += 2;
                    continue;
                }
                "<=" => {
                    tokens.push(Token::Le);
                    idx += 2;
                    continue;
                }
                ">=" => {
                    tokens.push(Token::Ge);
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
                let s = jp
                    .parse_string()
                    .map_err(|e| format!("Invalid string literal: {}", e))?;
                let end_byte = byte_pos + jp.pos;
                while idx < n && chars[idx].0 < end_byte {
                    idx += 1;
                }
                tokens.push(Token::Str(s));
                continue;
            }
            _ => {}
        }

        if ch.is_ascii_digit()
            || (ch == '-' && idx + 1 < n && chars[idx + 1].1.is_ascii_digit())
        {
            let start_byte = byte_pos;
            if ch == '-' {
                idx += 1;
            }
            while idx < n && chars[idx].1.is_ascii_digit() {
                idx += 1;
            }
            let mut is_float = false;
            if idx + 1 < n && chars[idx].1 == '.' && chars[idx + 1].1.is_ascii_digit() {
                is_float = true;
                idx += 1;
                while idx < n && chars[idx].1.is_ascii_digit() {
                    idx += 1;
                }
            }
            let end_byte = if idx < n { chars[idx].0 } else { src.len() };
            let raw = &src[start_byte..end_byte];
            if is_float {
                let f = raw
                    .parse::<f64>()
                    .map_err(|_| format!("Invalid float literal '{}'", raw))?;
                tokens.push(Token::Float(f));
            } else {
                let v = raw
                    .parse::<i64>()
                    .map_err(|_| format!("Invalid integer literal '{}'", raw))?;
                tokens.push(Token::Int(v));
            }
            continue;
        }

        if ch.is_alphabetic() || ch == '_' {
            let start_byte = byte_pos;
            idx += 1;
            while idx < n && (chars[idx].1.is_alphanumeric() || chars[idx].1 == '_') {
                idx += 1;
            }
            let end_byte = if idx < n { chars[idx].0 } else { src.len() };
            tokens.push(Token::Ident(src[start_byte..end_byte].to_string()));
            continue;
        }

        return Err(format!("Unexpected character '{}' at position {}", ch, byte_pos));
    }

    tokens.push(Token::Eof);
    Ok(tokens)
}

// ============================================================================
// Filter AST & Parser
// ============================================================================

#[derive(Debug, Clone)]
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
    Lit(Value),
    Pipe(Box<Expr>, Box<Expr>),
    Field {
        base: Box<Expr>,
        key: String,
        opt: bool,
    },
    Index {
        base: Box<Expr>,
        idx: i64,
        opt: bool,
    },
    Slice {
        base: Box<Expr>,
        start: Option<i64>,
        end: Option<i64>,
        opt: bool,
    },
    Iter {
        base: Box<Expr>,
        opt: bool,
    },
    Arr(Vec<Expr>),
    Obj(Vec<(String, Expr)>),
    Not(Box<Expr>),
    And(Box<Expr>, Box<Expr>),
    Or(Box<Expr>, Box<Expr>),
    Cmp(CmpOp, Box<Expr>, Box<Expr>),
    Builtin(String),
    Call(String, Box<Expr>),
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

    fn expect(&mut self, expected: &Token) -> Result<(), String> {
        if self.peek() == expected {
            self.pos += 1;
            Ok(())
        } else {
            Err(format!("Expected {:?}, got {:?}", expected, self.peek()))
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
        if matches!(self.peek(), Token::Ident(s) if s == "not") {
            let nxt = &self.tokens[self.pos + 1];
            if !matches!(
                nxt,
                Token::Eof
                    | Token::Pipe
                    | Token::RParen
                    | Token::RBracket
                    | Token::RBrace
                    | Token::Comma
            ) {
                self.pos += 1;
                let inner = self.parse_not()?;
                return Ok(Expr::Not(Box::new(inner)));
            }
        }
        self.parse_cmp()
    }

    fn parse_cmp(&mut self) -> Result<Expr, String> {
        let left = self.parse_postfix()?;
        let op = match self.peek() {
            Token::Eq => Some(CmpOp::Eq),
            Token::Ne => Some(CmpOp::Ne),
            Token::Lt => Some(CmpOp::Lt),
            Token::Le => Some(CmpOp::Le),
            Token::Gt => Some(CmpOp::Gt),
            Token::Ge => Some(CmpOp::Ge),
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
                    node = Expr::Field {
                        base: Box::new(node),
                        key: name,
                        opt,
                    };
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
        self.expect(&Token::LBracket)?;
        if matches!(self.peek(), Token::RBracket) {
            self.pos += 1;
            let opt = self.eat_opt();
            return Ok(Expr::Iter {
                base: Box::new(base),
                opt,
            });
        }
        if let Token::Str(key) = self.peek().clone() {
            self.pos += 1;
            self.expect(&Token::RBracket)?;
            let opt = self.eat_opt();
            return Ok(Expr::Field {
                base: Box::new(base),
                key,
                opt,
            });
        }
        if matches!(self.peek(), Token::Colon) {
            self.pos += 1;
            let end = self.parse_opt_int()?;
            self.expect(&Token::RBracket)?;
            let opt = self.eat_opt();
            return Ok(Expr::Slice {
                base: Box::new(base),
                start: None,
                end,
                opt,
            });
        }
        if let Token::Int(start) = self.peek().clone() {
            self.pos += 1;
            if matches!(self.peek(), Token::Colon) {
                self.pos += 1;
                let end = self.parse_opt_int()?;
                self.expect(&Token::RBracket)?;
                let opt = self.eat_opt();
                return Ok(Expr::Slice {
                    base: Box::new(base),
                    start: Some(start),
                    end,
                    opt,
                });
            }
            self.expect(&Token::RBracket)?;
            let opt = self.eat_opt();
            return Ok(Expr::Index {
                base: Box::new(base),
                idx: start,
                opt,
            });
        }
        Err(format!("Invalid bracket expression near {:?}", self.peek()))
    }

    fn parse_opt_int(&mut self) -> Result<Option<i64>, String> {
        if matches!(self.peek(), Token::RBracket) {
            return Ok(None);
        }
        match self.peek().clone() {
            Token::Int(v) => {
                self.pos += 1;
                Ok(Some(v))
            }
            other => Err(format!("Slice bound must be an integer, got {:?}", other)),
        }
    }

    fn parse_primary(&mut self) -> Result<Expr, String> {
        match self.peek().clone() {
            Token::Dot => {
                self.pos += 1;
                if let Token::Ident(name) = self.peek().clone() {
                    self.pos += 1;
                    let opt = self.eat_opt();
                    return Ok(Expr::Field {
                        base: Box::new(Expr::Id),
                        key: name,
                        opt,
                    });
                }
                if matches!(self.peek(), Token::Question) {
                    self.pos += 1;
                }
                Ok(Expr::Id)
            }
            Token::LParen => {
                self.pos += 1;
                let inner = self.parse_pipe()?;
                self.expect(&Token::RParen)?;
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
                self.expect(&Token::RBracket)?;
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
                            other => {
                                return Err(format!("Expected object key, got {:?}", other));
                            }
                        };
                        self.expect(&Token::Colon)?;
                        let val_expr = self.parse_pipe()?;
                        pairs.push((key, val_expr));
                        if matches!(self.peek(), Token::Comma) {
                            self.pos += 1;
                        } else {
                            break;
                        }
                    }
                }
                self.expect(&Token::RBrace)?;
                Ok(Expr::Obj(pairs))
            }
            Token::Int(n) => {
                self.pos += 1;
                Ok(Expr::Lit(Value::Int(n)))
            }
            Token::Float(f) => {
                self.pos += 1;
                Ok(Expr::Lit(Value::Float(f)))
            }
            Token::Str(s) => {
                self.pos += 1;
                Ok(Expr::Lit(Value::Str(s)))
            }
            Token::Ident(val) => {
                self.pos += 1;
                match val.as_str() {
                    "null" => Ok(Expr::Lit(Value::Null)),
                    "true" => Ok(Expr::Lit(Value::Bool(true))),
                    "false" => Ok(Expr::Lit(Value::Bool(false))),
                    "length" | "keys" | "type" | "add" | "not" => Ok(Expr::Builtin(val)),
                    "select" | "map" | "sort_by" => {
                        self.expect(&Token::LParen)?;
                        let arg = self.parse_pipe()?;
                        self.expect(&Token::RParen)?;
                        Ok(Expr::Call(val, Box::new(arg)))
                    }
                    _ => Err(format!("Unknown identifier '{}'", val)),
                }
            }
            other => Err(format!("Unexpected token {:?}", other)),
        }
    }
}

// ============================================================================
// Evaluator
// ============================================================================

fn clamp_slice(len: usize, start: Option<i64>, end: Option<i64>) -> (usize, usize) {
    let n = len as i64;
    let s = match start {
        None => 0,
        Some(v) => {
            let v = if v < 0 { n + v } else { v };
            v.clamp(0, n) as usize
        }
    };
    let e = match end {
        None => len,
        Some(v) => {
            let v = if v < 0 { n + v } else { v };
            v.clamp(0, n) as usize
        }
    };
    if s >= e {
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
        Expr::Field { base, key, opt } => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    Value::Null => out.push(Value::Null),
                    Value::Object(map) => {
                        out.push(map.get(key).cloned().unwrap_or(Value::Null));
                    }
                    _ if *opt => out.push(Value::Null),
                    other => {
                        return Err(format!(
                            "Cannot index {} with string '{}'",
                            other.type_name(),
                            key
                        ));
                    }
                }
            }
            Ok(out)
        }
        Expr::Index { base, idx, opt } => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    Value::Null => out.push(Value::Null),
                    Value::Array(arr) => {
                        let pos = if *idx >= 0 {
                            *idx
                        } else {
                            arr.len() as i64 + *idx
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
        Expr::Slice {
            base,
            start,
            end,
            opt,
        } => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    Value::Null => out.push(Value::Null),
                    Value::Array(arr) => {
                        let (s, e) = clamp_slice(arr.len(), *start, *end);
                        out.push(Value::Array(arr[s..e].to_vec()));
                    }
                    Value::Str(st) => {
                        let chars: Vec<char> = st.chars().collect();
                        let (s, e) = clamp_slice(chars.len(), *start, *end);
                        let sliced: String = chars[s..e].iter().collect();
                        out.push(Value::Str(sliced));
                    }
                    _ if *opt => out.push(Value::Null),
                    other => {
                        return Err(format!("Cannot slice {}", other.type_name()));
                    }
                }
            }
            Ok(out)
        }
        Expr::Iter { base, opt } => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    Value::Array(arr) => out.extend(arr),
                    Value::Object(map) => {
                        for (_, v) in map {
                            out.push(v);
                        }
                    }
                    _ if *opt => {}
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
            let mut map = BTreeMap::new();
            for (k, vexpr) in pairs {
                map.insert(k.clone(), eval_single(vexpr, val)?);
            }
            Ok(vec![Value::Object(map)])
        }
        Expr::Not(inner) => {
            let v = eval_single(inner, val)?;
            Ok(vec![Value::Bool(!v.is_truthy())])
        }
        Expr::And(left, right) => {
            let lv = eval_single(left, val)?.is_truthy();
            let res = if lv {
                eval_single(right, val)?.is_truthy()
            } else {
                false
            };
            Ok(vec![Value::Bool(res)])
        }
        Expr::Or(left, right) => {
            let lv = eval_single(left, val)?.is_truthy();
            let res = if lv {
                true
            } else {
                eval_single(right, val)?.is_truthy()
            };
            Ok(vec![Value::Bool(res)])
        }
        Expr::Cmp(op, left, right) => {
            let lv = eval_single(left, val)?;
            let rv = eval_single(right, val)?;
            let c = jq_cmp(&lv, &rv);
            let res = match op {
                CmpOp::Eq => c == Ordering::Equal,
                CmpOp::Ne => c != Ordering::Equal,
                CmpOp::Lt => c == Ordering::Less,
                CmpOp::Le => c != Ordering::Greater,
                CmpOp::Gt => c == Ordering::Greater,
                CmpOp::Ge => c != Ordering::Less,
            };
            Ok(vec![Value::Bool(res)])
        }
        Expr::Builtin(name) => match name.as_str() {
            "type" => Ok(vec![Value::Str(val.type_name().to_string())]),
            "not" => Ok(vec![Value::Bool(!val.is_truthy())]),
            "length" => match val {
                Value::Null => Ok(vec![Value::Int(0)]),
                Value::Str(s) => Ok(vec![Value::Int(s.chars().count() as i64)]),
                Value::Array(a) => Ok(vec![Value::Int(a.len() as i64)]),
                Value::Object(m) => Ok(vec![Value::Int(m.len() as i64)]),
                Value::Int(n) => {
                    if let Some(a) = n.checked_abs() {
                        Ok(vec![Value::Int(a)])
                    } else {
                        Ok(vec![Value::Float((*n as f64).abs())])
                    }
                }
                Value::Float(f) => Ok(vec![Value::Float(f.abs())]),
                other => Err(format!("length not supported on {}", other.type_name())),
            },
            "keys" => match val {
                Value::Object(m) => {
                    let ks = m.keys().map(|k| Value::Str(k.clone())).collect();
                    Ok(vec![Value::Array(ks)])
                }
                Value::Array(a) => {
                    let ks = (0..a.len()).map(|i| Value::Int(i as i64)).collect();
                    Ok(vec![Value::Array(ks)])
                }
                other => Err(format!("keys not supported on {}", other.type_name())),
            },
            "add" => {
                let arr = match val {
                    Value::Array(a) => a,
                    other => return Err(format!("add requires array, got {}", other.type_name())),
                };
                let items: Vec<&Value> = arr
                    .iter()
                    .filter(|x| !matches!(x, Value::Null))
                    .collect();
                if items.is_empty() {
                    return Ok(vec![Value::Null]);
                }
                match items[0] {
                    Value::Int(_) | Value::Float(_) => {
                        let mut all_int = true;
                        for x in &items {
                            match x {
                                Value::Int(_) => {}
                                Value::Float(_) => all_int = false,
                                _ => return Err("Cannot add mixed types".to_string()),
                            }
                        }
                        if all_int {
                            let mut sum: i64 = 0;
                            let mut overflow = false;
                            for x in &items {
                                if let Value::Int(n) = x {
                                    if let Some(next) = sum.checked_add(*n) {
                                        sum = next;
                                    } else {
                                        overflow = true;
                                        break;
                                    }
                                }
                            }
                            if !overflow {
                                return Ok(vec![Value::Int(sum)]);
                            }
                        }
                        let mut sum_f = 0.0;
                        for x in &items {
                            sum_f += x.as_f64().unwrap();
                        }
                        Ok(vec![Value::Float(sum_f)])
                    }
                    Value::Str(_) => {
                        let mut out = String::new();
                        for x in &items {
                            if let Value::Str(s) = x {
                                out.push_str(s);
                            } else {
                                return Err("Cannot add mixed types".to_string());
                            }
                        }
                        Ok(vec![Value::Str(out)])
                    }
                    Value::Array(_) => {
                        let mut out = Vec::new();
                        for x in &items {
                            if let Value::Array(a) = x {
                                out.extend(a.iter().cloned());
                            } else {
                                return Err("Cannot add mixed types".to_string());
                            }
                        }
                        Ok(vec![Value::Array(out)])
                    }
                    Value::Object(_) => {
                        let mut out = BTreeMap::new();
                        for x in &items {
                            if let Value::Object(m) = x {
                                for (k, v) in m {
                                    out.insert(k.clone(), v.clone());
                                }
                            } else {
                                return Err("Cannot add mixed types".to_string());
                            }
                        }
                        Ok(vec![Value::Object(out)])
                    }
                    other => Err(format!(
                        "Cannot add elements of type {}",
                        other.type_name()
                    )),
                }
            }
            other => Err(format!("Unsupported builtin '{}'", other)),
        },
        Expr::Call(name, arg) => match name.as_str() {
            "select" => {
                let conds = evaluate(arg, val)?;
                if conds.iter().any(Value::is_truthy) {
                    Ok(vec![val.clone()])
                } else {
                    Ok(Vec::new())
                }
            }
            "map" => {
                let arr = match val {
                    Value::Array(a) => a,
                    other => return Err(format!("map requires array, got {}", other.type_name())),
                };
                let mut out = Vec::new();
                for elem in arr {
                    out.extend(evaluate(arg, elem)?);
                }
                Ok(vec![Value::Array(out)])
            }
            "sort_by" => {
                let arr = match val {
                    Value::Array(a) => a,
                    other => {
                        return Err(format!("sort_by requires array, got {}", other.type_name()));
                    }
                };
                let mut keyed: Vec<(Value, Value)> = Vec::with_capacity(arr.len());
                for elem in arr {
                    let k = eval_single(arg, elem)?;
                    keyed.push((k, elem.clone()));
                }
                keyed.sort_by(|a, b| jq_cmp(&a.0, &b.0));
                let sorted = keyed.into_iter().map(|(_, v)| v).collect();
                Ok(vec![Value::Array(sorted)])
            }
            other => Err(format!("Unsupported call '{}'", other)),
        },
    }
}

// ============================================================================
// CLI Entrypoint
// ============================================================================

fn run() -> i32 {
    let mut raw_output = false;
    let mut _compact = true;
    let mut pos_args = Vec::new();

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
    let stdin_str = match String::from_utf8(raw_stdin) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("minijq: invalid input JSON: {}", e);
            return 3;
        }
    };
    let data = match JsonParser::new(&stdin_str).parse_document() {
        Ok(v) => v,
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
    let mut out = io::BufWriter::new(stdout.lock());
    let mut buf = String::new();
    for item in &results {
        buf.clear();
        if raw_output {
            if let Value::Str(s) = item {
                buf.push_str(s);
            } else {
                serialize_json(item, &mut buf);
            }
        } else {
            serialize_json(item, &mut buf);
        }
        buf.push('\n');
        if out.write_all(buf.as_bytes()).is_err() {
            return 1;
        }
    }
    if out.flush().is_err() {
        return 1;
    }
    0
}

fn main() {
    process::exit(run());
}
