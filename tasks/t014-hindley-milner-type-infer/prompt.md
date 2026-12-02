# BenchCraft T-014: 零依赖 Hindley-Milner (Algorithm W) 多态类型推导引擎 (`hm_infer.py`)

请仅使用 Python 3.11+ 标准库（禁止任何第三方包），在 `hm_infer.py` 中实现一个针对 S-表达式函数式语言的 **Hindley-Milner (Algorithm W)** 静态类型推导引擎。

## 接口契约 (`hm_infer.py`)

```python
class TypeInferenceError(Exception):
    code: str
    def __init__(self, code: str, message: str = "") -> None: ...

def infer(source: str) -> str: ...
```

### 错误码契约 (`TypeInferenceError.code`)
所有词法、语法、作用域、合一、无限类型与穷尽性错误必须抛出 `TypeInferenceError`，且 `.code` 必须属于以下 5 个枚举值之一：
- `"SYNTAX_ERROR"`：空输入、括号不匹配、多余尾随 token、非法字面量、特殊形式参数数量或结构错误、重复或非法 `match` 分支模式等。
- `"UNBOUND_VAR"`：引用了环境中未定义的变量。
- `"UNIFICATION_MISMATCH"`：无法合一的类型冲突（如 `Int` 与 `Bool`、分支类型不一致、对非函数调用、混用 `Option` 与 `List` 模式等）。
- `"OCCURS_CHECK"`：发生无限类型循环（如 `(fun (x) (x x))`）。
- `"NON_EXHAUSTIVE_MATCH"`：`match` 表达式缺少该 ADT 的必要构造子分支（如 `Option` 缺少 `none` 或 `some`，`List` 缺少 `nil` 或 `cons`）。

## 语言语法与语义规范

### 1. 字面量与词法
- 空白符（空格、制表符、换行）分隔 token；支持 `;` 开头至行尾的单行注释。
- 整数：`42`, `-3`, `0` -> `Int`
- 布尔：`true`, `false` -> `Bool`
- 字符串：双引号包裹 `"hi"`（支持 `\"`, `\\`, `\n`, `\t` 转义） -> `Str`

### 2. 默认内置环境 (Builtins)
| 名称 | 类型方案 |
|---|---|
| `+`, `-`, `*` | `Int -> Int -> Int` |
| `==` | `forall a. a -> a -> Bool` |
| `<` | `Int -> Int -> Bool` |
| `not` | `Bool -> Bool` |
| `pair` | `forall a b. a -> b -> Pair[a, b]` |
| `fst` | `forall a b. Pair[a, b] -> a` |
| `snd` | `forall a b. Pair[a, b] -> b` |
| `nil` | `forall a. List[a]` |
| `cons` | `forall a. a -> List[a] -> List[a]` |
| `none` | `forall a. Option[a]` |
| `some` | `forall a. a -> Option[a]` |

### 3. 核心表达式形式
- **Lambda**：`(fun (x) body)`（同时支持多参数语法糖 `(fun (x y ...) body)`，等价于右嵌套 `(fun (x) (fun (y) ... body))`；参数列表至少包含 1 个标识符，参数名不得重复）。Lambda 绑定的参数必须为**单态（monomorphic）**，严禁在 lambda 体内被多态实例化。
- **函数应用**：
  - 显式应用：`(app f arg)`（严格 2 个子表达式）。
  - 多参数应用语法糖：`(f a1 a2 ...)`（当 `f` 不是特殊形式关键字 `fun`/`app`/`let`/`letrec`/`if`/`match` 且至少有 1 个实参时，左结合等价于 `(((f a1) a2) ...)`）。
- **Let 多态绑定**：`(let (x e1) e2)`
  - 必须严格按 Algorithm W 对 `e1` 的推导结果相对于 `ftv(apply(s1, env))` 进行泛化（`generalize`），再将多态方案绑定到 `x` 推导 `e2`；允许内层 `x` 遮蔽（shadow）外层同名绑定。
- **递归绑定**：`(letrec (f e1) e2)`
  - 为 `f` 分配新鲜类型变量在单态环境下推导 `e1` 并与 `f` 合一，随后对 `f` 的结果类型相对于外层环境 `ftv(apply(s, env))` 泛化，使其在 `e2` 中可作为多态函数使用（如 `fact`, `length`, `map`, `foldl`）。
- **条件分支**：`(if cond then_expr else_expr)`
  - `cond` 必须合一为 `Bool`，`then_expr` 与 `else_expr` 必须合一为同一类型。
- **ADT 模式匹配**：`(match expr branch1 branch2 ...)`
  - 支持两类 ADT 构造子模式（分支顺序任意）：
    - `Option[a]`：`(some x)` 与 `none`
    - `List[a]`：`(cons h t)` 与 `nil`（`h` 与 `t` 必须为不同标识符）
  - 必须执行**穷尽性检查**：仅包含 `some` 缺少 `none`（或反之）、仅包含 `cons` 缺少 `nil`（或反之）必须抛出 `NON_EXHAUSTIVE_MATCH`。
  - 同一 `match` 中混用 `Option` 与 `List` 模式抛出 `UNIFICATION_MISMATCH`；重复同一构造子分支或非法模式抛出 `SYNTAX_ERROR`。
  - 所有分支体必须合一为同一返回类型，且模式变量遮蔽外层同名绑定。

### 4. 规范 α-归一化与输出格式
- 对最终推导出的类型应用完整替换后，按从左到右（中序：函数先左后右、类型构造子参数从左到右）首次出现顺序将所有自由类型变量依次重命名为 `a`, `b`, `c`, ..., `z`（超过 26 个可用 `t0`, `t1`, ...）。
- 函数箭头 `->` **右结合**：`a -> b -> c`（右侧箭头不加括号）。
- **仅当箭头的左侧本身是箭头类型时**才为左侧加括号，例如：`(a -> b) -> List[a] -> List[b]`、`((a -> b) -> c) -> d`。
- 参数化类型构造子格式为 `List[a]`、`Option[a]`、`Pair[a, b]`（逗号后单个空格）。
- 若归一化后包含至少 1 个类型变量，必须添加 `forall <vars>. ` 前缀（例如 `forall a. a -> a`、`forall a b. (a -> b) -> List[a] -> List[b]`）；若无自由类型变量（纯单态类型），**不得**添加 `forall` 前缀（例如 `Int`、`Int -> Int`、`Pair[Int, Bool]`）。
