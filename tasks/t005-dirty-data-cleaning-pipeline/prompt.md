# BenchCraft Official Task T-005: 零依赖异构脏数据清洗流水线

## 1. 任务目标
仅使用 **Python 3.11+ 标准库**，在 `cleaner.py` 中实现：

```python
def clean_records(raw_rows: list[dict]) -> dict:
    ...
```

返回结构必须严格包含：
```python
{
    "clean": [...],        # 标准化并去重后的合法记录列表，按 (order_id, email) 升序确定性排列
    "quarantined": [...],  # 含原始行与 reason（如 INVALID_DATE / INVALID_AMOUNT / INVALID_EMAIL / MISSING_ORDER_ID）
    "stats": {
        "input_count": int,
        "clean_count": int,
        "quarantined_count": int,
        "deduplicated_count": int,
    },
}
```
其中必须恒满足：`input_count == clean_count + quarantined_count + deduplicated_count`。

## 2. 清洗与校验规范
1. **文本清洗与公式注入防御**：
   - 剔除所有字符串字段中的零宽字符（`\u200b`, `\ufeff`）及 ASCII 控制字符并 `strip()`；
   - 若 `customer_name` / `note` 以 `=`, `+`, `-`, `@` 开头，必须在其前添加单引号 `'`（CSV Formula Injection Neutralization）。
2. **字段标准化与隔离规则**：
   - `order_id`：非空字符串（去除空白后为空则隔离 `MISSING_ORDER_ID`）。
   - `email`：转小写并校验基础格式 `local@domain.tld`（非法隔离 `INVALID_EMAIL`）。
   - `order_date`：支持 `YYYY-MM-DD`、`YYYY/MM/DD`、`DD-MM-YYYY`、`Nov 5, 2026`、`YYYY-MM-DDTHH:MM:SSZ` 并统一输出 `YYYY-MM-DD`；如 `2026-02-30` 等非法日历日期隔离为 `INVALID_DATE`。
   - `amount` + `currency`：支持 `"$1,299.50"` -> `(1299.50, "USD")`、`"€ 45,20"` -> `(45.20, "EUR")`、`"¥ 88.00"` -> `(88.00, "CNY")` 或数字 + 显式 `currency`；负数、NaN 或无法解析金额隔离 `INVALID_AMOUNT`。
   - `phone`（可选）：仅保留数字与可选前导 `+`，缺失或为空时输出 `None`。
3. **幂等去重**：
   - 合法记录按 `(email, order_id)` 去重，存在重复时保留 `updated_at`（ISO 字符串，缺省视为 `""`）最新的一条，其余计入 `deduplicated_count`。
