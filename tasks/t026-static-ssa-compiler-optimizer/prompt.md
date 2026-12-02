# BenchCraft T-026: 零依赖最小 SSA 构造、SCCP 与 DCE 编译器优化器 (`ssa_opt.py`)

请仅使用 Python 3.11+ 标准库（禁止任何第三方包），在 `ssa_opt.py` 中实现一个完整的**静态单赋值（SSA）编译器中端与解释器**：包含支配树与支配边界分析、最小 $\phi$ 节点 SSA 构造、**稀疏条件常量传播（Wegman-Zadeck SCCP）**、**死代码消除（DCE）**以及支持并行 $\phi$ 语义的 CFG 解释器。

## 公开接口契约 (`ssa_opt.py`)

```python
def compute_dominators(cfg: dict) -> dict[str, set[str]]: ...

def compute_idom(cfg: dict) -> dict[str, str | None]: ...

def compute_dominance_frontiers(cfg: dict) -> dict[str, set[str]]: ...

def to_ssa(cfg: dict) -> dict: ...

def optimize_ssa(ssa_cfg: dict) -> dict: ...

def interpret(cfg: dict, env: dict[str, int], max_steps: int = 10000) -> int: ...
```

## IR 数据格式规范

一个 CFG 表示为普通 Python `dict`：

```python
{
    "entry": "B0",
    "params": ["x", "y"],
    "blocks": {
        "B0": {
            "instrs": [
                ["const", "a", 1],
                ["copy", "b", "x"],
                ["binop", "c", "add", "a", "b"],
            ],
            "term": ["br", "c", "B1", "B2"],
        },
        "B1": {
            "instrs": [["phi", "r", {"B0": "a", "B2": "c"}]],
            "term": ["ret", "r"],
        },
        ...
    },
}
```

### 指令集 (`instrs`)
每条指令为一个列表：
1. `["const", dst, int_val]`：将整数常量 `int_val`（`int`）赋给 `dst`。
2. `["copy", dst, src]`：将变量 `src` 的值复制给 `dst`。
3. `["binop", dst, op, a, b]`：对变量 `a` 与 `b` 执行二元运算并将整数结果赋给 `dst`，`op` 支持以下 10 种：
   - 算术：`"add"` (`a + b`)、`"sub"` (`a - b`)、`"mul"` (`a * b`)、`"div"`（Python 整数地板除 `a // b`）、`"mod"`（Python 取模 `a % b`）。当 `b == 0` 时，解释执行抛出 `ZeroDivisionError`。
   - 比较（真返回 `1`，假返回 `0`）：`"eq"` (`1 if a == b else 0`)、`"lt"` (`1 if a < b else 0`)、`"gt"` (`1 if a > b else 0`)。
   - 逻辑（非零视为真、`0` 视为假，返回 `1` 或 `0`）：`"and"` (`1 if (a != 0 and b != 0) else 0`)、`"or"` (`1 if (a != 0 or b != 0) else 0`)。
4. `["phi", dst, incoming_map]`：
   - `incoming_map` 为 `dict[str, str]`，映射 `{pred_block_label: var_name}`。
   - 基本块内所有 `phi` 指令必须位于 `instrs` 最前端（全部出现在任何非 `phi` 指令之前）。
   - **并行赋值语义**：从前驱块 `P` 跳转进入块 `B` 时，块 `B` 中所有 `phi` 指令**同时**读取各自 `incoming_map[P]` 在当前环境中的旧值，再**同时**写入各自的 `dst`（从而正确支持循环内 `a, b = b, a` 互换等 $\phi$ 环）。

### 终结符 (`term`)
每个基本块恰好包含一个终结符：
1. `["jmp", target_bb]`：无条件跳转至 `target_bb`。
2. `["br", cond_var, true_bb, false_bb]`：若 `env[cond_var] != 0` 跳转至 `true_bb`，否则跳转至 `false_bb`。
3. `["ret", ret_var]`：结束执行并返回 `int(env[ret_var])`。

---

## 各函数语义与验收要求

### 1. 支配分析 (`compute_dominators`, `compute_idom`, `compute_dominance_frontiers`)
- 仅分析从 `cfg["entry"]` **可达**的基本块（自动忽略不可达死块）。
- `compute_dominators(cfg)`：返回 `dict[str, set[str]]`，`dom[b]` 为支配 `b` 的所有可达基本块集合（包含 `b` 自身）。
- `compute_idom(cfg)`：返回 `dict[str, str | None]`，入口块映射为 `None`，其余每个可达块映射到其唯一直接支配节点（Immediate Dominator）。
- `compute_dominance_frontiers(cfg)`：返回 `dict[str, set[str]]`，`df[b]` 严格遵循形式化定义：
  $$y \in DF(b) \iff (\exists p \in \text{Pred}(y),\ b \in \text{Dom}(p)) \land (b \notin \text{Dom}(y) \setminus \{y\})$$
  - 特别注意：包含循环头自边、入口块自环（`entry -> entry` 时 `entry in df[entry]`）以及不可约（Irreducible）双入口环 CFG 均必须精确计算。

### 2. 最小 SSA 构造 (`to_ssa`)
- **不得修改调用方传入的 `cfg`**，必须返回全新的 CFG `dict`。
- 首先清除所有从 `entry` 不可达的基本块。
- 若入口块 `cfg["entry"]` 存在来自可达块的入边（例如入口自环），则插入一个全新的前置空入口块（不与现有块名冲突，终结符为 `["jmp", old_entry]`）作为新 `entry`，以确保原入口块上的 $\phi$ 节点对初始入口与回边均有合法前驱标签。
- 保留 `params` 列表中的参数名作为入口初始定义（使 `interpret(to_ssa(cfg), env)` 可直接使用相同参数字典调用）。
- 采用 **Pruned Minimal SSA**：结合活跃变量分析（`live_in`）与迭代支配边界 $DF^+(\text{Defs}(v))$，仅在属于 $DF^+(\text{Defs}(v))$ 且变量在块入口活跃的汇合点插入 $\phi$ 节点；严禁在不属于 $DF^+$ 的块中滥插多余 $\phi$ 节点。
- 沿支配树前序遍历完成变量重命名，每个指令定义获得全局唯一的 SSA 名称（如 `v_0`, `v_1`, ... 且绝不与 `params` 或已有变量名冲突），并同步更新所有指令操作数、终结符与后继块 $\phi$ 映射。
- 输出必须严格满足全部 SSA 结构不变量：
  1. 无不可达块；
  2. 所有 `phi` 位于所在块 `instrs` 最前端；
  3. 静态单赋值（每个变量在全图 `params` 与所有 `dst` 中至多定义一次）；
  4. 每个 `phi` 的 `incoming` 键集合恰好等于该块的可达前驱集合，且每个前驱 `p` 对应的变量定义支配 `p`；
  5. 每个非 `phi` 指令及终结符使用的变量均被定义，且其定义严格支配使用点（位于严格支配块，或位于同块更早位置）。

### 3. 稀疏条件常量传播与死代码消除 (`optimize_ssa`)
- **不得修改调用方传入的 `ssa_cfg`**，返回优化后的新 SSA CFG `dict`（且同样必须满足全部 SSA 结构不变量）。
- **Wegman-Zadeck SCCP**：
  - 格值：$\top$（未定/未达） $\rightarrow$ `Const(int)` $\rightarrow$ $\bot$（过定义/非常量）。所有 `params` 初始为 $\bot$，其余 SSA 变量初始为 $\top$。
  - 仅沿着已标记为**可执行**的 CFG 边传播数据流：
    - `phi` 节点**仅对当前已标记为可执行的入边**执行格交汇（meet），忽略不可达分支边（因此当死分支引用参数 $\bot$ 而活分支提供常量时，汇合 `phi` 必须成功折叠为常量！）。
    - `br` 终结符若条件格值为 `Const(c)`，仅将对应目标边标记为可执行；若为 $\bot$，将两条边均标记为可执行；若为 $\top$，暂不标记。
    - 常量折叠 `div` / `mod` 时若除数为 `0`，**不得抛出异常**，应将其结果视为 $\bot$（保持安全，避免死分支中潜在除零导致编译器崩溃）。
  - 到达不动点后重写 CFG：
    - 删除所有不可执行的基本块；
    - 将常量条件的 `br` 改写为 `["jmp", target]`；
    - 从剩余 `phi` 中剔除不可执行前驱；已折叠为常量的 `phi` / `binop` / `copy` 替换为 `["const", dst, c]`（并保证所有剩余 `phi` 仍位于块最前端）；仅剩单个前驱的 `phi` 可化简为 `["copy", dst, src]`。
- **死代码消除（DCE）**：
  - 基于 SSA 定义-使用链执行反向标记-清除（Mark-and-Sweep）：以所有可达块的 `ret` 与 `br` 终结符所使用的变量为根，沿定义链反向标记所有依赖指令与 `phi`；清除所有未被标记的死指令与死 $\phi$ 节点（包括循环内自更新但结果从未被使用的死 $\phi$ 环！）。

### 4. 解释器 (`interpret`)
- 同时支持非 SSA 与 SSA 形态的 CFG，**不得修改调用方传入的 `env`**。
- 按块执行：块入口并行求值全部 `phi`，顺序执行非 `phi` 指令，再执行终结符。
- 每执行一条指令（含每条 `phi`）或终结符记 1 步；若步数超过 `max_steps`，抛出 `RuntimeError`。
- 严禁使用任何第三方库（仅限 Python 3.11+ 标准库）。
