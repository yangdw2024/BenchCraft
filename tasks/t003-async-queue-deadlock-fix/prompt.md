# BenchCraft Official Task T-003: 微型异步任务队列并发死锁与内存泄漏修复

## 1. 任务背景
`starter/async_queue.py` 实现了一个支持优先级调度与并发限流的 `AsyncTaskQueue`，但在高并发场景下存在 4 类隐蔽缺陷：
1. **AB-BA 锁死锁**：`run_next()` 与 `drain()` 获取 `_state_lock` 和 `_queue_lock` 的顺序相反，高并发下引发死锁。
2. **同优先级乱序与崩溃**：堆元素 `(priority, (task_id, fn))` 缺少单调序号 tie-breaker，导致同优先级任务不可比较时抛 `TypeError` 且破坏 FIFO 顺序。
3. **句柄与内存泄漏**：任务被 `cancel_task()` 取消或抛出异常时，`_active_tasks` 未在 `finally` 中清理，导致 `active_count` 长期泄漏。
4. **关机状态竞态**：`drain()` 后未拒绝后续 `enqueue()`（应抛出 `QueueClosedError`），重复 `drain()` 需保持幂等。

## 2. 硬性约束
- 保持 `AsyncTaskQueue` 与 `QueueClosedError` 所有公共方法与属性签名兼容。
- **严禁使用 `time.sleep` 规避并发竞态**（CI 包含 AST 静态检查）。
