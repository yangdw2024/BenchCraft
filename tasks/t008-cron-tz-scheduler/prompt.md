# BenchCraft T-008: 零依赖 5 字段 Cron 解析器与夏令时调度器 (`cron_sched.py`)

请仅使用 Python 3.11+ 标准库（`datetime`、`zoneinfo`），在 `cron_sched.py` 中实现精确的 5 字段 POSIX/Vixie Cron 表达式求值函数：

```python
def next_runs(expr: str, start_iso: str, tz_name: str = "UTC", count: int = 5) -> list[str]: ...
```

## 规格与硬性约束

1. **5 字段格式**：`minute hour day_of_month month day_of_week`（以空白分隔，字段数不为 5 抛出 `ValueError`）。
   - 取值范围：`minute` `0-59`，`hour` `0-23`，`day_of_month` `1-31`，`month` `1-12`，`day_of_week` `0-7`（其中 `0` 和 `7` 均表示星期日，`1`=周一 … `6`=周六）。
   - 支持 `*`、`*/step`、`a`、`a-b`、`a-b/step`、`a/step` 以及逗号组合列表（如 `1,15,30-35/2`）；`step <= 0`、越界或非法字符均抛出 `ValueError`。
   - 支持经典预定义宏：`@hourly` (`0 * * * *`)、`@daily` (`0 0 * * *`)、`@weekly` (`0 0 * * 0`)、`@monthly` (`0 0 1 * *`)。
2. **输入与输出约定**：
   - `start_iso` 为 ISO-8601 时间字符串（如 `"2026-03-08T01:30:00"` 或带偏移量）；若无 tzinfo 则解释为 `tz_name` 对应时区的墙上时间，若已带 tzinfo 则转换至 `tz_name`。
   - `count < 0` 抛 `ValueError`；`count == 0` 返回 `[]`。
   - 仅返回**严格晚于** `start_iso`（以 UTC 瞬时比较）的接下来的 `count` 个触发时间，格式为带时区偏移的 ISO-8601 字符串（`dt.isoformat()`，秒固定为 `00`）。
3. **Vixie Cron DOM / DOW 语义**：
   - 若 `day_of_month` 和 `day_of_week` **均非通配 `*`**，则满足任意其一（**OR**）即匹配该日期；若至少有一个是 `*`，则按常规 **AND** 匹配。
4. **夏令时（DST）边界处理**：
   - **春季跳变（Spring-Forward，如 `America/New_York` 2026-03-08 02:00→03:00）**：不存在的墙上时间（如 `02:30`）不得触发（直接跳过该不存在的时刻）。
   - **秋季回拨（Fall-Back，如 `America/New_York` 2026-11-01 02:00→01:00）**：重复出现的墙上时间（如 `01:30`）只触发一次（首次 `fold=0`），不得连续输出两次相同墙上时间。
5. **性能**：跨越闰年（如 `0 0 29 2 *`）查找未来 3 次触发须在 150ms 内完成，严禁纯逐分钟暴力空转多年。
