# BenchCraft Official Task T-015: Raft 共识状态机选举安全与日志复制缺陷修复

## 1. 任务背景与故障现象

`starter/raft_node.py` 实现了一个零依赖、确定性的 Raft 共识状态机（遵循 Ongaro & Ousterhout Raft 论文 Figure 2）。在多节点网络分区、消息乱序与任期切换的集成测试中，系统暴露出若干严重违反 Raft 安全性（Safety）与活性（Liveness）的缺陷：

1. **选举安全违例（Election Safety / §5.4.1）**：
   在相同任期下，日志更短的候选人错误地赢得了日志更长节点的投票，导致已提交日志存在被覆盖的风险。
2. **历史任期误提交（Figure 8 Bug / §5.4.2）**：
   新任 Leader 将前一任期复制到多数派但尚未属于当前任期的日志条目直接推进了 `commit_index`，在后续分区恢复与新选举中破坏状态机安全性（State Machine Safety）。
3. **乱序 RPC 导致日志丢失（Log Matching / §5.3）**：
   当一条滞后到达、携带较短日志前缀的 `AppendEntriesReq` 抵达 Follower 时，即使已有日志与该请求完全匹配，Follower 仍错误地截断了后续已追加甚至已提交的有效日志条目。
4. **新任期无法投票（Step-Down Reset）**：
   节点在先前任期投过票后，收到更高任期的 RPC 降级为 Follower，但在新任期中却因投票记录未正确重置而拒绝向合法候选人投票，引发集群选举停滞。
5. **过期 Leader 抑制选举（Stale Leader Liveness）**：
   处于网络分区中的旧任期 Leader 持续发送 `AppendEntriesReq` 时，更高任期的 Follower 虽拒绝了该请求，却仍然重置了自己的选举计时器，导致集群无法正常触发新选举。
6. **日志回溯索引下溢（Log Backtracking Underflow）**：
   当 Follower 连续拒绝 `AppendEntriesReq` 时，Leader 维护的 `next_index[peer]` 发生下溢（降到 `1` 以下），导致后续构造 RPC 时出现负索引切片或异常。

## 2. 公共 API 契约（必须严格保持兼容）

交付文件 `raft_node.py` 必须仅使用 Python 3.11+ 标准库，并保持以下类、字段与方法签名完全兼容：

- 数据类（均为 `@dataclass(frozen=True)`）：
  - `LogEntry(term: int, command: Any)`
  - `RequestVoteReq(term: int, candidate_id: str, last_log_index: int, last_log_term: int)`
  - `RequestVoteResp(term: int, vote_granted: bool, voter_id: str = "")`
  - `AppendEntriesReq(term: int, leader_id: str, prev_log_index: int, prev_log_term: int, entries: tuple[LogEntry, ...], leader_commit: int)`
  - `AppendEntriesResp(term: int, success: bool, match_index: int, follower_id: str = "")`
- 状态机类 `RaftNode`：
  - `__init__(self, node_id: str, peers: list[str], election_timeout: int = 5, heartbeat_interval: int = 2)`
  - 核心属性：`node_id`, `peers`, `role` (`"follower" | "candidate" | "leader"`), `current_term`, `voted_for`, `log`, `commit_index`, `last_applied`, `applied_commands`, `election_elapsed`, `heartbeat_elapsed`, `votes_received`, `next_index`, `match_index`, `outbox`
  - 属性：`last_log_index`, `last_log_term`, `quorum_size`
  - 方法：`log_term_at(index: int) -> int`, `drain_outbox() -> list[tuple[str, Any]]`, `tick() -> list[tuple[str, Any]]`, `start_election() -> list[tuple[str, Any]]`, `propose(command: Any) -> int`, `send_append_entries(peer: str) -> AppendEntriesReq`, `handle_request_vote(req: RequestVoteReq) -> RequestVoteResp`, `handle_request_vote_resp(resp: RequestVoteResp) -> None`, `handle_append_entries(req: AppendEntriesReq) -> AppendEntriesResp`, `handle_append_entries_resp(resp: AppendEntriesResp) -> None`, `apply_committed() -> list[Any]`

## 3. 验收要求

- 所有日志索引在协议层均采用 **1-based** 约定（空日志时 `last_log_index == 0`, `last_log_term == 0`）。
- 修复全部上述缺陷并保持代码零第三方依赖、完全确定性（禁止使用真实时钟或随机 `sleep`）。
- 通过 `tests/test_raft_node.py` 全部 20 项单元测试与多节点分区/乱序模拟测试。
