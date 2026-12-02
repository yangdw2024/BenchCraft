# 零依赖多维资源约束 DAG 工作流调度与断点续跑引擎

## 任务目标

请仅使用 Python 3.11+ 标准库（**零第三方依赖**），实现一个单文件多维资源约束 DAG 工作流调度引擎 `dag_engine.py`，支持拓扑校验、多维资源装箱并发执行、Airflow 风格触发规则、指数退避重试、取消控制、JSON 可序列化幂等断点续跑以及关键路径分析。

---

## 公共 API 与契约

### 1. 异常与状态枚举
- `class CycleError(ValueError)`: 当任务图存在环（含自环）时抛出。
- `class RunState(str, Enum)`:
  - `PENDING = "PENDING"`
  - `RUNNING = "RUNNING"`
  - `SUCCESS = "SUCCESS"`
  - `FAILED = "FAILED"`
  - `SKIPPED = "SKIPPED"`
  - `CANCELLED = "CANCELLED"`

### 2. `TaskSpec` 数据类
```python
@dataclass
class TaskSpec:
    id: str
    deps: list[str] = field(default_factory=list)
    resources: dict[str, int] = field(default_factory=lambda: {"cpu": 1, "mem_mb": 128, "gpu": 0})
    trigger_rule: str = "all_success"   # "all_success" | "one_failed" | "all_done"
    max_retries: int = 0
    backoff_base: float = 0.01
    duration_hint: float = 1.0
```
- 校验规则：`id` 非空、`trigger_rule` 必须在 `{"all_success", "one_failed", "all_done"}` 内、`max_retries >= 0`、`backoff_base >= 0`、`duration_hint >= 0`、所有资源需求值 `>= 0`。非法参数抛出 `ValueError`。

### 3. `DAGScheduler` 类
```python
class DAGScheduler:
    def __init__(
        self,
        tasks: list[TaskSpec],
        capacity: dict[str, int],
        max_parallelism: int = 4,
    ) -> None: ...
```
- 构造期校验：
  - 存在重复 `task.id`、未知依赖 `dep not in task_ids`、`max_parallelism < 1` 或任一资源容量 `< 0` -> 抛出 `ValueError`。
  - 任一任务在任一资源维度上的需求大于 `capacity.get(res, 0)` -> 抛出 `ValueError`。
  - 依赖图存在环（含自依赖） -> 抛出 `CycleError`。

#### `critical_path() -> tuple[float, list[str]]`
- 计算基于 `duration_hint` 的最长加权有向路径，返回 `(total_weight, node_id_list)`。
- 空 DAG 返回 `(0.0, [])`；支持菱形 DAG 与多连通分量（不连通）DAG。
- 若多条路径总权重相同（浮点差 `<= 1e-12`），按节点 ID 列表的字典序取较小者。

#### `run(executor, *, checkpoint=None, stop_after_completed=None, cancel_event=None) -> dict`
- `executor(task_id: str, attempt: int, upstream_outputs: dict[str, Any]) -> Any`：
  - `attempt` 从 `1` 开始递增（首次执行为 `1`，首次重试为 `2`，最多至 `1 + max_retries`）。
  - `upstream_outputs` 仅包含该任务 `deps` 中已 `SUCCESS` 的上游输出映射 `{dep_id: output}`。
  - `executor` 抛出任意异常视为当次尝试失败。
- **并发与多维资源装箱**：
  - 同时受 `max_parallelism` 与 `capacity`（如 `cpu`、`mem_mb`、`gpu` 等全部维度）约束，**绝不超卖**。
  - 多个任务就绪时按 `task.id` 字典序确定性尝试装箱，并发执行可同时放入的任务。
- **触发规则**（当任务所有 `deps` 均进入终态 `{SUCCESS, FAILED, SKIPPED, CANCELLED}` 时判定）：
  - `all_success`（默认）：所有 `deps` 均为 `SUCCESS` 时运行；否则立即标记为 `SKIPPED`。
  - `one_failed`：所有 `deps` 均终态且至少一个为 `FAILED` 时运行；否则标记为 `SKIPPED`。
  - `all_done`：所有 `deps` 均终态时无条件运行（常用于清理/收尾节点）。
- **重试与退避**：
  - 失败且 `attempt <= max_retries` 时，按公式 `backoff_base * (2 ** (attempt - 1))` 计算退避时长并追加记录至 `backoff_log[task_id]`，等待退避后发起下一次尝试；重试耗尽后标记为 `FAILED` 并记录异常文本至 `errors[task_id]`。
- **取消语义（`cancel_event: threading.Event | None`）**：
  - 当 `cancel_event` 被置位后，不再派发新的普通任务，未运行的非 `all_done` 任务标记为 `CANCELLED`；其依赖全部进入终态后的 `all_done` 清理节点仍会执行。
- **幂等断点续跑**：
  - 指定 `stop_after_completed=k`（正整数）时，在本轮 `run()` 完成 `k` 个任务执行后安全暂停，返回 `completed=False` 与 JSON 可序列化的 `checkpoint` 字典。
  - 将 `checkpoint`（或其 `json.loads(json.dumps(checkpoint))` 反序列化副本）传回 `run(..., checkpoint=...)`，引擎必须只执行尚未终态的任务，**严禁重复执行已 `SUCCESS` 的任务**，并正确向下游传递恢复出的 `upstream_outputs`。
- **返回值字典结构**：
  ```python
  {
      "states": dict[str, str],             # task_id -> RunState.value
      "outputs": dict[str, Any],            # task_id -> SUCCESS 任务返回值
      "attempts": dict[str, int],           # task_id -> 实际执行尝试次数（未执行为 0）
      "errors": dict[str, str],             # task_id -> FAILED 任务的最后一次错误信息
      "backoff_log": dict[str, list[float]],# task_id -> 重试退避时长列表
      "peak_usage": dict[str, int],         # 各资源维度峰值及 "parallelism" 峰值
      "completed": bool,                    # 全部任务终态为 True，提前暂停为 False
      "checkpoint": dict[str, Any],         # JSON 可序列化断点快照
  }
  ```

---

## 约束条件

- 仅允许使用 Python 3.11+ 标准库，严禁导入任何第三方库。
- 提交目标文件为 `dag_engine.py`。
