# BenchCraft T-013: 零依赖 MVCC B+Tree 存储引擎与 WAL 崩溃恢复 (`MVCCBPlusTree`)

请仅使用 Python 3.11+ 标准库（禁止任何第三方包），在 `mvcc_btree.py` 中实现一个支持 **B+Tree 平衡索引**、**多版本并发控制（MVCC 快照隔离）** 与 **二进制 CRC32 预写日志（WAL）崩溃恢复** 的嵌入式 KV 存储引擎。

## 接口契约 (`mvcc_btree.py`)

```python
from pathlib import Path
from typing import Any

class ConflictError(Exception):
    """Raised when commit violates First-Committer-Wins snapshot isolation."""

class MVCCBPlusTree:
    def __init__(self, wal_path: str | Path | None = None, order: int = 4) -> None: ...
    def begin(self) -> int: ...
    def get(self, tx_id: int, key: str) -> Any | None: ...
    def put(self, tx_id: int, key: str, value: Any) -> None: ...
    def delete(self, tx_id: int, key: str) -> None: ...
    def range_scan(self, tx_id: int, lo: str, hi: str) -> list[tuple[str, Any]]: ...
    def commit(self, tx_id: int) -> int: ...
    def abort(self, tx_id: int) -> None: ...
    def debug_invariants(self) -> dict[str, Any]: ...
```

## 必须满足的语义与不变量

### 1. 底层 B+Tree（阶数 `order >= 3`）
- `order < 3` 时 `__init__` 必须抛出 `ValueError`。
- **阶数与容量约束**：
  - 每个节点最多包含 `order - 1` 个键（内部节点最多 `order` 个子节点）。
  - 非根叶节点最少包含 `ceil(order / 2) - 1` 个键；非根内部节点最少包含 `ceil(order / 2)` 个子节点（即 `ceil(order / 2) - 1` 个键）。
  - 所有叶节点深度必须完全一致，并通过 `next` 指针组成按 key 严格升序排列的链表。
- **插入分裂与删除重平衡**：
  - 插入超出 `order - 1` 键时必须执行标准节点分裂并向上传播分裂键；根节点分裂时树高加 1。
  - 删除导致非根节点下溢时，必须优先尝试向左/右兄弟节点**借用（borrow）**；若兄弟节点均处于最小键数，则执行**合并（merge）**并向上递归调整；若内部根节点仅剩 1 个子节点，则收缩树高。
- **`debug_invariants() -> dict`**：
  - 必须遍历整棵 B+Tree 并主动验证全部结构不变量（树高一致、键值有序、节点容量上下限、内部路由键与子树区间关系、叶链表完整性与有序性；若违反任意不变量则抛 `AssertionError`）。
  - 返回 `{"height": int, "leaf_count": int, "sorted_keys": list[str]}`，其中：
    - `height` 为树高（单个根叶节点时 `height == 1`）；
    - `leaf_count` 为叶节点总数；
    - `sorted_keys` 为沿叶链表依次收集到的所有键列表。

### 2. 快照隔离（MVCC）与 First-Committer-Wins
- **`begin() -> int`**：
  - 开启新事务，分配全局单调递增的正整数 `tx_id`，捕获当前最新已提交时间戳作为 `snapshot_ts`（初始为 `0`）。
- **事务有效性检查**：
  - 对未知、已提交或已回滚的 `tx_id` 调用 `get`/`put`/`delete`/`range_scan`/`commit`/`abort` 必须抛出 `ValueError`。
  - `key` 必须为 `str`（否则抛 `TypeError`）。
- **`get(tx_id, key) -> Any | None`**：
  - **读己之写**：若 `key` 存在于当前事务的本地写集中，删除墓碑返回 `None`，写入则返回最新写入值。
  - **快照读**：否则在 B+Tree 中查找 `key` 在 `commit_ts <= tx.snapshot_ts` 下的最新版本；若无可见版本或最新版本为删除墓碑则返回 `None`。
- **`put(tx_id, key, value)` / `delete(tx_id, key)`**：
  - 仅写入当前事务的本地写集，在 `commit` 前对其他事务完全不可见，也不修改底层 B+Tree 或 WAL。
- **`range_scan(tx_id, lo, hi) -> list[tuple[str, Any]]`**：
  - 闭区间 `[lo, hi]`（若 `lo > hi` 返回 `[]`）。
  - 必须利用 B+Tree 叶链表从 `lo` 所在叶节点起顺序扫描，读取 `tx.snapshot_ts` 下的可见版本并合并当前事务未提交写集（包含本地新增/更新、隐藏本地删除与快照墓碑），按 `key` 升序返回 `[(key, value), ...]`。
  - 严禁出现幻读（其他事务在 `tx.snapshot_ts` 之后提交的新增键不得出现在 `tx` 的扫描结果中）。
- **`commit(tx_id) -> int`**：
  - **First-Committer-Wins 冲突检测**：若当前事务写集中的**任意键**曾被其他事务在 `other_commit_ts > tx.snapshot_ts` 提交过（无论 `put` 还是 `delete`），必须立即中止该事务（从活跃事务表移除、不修改 B+Tree 与 WAL），并抛出 `ConflictError`。
  - 若写集为空（只读事务），直接结束事务并返回当前最新 `commit_ts`（不写 WAL）。
  - 若写集非空且无冲突：分配 `commit_ts = current_ts + 1`，先将提交帧持久化写入 WAL（若配置了 `wal_path`），再将版本应用到 B+Tree，关闭事务并返回 `commit_ts`。
- **墓碑物理回收（GC）**：
  - 当已提交的删除墓碑不再被任何活跃事务的 `snapshot_ts` 所需要时（即所有活跃事务的 `snapshot_ts >= tombstone_ts`，或无活跃事务），引擎必须将该键从 B+Tree 中**物理删除**（从而触发借用/合并重平衡），同时保留该键的最新提交时间戳用于后续并发事务的 First-Committer-Wins 冲突检测。
- **`abort(tx_id) -> None`**：
  - 丢弃本地写集并结束事务，不影响已提交状态或其他事务，并触发可回收墓碑的物理清理。

### 3. 二进制 CRC32 预写日志（WAL）与崩溃恢复
- 若构造时传入 `wal_path`：
  - 每次非空事务提交时，向 `wal_path` 追加一帧：
    - `payload`：UTF-8 编码的 JSON 字节流（包含 `commit_ts` 及该事务的有序写操作列表，值须为 JSON 可序列化类型）。
    - 帧格式：`struct.pack(">II", len(payload), zlib.crc32(payload) & 0xFFFFFFFF) + payload`，写入后必须 `flush()`。
  - 重新打开 `MVCCBPlusTree(wal_path=..., order=...)` 时：
    - 从文件头顺序校验并重放全部有效提交帧，恢复所有已提交键值对及最新 `commit_ts`。
    - 若遇到**不完整的尾部截断帧**、**CRC32 校验失败（位翻转损坏）**或非法 JSON 载荷，必须**优雅停止重放**，保留该损坏帧之前的所有已提交数据，绝不崩溃抛异常。
