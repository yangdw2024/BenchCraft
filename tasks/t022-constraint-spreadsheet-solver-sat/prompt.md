# BenchCraft T-022: 零依赖增量 DPLL(T) 差分逻辑 SMT 求解器 (`diff_smt.py`)

请仅使用 Python 3.11+ 标准库（禁止任何第三方包），在 `diff_smt.py` 中实现一个支持**布尔逻辑（CNF）+ 整数差分逻辑（Integer Difference Logic, $x - y \le c$）**的增量 **DPLL(T) SMT 求解器**，并支持多级 `push()`/`pop()` 与有效 `unsat_core()` 提取。

## 接口契约 (`diff_smt.py`)

```python
class DiffSMTSolver:
    def __init__(self) -> None: ...

    def add_clause(self, lits: list[int], tag: str | None = None) -> None: ...

    def bind_diff(self, lit: int, u: str, v: str, bound: int) -> None: ...

    def push(self) -> None: ...

    def pop(self) -> None: ...

    def check(self) -> tuple[str, dict[int, bool] | None, dict[str, int] | None]: ...

    def unsat_core(self) -> set[str]: ...
```

## 语义与行为规范

### 1. 布尔子句 (`add_clause`)
- `lits` 为 DIMACS 风格的**非零整数**列表：`+k`（$k > 0$）表示布尔变量 $k$ 为 `True`，`-k` 表示布尔变量 $k$ 为 `False`。若 `lits` 包含 `0` 或非整数（含 `bool`），抛出 `ValueError`。
- 空子句 `[]` 合法，表示恒假（立即导致公式 `UNSAT`）。
- `tag` 为可选字符串标签（`str | None`），用于 `unsat_core()` 追踪不可满足核；多条子句可以共享同一标签，也可以不带标签（`None`）。

### 2. 整数差分逻辑绑定 (`bind_diff`)
- `lit` 为非零整数（可正可负！若为 `0` 或非整数则抛出 `ValueError`）；`u`、`v` 为非空整数变量名（`str`）；`bound` 为整数（`int`，不含 `bool`）。
- **语义**：当文字 `lit` 在布尔模型中被赋值为真（即 `lit > 0` 且 `bool_model[lit] is True`，或 `lit < 0` 且 `bool_model[-lit] is False`）时，整数模型必须满足：
  $$\text{int\_model}[u] - \text{int\_model}[v] \le \text{bound}$$
- 允许对**同一个文字**绑定多条差分不等式（该文字为真时必须全部满足），也允许同时对 `+k` 与 `-k` 绑定不同不等式（例如 `+k` 绑定 $x - y \le -1$，`-k` 绑定 $y - x \le 0$，从而编码 $x < y \lor y \le x$）。
- 自环约束 $u - u \le c$：当 $c < 0$ 时在理论中恒假（因此 `lit` 不能为真）；当 $c \ge 0$ 时恒真。

### 3. 增量栈 (`push` / `pop`)
- `push()` 将当前所有活跃子句与差分绑定压栈保存，支持任意多层嵌套。
- `pop()` 恢复至最近一次未匹配的 `push()` 时的状态，彻底撤销该层之后新增的所有子句与差分绑定。
- 在空栈状态下调用 `pop()` 必须抛出 `IndexError`。

### 4. 联合求解 (`check`)
- 返回三元组 `(status, bool_model, int_model)`：
  - 若可满足，返回 `("SAT", bool_model, int_model)`：
    - `bool_model: dict[int, bool]` 必须包含所有活跃子句与活跃差分绑定中出现的正整数布尔变量 `abs(lit)`，且满足每一条活跃子句；
    - `int_model: dict[str, int]` 必须包含所有活跃差分绑定中出现的整数变量名，值为 `int`，且对每一条活跃绑定 `(lit, u, v, bound)`，只要 `lit` 在 `bool_model` 中为真，就必须满足 `int_model[u] - int_model[v] <= bound`。
  - 若不可满足，返回 `("UNSAT", None, None)`。
- **边界要求**：
  - 差分约束图中的**零权环**（例如 $x - y \le 5$ 且 $y - x \le -5$）是**可满足的（SAT）**，必须返回合法整数解；
  - **负权环**（例如 $x - y \le 5$ 且 $y - x \le -6$）是**不可满足的（UNSAT）**；
  - 当纯布尔 SAT 的某个解违反差分约束时，DPLL(T) 引擎必须提取冲突理论引理（负权环对应的阻塞子句）并回溯探索其他布尔分支，直至找到联合满足解或证明全局 `UNSAT`。

### 5. 不可满足核 (`unsat_core`)
- 当最近一次 `check()` 返回 `"UNSAT"` 时，`unsat_core()` 返回一个 `set[str]`，满足：
  1. 其中每个元素均为当前活跃子句中实际出现过的非空 `tag`；
  2. **有效性（Validity）**：仅保留“标签属于 `unsat_core()` 的活跃子句 + 所有无标签（`tag is None`）的活跃子句 + 所有活跃差分绑定”构成的子问题，重新求解后**必须仍然为 `"UNSAT"`**；
  3. 应当基于冲突分析/归结证明追踪实际参与冲突的子句，**不得**粗暴返回所有活跃标签（测试会包含大量无关带标签子句并验证核的精简性与有效性）。
- 当最近一次 `check()` 返回 `"SAT"` 或尚未求解时，返回空集 `set()`。

### 6. 约束与验收标准
- 严禁使用任何第三方库（仅限 Python 3.11+ 标准库，禁止 `z3`/`pysat` 等）。
- 必须在 25 秒超时内通过全部 22 项测试，包括鸽巢原理 `PHP(4,3)`、5 任务析取作业车间无重叠调度与 100 组随机联合求解差分压测。
