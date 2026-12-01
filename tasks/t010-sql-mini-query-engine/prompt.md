# BenchCraft T-010: 零依赖内存关系型 SQL 查询引擎 (`mini_sql.py`)

请**仅使用 Python 3.11+ 标准库（严禁使用 `sqlite3` 或任何第三方库）**，在 `mini_sql.py` 中实现内存关系型 SQL 查询引擎：

```python
def execute_sql(tables: dict[str, list[dict[str, Any]]], query: str) -> list[dict[str, Any]]: ...
```

## 支持的 SQL 语法子集

1. **`SELECT` 子句**：
   - 支持 `*`、列名（支持 `col` 或 `table.col`）、`AS alias` 别名。
   - 支持聚合函数：`COUNT(*)`、`COUNT(col)`（忽略 `None`）、`SUM(col)`、`AVG(col)`、`MIN(col)`、`MAX(col)`（忽略 `None`）。
   - 支持 `SELECT DISTINCT ...`。
2. **`FROM` 与 `JOIN` 子句**：
   - 支持单表 `FROM t`（可选表别名 `FROM users u`）。
   - 支持 `INNER JOIN t2 [alias] ON left_col = right_col` 与 `LEFT JOIN t2 [alias] ON left_col = right_col`（未匹配行右表列填充 `None`）。
3. **`WHERE` 子句**：
   - 比较运算符：`=`, `!=`, `<>`, `<`, `<=`, `>`, `>=`（与 `None` 比较结果为假）。
   - 谓词：`IS NULL`、`IS NOT NULL`、`IN (v1, v2, ...)`、`LIKE 'pattern'`（`%` 匹配任意串，`_` 匹配单字符，大小写敏感）。
   - 逻辑运算符及优先级：括号 `(...)` > `NOT` > `AND` > `OR`。
   - 关键字大小写不敏感（`select` / `SELECT` 均合法）。
4. **`GROUP BY` 与 `HAVING`**：
   - 按一列或多列分组；支持无 `GROUP BY` 时的全局聚合（如 `SELECT COUNT(*) AS n FROM users`）。
   - `HAVING` 可引用聚合表达式或 `SELECT` 中定义的别名。
5. **`ORDER BY`、`LIMIT`、`OFFSET`**：
   - 支持多列排序 `ORDER BY col1 DESC, col2 ASC`（`None` 排在非空值之后）。
   - 支持 `LIMIT n` 与 `OFFSET m`。
   - 遇到语法错误、未知表或空查询时抛出 `ValueError`。
