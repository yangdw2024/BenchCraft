# BenchCraft T-007: 嵌套 JSON 点分路径扁平化与无损还原（已饱和示例题）

请仅使用 Python 3.11+ 标准库，在 `flatten.py` 中实现以下两个纯函数：

```python
def flatten_json(data: dict[str, Any], sep: str = ".") -> dict[str, Any]: ...
def unflatten_json(flat: dict[str, Any], sep: str = ".") -> dict[str, Any]: ...
```

## 规格要求
1. `flatten_json` 将任意深度嵌套的 `dict` 和 `list` 展平为单层键值对；列表元素使用十进制整数下标表示（如 `items.0.name`）。
2. 空字典 `{}` 与空列表 `[]` 作为叶子节点保留其空值（例如 `{"meta": {}}` 展平为 `{"meta": {}}`，`{"tags": []}` 展平为 `{"tags": []}`）。
3. 保留原始标量类型（`str`、`int`、`float`、`bool`、`None`），不得把数字或布尔值强转为字符串。
4. `unflatten_json` 将展平后的字典精确还原回嵌套结构；当某路径段为非负整数索引时构建 `list` 并按顺序填入元素。
5. 空输入 `{}` 互转均返回 `{}`；支持自定义 `sep`（如 `"/"`）。
