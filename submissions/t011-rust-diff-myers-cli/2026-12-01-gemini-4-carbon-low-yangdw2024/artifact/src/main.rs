use std::env;
use std::fs;
use std::io::{self, Write};
use std::process::ExitCode;

/// Equivalent to Python's `str.isspace()` for Unicode code points.
fn is_py_space(c: char) -> bool {
    if c.is_whitespace() {
        return true;
    }
    matches!(c, '\u{001C}' | '\u{001D}' | '\u{001E}' | '\u{001F}')
}

/// Equivalent to Python's `" ".join(line.split())`.
fn norm_line(line: &str, ignore_space: bool) -> String {
    if !ignore_space {
        return line.to_string();
    }
    let mut out = String::new();
    let mut in_word = false;
    for ch in line.chars() {
        if is_py_space(ch) {
            in_word = false;
        } else {
            if !in_word && !out.is_empty() {
                out.push(' ');
            }
            out.push(ch);
            in_word = true;
        }
    }
    out
}

/// Equivalent to Python's `str.splitlines()` (keepends=False).
/// Python line boundaries: \n, \r, \r\n, \x0b, \x0c, \x1c, \x1d, \x1e, \x85, \u2028, \u2029.
fn py_splitlines(s: &str) -> Vec<String> {
    let mut lines = Vec::new();
    let mut chars = s.char_indices().peekable();
    let mut line_start = 0usize;

    while let Some((idx, ch)) = chars.next() {
        let is_break = matches!(
            ch,
            '\n' | '\r'
                | '\u{000B}'
                | '\u{000C}'
                | '\u{001C}'
                | '\u{001D}'
                | '\u{001E}'
                | '\u{0085}'
                | '\u{2028}'
                | '\u{2029}'
        );
        if is_break {
            lines.push(s[line_start..idx].to_string());
            if ch == '\r' {
                if let Some(&(_, '\n')) = chars.peek() {
                    chars.next();
                }
            }
            line_start = chars.peek().map(|&(next_idx, _)| next_idx).unwrap_or(s.len());
        }
    }

    if line_start < s.len() {
        lines.push(s[line_start..].to_string());
    }

    lines
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum OpKind {
    Equal,
    Delete,
    Insert,
}

impl OpKind {
    fn prefix(self) -> char {
        match self {
            OpKind::Equal => ' ',
            OpKind::Delete => '-',
            OpKind::Insert => '+',
        }
    }
}

fn lcs_ops<'a>(a: &'a [String], b: &'a [String], ignore_space: bool) -> Vec<(OpKind, &'a str)> {
    let na: Vec<String> = a.iter().map(|x| norm_line(x, ignore_space)).collect();
    let nb: Vec<String> = b.iter().map(|x| norm_line(x, ignore_space)).collect();
    let n = na.len();
    let m = nb.len();
    let stride = m + 1;

    // Flattened (n + 1) x (m + 1) DP table of u32/usize
    let mut dp = vec![0usize; (n + 1) * stride];

    for i in (0..n).rev() {
        for j in (0..m).rev() {
            let v = if na[i] == nb[j] {
                dp[(i + 1) * stride + (j + 1)] + 1
            } else {
                let down = dp[(i + 1) * stride + j];
                let right = dp[i * stride + (j + 1)];
                if down >= right {
                    down
                } else {
                    right
                }
            };
            dp[i * stride + j] = v;
        }
    }

    let mut ops = Vec::with_capacity(n + m);
    let mut i = 0usize;
    let mut j = 0usize;

    while i < n && j < m {
        if na[i] == nb[j] {
            ops.push((OpKind::Equal, a[i].as_str()));
            i += 1;
            j += 1;
        } else if dp[(i + 1) * stride + j] >= dp[i * stride + (j + 1)] {
            ops.push((OpKind::Delete, a[i].as_str()));
            i += 1;
        } else {
            ops.push((OpKind::Insert, b[j].as_str()));
            j += 1;
        }
    }

    while i < n {
        ops.push((OpKind::Delete, a[i].as_str()));
        i += 1;
    }

    while j < m {
        ops.push((OpKind::Insert, b[j].as_str()));
        j += 1;
    }

    ops
}

fn parse_non_negative_usize(raw: &str) -> Result<usize, ()> {
    let trimmed = raw.trim_matches(is_py_space);
    if trimmed.is_empty() {
        return Err(());
    }
    let digits = if let Some(rest) = trimmed.strip_prefix('+') {
        if rest.is_empty() {
            return Err(());
        }
        rest
    } else if trimmed.starts_with('-') {
        return Err(());
    } else {
        trimmed
    };
    if !digits.bytes().all(|b| b.is_ascii_digit()) {
        return Err(());
    }
    Ok(digits.parse::<usize>().unwrap_or(usize::MAX / 2))
}

fn run() -> u8 {
    let args: Vec<String> = env::args_os()
        .skip(1)
        .map(|os| os.to_string_lossy().into_owned())
        .collect();

    let mut unified: usize = 3;
    let mut ignore_space = false;
    let mut stat_only = false;
    let mut files: Vec<String> = Vec::new();

    let mut idx = 0usize;
    while idx < args.len() {
        let arg = &args[idx];
        if arg == "-u" || arg == "--unified" {
            if idx + 1 >= args.len() {
                let _ = writeln!(io::stderr(), "Missing value for --unified");
                return 2;
            }
            let val_str = &args[idx + 1];
            match parse_non_negative_usize(val_str) {
                Ok(v) => unified = v,
                Err(()) => {
                    let _ = writeln!(io::stderr(), "Invalid --unified value: {val_str}");
                    return 2;
                }
            }
            idx += 2;
        } else if arg == "-w" || arg == "--ignore-space" {
            ignore_space = true;
            idx += 1;
        } else if arg == "--stat" {
            stat_only = true;
            idx += 1;
        } else if arg.starts_with('-') {
            let _ = writeln!(io::stderr(), "Unknown option: {arg}");
            return 2;
        } else {
            files.push(arg.clone());
            idx += 1;
        }
    }

    if files.len() != 2 {
        let _ = writeln!(io::stderr(), "Usage: minidiff [OPTIONS] <file_a> <file_b>");
        return 2;
    }

    let bytes_a = match fs::read(&files[0]) {
        Ok(b) => b,
        Err(exc) => {
            let _ = writeln!(io::stderr(), "I/O error: {exc}");
            return 2;
        }
    };
    let bytes_b = match fs::read(&files[1]) {
        Ok(b) => b,
        Err(exc) => {
            let _ = writeln!(io::stderr(), "I/O error: {exc}");
            return 2;
        }
    };

    let text_a = String::from_utf8_lossy(&bytes_a);
    let text_b = String::from_utf8_lossy(&bytes_b);
    let a = py_splitlines(&text_a);
    let b = py_splitlines(&text_b);

    let ops = lcs_ops(&a, &b, ignore_space);

    let mut added = 0usize;
    let mut removed = 0usize;
    let mut unchanged = 0usize;
    for &(kind, _) in &ops {
        match kind {
            OpKind::Insert => added += 1,
            OpKind::Delete => removed += 1,
            OpKind::Equal => unchanged += 1,
        }
    }

    let has_diff = added > 0 || removed > 0;
    let stdout = io::stdout();
    let mut out = io::BufWriter::new(stdout.lock());

    if stat_only {
        if let Err(exc) = writeln!(out, "+{added} -{removed} ={unchanged}").and_then(|_| out.flush())
        {
            let _ = writeln!(io::stderr(), "I/O error: {exc}");
            return 2;
        }
        return if has_diff { 1 } else { 0 };
    }

    if !has_diff {
        return 0;
    }

    let mut ranges: Vec<(usize, usize)> = Vec::new();
    let ops_len = ops.len();
    for (ci, &(kind, _)) in ops.iter().enumerate() {
        if kind != OpKind::Equal {
            let lo = ci.saturating_sub(unified);
            let hi = ci.saturating_add(unified).min(ops_len - 1);
            if let Some(last) = ranges.last_mut() {
                if lo <= last.1.saturating_add(1) {
                    if hi > last.1 {
                        last.1 = hi;
                    }
                    continue;
                }
            }
            ranges.push((lo, hi));
        }
    }

    // Prefix sums for O(1) old_before / new_before / old_cnt / new_cnt
    let mut old_prefix = Vec::with_capacity(ops_len + 1);
    let mut new_prefix = Vec::with_capacity(ops_len + 1);
    old_prefix.push(0usize);
    new_prefix.push(0usize);
    for &(kind, _) in &ops {
        let old_inc = usize::from(matches!(kind, OpKind::Equal | OpKind::Delete));
        let new_inc = usize::from(matches!(kind, OpKind::Equal | OpKind::Insert));
        old_prefix.push(old_prefix.last().copied().unwrap_or(0) + old_inc);
        new_prefix.push(new_prefix.last().copied().unwrap_or(0) + new_inc);
    }

    let write_res: io::Result<()> = (|| {
        writeln!(out, "--- {}", files[0])?;
        writeln!(out, "+++ {}", files[1])?;
        for (lo, hi) in ranges {
            let old_before = old_prefix[lo];
            let new_before = new_prefix[lo];
            let old_cnt = old_prefix[hi + 1] - old_before;
            let new_cnt = new_prefix[hi + 1] - new_before;
            let old_start = old_before + usize::from(old_cnt > 0);
            let new_start = new_before + usize::from(new_cnt > 0);
            writeln!(out, "@@ -{old_start},{old_cnt} +{new_start},{new_cnt} @@")?;
            for &(kind, line) in &ops[lo..=hi] {
                writeln!(out, "{}{}", kind.prefix(), line)?;
            }
        }
        out.flush()
    })();

    if let Err(exc) = write_res {
        let _ = writeln!(io::stderr(), "I/O error: {exc}");
        return 2;
    }

    1
}

fn main() -> ExitCode {
    ExitCode::from(run())
}
