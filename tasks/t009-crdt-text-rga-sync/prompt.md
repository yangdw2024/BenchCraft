# BenchCraft T-009: 零依赖分布式协同文本 CRDT (`RGAText`)

请仅使用 Python 3.11+ 标准库，在 `rga_crdt.py` 中实现基于 RGA（Replicated Growable Array）算法的多副本协同文本 CRDT `RGAText`。

## 接口契约 (`rga_crdt.py`)

```python
class RGAText:
    def __init__(self, site_id: str) -> None: ...
    def local_insert(self, index: int, char: str) -> dict[str, Any]: ...
    def local_delete(self, index: int) -> dict[str, Any]: ...
    def apply_op(self, op: dict[str, Any]) -> bool: ...
    def text(self) -> str: ...
    def export_ops(self) -> list[dict[str, Any]]: ...
```

## 必须满足的语义与边界条件

1. **节点 ID 与操作格式**：
   - 每个字符节点拥有全局唯一 ID `(clock: int, site_id: str)`，虚拟头节点 `HEAD = (0, "")`。
   - `local_insert(index, char)`：
     - `char` 必须是长度为 1 的字符串（否则抛 `ValueError`）；`index` 须在 `[0, len(self.text())]`（否则抛 `IndexError`）。
     - 递增本地 Lamport 时钟 `self.clock += 1`，创建并应用插入操作，返回可序列化 dict：
       `{"type": "insert", "id": [clock, site_id], "after": [parent_clock, parent_site_id], "char": char}`。
   - `local_delete(index)`：
     - `index` 须在 `[0, len(self.text()) - 1]`（否则抛 `IndexError`），按可见字符下标找到对应节点并标记墓碑，返回：
       `{"type": "delete", "target": [target_clock, target_site_id]}`。
2. **RGA 并发插入确定性排序**：
   - 若多个节点以同一个 `after` 为父节点并发插入，则直接跟在 `after` 之后的兄弟节点按 `id = (clock, site_id)` **降序**排列（即 `(clock, site_id)` 更大的排在更靠前位置，保证经典 RGA 强最终一致性：两个节点在同一点各自连续输入单词不会互相交错打碎，且任意投递顺序下所有副本 `text()` 100% 一致）。
   - 注意：向后扫描跳过已有更大 ID 兄弟节点时，也必须跳过属于那些更大 ID 节点的子树（等价于在节点线性表中，从 `after` 后一位开始向右扫描，遇到 `node.id < new_id` 即停下插入）。
3. **乱序因果缓冲与幂等性 (`apply_op`)**：
   - 收到 `insert` 时若 `after` 节点尚未存在，必须将其放入待决缓冲区并返回 `False`；一旦其父节点到达，必须自动级联冲刷所有满足因果依赖的缓冲操作。
   - 收到 `delete` 时若 `target` 节点尚未到达，同样放入待决缓冲区并返回 `False`；当 `target` 到达时立即生效标记为墓碑。
   - 重复收到同一 `id` 的 `insert` 或已删除节点的 `delete` 必须幂等（不重复插入、不报错，返回 `False`）。
   - 收到远端 `insert` 时更新本地 Lamport 时钟：`self.clock = max(self.clock, op_clock)`。
4. **`export_ops()`**：返回当前副本已知的全部因果有序操作列表（可用于冷启动新副本，使新副本 `apply_op` 后与原副本完全一致）。
