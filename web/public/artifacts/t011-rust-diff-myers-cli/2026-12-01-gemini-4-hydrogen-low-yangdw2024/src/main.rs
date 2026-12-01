use std::env;
use std::fs;
use std::process;

fn norm(line: &str, ignore_space: bool) -> String {
    if ignore_space {
        line.split_whitespace().collect::<Vec<_>>().join(" ")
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

    let mut ops = Vec::with_capacity(n + m);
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

fn run() -> i32 {
    let args: Vec<String> = env::args().skip(1).collect();
    let mut unified: usize = 3;
    let mut ignore_space = false;
    let mut stat_only = false;
    let mut files: Vec<String> = Vec::new();

    let mut idx = 0;
    while idx < args.len() {
        let arg = &args[idx];
        if arg == "-u" || arg == "--unified" {
            if idx + 1 >= args.len() {
                eprintln!("Missing value for --unified");
                return 2;
            }
            match args[idx + 1].parse::<usize>() {
                Ok(val) => unified = val,
                Err(_) => {
                    eprintln!("Invalid --unified value: {}", args[idx + 1]);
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
            eprintln!("Unknown option: {}", arg);
            return 2;
        } else {
            files.push(arg.clone());
            idx += 1;
        }
    }

    if files.len() != 2 {
        eprintln!("Usage: minidiff [OPTIONS] <file_a> <file_b>");
        return 2;
    }

    let bytes_a = match fs::read(&files[0]) {
        Ok(b) => b,
        Err(e) => {
            eprintln!("I/O error: {}", e);
            return 2;
        }
    };
    let bytes_b = match fs::read(&files[1]) {
        Ok(b) => b,
        Err(e) => {
            eprintln!("I/O error: {}", e);
            return 2;
        }
    };

    let a: Vec<String> = String::from_utf8_lossy(&bytes_a)
        .lines()
        .map(|s| s.to_string())
        .collect();
    let b: Vec<String> = String::from_utf8_lossy(&bytes_b)
        .lines()
        .map(|s| s.to_string())
        .collect();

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
        if *t != ' ' {
            let lo = ci.saturating_sub(unified);
            let hi = (ci + unified).min(ops.len() - 1);
            if let Some(last) = ranges.last_mut() {
                if lo <= last.1 + 1 {
                    last.1 = last.1.max(hi);
                    continue;
                }
            }
            ranges.push((lo, hi));
        }
    }

    println!("--- {}", files[0]);
    println!("+++ {}", files[1]);
    for (lo, hi) in ranges {
        let old_before = ops[..lo]
            .iter()
            .filter(|(k, _)| *k == ' ' || *k == '-')
            .count();
        let new_before = ops[..lo]
            .iter()
            .filter(|(k, _)| *k == ' ' || *k == '+')
            .count();
        let old_cnt = ops[lo..=hi]
            .iter()
            .filter(|(k, _)| *k == ' ' || *k == '-')
            .count();
        let new_cnt = ops[lo..=hi]
            .iter()
            .filter(|(k, _)| *k == ' ' || *k == '+')
            .count();
        let old_start = old_before + if old_cnt > 0 { 1 } else { 0 };
        let new_start = new_before + if new_cnt > 0 { 1 } else { 0 };
        println!("@@ -{},{} +{},{} @@", old_start, old_cnt, new_start, new_cnt);
        for (k, line) in &ops[lo..=hi] {
            println!("{}{}", k, line);
        }
    }

    1
}

fn main() {
    process::exit(run());
}
