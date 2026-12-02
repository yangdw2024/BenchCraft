# BenchCraft Official Task T-016: HTTP/2 二进制分帧状态机与 HPACK 编解码协议缺陷修复

## 1. 任务背景与故障现象

`starter/h2_codec.py` 实现了一个零第三方依赖的 HTTP/2（RFC 7540）二进制分帧解析器与 HPACK（RFC 7541）头部压缩编解码器。在互操作与边界模糊测试中，发现了 5 类严重违反 RFC 规范的协议缺陷：

1. **动态表体积计算缺失固定开销（RFC 7541 §4.1）**：
   动态表条目大小未计入规范要求的 32 字节固定开销，导致动态表淘汰边界与标准客户端/服务端不一致，在多轮请求后引发索引错位。
2. **多字节前缀整数解码失真（RFC 7541 §5.1）**：
   当编码整数需要多个延续字节（例如 1337、65535 等大于等于 `2^N - 1 + 128` 的值）时，`decode_int` 解码出错误数值，导致大长度字符串或大表尺寸更新损坏。
3. **动态表尺寸更新越界与淘汰顺序错误（RFC 7541 §4.4 / §6.3）**：
   收到超过 `max_allowed_table_size` 的动态表尺寸更新指令（`001xxxxx`）时未拒绝并抛出 `COMPRESSION_ERROR`；且表满淘汰时错误地丢弃了最新条目而非最旧条目（应为 FIFO 淘汰）。
4. **流量控制窗口非法增量与溢出未拦截（RFC 7540 §6.9）**：
   收到增量为 `0` 的 `WINDOW_UPDATE` 帧时未抛出 `PROTOCOL_ERROR`；收到使连接级或流级窗口超过 `2^31 - 1` 的增量时未抛出 `FLOW_CONTROL_ERROR`。
5. **头部块分片穿插未拒绝（RFC 7540 §6.2 / §6.10）**：
   在收到未设置 `END_HEADERS` 标志的 `HEADERS` 帧后、完整头部块尚未结束前，连接错误地允许了其他帧类型（如 `DATA`、`PING`、`HEADERS`）或不同 `stream_id` 的 `CONTINUATION` 帧穿插进入，而未抛出 `PROTOCOL_ERROR`。

## 2. 公共 API 契约（必须严格保持兼容）

交付文件 `h2_codec.py` 必须仅使用 Python 3.11+ 标准库，并保持以下导出符号与方法签名完全兼容：

- 异常类：`H2ProtocolError(Exception)`，具有属性 `.code`（取值集合：`{"PROTOCOL_ERROR", "FLOW_CONTROL_ERROR", "COMPRESSION_ERROR", "FRAME_SIZE_ERROR"}`）与 `.message`。
- 常量：`FRAME_DATA`, `FRAME_HEADERS`, `FRAME_SETTINGS`, `FRAME_PING`, `FRAME_WINDOW_UPDATE`, `FRAME_CONTINUATION`, `FLAG_END_STREAM`, `FLAG_END_HEADERS`, `MAX_FLOW_WINDOW`。
- 数据类与编解码函数：
  - `H2Frame(frame_type: int, flags: int, stream_id: int, payload: bytes)`
  - `encode_frame(frame: H2Frame) -> bytes`
  - `decode_frame(data: bytes, offset: int = 0, max_frame_size: int = 16384) -> tuple[H2Frame, int]`
- `HPACKCodec(max_table_size: int = 4096, max_allowed_table_size: int = 4096)`：
  - 属性：`STATIC_TABLE`, `dynamic_table`, `dynamic_table_size`, `max_table_size`, `max_allowed_table_size`
  - 方法：`entry_size(name: str, value: str) -> int`, `encode_int(value: int, prefix_bits: int, first_byte_mask: int = 0) -> bytes`, `decode_int(data: bytes, offset: int, prefix_bits: int) -> tuple[int, int]`, `encode_string(value: str) -> bytes`, `decode_string(data: bytes, offset: int) -> tuple[str, int]`, `add_dynamic(name: str, value: str) -> None`, `set_max_table_size(new_size: int) -> None`, `encode(headers: list[tuple[str, str]], never_index: set[str] | None = None) -> bytes`, `decode(block: bytes) -> list[tuple[str, str]]`
- `H2Connection(max_frame_size: int = 16384, max_header_table_size: int = 4096, initial_window_size: int = 65535)`：
  - 属性：`max_frame_size`, `conn_window`, `stream_windows`, `decoder`, `encoder`, `streams`
  - 方法：`feed(data: bytes) -> list[dict[str, Any]]`

## 3. 验收要求

- 修复全部 5 类 RFC 7540/7541 缺陷，保持零第三方依赖。
- 通过 `tests/test_h2_codec.py` 全部 20 项测试。
