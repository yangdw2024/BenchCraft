# BenchCraft Official Task T-001: 零依赖 GFM 子集 Markdown 解析器

## 1. 任务目标与环境约束
- 仅使用 **Python 3.11+ 标准库**（**严禁**导入任何第三方包），在 `md_parser.py` 中导出函数：
  ```python
  def render_markdown(text: str) -> str:
      ...
  ```
- 空输入或纯空白输入返回 `""`。

## 2. 必须支持的 GFM 子集语法
1. **块级元素**：
   - **ATX 标题**：`# H1` ~ `###### H6` -> `<h1>...</h1>` ~ `<h6>...</h6>`
   - **段落与分割线**：连续非空行合并为 `<p>...</p>`；`---` / `***` -> `<hr />`
   - **多层嵌套引用块**：支持 `>` 与 `>>` / `>>>` 至少 3 层递归 `<blockquote>`
   - **嵌套有序/无序列表**：`- ` / `* ` -> `<ul><li>...</li></ul>`；`1. ` -> `<ol><li>...</li></ol>`；支持缩进嵌套子列表
   - **围栏代码块**：```` ```lang ... ``` ```` -> `<pre><code class="language-lang">...</code></pre>`（无语言则为 `<pre><code>...</code></pre>`）；内部 `<`, `>`, `&` 必须转义；遇到文件末尾未闭合围栏时优雅闭合而不吞掉后续解析崩溃
   - **GFM 表格**：支持表头分隔行 `| :--- | :---: | ---: |`，输出 `<table><thead><tr>...</tr></thead><tbody>...</tbody></table>`，并在 `<th>`/`<td>` 设置 `style="text-align:left|center|right"`
2. **行内元素、转义与安全约束**：
   - `**bold**` (`<strong>`)、`*italic*` (`<em>`)、`~~strike~~` (`<del>`)
   - 行内代码：支持单反引号 `` `code` `` 与多反引号定界 `` `` `x < y` `` ``（内部 HTML 转义）
   - 反斜杠转义：如 `\*literal\*`、`\`not code\`` 不得触发样式标签
   - **安全清洗**：链接 `[label](url)` 仅放行 `http://`, `https://`, `mailto:`, `#`, `/` 或相对路径；**严禁输出 `javascript:`、`data:`、`vbscript:`** 危险协议
   - **ReDoS 防护**：面对 `10,000` 字符未闭合星号或反引号畸形输入，单次渲染耗时必须 `< 150ms`
