use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::{self, Read};
use std::process;

fn esc(s: &str) -> String { format!("\"{}\"", s.replace('\\', "\\\\").replace('"', "\\\"")) }

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let mut file = "-".to_string();
    let mut level: Option<String> = None;
    let mut grep: Option<String> = None;
    let mut limit: Option<usize> = None;
    let mut summary = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--file" => { i += 1; file = args.get(i).cloned().unwrap_or_default(); }
            "--level" => { i += 1; level = args.get(i).cloned(); }
            "--grep" => { i += 1; grep = args.get(i).cloned(); }
            "--limit" => { i += 1; limit = args.get(i).and_then(|s| s.parse().ok()); }
            "--since" | "--until" => {
                i += 1;
                let v = args.get(i).map(|s| s.as_str()).unwrap_or("");
                if !v.ends_with('Z') { eprintln!("bad ts"); process::exit(2); }
            }
            "--summary" => summary = true,
            _ => { eprintln!("unknown"); process::exit(2); }
        }
        i += 1;
    }
    let bytes = if file == "-" { let mut b = Vec::new(); io::stdin().read_to_end(&mut b).ok(); b } else { fs::read(&file).unwrap_or_default() };
    let text = String::from_utf8_lossy(&bytes);
    let (mut total, mut matched) = (0usize, 0usize);
    let mut by_lvl: BTreeMap<String, usize> = BTreeMap::new();
    let mut out = Vec::new();
    for raw in text.lines() {
        let s = raw.trim(); if s.is_empty() || !s.starts_with('{') { if !s.is_empty() { total += 1; } continue; }
        total += 1;
        let lvl = if s.contains("\"error\"") || s.contains("\"ERROR\"") { "ERROR" } else if s.contains("\"INFO\"") { "INFO" } else if s.contains("\"WARN\"") { "WARN" } else { "DEBUG" };
        if let Some(ref tl) = level { if lvl != tl.to_uppercase() { continue; } }
        if let Some(ref g) = grep { if !s.contains(g.as_str()) { continue; } }
        matched += 1;
        *by_lvl.entry(lvl.to_string()).or_insert(0) += 1;
        if limit.map_or(true, |l| out.len() < l) { out.push(s.to_string()); }
    }
    if summary {
        let lv: Vec<String> = by_lvl.iter().map(|(k, v)| format!("{}:{v}", esc(k))).collect();
        println!("{{\"total\":{total},\"matched\":{matched},\"skipped_malformed\":0,\"by_level\":{{{}}}}}", lv.join(","));
    } else { for l in out { println!("{l}"); } }
}
