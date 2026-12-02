use std::collections::BTreeMap;
use std::io::{self, Read, Write};

#[derive(Debug, Clone, PartialEq)]
enum JsonValue {
    Null,
    Bool(bool),
    Number(f64),
    String(String),
    Array(Vec<JsonValue>),
    Object(BTreeMap<String, JsonValue>),
}

impl JsonValue {
    fn type_name(&self) -> &'static str {
        match self {
            JsonValue::Null => "null",
            JsonValue::Bool(_) => "boolean",
            JsonValue::Number(_) => "number",
            JsonValue::String(_) => "string",
            JsonValue::Array(_) => "array",
            JsonValue::Object(_) => "object",
        }
    }

    fn type_rank(&self) -> i32 {
        match self {
            JsonValue::Null => 0,
            JsonValue::Bool(b) => if *b { 2 } else { 1 },
            JsonValue::Number(_) => 3,
            JsonValue::String(_) => 4,
            JsonValue::Array(_) => 5,
            JsonValue::Object(_) => 6,
        }
    }
}

fn jq_cmp(a: &JsonValue, b: &JsonValue) -> std::cmp::Ordering {
    let ra = a.type_rank();
    let rb = b.type_rank();
    if ra != rb {
        return ra.cmp(&rb);
    }
    match (a, b) {
        (JsonValue::Null, JsonValue::Null) => std::cmp::Ordering::Equal,
        (JsonValue::Bool(_), JsonValue::Bool(_)) => std::cmp::Ordering::Equal,
        (JsonValue::Number(na), JsonValue::Number(nb)) => {
            na.partial_cmp(nb).unwrap_or(std::cmp::Ordering::Equal)
        }
        (JsonValue::String(sa), JsonValue::String(sb)) => sa.cmp(sb),
        (JsonValue::Array(aa), JsonValue::Array(ab)) => {
            for (x, y) in aa.iter().zip(ab.iter()) {
                let c = jq_cmp(x, y);
                if c != std::cmp::Ordering::Equal {
                    return c;
                }
            }
            aa.len().cmp(&ab.len())
        }
        (JsonValue::Object(oa), JsonValue::Object(ob)) => {
            let ka: Vec<&String> = oa.keys().collect();
            let kb: Vec<&String> = ob.keys().collect();
            if ka != kb {
                return ka.cmp(&kb);
            }
            for k in &ka {
                let c = jq_cmp(&oa[*k], &ob[*k]);
                if c != std::cmp::Ordering::Equal {
                    return c;
                }
            }
            std::cmp::Ordering::Equal
        }
        _ => std::cmp::Ordering::Equal,
    }
}

// JSON Parser
struct JsonParser<'a> {
    chars: &'a [char],
    pos: usize,
}

impl<'a> JsonParser<'a> {
    fn new(s: &'a str) -> Self {
        let chars: Vec<char> = s.chars().collect();
        JsonParser { chars: Box::leak(chars.into_boxed_slice()), pos: 0 }
    }

    fn skip_whitespace(&mut self) {
        while self.pos < self.chars.len() && self.chars[self.pos].is_whitespace() {
            self.pos += 1;
        }
    }

    fn parse_value(&mut self) -> Result<JsonValue, String> {
        self.skip_whitespace();
        if self.pos >= self.chars.len() {
            return Err("Unexpected EOF while parsing JSON".into());
        }
        let ch = self.chars[self.pos];
        match ch {
            'n' => self.parse_literal("null", JsonValue::Null),
            't' => self.parse_literal("true", JsonValue::Bool(true)),
            'f' => self.parse_literal("false", JsonValue::Bool(false)),
            '"' => self.parse_string().map(JsonValue::String),
            '[' => self.parse_array(),
            '{' => self.parse_object(),
            '-' | '0'..='9' => self.parse_number(),
            _ => Err(format!("Unexpected character in JSON: {}", ch)),
        }
    }

    fn parse_literal(&mut self, lit: &str, val: JsonValue) -> Result<JsonValue, String> {
        let l_chars: Vec<char> = lit.chars().collect();
        if self.pos + l_chars.len() <= self.chars.len() {
            let slice = &self.chars[self.pos..self.pos + l_chars.len()];
            if slice == l_chars.as_slice() {
                self.pos += l_chars.len();
                return Ok(val);
            }
        }
        Err(format!("Expected literal {}", lit))
    }

    fn parse_string(&mut self) -> Result<String, String> {
        self.pos += 1; // consume opening quote
        let mut s = String::new();
        while self.pos < self.chars.len() {
            let ch = self.chars[self.pos];
            if ch == '"' {
                self.pos += 1;
                return Ok(s);
            }
            if ch == '\\' {
                self.pos += 1;
                if self.pos >= self.chars.len() {
                    return Err("Unterminated string escape".into());
                }
                let esc = self.chars[self.pos];
                self.pos += 1;
                match esc {
                    '"' => s.push('"'),
                    '\\' => s.push('\\'),
                    '/' => s.push('/'),
                    'b' => s.push('\x08'),
                    'f' => s.push('\x0c'),
                    'n' => s.push('\n'),
                    'r' => s.push('\r'),
                    't' => s.push('\t'),
                    'u' => {
                        if self.pos + 4 > self.chars.len() {
                            return Err("Invalid \\uXXXX escape".into());
                        }
                        let hex: String = self.chars[self.pos..self.pos + 4].iter().collect();
                        self.pos += 4;
                        let code = u32::from_str_radix(&hex, 16)
                            .map_err(|_| format!("Invalid \\u{} escape", hex))?;
                        
                        if (0xD800..=0xDBFF).contains(&code) {
                            // High surrogate, look for low surrogate
                            if self.pos + 6 <= self.chars.len() 
                                && self.chars[self.pos] == '\\' 
                                && self.chars[self.pos + 1] == 'u' {
                                let hex2: String = self.chars[self.pos + 2..self.pos + 6].iter().collect();
                                if let Ok(code2) = u32::from_str_radix(&hex2, 16) {
                                    if (0xDC00..=0xDFFF).contains(&code2) {
                                        self.pos += 6;
                                        let full_code = 0x10000 + (((code - 0xD800) << 10) | (code2 - 0xDC00));
                                        if let Some(c) = char::from_u32(full_code) {
                                            s.push(c);
                                            continue;
                                        }
                                    }
                                }
                            }
                            return Err("Unpaired high surrogate".into());
                        }

                        let c = char::from_u32(code).ok_or("Invalid unicode codepoint")?;
                        s.push(c);
                    }
                    _ => return Err(format!("Unknown escape \\{}", esc)),
                }
            } else {
                if (ch as u32) < 0x20 {
                    return Err("Unescaped control character in string".into());
                }
                s.push(ch);
                self.pos += 1;
            }
        }
        Err("Unterminated string".into())
    }

    fn parse_array(&mut self) -> Result<JsonValue, String> {
        self.pos += 1; // consume '['
        let mut arr = Vec::new();
        self.skip_whitespace();
        if self.pos < self.chars.len() && self.chars[self.pos] == ']' {
            self.pos += 1;
            return Ok(JsonValue::Array(arr));
        }
        loop {
            arr.push(self.parse_value()?);
            self.skip_whitespace();
            if self.pos >= self.chars.len() {
                return Err("Unterminated array".into());
            }
            let ch = self.chars[self.pos];
            if ch == ']' {
                self.pos += 1;
                return Ok(JsonValue::Array(arr));
            } else if ch == ',' {
                self.pos += 1;
                self.skip_whitespace();
                if self.pos < self.chars.len() && self.chars[self.pos] == ']' {
                    return Err("Trailing comma in array".into());
                }
            } else {
                return Err(format!("Expected ',' or ']' in array, got {}", ch));
            }
        }
    }

    fn parse_object(&mut self) -> Result<JsonValue, String> {
        self.pos += 1; // consume '{'
        let mut obj = BTreeMap::new();
        self.skip_whitespace();
        if self.pos < self.chars.len() && self.chars[self.pos] == '}' {
            self.pos += 1;
            return Ok(JsonValue::Object(obj));
        }
        loop {
            self.skip_whitespace();
            if self.pos >= self.chars.len() || self.chars[self.pos] != '"' {
                return Err("Expected string key in object".into());
            }
            let key = self.parse_string()?;
            self.skip_whitespace();
            if self.pos >= self.chars.len() || self.chars[self.pos] != ':' {
                return Err("Expected ':' after key in object".into());
            }
            self.pos += 1; // consume ':'
            let val = self.parse_value()?;
            obj.insert(key, val);
            self.skip_whitespace();
            if self.pos >= self.chars.len() {
                return Err("Unterminated object".into());
            }
            let ch = self.chars[self.pos];
            if ch == '}' {
                self.pos += 1;
                return Ok(JsonValue::Object(obj));
            } else if ch == ',' {
                self.pos += 1;
                self.skip_whitespace();
                if self.pos < self.chars.len() && self.chars[self.pos] == '}' {
                    return Err("Trailing comma in object".into());
                }
            } else {
                return Err(format!("Expected ',' or '}}' in object, got {}", ch));
            }
        }
    }

    fn parse_number(&mut self) -> Result<JsonValue, String> {
        let start = self.pos;
        if self.chars[self.pos] == '-' {
            self.pos += 1;
        }
        if self.pos >= self.chars.len() || !self.chars[self.pos].is_ascii_digit() {
            return Err("Malformed number".into());
        }
        if self.chars[self.pos] == '0' {
            self.pos += 1;
        } else {
            while self.pos < self.chars.len() && self.chars[self.pos].is_ascii_digit() {
                self.pos += 1;
            }
        }
        let mut is_float = false;
        if self.pos < self.chars.len() && self.chars[self.pos] == '.' {
            is_float = true;
            self.pos += 1;
            if self.pos >= self.chars.len() || !self.chars[self.pos].is_ascii_digit() {
                return Err("Malformed number: digits required after decimal point".into());
            }
            while self.pos < self.chars.len() && self.chars[self.pos].is_ascii_digit() {
                self.pos += 1;
            }
        }
        if self.pos < self.chars.len() && (self.chars[self.pos] == 'e' || self.chars[self.pos] == 'E') {
            is_float = true;
            self.pos += 1;
            if self.pos < self.chars.len() && (self.chars[self.pos] == '+' || self.chars[self.pos] == '-') {
                self.pos += 1;
            }
            if self.pos >= self.chars.len() || !self.chars[self.pos].is_ascii_digit() {
                return Err("Malformed number: exponent digits required".into());
            }
            while self.pos < self.chars.len() && self.chars[self.pos].is_ascii_digit() {
                self.pos += 1;
            }
        }
        let s: String = self.chars[start..self.pos].iter().collect();
        if is_float {
            let f = s.parse::<f64>().map_err(|_| format!("Invalid float: {}", s))?;
            Ok(JsonValue::Number(f))
        } else {
            if let Ok(i) = s.parse::<i64>() {
                Ok(JsonValue::Number(i as f64))
            } else {
                let f = s.parse::<f64>().map_err(|_| format!("Invalid number: {}", s))?;
                Ok(JsonValue::Number(f))
            }
        }
    }
}

// AST & Filter
#[derive(Debug, Clone)]
enum Ast {
    Id,
    Lit(JsonValue),
    Pipe(Box<Ast>, Box<Ast>),
    Field(Box<Ast>, String, bool),
    Index(Box<Ast>, i32, bool),
    Slice(Box<Ast>, Option<i32>, Option<i32>, bool),
    Iter(Box<Ast>, bool),
    Arr(Vec<Ast>),
    Obj(Vec<(String, Ast)>),
    Not(Box<Ast>),
    And(Box<Ast>, Box<Ast>),
    Or(Box<Ast>, Box<Ast>),
    Cmp(String, Box<Ast>, Box<Ast>),
    Builtin(String),
    Call(String, Box<Ast>),
}

#[derive(Clone)]
enum Token {
    Ident(String),
    Str(String),
    Num(f64),
    Op(String),
    Symbol(char),
    Eof,
}

struct Tokenizer {
    chars: Vec<char>,
    pos: usize,
}

impl Tokenizer {
    fn new(src: &str) -> Self {
        Tokenizer { chars: src.chars().collect(), pos: 0 }
    }

    fn tokenize(&mut self) -> Result<Vec<Token>, String> {
        let mut tokens = Vec::new();
        let n = self.chars.len();
        while self.pos < n {
            let ch = self.chars[self.pos];
            if ch.is_whitespace() {
                self.pos += 1;
                continue;
            }
            let two: String = if self.pos + 1 < n {
                vec![ch, self.chars[self.pos + 1]].into_iter().collect()
            } else {
                String::new()
            };
            if two == "==" || two == "!=" || two == "<=" || two == ">=" {
                tokens.push(Token::Op(two));
                self.pos += 2;
                continue;
            }
            if "|.,:?()[]{}<>".contains(ch) {
                if ch == '<' || ch == '>' {
                    tokens.push(Token::Op(ch.to_string()));
                } else {
                    tokens.push(Token::Symbol(ch));
                }
                self.pos += 1;
                continue;
            }
            if ch == '"' {
                let start = self.pos;
                self.pos += 1;
                while self.pos < n {
                    if self.chars[self.pos] == '\\' {
                        self.pos += 2;
                    } else if self.chars[self.pos] == '"' {
                        self.pos += 1;
                        break;
                    } else {
                        self.pos += 1;
                    }
                }
                let raw: String = self.chars[start..self.pos].iter().collect();
                let mut jp = JsonParser::new(&raw);
                let val = jp.parse_string().map_err(|e| format!("Invalid string literal: {}", e))?;
                tokens.push(Token::Str(val));
                continue;
            }
            if ch.is_ascii_digit() || (ch == '-' && self.pos + 1 < n && self.chars[self.pos + 1].is_ascii_digit()) {
                let start = self.pos;
                if ch == '-' { self.pos += 1; }
                while self.pos < n && self.chars[self.pos].is_ascii_digit() { self.pos += 1; }
                if self.pos < n && self.chars[self.pos] == '.' && self.pos + 1 < n && self.chars[self.pos + 1].is_ascii_digit() {
                    self.pos += 1;
                    while self.pos < n && self.chars[self.pos].is_ascii_digit() { self.pos += 1; }
                }
                let s: String = self.chars[start..self.pos].iter().collect();
                let num = s.parse::<f64>().map_err(|_| format!("Invalid number {}", s))?;
                tokens.push(Token::Num(num));
                continue;
            }
            if ch.is_alphabetic() || ch == '_' {
                let start = self.pos;
                self.pos += 1;
                while self.pos < n && (self.chars[self.pos].is_alphanumeric() || self.chars[self.pos] == '_') {
                    self.pos += 1;
                }
                let s: String = self.chars[start..self.pos].iter().collect();
                tokens.push(Token::Ident(s));
                continue;
            }
            return Err(format!("Unexpected character '{:?}' at position {}", ch, self.pos));
        }
        tokens.push(Token::Eof);
        Ok(tokens)
    }
}

struct Parser {
    tokens: Vec<Token>,
    pos: usize,
}

impl Parser {
    fn new(tokens: Vec<Token>) -> Self {
        Parser { tokens, pos: 0 }
    }

    fn peek(&self) -> &Token {
        &self.tokens[self.pos]
    }

    fn eat_symbol(&mut self, expected: char) -> Result<(), String> {
        match self.peek() {
            Token::Symbol(c) if *c == expected => {
                self.pos += 1;
                Ok(())
            }
            other => Err(format!("Expected symbol '{}', got {:?}", expected, other)),
        }
    }

    fn eat_ident(&mut self) -> Result<String, String> {
        match self.peek() {
            Token::Ident(s) => {
                let s = s.clone();
                self.pos += 1;
                Ok(s)
            }
            other => Err(format!("Expected identifier, got {:?}", other)),
        }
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

    fn parse(&mut self) -> Result<Ast, String> {
        let node = self.parse_pipe()?;
        if !matches!(self.peek(), Token::Eof) {
            return Err(format!("Unexpected trailing token {:?}", self.peek()));
        }
        Ok(node)
    }

    fn parse_pipe(&mut self) -> Result<Ast, String> {
        let mut left = self.parse_or()?;
        while let Token::Symbol('|') = self.peek() {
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
                if self.pos + 1 < self.tokens.len() {
                    match &self.tokens[self.pos + 1] {
                        Token::Eof | Token::Symbol('|') | Token::Symbol(')') | Token::Symbol(']') | Token::Symbol('}') | Token::Symbol(',') => {}
                        _ => {
                            self.pos += 1;
                            let inner = self.parse_not()?;
                            return Ok(Ast::Not(Box::new(inner)));
                        }
                    }
                }
            }
        }
        self.parse_cmp()
    }

    fn parse_cmp(&mut self) -> Result<Ast, String> {
        let left = self.parse_postfix()?;
        let op = match self.peek() {
            Token::Op(op) if ["==", "!=", "<", "<=", ">", ">="].contains(&op.as_str()) => op.clone(),
            _ => return Ok(left),
        };
        self.pos += 1;
        let right = self.parse_postfix()?;
        Ok(Ast::Cmp(op, Box::new(left), Box::new(right)))
    }

    fn parse_postfix(&mut self) -> Result<Ast, String> {
        let mut node = self.parse_primary()?;
        loop {
            match self.peek() {
                Token::Symbol('.') => {
                    self.pos += 1;
                    let name = self.eat_ident()?;
                    let opt = self.eat_opt();
                    node = Ast::Field(Box::new(node), name, opt);
                }
                Token::Symbol('[') => {
                    node = self.parse_bracket(node)?;
                }
                _ => break,
            }
        }
        Ok(node)
    }

    fn eat_opt(&mut self) -> bool {
        if let Token::Symbol('?') = self.peek() {
            self.pos += 1;
            true
        } else {
            false
        }
    }

    fn parse_bracket(&mut self, base: Ast) -> Result<Ast, String> {
        self.eat_symbol('[')?;
        if let Token::Symbol(']') = self.peek() {
            self.pos += 1;
            let opt = self.eat_opt();
            return Ok(Ast::Iter(Box::new(base), opt));
        }
        if let Token::Str(key) = self.peek() {
            let k = key.clone();
            self.pos += 1;
            self.eat_symbol(']')?;
            let opt = self.eat_opt();
            return Ok(Ast::Field(Box::new(base), k, opt));
        }
        if let Token::Symbol(':') = self.peek() {
            self.pos += 1;
            let end = self.parse_opt_int()?;
            self.eat_symbol(']')?;
            let opt = self.eat_opt();
            return Ok(Ast::Slice(Box::new(base), None, end, opt));
        }
        if let Token::Num(n) = self.peek() {
            let start = *n as i32;
            self.pos += 1;
            if let Token::Symbol(':') = self.peek() {
                self.pos += 1;
                let end = self.parse_opt_int()?;
                self.eat_symbol(']')?;
                let opt = self.eat_opt();
                return Ok(Ast::Slice(Box::new(base), Some(start), end, opt));
            }
            self.eat_symbol(']')?;
            let opt = self.eat_opt();
            return Ok(Ast::Index(Box::new(base), start, opt));
        }
        Err(format!("Invalid bracket expression near {:?}", self.peek()))
    }

    fn parse_opt_int(&mut self) -> Result<Option<i32>, String> {
        if let Token::Symbol(']') = self.peek() {
            return Ok(None);
        }
        if let Token::Num(n) = self.peek() {
            let val = *n as i32;
            self.pos += 1;
            Ok(Some(val))
        } else {
            Err("Slice bound must be an integer".into())
        }
    }

    fn parse_primary(&mut self) -> Result<Ast, String> {
        match self.peek() {
            Token::Symbol('.') => {
                self.pos += 1;
                if let Token::Ident(name) = self.peek() {
                    let name = name.clone();
                    self.pos += 1;
                    let opt = self.eat_opt();
                    Ok(Ast::Field(Box::new(Ast::Id), name, opt))
                } else {
                    let _ = self.eat_opt();
                    Ok(Ast::Id)
                }
            }
            Token::Symbol('(') => {
                self.pos += 1;
                let inner = self.parse_pipe()?;
                self.eat_symbol(')')?;
                Ok(inner)
            }
            Token::Symbol('[') => {
                self.pos += 1;
                let mut items = Vec::new();
                if !matches!(self.peek(), Token::Symbol(']')) {
                    items.push(self.parse_pipe()?);
                    while let Token::Symbol(',') = self.peek() {
                        self.pos += 1;
                        items.push(self.parse_pipe()?);
                    }
                }
                self.eat_symbol(']')?;
                Ok(Ast::Arr(items))
            }
            Token::Symbol('{') => {
                self.pos += 1;
                let mut pairs = Vec::new();
                if !matches!(self.peek(), Token::Symbol('}')) {
                    loop {
                        let key = match self.peek() {
                            Token::Ident(s) => { let k = s.clone(); self.pos += 1; k }
                            Token::Str(s) => { let k = s.clone(); self.pos += 1; k }
                            other => return Err(format!("Expected object key, got {:?}", other)),
                        };
                        self.eat_symbol(':')?;
                        let val = self.parse_pipe()?;
                        pairs.push((key, val));
                        if let Token::Symbol(',') = self.peek() {
                            self.pos += 1;
                        } else {
                            break;
                        }
                    }
                }
                self.eat_symbol('}')?;
                Ok(Ast::Obj(pairs))
            }
            Token::Num(n) => {
                let val = *n;
                self.pos += 1;
                Ok(Ast::Lit(JsonValue::Number(val)))
            }
            Token::Str(s) => {
                let val = s.clone();
                self.pos += 1;
                Ok(Ast::Lit(JsonValue::String(val)))
            }
            Token::Ident(val) => {
                let val = val.clone();
                self.pos += 1;
                match val.as_str() {
                    "null" => Ok(Ast::Lit(JsonValue::Null)),
                    "true" => Ok(Ast::Lit(JsonValue::Bool(true))),
                    "false" => Ok(Ast::Lit(JsonValue::Bool(false))),
                    "length" | "keys" | "type" | "add" | "not" => Ok(Ast::Builtin(val)),
                    "select" | "map" | "sort_by" => {
                        self.eat_symbol('(')?;
                        let arg = self.parse_pipe()?;
                        self.eat_symbol(')')?;
                        Ok(Ast::Call(val, Box::new(arg)))
                    }
                    _ => Err(format!("Unknown identifier '{}'", val)),
                }
            }
            other => Err(format!("Unexpected token {:?}", other)),
        }
    }
}

fn is_truthy(v: &JsonValue) -> bool {
    match v {
        JsonValue::Null => false,
        JsonValue::Bool(false) => false,
        _ => true,
    }
}

fn evaluate(node: &Ast, val: &JsonValue) -> Result<Vec<JsonValue>, String> {
    match node {
        Ast::Id => Ok(vec![val.clone()]),
        Ast::Lit(l) => Ok(vec![l.clone()]),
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
                    JsonValue::Null => out.push(JsonValue::Null),
                    JsonValue::Object(map) => {
                        out.push(map.get(key).cloned().unwrap_or(JsonValue::Null));
                    }
                    _ if *opt => out.push(JsonValue::Null),
                    _ => return Err(format!("Cannot index {} with string '{}'", cur.type_name(), key)),
                }
            }
            Ok(out)
        }
        Ast::Index(base, idx, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    JsonValue::Null => out.push(JsonValue::Null),
                    JsonValue::Array(arr) => {
                        let pos = if *idx >= 0 { *idx as usize } else { (arr.len() as i32 + idx) as usize };
                        if pos < arr.len() {
                            out.push(arr[pos].clone());
                        } else {
                            out.push(JsonValue::Null);
                        }
                    }
                    _ if *opt => out.push(JsonValue::Null),
                    _ => return Err(format!("Cannot index {} with number {}", cur.type_name(), idx)),
                }
            }
            Ok(out)
        }
        Ast::Slice(base, start, end, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    JsonValue::Null => out.push(JsonValue::Null),
                    JsonValue::Array(arr) => {
                        let len = arr.len() as i32;
                        let s = match start {
                            Some(st) => if *st >= 0 { *st } else { (len + st).max(0) },
                            None => 0,
                        };
                        let e = match end {
                            Some(et) => if *et >= 0 { *et } else { (len + et).max(0) },
                            None => len,
                        };
                        let s = (s.max(0) as usize).min(arr.len());
                        let e = (e.max(0) as usize).min(arr.len());
                        if s <= e {
                            out.push(JsonValue::Array(arr[s..e].to_vec()));
                        } else {
                            out.push(JsonValue::Array(vec![]));
                        }
                    }
                    JsonValue::String(s_str) => {
                        let chars: Vec<char> = s_str.chars().collect();
                        let len = chars.len() as i32;
                        let s = match start {
                            Some(st) => if *st >= 0 { *st } else { (len + st).max(0) },
                            None => 0,
                        };
                        let e = match end {
                            Some(et) => if *et >= 0 { *et } else { (len + et).max(0) },
                            None => len,
                        };
                        let s = (s.max(0) as usize).min(chars.len());
                        let e = (e.max(0) as usize).min(chars.len());
                        let slice_s: String = if s <= e { chars[s..e].iter().collect() } else { String::new() };
                        out.push(JsonValue::String(slice_s));
                    }
                    _ if *opt => out.push(JsonValue::Null),
                    _ => return Err(format!("Cannot slice {}", cur.type_name())),
                }
            }
            Ok(out)
        }
        Ast::Iter(base, opt) => {
            let mut out = Vec::new();
            for cur in evaluate(base, val)? {
                match cur {
                    JsonValue::Array(arr) => out.extend(arr),
                    JsonValue::Object(map) => {
                        for (_, v) in map {
                            out.push(v);
                        }
                    }
                    _ if *opt => {}
                    _ => return Err(format!("Cannot iterate over {}", cur.type_name())),
                }
            }
            Ok(out)
        }
        Ast::Arr(items) => {
            let mut arr = Vec::new();
            for item in items {
                arr.extend(evaluate(item, val)?);
            }
            Ok(vec![JsonValue::Array(arr)])
        }
        Ast::Obj(pairs) => {
            let mut map = BTreeMap::new();
            for (k, vnode) in pairs {
                let res = evaluate(vnode, val)?;
                if res.len() != 1 {
                    return Err(format!("Expected single value, got {}", res.len()));
                }
                map.insert(k.clone(), res[0].clone());
            }
            Ok(vec![JsonValue::Object(map)])
        }
        Ast::Not(node) => {
            let res = evaluate(node, val)?;
            if res.len() != 1 {
                return Err(format!("Expected single value, got {}", res.len()));
            }
            Ok(vec![JsonValue::Bool(!is_truthy(&res[0]))])
        }
        Ast::And(l, r) => {
            let lres = evaluate(l, val)?;
            if lres.len() != 1 {
                return Err(format!("Expected single value, got {}", lres.len()));
            }
            let lv = is_truthy(&lres[0]);
            if !lv {
                return Ok(vec![JsonValue::Bool(false)]);
            }
            let rres = evaluate(r, val)?;
            if rres.len() != 1 {
                return Err(format!("Expected single value, got {}", rres.len()));
            }
            Ok(vec![JsonValue::Bool(is_truthy(&rres[0]))])
        }
        Ast::Or(l, r) => {
            let lres = evaluate(l, val)?;
            if lres.len() != 1 {
                return Err(format!("Expected single value, got {}", lres.len()));
            }
            let lv = is_truthy(&lres[0]);
            if lv {
                return Ok(vec![JsonValue::Bool(true)]);
            }
            let rres = evaluate(r, val)?;
            if rres.len() != 1 {
                return Err(format!("Expected single value, got {}", rres.len()));
            }
            Ok(vec![JsonValue::Bool(is_truthy(&rres[0]))])
        }
        Ast::Cmp(op, left, right) => {
            let lres = evaluate(left, val)?;
            if lres.len() != 1 { return Err("Expected single value".into()); }
            let rres = evaluate(right, val)?;
            if rres.len() != 1 { return Err("Expected single value".into()); }
            let c = jq_cmp(&lres[0], &rres[0]);
            let b = match op.as_str() {
                "==" => c == std::cmp::Ordering::Equal,
                "!=" => c != std::cmp::Ordering::Equal,
                "<" => c == std::cmp::Ordering::Less,
                "<=" => c != std::cmp::Ordering::Greater,
                ">" => c == std::cmp::Ordering::Greater,
                ">=" => c != std::cmp::Ordering::Less,
                _ => false,
            };
            Ok(vec![JsonValue::Bool(b)])
        }
        Ast::Builtin(name) => {
            match name.as_str() {
                "type" => Ok(vec![JsonValue::String(val.type_name().to_string())]),
                "not" => Ok(vec![JsonValue::Bool(!is_truthy(val))]),
                "length" => {
                    match val {
                        JsonValue::Null => Ok(vec![JsonValue::Number(0.0)]),
                        JsonValue::String(s) => Ok(vec![JsonValue::Number(s.chars().count() as f64)]),
                        JsonValue::Array(a) => Ok(vec![JsonValue::Number(a.len() as f64)]),
                        JsonValue::Object(o) => Ok(vec![JsonValue::Number(o.len() as f64)]),
                        JsonValue::Number(n) => Ok(vec![JsonValue::Number(n.abs())]),
                        _ => Err(format!("length not supported on {}", val.type_name())),
                    }
                }
                "keys" => {
                    match val {
                        JsonValue::Object(o) => {
                            let keys: Vec<JsonValue> = o.keys().map(|k| JsonValue::String(k.clone())).collect();
                            Ok(vec![JsonValue::Array(keys)])
                        }
                        JsonValue::Array(a) => {
                            let keys: Vec<JsonValue> = (0..a.len()).map(|i| JsonValue::Number(i as f64)).collect();
                            Ok(vec![JsonValue::Array(keys)])
                        }
                        _ => Err(format!("keys not supported on {}", val.type_name())),
                    }
                }
                "add" => {
                    let arr = match val {
                        JsonValue::Array(a) => a,
                        _ => return Err(format!("add requires array, got {}", val.type_name())),
                    };
                    let items: Vec<&JsonValue> = arr.iter().filter(|x| !matches!(x, JsonValue::Null)).collect();
                    if items.is_empty() {
                        return Ok(vec![JsonValue::Null]);
                    }
                    let first = items[0];
                    match first {
                        JsonValue::Number(_) => {
                            let mut sum = 0.0;
                            for x in items {
                                if let JsonValue::Number(n) = x {
                                    sum += *n;
                                } else {
                                    return Err("Cannot add mixed types".into());
                                }
                            }
                            Ok(vec![JsonValue::Number(sum)])
                        }
                        JsonValue::String(_) => {
                            let mut s = String::new();
                            for x in items {
                                if let JsonValue::String(st) = x {
                                    s.push_str(st);
                                } else {
                                    return Err("Cannot add mixed types".into());
                                }
                            }
                            Ok(vec![JsonValue::String(s)])
                        }
                        JsonValue::Array(_) => {
                            let mut res = Vec::new();
                            for x in items {
                                if let JsonValue::Array(a) = x {
                                    res.extend(a.clone());
                                } else {
                                    return Err("Cannot add mixed types".into());
                                }
                            }
                            Ok(vec![JsonValue::Array(res)])
                        }
                        JsonValue::Object(_) => {
                            let mut res = BTreeMap::new();
                            for x in items {
                                if let JsonValue::Object(o) = x {
                                    for (k, v) in o {
                                        res.insert(k.clone(), v.clone());
                                    }
                                } else {
                                    return Err("Cannot add mixed types".into());
                                }
                            }
                            Ok(vec![JsonValue::Object(res)])
                        }
                        _ => Err(format!("Cannot add elements of type {}", first.type_name())),
                    }
                }
                _ => Err(format!("Unknown builtin {}", name)),
            }
        }
        Ast::Call(name, arg) => {
            match name.as_str() {
                "select" => {
                    let res = evaluate(arg, val)?;
                    if res.iter().any(is_truthy) {
                        Ok(vec![val.clone()])
                    } else {
                        Ok(vec![])
                    }
                }
                "map" => {
                    let arr = match val {
                        JsonValue::Array(a) => a,
                        _ => return Err(format!("map requires array, got {}", val.type_name())),
                    };
                    let mut out = Vec::new();
                    for elem in arr {
                        out.extend(evaluate(arg, elem)?);
                    }
                    Ok(vec![JsonValue::Array(out)])
                }
                "sort_by" => {
                    let arr = match val {
                        JsonValue::Array(a) => a,
                        _ => return Err(format!("sort_by requires array, got {}", val.type_name())),
                    };
                    let mut keyed = Vec::new();
                    for (idx, elem) in arr.iter().enumerate() {
                        let res = evaluate(arg, elem)?;
                        if res.len() != 1 {
                            return Err("Expected single value for sort key".into());
                        }
                        keyed.push((res[0].clone(), idx, elem.clone()));
                    }
                    keyed.sort_by(|a, b| {
                        let c = jq_cmp(&a.0, &b.0);
                        if c != std::cmp::Ordering::Equal {
                            c
                        } else {
                            a.1.cmp(&b.1)
                        }
                    });
                    Ok(vec![JsonValue::Array(keyed.into_iter().map(|x| x.2).collect())])
                }
                _ => Err(format!("Unknown call {}", name)),
            }
        }
    }
}

fn serialize_json(v: &JsonValue) -> String {
    match v {
        JsonValue::Null => "null".to_string(),
        JsonValue::Bool(true) => "true".to_string(),
        JsonValue::Bool(false) => "false".to_string(),
        JsonValue::Number(n) => {
            if n.is_infinite() || n.is_nan() {
                "null".to_string()
            } else if *n == (*n as i64) as f64 && *n >= -9007199254740992.0 && *n <= 9007199254740992.0 {
                format!("{}", *n as i64)
            } else {
                format!("{}", n)
            }
        }
        JsonValue::String(s) => {
            let mut out = String::new();
            out.push('"');
            for c in s.chars() {
                match c {
                    '"' => out.push_str("\\\""),
                    '\\' => out.push_str("\\\\"),
                    '\x08' => out.push_str("\\b"),
                    '\x0c' => out.push_str("\\f"),
                    '\n' => out.push_str("\\n"),
                    '\r' => out.push_str("\\r"),
                    '\t' => out.push_str("\\t"),
                    other => {
                        let u = other as u32;
                        if u < 0x20 {
                            out.push_str(&format!("\\u{:04x}", u));
                        } else {
                            out.push(other);
                        }
                    }
                }
            }
            out.push('"');
            out
        }
        JsonValue::Array(arr) => {
            let mut s = String::new();
            s.push('[');
            for (i, item) in arr.iter().enumerate() {
                if i > 0 { s.push(','); }
                s.push_str(&serialize_json(item));
            }
            s.push(']');
            s
        }
        JsonValue::Object(obj) => {
            let mut s = String::new();
            s.push('{');
            for (i, (k, v)) in obj.iter().enumerate() {
                if i > 0 { s.push(','); }
                s.push_str(&serialize_json(&JsonValue::String(k.clone())));
                s.push(':');
                s.push_str(&serialize_json(v));
            }
            s.push('}');
            s
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let mut raw_output = false;
    let mut pos_args = Vec::new();

    for arg in args.iter().skip(1) {
        if arg.starts_with('-') && arg.len() > 1 {
            for flag in arg[1..].chars() {
                match flag {
                    'r' => raw_output = true,
                    'c' => {}
                    other => {
                        eprintln!("minijq: unknown flag -{}", other);
                        std::process::exit(2);
                    }
                }
            }
        } else {
            pos_args.push(arg);
        }
    }

    if pos_args.len() != 1 {
        eprintln!("usage: minijq [-r] [-c] <filter>");
        std::process::exit(2);
    }

    let mut tokenizer = Tokenizer::new(pos_args[0]);
    let tokens = match tokenizer.tokenize() {
        Ok(t) => t,
        Err(e) => {
            eprintln!("minijq: filter syntax error: {}", e);
            std::process::exit(2);
        }
    };

    let mut parser = Parser::new(tokens);
    let ast = match parser.parse() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("minijq: filter syntax error: {}", e);
            std::process::exit(2);
        }
    };

    let mut raw_stdin = String::new();
    if let Err(e) = io::stdin().read_to_string(&mut raw_stdin) {
        eprintln!("minijq: invalid input JSON: {}", e);
        std::process::exit(3);
    }

    // Check for trailing garbage by parsing with a custom check
    let mut jp = JsonParser::new(&raw_stdin);
    let data = match jp.parse_value() {
        Ok(v) => {
            jp.skip_whitespace();
            if jp.pos < jp.chars.len() {
                eprintln!("minijq: invalid input JSON: trailing garbage");
                std::process::exit(3);
            }
            v
        }
        Err(e) => {
            eprintln!("minijq: invalid input JSON: {}", e);
            std::process::exit(3);
        }
    };

    let results = match evaluate(&ast, &data) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("minijq: runtime type error: {}", e);
            std::process::exit(4);
        }
    };

    let stdout = io::stdout();
    let mut out_lock = stdout.lock();
    for item in results {
        let line = if raw_output {
            if let JsonValue::String(s) = item {
                format!("{}\n", s)
            } else {
                format!("{}\n", serialize_json(&item))
            }
        } else {
            format!("{}\n", serialize_json(&item))
        };
        if let Err(_) = out_lock.write_all(line.as_bytes()) {
            break;
        }
    }
    let _ = out_lock.flush();
}
