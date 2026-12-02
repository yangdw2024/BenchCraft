# BenchCraft T-021: 零依赖分层 Datalog 与 DRed 增量维护引擎 (`dred_datalog.py`)

请仅使用 Python 3.11+ 标准库（禁止任何第三方包），在 `dred_datalog.py` 中实现一个支持**分层否定（Stratified Negation）**、**分组聚合（Grouped Aggregation）**与 **DRed（Delete & Rederive）增量维护**的 Datalog 推理引擎。

## 接口契约 (`dred_datalog.py`)

```python
class StratificationError(ValueError):
    """Raised when the rule dependency graph contains a cycle through negation or aggregation."""


class DatalogEngine:
    def __init__(self) -> None: ...

    def add_rule(
        self,
        head: tuple[str, tuple[str | int, ...]],
        body: list[tuple[bool, str, tuple[str | int, ...]]],
    ) -> None: ...

    def add_agg_rule(
        self,
        head_pred: str,
        group_vars: tuple[str, ...],
        agg_op: str,
        agg_var: str,
        body: list[tuple[bool, str, tuple[str | int, ...]]],
    ) -> None: ...

    def validate_stratification(self) -> dict[str, int]: ...

    def insert_fact(self, pred: str, args: tuple[str | int, ...]) -> None: ...

    def delete_fact(self, pred: str, args: tuple[str | int, ...]) -> None: ...

    def query(self, pred: str) -> set[tuple[str | int, ...]]: ...
```

## 语法与语义规范

### 1. 项（Term）与事实（Fact）
- **变量**：以 `"?"` 开头的非空字符串（长度 $\ge 2$，例如 `"?x"`, `"?node"`, `"?v1"`）。
- **常量**：任意不以 `"?"` 开头的 `str` 或 `int`（不含 `bool`）。
- **基事实（EDB）**：通过 `insert_fact(pred, args)` 插入、`delete_fact(pred, args)` 删除的元组 `args`。同一谓词允许同时拥有基事实与规则推导出的事实（IDB）；删除某条基事实后，若该元组仍可由规则推导出来，则必须继续保留在 `query(pred)` 中。
- `insert_fact` 与 `delete_fact` 均须**幂等**（重复插入已存在的基事实或删除不存在的基事实均为空操作）。
- `query(pred)` 返回当前所有为真的元组集合（浅拷贝 `set`，避免外部修改破坏内部状态）；未知谓词返回空集 `set()`。

### 2. 普通规则与范围受限检查 (`add_rule`)
- `head` 为 `(head_pred, head_args)`；`body` 为体文字列表，每个元素为 `(is_positive: bool, pred: str, args: tuple[str | int, ...])`。
  - `is_positive == True` 表示正文字；`is_positive == False` 表示否定文字（`not pred(...)`）。
- **范围受限（Range-Restriction / Safety）检查**：
  - `head_args` 中出现的每一个变量，以及任意否定体文字（`is_positive == False`）中出现的每一个变量，**必须**至少出现在一个正体文字（`is_positive == True`）中。
  - 若违反范围受限规则，必须在 `add_rule` 时立即抛出 `ValueError`。
- `add_rule` 本身不要求立即抛出 `StratificationError`（允许调用方先添加完整规则集再调用 `validate_stratification()`），但在调用 `validate_stratification()`、`insert_fact()`、`delete_fact()` 或 `query()` 时若规则不可分层，必须抛出 `StratificationError`。

### 3. 分组聚合规则 (`add_agg_rule`)
- `agg_op` 必须属于 `{"count", "sum", "min", "max"}`（否则立即抛出 `ValueError`）。
- `group_vars` 为分组变量元组（每个元素必须是变量，允许空元组 `()` 表示全局聚合）；`agg_var` 必须是单个变量。
- **范围受限检查**：`group_vars`、`agg_var` 以及 `body` 中所有否定体文字出现的变量，**必须**全部出现在 `body` 的正体文字中（否则立即抛出 `ValueError`）。
- **聚合语义**：
  - 对 `body` 求值，得到所有满足 `body` 的**互不相同的体变量赋值**（即按 `body` 中出现的所有变量集合去重后的赋值映射 `env`）。
  - 按 `group_key = tuple(env[v] for v in group_vars)` 分组；对每个**非空分组**，收集该组所有赋值对应的 `vals = [env[agg_var] for env in group_envs]`：
    - `"count"`：`len(vals)`（`int`）
    - `"sum"`：`sum(vals)`
    - `"min"`：`min(vals)`
    - `"max"`：`max(vals)`
  - 对每个非空分组向 `head_pred` 产出元组 `(*group_key, agg_result)`；空分组（没有任何满足 `body` 的赋值）不产出任何元组。
  - **分层约束**：聚合规则的 `head_pred` 对 `body` 中的**每一个谓词**（无论正负）都存在**负/分层依赖边**（即 `stratum(head_pred) >= stratum(body_pred) + 1`），因此不允许通过聚合形成递归环。

### 4. 分层校验 (`validate_stratification`)
- 构造谓词依赖图：
  - 普通规则 `H :- ..., B, ...`：正文字产生边 `B -> H`（权重 `0`，要求 `stratum(H) >= stratum(B)`）；否定文字产生负边 `B -> H`（权重 `1`，要求 `stratum(H) >= stratum(B) + 1`）。
  - 聚合规则 `H :- ..., B, ...`：对所有体谓词 `B` 产生负边 `B -> H`（权重 `1`，要求 `stratum(H) >= stratum(B) + 1`）。
- 若依赖图中存在**任何包含至少一条负边的有向环**（包括直接自环如 `p(?x) :- q(?x), not p(?x)`，或经多跳正负边构成的间接环，或经聚合形成的环），必须抛出 `StratificationError`。
- 否则返回 `dict[str, int]`，将所有已知谓词映射到最小非负整数分层号 `0..k`（无前置负依赖的基谓词为 `0`）。

### 5. 增量插入与 DRed 增量删除 (`insert_fact` / `delete_fact`)
- **增量插入（Semi-Naive）**：插入基事实时，按分层号从小到大传播增量；同层递归规则采用半朴素增量迭代；跨层正依赖传播新增、负依赖触发高层删除、聚合依赖触发受影响聚合层更新并继续向高层传播。
- **DRed 增量删除（Delete & Rederive）**：删除基事实时，按分层号从小到大执行：
  1. **过度删除（Over-deletion）**：从本层被删事实出发，递归标记所有依赖被删事实的本层推导事实为待删除。
  2. **重推导（Rederivation）**：检查待删除集合中哪些事实仍属于 EDB 或可仅由**未被删除的幸存事实**一步推导出，以此为种子在本层做半朴素重推导，恢复所有仍有合法接地证明（grounded proof）的事实。
     - 若存在备选路径（如菱形图或双路径环中删掉一条边），仍可达的推导必须保留；
     - 若仅剩自支撑孤立环（与基事实断开），过度删除与重推导必须将其彻底清除，不得残留幽灵事实。
  3. **高层联动**：将本层最终净增/净删增量传播至更高层——特别地，当某低层事实被删除导致高层否定文字 `not p(...)` **重新变为真**时，必须触发高层新事实推导；当聚合输入发生变化时，必须同步更新聚合结果及其下游依赖层。

### 6. 约束与验收标准
- 严禁使用任何第三方库（仅限 Python 3.11+ 标准库）。
- 任意随机插入/删除序列执行过程中，每一步后所有谓词的 `query(pred)` 结果必须与从零全量求值完全一致。
