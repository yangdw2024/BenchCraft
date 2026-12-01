use std::env;
use std::fs;
use std::io::{self, Write};

fn norm(line: &str, ignore_space: bool) -> String {
    if ignore_space {
        line.split_whitespace().collect::<Vec<_>>().join(" ")
    } else {
        line.to_string()
    }
}

fn lcs_ops(a: &[String], b: &[String], ignore_space: bool) -> Vec<(char, String)> {
    let na: Vec<String> = a.iter().map(|x| norm(x, ignore_space)).collect();
    let nb: Vec<String> = b.iter().map(|x| norm(x, ignore_space)).collect();
    let n = na.len();
    let m = nb.len();

    // dp table of size (n + 1) * (m + 1)
    let mut dp = vec![vec![0usize; m + 1]; n + 1];
    for i in (0..n).rev() {
        for j in (0..m).rev() {
            if na[i] == nb[j] {
                dp[i][j] = dp[i + 1][j + 1] + 1;
            } else {
                dp[i][j] = std::cmp::max(dp[i + 1][j], dp[i][j + 1]);
            }
        }
    }

    let mut ops = Vec::new();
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

fn real_main() -> i32 {
    let args: Vec<String> = env::args().collect();
    let argv = &args[1..];

    let mut unified = 3;
    let mut ignore_space = false;
    let mut stat_only = false;
    let mut files = Vec::new();
    let mut idx = 0;

    while idx < argv.len() {
        let arg = &argv[idx];
        if arg == "-u" || arg == "--unified" {
            if idx + 1 >= argv.len() {
                writeln!(io::stderr(), "Missing value for --unified").unwrap();
                return 2;
            }
            match argv[idx + 1].parse::<i32>() {
                Ok(val) if val >= 0 => {
                    unified = val as usize;
                }
                _ => {
                    writeln!(io::stderr(), "Invalid --unified value: {}", argv[idx + 1]).unwrap();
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
            writeln!(io::stderr(), "Unknown option: {}", arg).unwrap();
            return 2;
        } else {
            files.push(arg.clone());
            idx += 1;
        }
    }

    if files.len() != 2 {
        writeln!(io::stderr(), "Usage: minidiff [OPTIONS] <file_a> <file_b>").unwrap();
        return 2;
    }

    let read_file = |path: &str| -> Result<Vec<String>, String> {
        let bytes = fs::read(path).map_err(|e| e.to_string())?;
        let s = String::from_utf8_lossy(&bytes);
        Ok(s.lines().map(|x| x.to_string()).collect())
    };

    let a = match read_file(&files[0]) {
        Ok(val) => val,
        Err(e) => {
            writeln!(io::stderr(), "I/O error: {}", e).unwrap();
            return 2;
        }
    };

    let b = match read_file(&files[1]) {
        Ok(val) => val,
        Err(e) => {
            writeln!(io::stderr(), "I/O error: {}", e).unwrap();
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

    let mut change_indices = Vec::new();
    for (k, (t, _)) in ops.iter().enumerate() {
        if *t != ' ' {
            change_indices.push(k);
        }
    }

    let mut ranges: Vec<(usize, usize)> = Vec::new();
    for ci in change_indices {
        let lo = if ci > unified { ci - unified } else { 0 };
        let hi = std::cmp::min(ops.len() - 1, ci + unified);
        if let Some(last) = ranges.last_mut() {
            if lo <= last.1 + 1 {
                last.1 = std::cmp::max(last.1, hi);
                continue;
            }
        }
        ranges.push((lo, hi));
    }

    println!("--- {}", files[0]);
    println!("+++ {}", files[1]);

    for &(lo, hi) in &ranges {
        let old_before = ops[..lo].iter().filter(|(k, _)| *k == ' ' || *k == '-').count();
        let new_before = ops[..lo].iter().filter(|(k, _)| *k == ' ' || *k == '+').count();
        let old_cnt = ops[lo..=hi].iter().filter(|(k, _)| *k == ' ' || *k == '-').count();
        let new_cnt = ops[lo..=hi].iter().filter(|(k, _)| *k == ' ' || *k == '+').count();

        let old_start = old_before + if old_cnt > 0 { 1 } else { 0 };
        let new_start = new_before + if new_cnt > 0 { 1 } else { 0 };

        println!("@@ -{},{} +{},{} @@", old_start, old_cnt, new_start, new_cnt);
        for k in lo..=hi {
            println!("{}{}", ops[k].0, ops[k].1);
        }
    }

    1
}

fn main() {
    std::process::exit(real_main());
}
