# BenchCraft T-025: 零依赖规范十六进制 Merkle Patricia Trie (`mpt_trie.py`)

请仅使用 Python 3.11+ 标准库（禁止任何第三方包），在 `mpt_trie.py` 中实现一个**插入顺序无关、删除历史无关的规范十六进制 Merkle Patricia Trie（Canonical Hexary Merkle Patricia Trie）**，支持增量哈希维护以及**存在性（Inclusion）与不存在性（Non-Inclusion）Merkle 证明**生成与独立验证。

## 公开接口契约 (`mpt_trie.py`)

```python
class MerklePatriciaTrie:
    def __init__(self) -> None: ...

    def put(self, key: bytes, value: bytes) -> None: ...

    def get(self, key: bytes) -> bytes | None: ...

    def delete(self, key: bytes) -> bool: ...

    def root_hash(self) -> str: ...

    def prove(self, key: bytes) -> list[bytes]: ...


def verify_proof(
    root_hash: str,
    key: bytes,
    proof: list[bytes],
) -> tuple[bool, bytes | None]: ...
```

## 规范细节

### 1. 键值与半字节（Nibble）编码
- `key` 与 `value` 均必须为 `bytes`（允许空字节串 `b""`；注意 `b""` 是合法的已存在值，与表示不存在的 `None` 严格区分）。
  - `put(key, value)` 若 `key` 或 `value` 非 `bytes`，抛出 `TypeError`。
  - `get(key)`、`delete(key)`、`prove(key)`、`verify_proof(root_hash, key, proof)` 若 `key` 非 `bytes`，抛出 `TypeError`。
- **Nibble 展开规则**：每个字节 `b` 拆分为高 4 位 `(b >> 4)` 和低 4 位 `(b & 0x0F)`，按顺序编码为小写十六进制字符 `"0"`..`"f"`。因此 `key: bytes` 对应的完整 nibble 路径字符串即为 `key.hex()`（长度为 `2 * len(key)`，空键 `b""` 对应 `""`）。
- `put(key, value)`：插入或覆盖 `key` 对应的值。
- `get(key)`：返回 `key` 对应的 `bytes` 值；若不存在返回 `None`。
- `delete(key)`：若 `key` 存在则删除之、执行规范坍缩并返回 `True`；若不存在则保持树不变并返回 `False`。

### 2. 四类规范节点与确定性 JSON + SHA-256 哈希
所有节点均序列化为规范 UTF-8 JSON 字节串：
```python
json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
```
节点的哈希为其序列化字节串的 SHA-256 小写十六进制摘要（64 字符）：`hashlib.sha256(encoded_bytes).hexdigest()`。

四类节点结构与**规范唯一性不变量**如下：

1. **Empty**（仅当整棵树为空时作为根节点出现）：
   ```json
   {"type":"empty"}
   ```
   空树的 `root_hash()` 必须等于 `sha256(b'{"type":"empty"}').hexdigest()`。

2. **Leaf**（当且仅当该子树中恰好包含 1 个键值对时使用）：
   ```json
   {"path":"<hex_nibbles>","type":"leaf","value":"<hex_bytes>"}
   ```
   - `path`：剩余 nibble 路径的小写十六进制字符串（可为 `""`，例如键 `b""` 独存于树中，或作为 Branch 某槽位下最后一个 nibble 已由槽位消耗的叶子）。
   - `value`：`value_bytes.hex()`（小写十六进制字符串，长度为偶数，`b""` 对应 `""`）。

3. **Extension**（当且仅当该子树包含 $\ge 2$ 个键且它们共享非空公共 nibble 前缀时使用）：
   ```json
   {"child":"<64_hex_hash>","path":"<non_empty_hex_nibbles>","type":"extension"}
   ```
   - `path`：非空公共前缀的小写十六进制字符串（`len(path) >= 1`）。
   - `child`：其子节点的 64 字符 SHA-256 哈希。
   - **规范约束**：Extension 的子节点**必须**是 `Branch` 节点（严禁出现 Extension 直接指向 Leaf、Empty 或另一个 Extension）。

4. **Branch**（当且仅当该子树包含 $\ge 2$ 个键且它们的最长公共 nibble 前缀为空时使用）：
   ```json
   {"children":[null,"<64_hex_hash>",...],"type":"branch","value":null}
   ```
   - `children`：长度严格为 16 的列表，索引 `0..15` 对应 nibble `0..f`；空槽为 `null`，非空槽为对应子节点的 64 字符 SHA-256 哈希。
   - `value`：若存在键恰好终止于该 Branch，则为 `value_bytes.hex()`；否则为 `null`。
   - **规范基数不变量**：设非空子槽数为 $c$，是否存在值 $v \in \{0, 1\}$，则任意 Branch 节点必须始终满足 $c + v \ge 2$。

### 3. 删除坍缩与历史无关规范性（核心要求）
上述规范不变量保证了任意有限键值对集合 $S$ 对应**唯一**的规范树形态与 `root_hash()`：
- **插入顺序无关**：以任意排列顺序插入同一批键值对，最终 `root_hash()` 必须完全一致。
- **删除历史无关**：执行 `delete(key)` 后必须沿路径自底向上恢复规范不变量：
  - 若 Branch 删后变为 $c = 0, v = 0$：该子树变为空。
  - 若 Branch 删后变为 $c = 0, v = 1$：坍缩为 `Leaf(path="", value=branch.value)`。
  - 若 Branch 删后变为 $c = 1, v = 0$（设唯一非空子槽为 `idx`，十六进制字符为 `h = f"{idx:x}"`）：
    - 子节点为 `Leaf(path=p, value=val)` $\rightarrow$ 坍缩为 `Leaf(path=h + p, value=val)`；
    - 子节点为 `Extension(path=p, child=gc)` $\rightarrow$ 坍缩为 `Extension(path=h + p, child=gc)`；
    - 子节点为 `Branch(...)` $\rightarrow$ 坍缩为 `Extension(path=h, child=child)`。
  - 若某个 `Extension(path=p_ext, child=...)` 的子节点因坍缩不再是 `Branch`：
    - 若新子节点为 `Leaf(path=p_leaf, value=val)` $\rightarrow$ 合并为 `Leaf(path=p_ext + p_leaf, value=val)`；
    - 若新子节点为 `Extension(path=p_c, child=gc)` $\rightarrow$ 合并为 `Extension(path=p_ext + p_c, child=gc)`。
- **Worked Example**：
  - `put(b"\xab", b"hi")` $\rightarrow$ 根为 `{"path":"ab","type":"leaf","value":"6869"}`。
  - 再 `put(b"\xac", b"yo")` $\rightarrow$ 根为 `Extension(path="a", child=Branch)`，`Branch` 在槽位 `11` (`"b"`) 指向 `Leaf(path="", value="6869")`，在槽位 `12` (`"c"`) 指向 `Leaf(path="", value="796f")`。
  - 再 `delete(b"\xac")` $\rightarrow$ `Branch` 坍缩为 `Leaf(path="b", value="6869")`，再与根 `Extension(path="a")` 合并还原为 `{"path":"ab","type":"leaf","value":"6869"}`，`root_hash()` 精确回到插入 `b"\xac"` 之前的值。

### 4. Merkle 证明生成 (`prove`) 与独立验证 (`verify_proof`)
- `prove(key: bytes) -> list[bytes]`：沿 `key` 的 nibble 路径从根节点向下收集所经每一个节点的规范 JSON 字节串列表（从根到终止节点）。
  - 空树时返回 `[b'{"type":"empty"}']`。
  - 键存在时：路径终止于匹配的 `Leaf` 或携带非空 `value` 的 `Branch`。
  - 键不存在时：路径终止于足以证明不存在的节点——空树 `Empty`、剩余路径不匹配的 `Leaf`、前缀不匹配的 `Extension`、对应槽位为 `null` 的 `Branch`，或剩余路径为空但 `value` 为 `null` 的 `Branch`。
  - 返回的 `list[bytes]` 必须独立于树后续的修改。
- `verify_proof(root_hash: str, key: bytes, proof: list[bytes]) -> tuple[bool, bytes | None]`：
  - 若证明合法且证明 `key` 存在：返回 `(True, value_bytes)`。
  - 若证明合法且证明 `key` 不存在：返回 `(True, None)`。
  - 若证明不合法（`root_hash` 非 64 位小写十六进制、`proof` 为空、任意节点字节非合法规范 JSON 或结构违反规范不变量、哈希链与 `root_hash` 或父节点引用不匹配、Extension 后非 Branch、路径未终止即截断、或在终止节点后附带多余节点）：**必须返回 `(False, None)`**，不得因篡改证明字节而抛出未捕获异常。

### 5. 性能与约束
- **增量哈希**：节点哈希与序列化字节应在节点上按路径增量更新/缓存，避免每次 `put` / `delete` 重算整棵树。
- 严禁使用任何第三方库（仅限 Python 3.11+ 标准库）。
