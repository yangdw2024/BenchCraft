# BenchCraft Official Task T-004: Python CLI 等价无损移植至 Rust

## 1. 任务目标与硬性约束
将 `starter/logslice.py`（结构化 JSONL 日志切片与聚合 CLI 工具）无损移植为 **零第三方依赖** 的 Rust Cargo 工程（`Cargo.toml` + `src/main.rs`）：
- **禁止任何外部 Crate**（`[dependencies]` 必须为空），确保断网沙箱 `rustc -O src/main.rs` 零警告通过。
- 必须严格等价支持以下命令行参数：
  - `--file <path>`（缺省或 `-` 表示从 `stdin` 读取；支持包含非 UTF-8 坏字节的日志流，不得 panic）
  - `--level <INFO|WARN|ERROR|DEBUG>`（大小写不敏感匹配 `level` 字段）
  - `--since <ISO8601>` / `--until <ISO8601>`（闭区间过滤 `ts` 字段，支持 `Z` 与 `±HH:MM` 时区偏移）
  - `--grep <substr>`（大小写敏感匹配 `msg` 字段子串）
  - `--limit <N>`（正整数 `N >= 1`，最多输出前 N 条匹配记录，但 `--summary` 的 `matched` 统计全量匹配数）
  - `--summary`（输出单行 JSON：`{"total":..., "matched":..., "skipped_malformed":..., "by_level":{...}}`）
- **错误退出码契约**：
  - `--since`/`--until` 非法日期、缺少参数值、未知标志、`--limit <= 0` 或非整数时，向 `stderr` 打印错误并以 **退出码 `2`** 退出。
