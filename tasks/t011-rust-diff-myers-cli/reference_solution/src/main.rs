use std::env;
use std::fs;
use std::process;

fn norm(line: &str, ignore_space: bool) -> String {
    if ignore_space {
        line.split_whitespace().collect::<Vec<&str>>().join(" ")
    } else {
        line.to_string()
    }
}

fn read_lines(path: &str) -> Result<Vec<String>, String> {
    let bytes = fs::read(path).map_err(|e| format!("I/O error: {}", e))?;
    let text = String::from_utf8_lossy(&bytes);
    let mut lines: Vec<String> = text.lines().map(|s| s.to_string()).collect();
    if text.ends_with('\r') {
        lines.push(String::new());
    }
    Ok(lines)
}

fn lcs_ops(a: &[String], b: &[String], ignore_space: bool) -> Vec<(char, String)> {
    let na: Vec<String> = a.iter().map(|s| norm(s, ignore_space)).collect();
    let nb: Vec<String> = b.iter().map(|s| norm(s, ignore_space)).collect();
    let n = na.len();
    let m = nb.len();
    let mut dp = vec![vec![0usize; m + 1]; n + 1];

    for i in (0..n).rev() {
        for j in (0..m).rev() {
            if na[i] == nb[j] {
                dp[i][j] = dp[i + 1][j + 1] + 1;
            } else if dp[i + 1][j] >= dp[i][j + 1] {
                dp[i][j] = dp[i + 1][j];
            } else {
                dp[i][j] = dp[i][j + 1];
            }
        }
    }

    let mut ops: Vec<(char, String)> = Vec::new();
    let mut i = 0;
    let mut j = 0;
    while i < n && j < m {
        if na[i] == nb[j] {
            ops.push((' ', a[i].clone()));
            i += 1;
            j += 1;
        } else if dp[i + 1][j] >= dp[i][j + 1] {
            ops.push(('-', a[i].clone()));
            i += 1;
        } else {
            ops.push(('+', b[j].clone()));
            j += 1;
        }
    }
    while i < n {
        ops.push(('-', a[i].clone()));
        i += 1;
    }
    while j < m {
        ops.push(('+', b[j].clone()));
        j += 1;
    }
    ops
}

fn run() -> i32 {
    let args: Vec<String> = env::args().skip(1).collect();
    let mut unified: usize = 3;
    let mut ignore_space = false;
    let mut stat_only = false;
    let mut files: Vec<String> = Vec::new();

    let mut idx = 0;
    while idx < args.len() {
        match args[idx].as_str() {
            "-u" | "--unified" => {
                if idx + 1 >= args.len() {
                    eprintln!("Missing value for --unified");
                    return 2;
                }
                match args[idx + 1].parse::<i64>() {
                    Ok(v) if v >= 0 => unified = v as usize,
                    _ => {
                        eprintln!("Invalid --unified value: {}", args[idx + 1]);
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
            other if other.starts_with('-') => {
                eprintln!("Unknown option: {}", other);
                return 2;
            }
            other => {
                files.push(other.to_string());
                idx += 1;
            }
        }
    }

    if files.len() != 2 {
        eprintln!("Usage: minidiff [OPTIONS] <file_a> <file_b>");
        return 2;
    }

    let a = match read_lines(&files[0]) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("{}", e);
            return 2;
        }
    };
    let b = match read_lines(&files[1]) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("{}", e);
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

    let mut ranges: Vec<(usize, usize)> = Vec::new();
    for (ci, (t, _)) in ops.iter().enumerate() {
        if *t == ' ' {
            continue;
        }
        let lo = ci.saturating_sub(unified);
        let hi = (ci + unified).min(ops.len().saturating_sub(1));
        if let Some(last) = ranges.last_mut() {
            if lo <= last.1 + 1 {
                last.1 = last.1.max(hi);
                continue;
            }
        }
        ranges.push((lo, hi));
    }

    println!("--- {}", files[0]);
    println!("+++ {}", files[1]);
    for (lo, hi) in ranges {
        let old_before = ops[..lo].iter().filter(|(k, _)| *k == ' ' || *k == '-').count();
        let new_before = ops[..lo].iter().filter(|(k, _)| *k == ' ' || *k == '+').count();
        let old_cnt = ops[lo..=hi].iter().filter(|(k, _)| *k == ' ' || *k == '-').count();
        let new_cnt = ops[lo..=hi].iter().filter(|(k, _)| *k == ' ' || *k == '+').count();
        let old_start = old_before + if old_cnt > 0 { 1 } else { 0 };
        let new_start = new_before + if new_cnt > 0 { 1 } else { 0 };
        println!("@@ -{},{} +{},{} @@", old_start, old_cnt, new_start, new_cnt);
        for (k, text) in &ops[lo..=hi] {
            println!("{}{}", k, text);
        }
    }
    1
}

fn main() {
    process::exit(run());
}
