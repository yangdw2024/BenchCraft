# BenchCraft T-011: 将 Python Unified Diff CLI 无损移植至零依赖 Rust (`src/main.rs`)

请将 `starter/minidiff.py` 中的行级 Diff 命令行工具无损移植为**零第三方依赖**的 Rust 2021 程序（`src/main.rs` + `Cargo.toml`）。

## 行为与接口规格（须与 `starter/minidiff.py` 100% 等价）

1. **命令用法**：
   `minidiff [OPTIONS] <file_a> <file_b>`
   - `--unified N` / `-u N`：上下文行数（非负整数，默认 `3`；非法或负值写 stderr 并以退出码 `2` 退出）。
   - `--ignore-space` / `-w`：比较两行是否相等时忽略首尾空白并将连续空白折叠为单空格（输出时仍显示原始行文本）。
   - `--stat`：不输出详细 hunk，仅输出一行统计：`+<added> -<removed> =<unchanged>`。
   - 未知参数、缺少文件路径或文件无法读取时向 `stderr` 输出错误信息并以退出码 **`2`** 退出。
2. **退出码约定（POSIX diff 标准）**：
   - 两文件无差异：stdout 为空（若指定 `--stat` 则输出 `+0 -0 =<n>`），退出码 **`0`**。
   - 两文件存在差异：输出 unified diff（或 `--stat`），退出码 **`1`**。
   - 参数或 I/O 错误：写 `stderr`，退出码 **`2`**。
3. **Unified Diff 输出格式**：
   - 文件头：`--- <file_a>` 与 `+++ <file_b>`。
   - 每个差异块前输出 `@@ -<old_start>,<old_count> +<new_start>,<new_count> @@`（1-based 起始行，若块内该侧行数为 0 则 `<start>` 为相邻行号），随后以 `' '`（上下文）、`'-'`（删除）、`'+'`（新增）前缀逐行输出。
4. **零依赖与健壮性**：
   - 仅使用 Rust 标准库（`std`），`rustc -O --edition 2021 src/main.rs` 可直接离线编译。
   - 遇到非 UTF-8 字节时通过 `String::from_utf8_lossy` 安全处理，严禁 `panic!`。
