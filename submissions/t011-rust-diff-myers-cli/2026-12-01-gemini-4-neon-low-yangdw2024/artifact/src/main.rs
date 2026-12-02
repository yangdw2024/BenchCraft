use std::env;
use std::fs;
use std::io::{self, BufWriter, Write};
use std::process;

fn norm(line: &str, ignore_space: bool) -> String {
    if ignore_space {
        line.split_whitespace().collect::<Vec<&str>>().join(" ")
    } else {
        line.to_string()
    }
}

fn lcs_ops<'a>(a: &'a [String], b: &'a [String], ignore_space: bool) -> Vec<(char, &'a str)> {
    let na: Vec<String> = a.iter().map(|x| norm(x, ignore_space)).collect();
    let nb: Vec<String> = b.iter().map(|x| norm(x, ignore_space)).collect();
    let n = na.len();
    let m = nb.len();
    let stride = m + 1;
    let mut dp = vec![0usize; (n + 1) * stride];

    for i in (0..n).rev() {
        for j in (0..m).rev() {
            if na[i] == nb[j] {
                dp[i * stride + j] = dp[(i + 1) * stride + (j + 1)] + 1;
            } else {
                let down = dp[(i + 1) * stride + j];
                let right = dp[i * stride + (j + 1)];
                dp[i * stride + j] = if down >= right { down } else { right };
            }
        }
    }

    let mut ops: Vec<(char, &'a str)> = Vec::new();
    let mut i = 0;
    let mut j = 0;
    while i < n && j < m {
        if na[i] == nb[j] {
            ops.push((' ', a[i].as_str()));
            i += 1;
            j += 1;
        } else if dp[(i + 1) * stride + j] >= dp[i * stride + (j + 1)] {
            ops.push(('-', a[i].as_str()));
            i += 1;
        } else {
            ops.push(('+', b[j].as_str()));
            j += 1;
        }
    }
    while i < n {
        ops.push(('-', a[i].as_str()));
        i += 1;
    }
    while j < m {
        ops.push(('+', b[j].as_str()));
        j += 1;
    }
    ops
}

fn read_lines(path: &str) -> io::Result<Vec<String>> {
    let bytes = fs::read(path)?;
    let text = String::from_utf8_lossy(&bytes);
    Ok(text.lines().map(|s| s.to_string()).collect())
}

fn run(argv: &[String]) -> i32 {
    let mut unified: usize = 3;
    let mut ignore_space = false;
    let mut stat_only = false;
    let mut files: Vec<String> = Vec::new();

    let mut idx = 0;
    while idx < argv.len() {
        let arg = &argv[idx];
        match arg.as_str() {
            "-u" | "--unified" => {
                if idx + 1 >= argv.len() {
                    eprintln!("Missing value for --unified");
                    return 2;
                }
                match argv[idx + 1].parse::<usize>() {
                    Ok(v) => unified = v,
                    Err(_) => {
                        eprintln!("Invalid --unified value: {}", argv[idx + 1]);
                        return 2;
                    }
                }
                idx += 2;
            }
            "-w" | "--ignore-space" => {
                ignore_space = true;
                idx += 1;
            }
            "--stat" => {
                stat_only = true;
                idx += 1;
            }
            _ if arg.starts_with('-') => {
                eprintln!("Unknown option: {}", arg);
                return 2;
            }
            _ => {
                files.push(arg.clone());
                idx += 1;
            }
        }
    }

    if files.len() != 2 {
        eprintln!("Usage: minidiff [OPTIONS] <file_a> <file_b>");
        return 2;
    }

    let a = match read_lines(&files[0]) {
        Ok(lines) => lines,
        Err(exc) => {
            eprintln!("I/O error: {}", exc);
            return 2;
        }
    };
    let b = match read_lines(&files[1]) {
        Ok(lines) => lines,
        Err(exc) => {
            eprintln!("I/O error: {}", exc);
            return 2;
        }
    };

    let ops = lcs_ops(&a, &b, ignore_space);
    let added = ops.iter().filter(|(k, _)| *k == '+').count();
    let removed = ops.iter().filter(|(k, _)| *k == '-').count();
    let unchanged = ops.iter().filter(|(k, _)| *k == ' ').count();
    let has_diff = added > 0 || removed > 0;

    if stat_only {
        println!("+{} -{} ={}", added, removed, unchanged);
        return if has_diff { 1 } else { 0 };
    }

    if !has_diff {
        return 0;
    }

    let change_indices: Vec<usize> = ops
        .iter()
        .enumerate()
        .filter_map(|(k, (t, _))| if *t != ' ' { Some(k) } else { None })
        .collect();

    let mut ranges: Vec<(usize, usize)> = Vec::new();
    for ci in change_indices {
        let lo = ci.saturating_sub(unified);
        let hi = ci.saturating_add(unified).min(ops.len() - 1);
        if let Some(last) = ranges.last_mut() {
            if lo <= last.1 + 1 {
                if hi > last.1 {
                    last.1 = hi;
                }
            } else {
                ranges.push((lo, hi));
            }
        } else {
            ranges.push((lo, hi));
        }
    }

    let stdout = io::stdout();
    let mut out = BufWriter::new(stdout.lock());
    let _ = writeln!(out, "--- {}", files[0]);
    let _ = writeln!(out, "+++ {}", files[1]);
    for (lo, hi) in ranges {
        let old_before = ops[..lo]
            .iter()
            .filter(|(t, _)| *t == ' ' || *t == '-')
            .count();
        let new_before = ops[..lo]
            .iter()
            .filter(|(t, _)| *t == ' ' || *t == '+')
            .count();
        let old_cnt = ops[lo..=hi]
            .iter()
            .filter(|(t, _)| *t == ' ' || *t == '-')
            .count();
        let new_cnt = ops[lo..=hi]
            .iter()
            .filter(|(t, _)| *t == ' ' || *t == '+')
            .count();
        let old_start = old_before + if old_cnt > 0 { 1 } else { 0 };
        let new_start = new_before + if new_cnt > 0 { 1 } else { 0 };
        let _ = writeln!(out, "@@ -{},{} +{},{} @@", old_start, old_cnt, new_start, new_cnt);
        for (tag, line) in &ops[lo..=hi] {
            let _ = writeln!(out, "{}{}", tag, line);
        }
    }
    let _ = out.flush();
    1
}

fn main() {
    let argv: Vec<String> = env::args().skip(1).collect();
    process::exit(run(&argv));
}
