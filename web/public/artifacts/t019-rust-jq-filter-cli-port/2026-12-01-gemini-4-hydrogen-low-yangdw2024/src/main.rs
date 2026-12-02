use std::cmp::Ordering;
use std::collections::BTreeMap;
use std::io::{self, BufWriter, Read, Write};
use std::process;

#[derive(Clone, Debug)]
enum Num {
    Int(i64),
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
            Num::Int(i) => match i.checked_abs() {
                Some(v) => Num::Int(v),
                None => Num::Float((*i as f64).abs()),
            },
            Num::Float(f) => Num::Float(f.abs()),
        }
    }
}

#[derive(Clone, Debug)]
enum Value {
    Null,
    Bool(bool),
    Num(Num),
    Str(String),
    Arr(Vec<Value>),
    Obj(BTreeMap<String, Value>),
}

impl Value {
    fn type_name(&self) -> &'static str {
        match self {
            Value::Null => "null",
            Value::Bool(_) => "boolean",
            Value::Num(_) => "number",
            Value::Str(_) => "string",
            Value::Arr(_) => "array",
            Value::Obj(_) => "object",
        }
    }

    fn type_rank(&self) -> u8 {
        match self {
            Value::Null => 0,
            Value::Bool(false) => 1,
            Value::Bool(true) => 2,
            Value::Num(_) => 3,
            Value::Str(_) => 4,
            Value::Arr(_) => 5,
            Value::Obj(_) => 6,
        }
    }

    fn is_truthy(&self) -> bool {
        !matches!(self, Value::Null | Value::Bool(false))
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
        (Value::Num(na), Value::Num(nb)) => match (na, nb) {
            (Num::Int(ia), Num::Int(ib)) => ia.cmp(ib),
            _ => na
                .as_f64()
                .partial_cmp(&nb.as_f64())
                .unwrap_or(Ordering::Equal),
        },
        (Value::Str(sa), Value::Str(sb)) => sa.cmp(sb),
        (Value::Arr(aa), Value::Arr(ab)) => {
            for (x, y) in aa.iter().zip(ab.iter()) {
                let c = jq_cmp(x, y);
                if c != Ordering::Equal {
                    return c;
                }
            }
            aa.len().cmp(&ab.len())
        }
        (Value::Obj(oa), Value::Obj(ob)) => {
            let ka: Vec<&String> = oa.keys().collect();
            let kb: Vec<&String> = ob.keys().collect();
            if ka != kb {
                return ka.cmp(&kb);
            }
            for k in ka {
                let c = jq_cmp(&oa[k], &ob[k]);
                if c != Ordering::Equal {
                    return c;
                }
            }
            Ordering::Equal
        }
        _ => Ordering::Equal,
    }
}

// --- RFC 8259 JSON Parser ---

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

    fn parse_root(&mut self) -> Result<Value, String> {
        self.skip_ws();
        let val = self.parse_value()?;
        self.skip_ws();
        if self.pos != self.bytes.len() {
            return Err("Trailing characters after JSON value".to_string());
        }
        Ok(val)
    }

    fn parse_value(&mut self) -> Result<Value, String> {
        self.skip_ws();
        match self.peek() {
            Some(b'n') => self.parse_null(),
            Some(b't') => self.parse_true(),
            Some(b'f') => self.parse_false(),
            Some(b'"') => Ok(Value::Str(self.parse_string()?)),
            Some(b'[') => self.parse_array(),
            Some(b'{') => self.parse_object(),
            Some(b'-' | b'0'..=b'9') => self.parse_number(),
            Some(c) => Err(format!("Unexpected byte 0x{:02x} at {}", c, self.pos)),
            None => Err("Unexpected end of JSON input".to_string()),
        }
    }

    fn parse_null(&mut self) -> Result<Value, String> {
        if self.bytes[self.pos..].starts_with(b"null") {
            self.pos += 4;
            Ok(Value::Null)
        } else {
            Err("Invalid literal, expected null".to_string())
        }
    }

    fn parse_true(&mut self) -> Result<Value, String> {
        if self.bytes[self.pos..].starts_with(b"true") {
            self.pos += 4;
            Ok(Value::Bool(true))
        } else {
            Err("Invalid literal, expected true".to_string())
        }
    }

    fn parse_false(&mut self) -> Result<Value, String> {
        if self.bytes[self.pos..].starts_with(b"false") {
            self.pos += 5;
            Ok(Value::Bool(false))
        } else {
            Err("Invalid literal, expected false".to_string())
        }
    }

    fn parse_hex4(&mut self) -> Result<u32, String> {
        if self.pos + 4 > self.bytes.len() {
            return Err("Incomplete unicode escape".to_string());
        }
        let mut val: u32 = 0;
        for i in 0..4 {
            let b = self.bytes[self.pos + i];
            let d = match b {
                b'0'..=b'9' => (b - b'0') as u32,
                b'a'..=b'f' => (b - b'a' + 10) as u32,
                b'A'..=b'F' => (b - b'A' + 10) as u32,
                _ => return Err("Invalid hex digit in unicode escape".to_string()),
            };
            val = (val << 4) | d;
        }
        self.pos += 4;
        Ok(val)
    }

    fn parse_string(&mut self) -> Result<String, String> {
        if self.peek() != Some(b'"') {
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
            if b < 0x20 {
                return Err("Unescaped control character in string".to_string());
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
                            if self.pos + 2 <= self.bytes.len()
                                && self.bytes[self.pos] == b'\\'
                                && self.bytes[self.pos + 1] == b'u'
                            {
                                self.pos += 2;
                                let low = self.parse_hex4()?;
                                if !(0xDC00..=0xDFFF).contains(&low) {
                                    return Err("Invalid low surrogate".to_string());
                                }
                                let cp = 0x10000 + (((code - 0xD800) << 10) | (low - 0xDC00));
                                let ch = char::from_u32(cp)
                                    .ok_or_else(|| "Invalid unicode scalar".to_string())?;
                                out.push(ch);
                            } else {
                                return Err("Lone high surrogate".to_string());
                            }
                        } else if (0xDC00..=0xDFFF).contains(&code) {
                            return Err("Lone low surrogate".to_string());
                        } else {
                            let ch = char::from_u32(code)
                                .ok_or_else(|| "Invalid unicode scalar".to_string())?;
                            out.push(ch);
                        }
                    }
                    _ => return Err(format!("Invalid escape \\{}", esc as char)),
                }
            } else {
                let s = std::str::from_utf8(&self.bytes[self.pos..])
                    .map_err(|_| "Invalid UTF-8 in string".to_string())?;
                let ch = s.chars().next().unwrap();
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
                if matches!(self.peek(), Some(b'0'..=b'9')) {
                    return Err("Leading zero in number".to_string());
                }
            }
            Some(b'1'..=b'9') => {
                self.pos += 1;
                while matches!(self.peek(), Some(b'0'..=b'9')) {
                    self.pos += 1;
                }
            }
            _ => return Err("Invalid number".to_string()),
        }
        let mut is_float = false;
        if self.peek() == Some(b'.') {
            is_float = true;
            self.pos += 1;
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err("Expected digit after decimal point".to_string());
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
                return Err("Expected digit in exponent".to_string());
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }
        let raw = std::str::from_utf8(&self.bytes[start..self.pos])
            .map_err(|_| "Invalid UTF-8 in number".to_string())?;
        if !is_float {
            if let Ok(i) = raw.parse::<i64>() {
                return Ok(Value::Num(Num::Int(i)));
            }
        }
        let f = raw
            .parse::<f64>()
            .map_err(|_| "Invalid float number".to_string())?;
        if !f.is_finite() {
            return Err("Non-finite float number".to_string());
        }
        Ok(Value::Num(Num::Float(f)))
    }

    fn parse_array(&mut self) -> Result<Value, String> {
        self.pos += 1; // '['
        self.skip_ws();
        let mut items = Vec::new();
        if self.peek() == Some(b']') {
            self.pos += 1;
            return Ok(Value::Arr(items));
        }
        loop {
            items.push(self.parse_value()?);
            self.skip_ws();
            match self.peek() {
                Some(b',') => self.pos += 1,
                Some(b']') => {
                    self.pos += 1;
                    return Ok(Value::Arr(items));
                }
                _ => return Err("Expected ',' or ']' in array".to_string()),
            }
        }
    }

    fn parse_object(&mut self) -> Result<Value, String> {
        self.pos += 1; // '{'
        self.skip_ws();
        let mut map = BTreeMap::new();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            return Ok(Value::Obj(map));
        }
        loop {
            self.skip_ws();
            if self.peek() != Some(b'"') {
                return Err("Expected string key in object".to_string());
            }
            let key = self.parse_string()?;
            self.skip_ws();
            if self.peek() != Some(b':') {
                return Err("Expected ':' after object key".to_string());
            }
            self.pos += 1;
            let val = self.parse_value()?;
            map.insert(key, val);
            self.skip_ws();
            match self.peek() {
                Some(b',') => self.pos += 1,
                Some(b'}') => {
                    self.pos += 1;
                    return Ok(Value::Obj(map));
                }
                _ => return Err("Expected ',' or '}' in object".to_string()),
            }
        }
    }
}

// --- JSON Serializer ---

fn write_json_str(out: &mut String, s: &str) {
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

fn write_json(out: &mut String, val: &Value) {
    match val {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Num(Num::Int(i)) => out.push_str(&i.to_string()),
        Value::Num(Num::Float(f)) => out.push_str(&format!("{:?}", f)),
        Value::Str(s) => write_json_str(out, s),
        Value::Arr(items) => {
            out.push('[');
            for (idx, item) in items.iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                }
                write_json(out, item);
            }
            out.push(']');
        }
        Value::Obj(map) => {
            out.push('{');
            for (idx, (k, v)) in map.iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                }
                write_json_str(out, k);
                out.push(':');
                write_json(out, v);
            }
            out.push('}');
        }
    }
}

// --- Filter Tokenizer & Parser ---

#[derive(Clone, Debug, PartialEq)]
enum Token {
    Eq,
    Ne,
    Le,
    Ge,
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
    Lt,
    Gt,
    Str(String),
    NumInt(i64),
    NumFloat(f64),
    Ident(String),
    Eof,
}

fn tokenize(src: &str) -> Result<Vec<Token>, String> {
    let bytes = src.as_bytes();
    let n = bytes.len();
    let mut i = 0;
    let mut tokens = Vec::new();
    while i < n {
        let ch = bytes[i];
        if ch.is_ascii_whitespace() {
            i += 1;
            continue;
        }
        if i + 1 < n {
            match &bytes[i..i + 2] {
                b"==" => {
                    tokens.push(Token::Eq);
                    i += 2;
                    continue;
                }
                b"!=" => {
                    tokens.push(Token::Ne);
                    i += 2;
                    continue;
                }
                b"<=" => {
                    tokens.push(Token::Le);
                    i += 2;
                    continue;
                }
                b">=" => {
                    tokens.push(Token::Ge);
                    i += 2;
                    continue;
                }
                _ => {}
            }
        }
        let single = match ch {
            b'|' => Some(Token::Pipe),
            b'.' => Some(Token::Dot),
            b',' => Some(Token::Comma),
            b':' => Some(Token::Colon),
            b'?' => Some(Token::Question),
            b'(' => Some(Token::LParen),
            b')' => Some(Token::RParen),
            b'[' => Some(Token::LBracket),
            b']' => Some(Token::RBracket),
            b'{' => Some(Token::LBrace),
            b'}' => Some(Token::RBrace),
            b'<' => Some(Token::Lt),
            b'>' => Some(Token::Gt),
            _ => None,
        };
        if let Some(tok) = single {
            tokens.push(tok);
            i += 1;
            continue;
        }
        if ch == b'"' {
            let mut jp = JsonParser::new(&src[i..]);
            let s = jp.parse_string()?;
            tokens.push(Token::Str(s));
            i += jp.pos;
            continue;
        }
        if ch.is_ascii_digit() || (ch == b'-' && i + 1 < n && bytes[i + 1].is_ascii_digit()) {
            let mut j = i + if ch == b'-' { 1 } else { 0 };
            while j < n && bytes[j].is_ascii_digit() {
                j += 1;
            }
            let mut is_float = false;
            if j < n && bytes[j] == b'.' && j + 1 < n && bytes[j + 1].is_ascii_digit() {
                is_float = true;
                j += 1;
                while j < n && bytes[j].is_ascii_digit() {
                    j += 1;
                }
            }
            let raw = &src[i..j];
            if is_float {
                let f = raw
                    .parse::<f64>()
                    .map_err(|_| format!("Invalid float literal {}", raw))?;
                tokens.push(Token::NumFloat(f));
            } else {
                let v = raw
                    .parse::<i64>()
                    .map_err(|_| format!("Invalid integer literal {}", raw))?;
                tokens.push(Token::NumInt(v));
            }
            i = j;
            continue;
        }
        if ch.is_ascii_alphabetic() || ch == b'_' {
            let mut j = i + 1;
            while j < n && (bytes[j].is_ascii_alphanumeric() || bytes[j] == b'_') {
                j += 1;
            }
            tokens.push(Token::Ident(src[i..j].to_string()));
            i = j;
            continue;
        }
        return Err(format!("Unexpected character '{}' at position {}", ch as char, i));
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

#[derive(Clone, Debug)]
enum Ast {
    Id,
    Lit(Value),
    Pipe(Box<Ast>, Box<Ast>),
    Field(Box<Ast>, String, bool),
    Index(Box<Ast>, i64, bool),
    Slice(Box<Ast>, Option<i64>, Option<i64>, bool),
    Iter(Box<Ast>, bool),
    Arr(Vec<Ast>),
    Obj(Vec<(String, Ast)>),
    Not(Box<Ast>),
    And(Box<Ast>, Box<Ast>),
    Or(Box<Ast>, Box<Ast>),
    Cmp(CmpOp, Box<Ast>, Box<Ast>),
    Builtin(String),
    Call(String, Box<Ast>),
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

    fn eat_ident(&mut self) -> Result<String, String> {
        match self.peek().clone() {
            Token::Ident(s) => {
                self.pos += 1;
                Ok(s)
            }
            other => Err(format!("Expected IDENT, got {:?}", other)),
        }
    }

    fn eat_token(&mut self, expected: &Token) -> Result<(), String> {
        if self.peek() == expected {
            self.pos += 1;
            Ok(())
        } else {
            Err(format!("Expected {:?}, got {:?}", expected, self.peek()))
        }
    }

    fn eat_opt(&mut self) -> bool {
        if *self.peek() == Token::Question {
            self.pos += 1;
            true
        } else {
            false
        }
    }

    fn parse(&mut self) -> Result<Ast, String> {
        let node = self.parse_pipe()?;
        if *self.peek() != Token::Eof {
            return Err(format!("Unexpected trailing token {:?}", self.peek()));
        }
        Ok(node)
    }

    fn parse_pipe(&mut self) -> Result<Ast, String> {
        let mut left = self.parse_or()?;
        while *self.peek() == Token::Pipe {
            self.pos += 1;
            let right = self.parse_or()?;
            left = Ast::Pipe(Box::new(left), Box::new(right));
        }
        Ok(left)
    }

    fn parse_or(&mut self) -> Result<Ast, String> {
        let mut left = self.parse_and()?;
        while self.match_kw("or") {
            let right = self.parse_and()?;
            left = Ast::Or(Box::new(left), Box::new(right));
        }
        Ok(left)
    }

    fn parse_and(&mut self) -> Result<Ast, String> {
        let mut left = self.parse_not()?;
        while self.match_kw("and") {
            let right = self.parse_not()?;
            left = Ast::And(Box::new(left), Box::new(right));
        }
        Ok(left)
    }

    fn parse_not(&mut self) -> Result<Ast, String> {
        if let Token::Ident(s) = self.peek() {
            if s == "not" {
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
                    return Ok(Ast::Not(Box::new(self.parse_not()?)));
                }
            }
        }
        self.parse_cmp()
    }

    fn parse_cmp(&mut self) -> Result<Ast, String> {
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
        if let Some(op) = op {
            self.pos += 1;
            let right = self.parse_postfix()?;
            return Ok(Ast::Cmp(op, Box::new(left), Box::new(right)));
        }
        Ok(left)
    }

    fn parse_postfix(&mut self) -> Result<Ast, String> {
        let mut node = self.parse_primary()?;
        loop {
            match self.peek() {
                Token::Dot => {
                    self.pos += 1;
                    let name = self.eat_ident()?;
                    let opt = self.eat_opt();
                    node = Ast::Field(Box::new(node), name, opt);
                }
                Token::LBracket => {
                    node = self.parse_bracket(node)?;
                }
                _ => break,
            }
        }
        Ok(node)
    }

    fn parse_bracket(&mut self, base: Ast) -> Result<Ast, String> {
        self.eat_token(&Token::LBracket)?;
        if *self.peek() == Token::RBracket {
            self.pos += 1;
            return Ok(Ast::Iter(Box::new(base), self.eat_opt()));
        }
        if let Token::Str(key) = self.peek().clone() {
            self.pos += 1;
            self.eat_token(&Token::RBracket)?;
            return Ok(Ast::Field(Box::new(base), key, self.eat_opt()));
        }
        if *self.peek() == Token::Colon {
            self.pos += 1;
            let end = self.parse_opt_int()?;
            self.eat_token(&Token::RBracket)?;
            return Ok(Ast::Slice(Box::new(base), None, end, self.eat_opt()));
        }
        if let Token::NumInt(start) = *self.peek() {
            self.pos += 1;
            if *self.peek() == Token::Colon {
                self.pos += 1;
                let end = self.parse_opt_int()?;
                self.eat_token(&Token::RBracket)?;
                return Ok(Ast::Slice(Box::new(base), Some(start), end, self.eat_opt()));
            }
            self.eat_token(&Token::RBracket)?;
            return Ok(Ast::Index(Box::new(base), start, self.eat_opt()));
        }
        Err(format!("Invalid bracket expression near {:?}", self.peek()))
    }

    fn parse_opt_int(&mut self) -> Result<Option<i64>, String> {
        if *self.peek() == Token::RBracket {
            return Ok(None);
        }
        match *self.peek() {
            Token::NumInt(v) => {
                self.pos += 1;
                Ok(Some(v))
            }
            _ => Err("Slice bound must be an integer".to_string()),
        }
    }

    fn parse_primary(&mut self) -> Result<Ast, String> {
        match self.peek().clone() {
            Token::Dot => {
                self.pos += 1;
                if let Token::Ident(name) = self.peek().clone() {
                    self.pos += 1;
                    return Ok(Ast::Field(Box::new(Ast::Id), name, self.eat_opt()));
                }
                if *self.peek() == Token::Question {
                    self.pos += 1;
                }
                Ok(Ast::Id)
            }
            Token::LParen => {
                self.pos += 1;
                let inner = self.parse_pipe()?;
                self.eat_token(&Token::RParen)?;
                Ok(inner)
            }
            Token::LBracket => {
                self.pos += 1;
                let mut items = Vec::new();
                if *self.peek() != Token::RBracket {
                    items.push(self.parse_pipe()?);
                    while *self.peek() == Token::Comma {
                        self.pos += 1;
                        items.push(self.parse_pipe()?);
                    }
                }
                self.eat_token(&Token::RBracket)?;
                Ok(Ast::Arr(items))
            }
            Token::LBrace => {
                self.pos += 1;
                let mut pairs = Vec::new();
                if *self.peek() != Token::RBrace {
                    loop {
                        let key = match self.peek().clone() {
                            Token::Ident(s) | Token::Str(s) => {
                                self.pos += 1;
                                s
                            }
                            other => return Err(format!("Expected object key, got {:?}", other)),
                        };
                        self.eat_token(&Token::Colon)?;
                        pairs.push((key, self.parse_pipe()?));
                        if *self.peek() == Token::Comma {
                            self.pos += 1;
                        } else {
                            break;
                        }
                    }
                }
                self.eat_token(&Token::RBrace)?;
                Ok(Ast::Obj(pairs))
            }
            Token::NumInt(i) => {
                self.pos += 1;
                Ok(Ast::Lit(Value::Num(Num::Int(i))))
            }
            Token::NumFloat(f) => {
                self.pos += 1;
                Ok(Ast::Lit(Value::Num(Num::Float(f))))
            }
            Token::Str(s) => {
                self.pos += 1;
                Ok(Ast::Lit(Value::Str(s)))
            }
            Token::Ident(val) => {
                self.pos += 1;
                match val.as_str() {
                    "null" => Ok(Ast::Lit(Value::Null)),
                    "true" => Ok(Ast::Lit(Value::Bool(true))),
                    "false" => Ok(Ast::Lit(Value::Bool(false))),
                    "length" | "keys" | "type" | "add" | "not" => Ok(Ast::Builtin(val)),
                    "select" | "map" | "sort_by" => {
                        self.eat_token(&Token::LParen)?;
                        let arg = self.parse_pipe()?;
                        self.eat_token(&Token::RParen)?;
                        Ok(Ast::Call(val, Box::new(arg)))
                    }
                    _ => Err(format!("Unknown identifier {:?}", val)),
                }
            }
            other => Err(format!("Unexpected token {:?}", other)),
        }
    }
}

// --- Evaluator ---

fn single(node: &Ast, val: &Value) -> Result<Value, String> {
    let mut res = evaluate(node, val)?;
    if res.len() != 1 {
        return Err(format!("Expected single value, got {}", res.len()));
    }
    Ok(res.pop().unwrap())
}

fn slice_bounds(len: usize, start: Option<i64>, end: Option<i64>) -> (usize, usize) {
    let clamp = |v: i64| -> usize {
        if v < 0 {
            (len as i64 + v).max(0) as usize
        } else {
            (v as usize).min(len)
        }
    };
    let s = start.map(clamp).unwrap_or(0);
    let e = end.map(clamp).unwrap_or(len);
    if e < s {
        (s, s)
    } else {
        (s, e)
    }
}

fn evaluate(node: &Ast, val: &Value) -> Result<Vec<Value>, String> {
    match node {
        Ast::Id => Ok(vec![val.clone()]),
        Ast::Lit(v) => Ok(vec![v.clone()]),
        Ast::Pipe(left, right) => {
            let mut out = Vec::new();
            for mid in evaluate(left, val)? {
                out.extend(evaluate(right, &mid)?);
            }
            Ok(out)
        }
        Ast::Field(base, key, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    Value::Null => out.push(Value::Null),
                    Value::Obj(map) => out.push(map.get(key).cloned().unwrap_or(Value::Null)),
                    _ if *opt => out.push(Value::Null),
                    other => {
                        return Err(format!(
                            "Cannot index {} with string {:?}",
                            other.type_name(),
                            key
                        ))
                    }
                }
            }
            Ok(out)
        }
        Ast::Index(base, idx, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    Value::Null => out.push(Value::Null),
                    Value::Arr(arr) => {
                        let pos = if *idx >= 0 {
                            *idx as usize
                        } else {
                            let p = arr.len() as i64 + *idx;
                            if p < 0 {
                                out.push(Value::Null);
                                continue;
                            }
                            p as usize
                        };
                        out.push(arr.get(pos).cloned().unwrap_or(Value::Null));
                    }
                    _ if *opt => out.push(Value::Null),
                    other => {
                        return Err(format!(
                            "Cannot index {} with number {}",
                            other.type_name(),
                            idx
                        ))
                    }
                }
            }
            Ok(out)
        }
        Ast::Slice(base, start, end, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    Value::Null => out.push(Value::Null),
                    Value::Arr(arr) => {
                        let (s, e) = slice_bounds(arr.len(), *start, *end);
                        out.push(Value::Arr(arr[s..e].to_vec()));
                    }
                    Value::Str(st) => {
                        let len = st.chars().count();
                        let (s, e) = slice_bounds(len, *start, *end);
                        let sliced: String = st.chars().skip(s).take(e - s).collect();
                        out.push(Value::Str(sliced));
                    }
                    _ if *opt => out.push(Value::Null),
                    other => return Err(format!("Cannot slice {}", other.type_name())),
                }
            }
            Ok(out)
        }
        Ast::Iter(base, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    Value::Arr(arr) => out.extend(arr),
                    Value::Obj(map) => out.extend(map.into_values()),
                    _ if *opt => {}
                    other => return Err(format!("Cannot iterate over {}", other.type_name())),
                }
            }
            Ok(out)
        }
        Ast::Arr(items) => {
            let mut arr = Vec::new();
            for item in items {
                arr.extend(evaluate(item, val)?);
            }
            Ok(vec![Value::Arr(arr)])
        }
        Ast::Obj(pairs) => {
            let mut map = BTreeMap::new();
            for (k, vnode) in pairs {
                map.insert(k.clone(), single(vnode, val)?);
            }
            Ok(vec![Value::Obj(map)])
        }
        Ast::Not(inner) => Ok(vec![Value::Bool(!single(inner, val)?.is_truthy())]),
        Ast::And(left, right) => {
            let lv = single(left, val)?.is_truthy();
            let res = lv && single(right, val)?.is_truthy();
            Ok(vec![Value::Bool(res)])
        }
        Ast::Or(left, right) => {
            let lv = single(left, val)?.is_truthy();
            let res = lv || single(right, val)?.is_truthy();
            Ok(vec![Value::Bool(res)])
        }
        Ast::Cmp(op, left, right) => {
            let c = jq_cmp(&single(left, val)?, &single(right, val)?);
            let b = match op {
                CmpOp::Eq => c == Ordering::Equal,
                CmpOp::Ne => c != Ordering::Equal,
                CmpOp::Lt => c == Ordering::Less,
                CmpOp::Le => c != Ordering::Greater,
                CmpOp::Gt => c == Ordering::Greater,
                CmpOp::Ge => c != Ordering::Less,
            };
            Ok(vec![Value::Bool(b)])
        }
        Ast::Builtin(name) => match name.as_str() {
            "type" => Ok(vec![Value::Str(val.type_name().to_string())]),
            "not" => Ok(vec![Value::Bool(!val.is_truthy())]),
            "length" => match val {
                Value::Null => Ok(vec![Value::Num(Num::Int(0))]),
                Value::Str(s) => Ok(vec![Value::Num(Num::Int(s.chars().count() as i64))]),
                Value::Arr(a) => Ok(vec![Value::Num(Num::Int(a.len() as i64))]),
                Value::Obj(o) => Ok(vec![Value::Num(Num::Int(o.len() as i64))]),
                Value::Num(n) => Ok(vec![Value::Num(n.abs())]),
                other => Err(format!("length not supported on {}", other.type_name())),
            },
            "keys" => match val {
                Value::Obj(o) => Ok(vec![Value::Arr(
                    o.keys().map(|k| Value::Str(k.clone())).collect(),
                )]),
                Value::Arr(a) => Ok(vec![Value::Arr(
                    (0..a.len()).map(|i| Value::Num(Num::Int(i as i64))).collect(),
                )]),
                other => Err(format!("keys not supported on {}", other.type_name())),
            },
            "add" => {
                let arr = match val {
                    Value::Arr(a) => a,
                    other => return Err(format!("add requires array, got {}", other.type_name())),
                };
                let items: Vec<&Value> = arr.iter().filter(|x| !matches!(x, Value::Null)).collect();
                if items.is_empty() {
                    return Ok(vec![Value::Null]);
                }
                match items[0] {
                    Value::Num(_) => {
                        let mut all_int = true;
                        let mut sum_i: i64 = 0;
                        let mut sum_f: f64 = 0.0;
                        for x in &items {
                            match x {
                                Value::Num(Num::Int(i)) => {
                                    if all_int {
                                        if let Some(s) = sum_i.checked_add(*i) {
                                            sum_i = s;
                                        } else {
                                            all_int = false;
                                            sum_f = sum_i as f64 + *i as f64;
                                        }
                                    } else {
                                        sum_f += *i as f64;
                                    }
                                }
                                Value::Num(Num::Float(f)) => {
                                    if all_int {
                                        all_int = false;
                                        sum_f = sum_i as f64;
                                    }
                                    sum_f += *f;
                                }
                                _ => return Err("Cannot add mixed types".to_string()),
                            }
                        }
                        if all_int {
                            Ok(vec![Value::Num(Num::Int(sum_i))])
                        } else {
                            Ok(vec![Value::Num(Num::Float(sum_f))])
                        }
                    }
                    Value::Str(_) => {
                        let mut res = String::new();
                        for x in &items {
                            match x {
                                Value::Str(s) => res.push_str(s),
                                _ => return Err("Cannot add mixed types".to_string()),
                            }
                        }
                        Ok(vec![Value::Str(res)])
                    }
                    Value::Arr(_) => {
                        let mut res = Vec::new();
                        for x in &items {
                            match x {
                                Value::Arr(a) => res.extend(a.iter().cloned()),
                                _ => return Err("Cannot add mixed types".to_string()),
                            }
                        }
                        Ok(vec![Value::Arr(res)])
                    }
                    Value::Obj(_) => {
                        let mut res = BTreeMap::new();
                        for x in &items {
                            match x {
                                Value::Obj(o) => {
                                    for (k, v) in o {
                                        res.insert(k.clone(), v.clone());
                                    }
                                }
                                _ => return Err("Cannot add mixed types".to_string()),
                            }
                        }
                        Ok(vec![Value::Obj(res)])
                    }
                    other => Err(format!("Cannot add elements of type {}", other.type_name())),
                }
            }
            other => Err(format!("Unknown builtin {}", other)),
        },
        Ast::Call(name, arg) => match name.as_str() {
            "select" => {
                if evaluate(arg, val)?.iter().any(|x| x.is_truthy()) {
                    Ok(vec![val.clone()])
                } else {
                    Ok(Vec::new())
                }
            }
            "map" => {
                let arr = match val {
                    Value::Arr(a) => a,
                    other => return Err(format!("map requires array, got {}", other.type_name())),
                };
                let mut out = Vec::new();
                for elem in arr {
                    out.extend(evaluate(arg, elem)?);
                }
                Ok(vec![Value::Arr(out)])
            }
            "sort_by" => {
                let arr = match val {
                    Value::Arr(a) => a,
                    other => {
                        return Err(format!("sort_by requires array, got {}", other.type_name()))
                    }
                };
                let mut keyed: Vec<(Value, usize, &Value)> = Vec::with_capacity(arr.len());
                for (idx, elem) in arr.iter().enumerate() {
                    keyed.push((single(arg, elem)?, idx, elem));
                }
                keyed.sort_by(|a, b| jq_cmp(&a.0, &b.0).then_with(|| a.1.cmp(&b.1)));
                Ok(vec![Value::Arr(
                    keyed.into_iter().map(|(_, _, e)| e.clone()).collect(),
                )])
            }
            other => Err(format!("Unknown call {}", other)),
        },
    }
}

fn main() {
    let mut raw_output = false;
    let mut pos_args = Vec::new();
    for arg in std::env::args().skip(1) {
        if arg.starts_with('-') && arg.len() > 1 {
            for flag in arg[1..].chars() {
                match flag {
                    'r' => raw_output = true,
                    'c' => {}
                    _ => {
                        eprintln!("minijq: unknown flag -{}", flag);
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

    let tokens = match tokenize(&pos_args[0]) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("minijq: filter syntax error: {}", e);
            process::exit(2);
        }
    };
    let ast = match Parser::new(tokens).parse() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("minijq: filter syntax error: {}", e);
            process::exit(2);
        }
    };

    let mut raw_stdin = Vec::new();
    if let Err(e) = io::stdin().read_to_end(&mut raw_stdin) {
        eprintln!("minijq: invalid input JSON: {}", e);
        process::exit(3);
    }
    let stdin_str = match String::from_utf8(raw_stdin) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("minijq: invalid input JSON: {}", e);
            process::exit(3);
        }
    };
    let data = match JsonParser::new(&stdin_str).parse_root() {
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
    let mut out = BufWriter::new(stdout.lock());
    for item in results {
        if raw_output {
            if let Value::Str(s) = &item {
                let _ = writeln!(out, "{}", s);
                continue;
            }
        }
        let mut line = String::new();
        write_json(&mut line, &item);
        let _ = writeln!(out, "{}", line);
    }
    let _ = out.flush();
}
