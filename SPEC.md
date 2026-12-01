# BenchCraft 产品与技术规格说明书 (`SPEC.md`)

> 版本：`v1.0` | 状态：待确认基线 | 架构模式：`Git-as-a-Database`

---

## 1. 项目定位与架构铁律 (Architecture Iron Laws)

BenchCraft 是一个**零成本、全自动、GitHub-Native 的社区双榜 AI 模型实战评测平台**。任何后续架构演进、脚本开发与前端实现必须无条件遵守以下三条架构铁律：

1. **全链路零服务器费用（Zero-Cost Guarantee: \$0 / month）**
   - 运行基础设施严格限定为：**GitHub Repository + GitHub Actions（免费额度） + GitHub Pages（静态托管）**。
   - **严禁**引入任何自建后端 API 服务器（Node/FastAPI/Go 等常驻进程）、云数据库（PostgreSQL/MongoDB/Supabase 等）、对象存储服务或付费第三方 SaaS。
2. **Git-as-a-Database（仓库即唯一事实源）**
   - 所有模型注册信息、考题卡带、社区交卷记录及模型产物源码均以纯文本 YAML / Markdown / 源码文件存储在 Git 仓库中，具备完整审计轨迹与可复现性。
   - 交卷采用**一测一目录**（`submissions/<task_id>/<sub_id>/`）隔离策略，确保社区高并发提交 PR 时**零合并冲突**。
3. **确定性离线编译与纯静态产出（Deterministic Build & Static Output）**
   - 前端不具备任何运行时计算或远程动态接口依赖。
   - 所有页面展示数据必须由 `scripts/ranking_engine.py` 离线确定性计算，输出至 `web/src/data/leaderboard.json` 及导出产物目录 `web/public/artifacts/`，再由前端编译为纯静态站点发布至 GitHub Pages。

### 1.1 目标仓库目录拓扑

```text
BenchCraft/
├── SPEC.md                              # 本规格说明书
├── AGENTS.md                            # Agent 协作规范与防偷懒红线
├── ACCEPTANCE_CRITERIA.md               # 分阶段可机器验证验收清单
├── README.md                            # 项目总览与本地/CI 运行指南（Batch 4）
├── requirements.txt                     # 仅 PyYAML, pytest, pytest-json-report
├── models/
│   └── registry.yaml                    # 模型元数据唯一注册表
├── tasks/                               # 考题卡带库（官方 + 社区贡献）
│   └── <task_id>/                       # 如 t001-mini-markdown-zero-dep
│       ├── task.yaml                    # 考题元数据、自动测试命令与 Rubric 量表
│       ├── prompt.md                    # 标准化专业提示词（支持前端一键复制）
│       ├── starter/                     # 可选：初始代码骨架
│       └── tests/                       # 自动化验收测试套件（CI 锁定只读，防作弊）
├── submissions/                         # 社区实测交卷区（一测一目录）
│   └── <task_id>/
│       └── <sub_id>/                    # YYYY-MM-DD-<model_id>-<tester>[-n]
│           ├── submission.yaml          # 成绩、执行赛道、成本与对考题的公开打分
│           └── artifact/                # 模型生成的完整源码或可运行单文件
├── scripts/
│   ├── schema.py                        # YAML Schema 与跨文件引用完整性校验器
│   ├── verify_pr.py                     # PR 准入校验（Schema + 防篡改 + 断网沙箱 + 锁分）
│   ├── ranking_engine.py                # 双榜/贡献榜评分引擎 & Artifact 导出器
│   └── e2e_check.py                     # 静态产物构建与端到端巡检脚本（Batch 4）
├── tests/                               # BenchCraft 平台自身引擎与校验器的单元测试
├── web/                                 # 纯静态前端（Vite + React + TS + Tailwind + Recharts）
│   ├── public/
│   │   └── artifacts/                   # 由 ranking_engine.py 自动复制导出的可读/可预览产物
│   └── src/
│       ├── data/
│       │   └── leaderboard.json         # 由 ranking_engine.py 自动生成的聚合数据
│       ├── types/
│       │   └── leaderboard.ts           # 与 leaderboard.json 严格对齐的 TS 类型
│       └── ...
└── .github/
    ├── ISSUE_TEMPLATE/
    │   ├── submit-result.yml            # 零代码门槛表单：提交实测结果
    │   └── new-task.yml                 # 零代码门槛表单：贡献新考题
    └── workflows/
        ├── pr-verify.yml                # 每次 PR 自动触发沙箱判卷并回写/评论打分
        └── build-deploy.yml             # 合入 main + 每日定时重算榜单并部署 GitHub Pages
```

> **关于根目录现有原型文件**：当前仓库根目录的 `benchcraft_v1_0.html`、`folder.txt`、`models_registry.yaml`、`tasks-id.yaml`、`submissions_task-id.yaml` 为前期视觉与 Schema 原型文件，本阶段保持不动；将在后续 Batch 1 / Batch 2 / Batch 4 中完成正式迁移或归档清理，避免与 `models/`、`tasks/`、`submissions/` 正式目录混淆。

---

## 2. 核心业务模块 (Core Business Modules)

平台前端包含五大核心业务视图，共享同一份 `leaderboard.json` 静态数据源：

### 2.1 模块 A：模型天梯榜 (Model Leaderboard)
- **严格分赛道隔离**：`1-shot`（单轮直出）、`multi-turn`（多轮对话）、`agentic`（工具链 Agent）三条赛道独立计算 Elo 与排名区间，**绝不跨赛道混排**。
- **真实分类筛选**：支持 `overall`（全部认证题）、`core-algorithm`、`frontend-ui`、`bugfix`、`port`、`fullstack`。**所有分类 Elo 必须由 `ranking_engine.py` 基于该类别真实提交子集离线重算得出，严禁前端通过偏移量（如 `categoryOffset`）伪造分数。**
- **多维过滤与排序**：
  - 权重开放度：`All` / `Open weights`（仅看开源权重模型）。
  - 布尔开关：`隐藏研究预览版 (research_preview)`、`隐藏样本不足 (provisional, tasks_covered < 5)`。
  - 表头双向排序：`Rank / Elo`、`Rank Range`、`Model Name`、`Samples`、`Released`、`Avg Cost / Task`。
- **Scientific Table 视觉规范**：
  - 所有数字列启用 `tabular-nums` 等宽对齐。
  - 横向 Elo 色条叠加 **95% 置信区间误差棒（Whisker）**（深色条内部段使用高对比浅色细线，外部段使用深色细线）。
  - 展示 90% Bootstrap 排名区间（`rank_min - rank_max`）。
  - 点击任意模型行可就地展开认证考题明细（单测通过率、Rubric 均值、综合分），并提供**直达 Artifact Arena 对比**的快捷跳转。
- **帕累托性价比可视化（Recharts）**：提供 **Weighted Elo vs Avg Cost / Task 散点图**（区分开源权重与闭源模型图例，支持悬停查看模型名、Elo、样本数与单题成本）。

### 2.2 模块 B：神题精选榜 (Task Benchmark Packs)
- **四级考题生命周期状态机**：
  1. `sandbox`（沙盒池）：新提交考题默认进入 `sandbox`，不计入模型总榜 Elo。
  2. `verified`（认证池）：当且仅当满足 `models_tested >= 3`、`tester_count >= 3` 且 `quality_score >= 4.0` 时，引擎自动推荐晋升为 `verified`，计入模型总榜。
  3. `core`（镇站题）：由维护者从优质 `verified` 题中晋升，模型 Elo 计算权重享有 `1.2x` 系数。
  4. `saturated`（已打穿退役）：当 `models_tested >= 3` 且模型中位均分 `mean_score >= 95.0` 时，引擎自动标记 `suggested_tier = "saturated"` 并移出模型总榜计分，防止刷榜与背题污染。
- **考题详情弹窗 (Task Detail Modal)**：
  - 展示完整 `prompt.md` 原文与**一键复制**按钮。
  - 展示 `auto_test` 验收命令、超时限制、权重比例与 `rubric.criteria` 人工评分细则列表。
  - 展示社区实测者的公开短评（`task_review.comment`）与实时沙盒进度条（Sandbox 题显示距离晋升 Verified 还需的实测者人数）。
  - 提供**实测评分预演滑块**（仅作即时公式预览说明，不伪造持久化状态）以及**“用此题去交卷”**快捷跳转至生成器。
- **质量四象限可视化（Recharts）**：提供 **Discrimination Score vs Tester Rating 散点图**（按 `tier` 着色，直观区分高区分度镇站题与已饱和退役题）。

### 2.3 模块 C：产物实景对比 (Artifact Arena)
- 允许用户选择任意考题，并并排选择任意两份通过校验的提交（`Submission A` vs `Submission B`，支持不同模型对比或同模型跨赛道对比）。
- **双模式渲染**：
  1. **前端 / 单文件 HTML 考题（`artifact_type == "html-single"`）**：
     - 双栏实时渲染沙盒：`<iframe sandbox="allow-scripts" src="...">`。
     - **安全铁律**：严禁添加 `allow-same-origin` 或 `allow-top-navigation`，彻底隔离潜在恶意脚本对主站 DOM/Storage 的访问。
     - 支持独立“重载沙盒”按钮与“切换源码视图”开关。
  2. **代码 / 算法 / CLI 考题（`artifact_type == "code"`）**：
     - 双栏等宽代码浏览器，支持多文件切换、行号显示，以及切换“并排原文件视图 / 行级 Diff 视图”。
- **顶部指标同步对比栏**：并排展示两份提交的 `auto_pass_rate`、各维度 `rubric_scores`、综合得分、赛道与轮数、估算成本及实测者评语。

### 2.4 模块 D：贡献者荣誉榜 (Contributors Hall of Fame)
- 汇总统计仓库中全部出题者（`tasks[].author`）与实测者（`submissions[].tester`），支持切换**综合积分榜 / 出题贡献榜 / 实测贡献榜**，点击贡献者行可展开其关联考题与交卷明细。
- **确定性积分公式**：
  - **出题积分**（按当前 `tier` 计分）：
    - 基础分：`core` = `+50`，`verified` = `+30`，`sandbox` = `+10`，`saturated` = `+5`。
    - 质量分加成（仅非 `saturated` 题）：`+ round(quality_score * 5)`。
  - **实测积分**：
    - 每份合入仓库的实测交卷：`+10`。
    - 有效评测评语奖励（`len(task_review.comment.strip()) >= 15`）：额外 `+2`。
- **自动授予徽章**：
  - `Core Architect`：拥有 ≥ 1 道 `core` 考题。
  - `Verified Author`：拥有 ≥ 1 道 `verified` 或 `core` 考题。
  - `Dedicated Tester`：提交 ≥ 3 份实测交卷。
  - `Multi-Track Evaluator`：在 ≥ 2 条不同赛道提交过实测。

### 2.5 模块 E：交卷 / 出题生成器 (Submit & Automation)
- 顶部展示 4 步 Zero-Touch GitHub Actions 全自动闭环流水线图解（表单提 PR → 断网 Docker 沙箱判卷 → 防篡改锁分 → 定时重算部署 Pages）。
- 双模式实时配置生成器：
  - **提交模型实测成绩（`submission.yaml`）**：考题下拉与模型下拉 100% 动态取自 `leaderboard.json`；选择考题后自动加载该考题真实的 `rubric.criteria` 生成对应输入滑块，并根据 `mode` 自动联动校验 `turns` 与 `agent_harness` 约束。
  - **贡献新考题（`task.yaml`）**：支持编辑考题 Slug、分类、语言、CI 命令、超时、权重配比（自动保持 `auto + rubric = 1.00`）与 Rubric 细则。
- 实时执行前端 Schema 合规提示，提供**一键复制标准 YAML** 与**一键生成预填 GitHub Issue 链接**（仓库 owner/repo 支持通过构建变量 `VITE_GITHUB_REPO` 配置，默认可配置并在缺失时给出显式仓库提示）。

---

## 3. 核心算法规范 (Ranking & Statistical Engine)

### 3.1 提交综合分与神题质量分
- **单份提交综合分（0–100）**：
  $$\text{composite} = w_{\text{auto}} \cdot (\text{auto\_pass\_rate} \times 100) + w_{\text{rubric}} \cdot \left(\frac{\text{mean}(\text{rubric\_scores})}{5.0} \times 100\right)$$
  默认 $w_{\text{auto}} = 0.70$，$w_{\text{rubric}} = 0.30$（由 `task.yaml` 指定且之和必须为 `1.0`）。若提交未含 rubric 项（合规校验已阻止缺失，兜底按 `auto_score` 处理）。
- **考题区分度（0–5）**：
  对同一考题下每个模型的提交取中位数得到 `model_medians`（至少 2 个模型时计算样本标准差 `stdev_score`）：
  $$\text{spread\_norm} = \min\left(1.0, \frac{\text{stdev\_score}}{25.0}\right)$$
  $$\text{saturation\_penalty} = 1.0 - \max\left(0.0, \frac{\text{mean\_score} - 90.0}{10.0}\right)$$
  $$\text{broken\_penalty} = \begin{cases} 0.0, & \text{if } \text{mean\_score} < 5.0 \text{ and } |\text{model\_medians}| \ge 3 \\ 1.0, & \text{otherwise} \end{cases}$$
  $$\text{discrimination\_score} = \text{round}(5.0 \times \text{spread\_norm} \times \text{saturation\_penalty} \times \text{broken\_penalty}, 2)$$
- **实测者评分均分与考题综合质量分（0–5）**：
  $$\text{tester\_rating} = \text{mean}\left(\frac{\text{realism} + \text{clarity} + \text{anti\_memorization}}{3.0}\right)$$
  $$\text{quality\_score} = \text{round}(0.60 \times \text{tester\_rating} + 0.40 \times \text{discrimination\_score}, 2)$$
- **考题 Elo 权重**：
  $$\text{elo\_weight} = \text{round}\left(\frac{\text{quality\_score}}{5.0} \times (1.2 \text{ if } \text{tier} == \text{"core"} \text{ else } 1.0), 3\right)$$

### 3.2 稀疏矩阵加权 Bradley-Terry / Soft-Logistic Elo
- **准入过滤**：仅纳入 `task.tier in {"verified", "core"}` 且在当前 `(track, category)` 切片下**至少有 2 个不同模型参评**的考题；同一模型在同一考题同一赛道有多份提交时，取其中位数作为该模型在该题的得分。
- **配对软胜率更新**（初始评分 $R_m = 1100.0$，迭代 `80` 轮，学习率 $\eta = 16.0$，题目有效权重 $w_t = \max(0.1, \text{elo\_weight}_t)$）：
  $$S_{ab} = \frac{1}{1 + \exp(-(s_a - s_b) / 10.0)}, \quad E_{ab} = \frac{1}{1 + 10^{(R_b - R_a) / 400.0}}$$
  $$\Delta R_a \mathrel{+}= w_t (S_{ab} - E_{ab}), \quad \Delta R_b \mathrel{-}= w_t (S_{ab} - E_{ab})$$
  每轮结束后按各自累积权重归一化更新并整体归中至均值 `1100.0`，消除评分漂移。

### 3.3 确定性 Bootstrap 置信区间
- 使用固定随机种子 `random.Random(42)`，在 `(track, category)` 参与计算的考题 ID 列表上进行 `n_bootstrap = 100` 次有放回重采样（每次用 `iterations = 40` 拟合 Elo）。
- 输出：
  - `elo`：基准全量加权 Elo 四舍五入整数值。
  - `elo_ci`：95% 置信区间半宽，取有序 Bootstrap 样本的 `[2.5%, 97.5%]` 分位差的一半：`round((P97.5 - P2.5) / 2)`。
  - `rank_min`、`rank_max`：90% 排名置信区间，取有序 Bootstrap 排名的 `[5%, 95%]` 分位。
  - `provisional`：`tasks_covered < 5`。

---

## 4. 数据协议与类型校验规则 (Data Protocol & Schema Validation)

所有规则由 `scripts/schema.py` 在本地单测、PR 验收与引擎构建阶段统一强制执行。

### 4.1 `models/registry.yaml`

顶层必须是包含必填键 `models`（非空数组）及可选布尔开关 `is_demo_dataset`（`true` 表示当前为内置演示种子数据集，生产环境可用 `python scripts/reset_demo_data.py --apply` 一键清理并置为 `false`）的 YAML Mapping，数组内 `id` 不允许重复。

| 字段名 | 类型 | 必填 | 校验规则 / 枚举 / 约束 |
| :--- | :--- | :--- | :--- |
| `id` | `string` | 是 | 正则 `^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$`，全局唯一 |
| `name` | `string` | 是 | 非空字符串，长度 `1..80` |
| `provider` | `string` | 是 | 非空字符串，长度 `1..60` |
| `open_weights` | `boolean` | 是 | 严格布尔值（`true` / `false`） |
| `research_preview` | `boolean` | 是 | 严格布尔值 |
| `released` | `string` | 是 | 正则 `^\d{4}-(0[1-9]|1[0-2])$`（`YYYY-MM`） |
| `est_cost_per_1m_tokens_usd` | `number \| null` | 是 | `null`（纯本地/未公开定价）或 `>= 0.0` 的数值 |
| `api_available` | `boolean` | 是 | 严格布尔值 |
| `brand_color` | `string` | 否 | 正则 `^#[0-9A-Fa-f]{6}$`，缺省由 `id` 哈希确定性分配调色板 |
| `monogram` | `string` | 否 | 长度 `1..3` 字符，缺省由 `name` 首字母确定性生成 |

### 4.2 `tasks/<task_id>/task.yaml`

**目录与伴生文件约束**：
- 所在目录名 `<task_id>` 必须严格等于 `task.yaml` 中的 `id`。
- 同目录下**必须**存在非空的 `prompt.md`（UTF-8，`>= 50` 字符）及非空的 `tests/` 目录（至少包含 1 个非空测试文件）。
- `starter/` 为可选目录（不得包含符号链接或路径穿越）。
- `reference_solution/` 为可选目录（存在时由 `verify_pr.py --verify-references` 在 CI 强制验证必须 **100% 通过** `tests/`，证明考题自身无缺陷）。
- `reviews/` 为可选目录（存放社区成员补充的单独评题 YAML 文件 `<YYYY-MM-DD>-<reviewer>.yaml`，含 `task_id`、`reviewer`、`reviewed_at`、`realism`、`clarity`、`anti_memorization`、`comment`）。

| 字段路径 | 类型 | 必填 | 校验规则 / 枚举 / 约束 |
| :--- | :--- | :--- | :--- |
| `id` | `string` | 是 | 正则 `^t\d{3}-[a-z0-9]+(?:-[a-z0-9]+)*$`，全局唯一 |
| `title` | `string` | 是 | 非空字符串，长度 `5..120` |
| `author` | `string` | 是 | GitHub 用户名格式 `^[a-zA-Z0-9](?:[a-zA-Z0-9_-]{0,37}[a-zA-Z0-9])?$` |
| `created_at` | `string` | 是 | 合法 `YYYY-MM-DD` 日期 |
| `category` | `string` | 是 | 枚举：`core-algorithm` \| `frontend-ui` \| `bugfix` \| `port` \| `fullstack` |
| `language` | `string` | 是 | 枚举：`python` \| `typescript` \| `rust` \| `html-single` \| `multi` |
| `tier` | `string` | 是 | 枚举：`sandbox` \| `verified` \| `core` \| `saturated` |
| `artifact_type` | `string` | 否 | 枚举：`code` \| `html-single`（缺省：若 `language == "html-single"` 则为 `html-single`，否则为 `code`） |
| `artifact_entrypoint` | `string` | 否 | 相对 `artifact/` 的安全文件相对路径（禁止 `/` 开头、`..`、反斜杠） |
| `auto_test` | `object` | 是 | 自动化测试配置对象 |
| `auto_test.command` | `string` | 是 | 非空，首个 token 须在命令白名单（`pytest`、`python`、`python3`、`node`、`npx`、`cargo`），**禁止**包含 `;`、`&&`、`||`、`|`、`` ` ``、`$(`、`>`、`<` 等 shell 注入特征 |
| `auto_test.timeout_seconds` | `integer` | 是 | 整数，`5 <= timeout_seconds <= 300` |
| `auto_test.weight` | `number` | 是 | 浮点数，`0.0 <= weight <= 1.0` |
| `auto_test.runtime` | `string` | 否 | 枚举：`python3.11` \| `node20` \| `rust-stable` \| `multi` |
| `rubric` | `object` | 是 | 人工评分细则配置对象 |
| `rubric.weight` | `number` | 是 | 浮点数，`0.0 <= weight <= 1.0`，且强约束 `abs(auto_test.weight + rubric.weight - 1.0) <= 1e-6` |
| `rubric.criteria` | `array` | 是 | 长度 `1..8`，元素内 `id` 唯一 |
| `rubric.criteria[].id` | `string` | 是 | 正则 `^[a-z][a-z0-9_]{1,40}$` |
| `rubric.criteria[].label` | `string` | 是 | 长度 `1..60` |
| `rubric.criteria[].description` | `string` | 是 | 长度 `1..300` |

### 4.3 `submissions/<task_id>/<sub_id>/submission.yaml`

**目录与伴生文件约束**：
- `<task_id>` 目录名必须与 `submission.yaml` 中 `task_id` 完全一致，且在 `tasks/` 中存在。
- `<sub_id>` 须匹配 `^\d{4}-\d{2}-\d{2}-[a-z0-9-]+-[a-zA-Z0-9_-]+(?:-[0-9]+)?$`。
- 同目录下**必须**存在非空的 `artifact/` 目录：
  - 不得包含符号链接、隐藏系统垃圾文件外的不安全路径。
  - 单文件大小上限 `512 KB`，`artifact/` 目录总大小上限 `2 MB`。
  - 禁止二进制可执行文件与敏感后缀（如 `.exe`、`.dll`、`.so`、`.dylib`、`.bin`、`.pyc`）。

| 字段路径 | 类型 | 必填 | 校验规则 / 枚举 / 约束 |
| :--- | :--- | :--- | :--- |
| `task_id` | `string` | 是 | 外键：必须在 `tasks/` 存在且等于父目录名 |
| `model_id` | `string` | 是 | 外键：必须在 `models/registry.yaml` 中存在 |
| `tester` | `string` | 是 | GitHub 用户名格式 `^[a-zA-Z0-9](?:[a-zA-Z0-9_-]{0,37}[a-zA-Z0-9])?$` |
| `submitted_at` | `string` | 是 | 合法 `YYYY-MM-DD` 日期 |
| `execution` | `object` | 是 | 执行赛道配置对象 |
| `execution.mode` | `string` | 是 | 枚举：`1-shot` \| `multi-turn` \| `agentic` |
| `execution.turns` | `integer` | 是 | 整数 `>= 1`；若 `mode == "1-shot"` 则强制 `turns == 1` |
| `execution.est_cost_usd` | `number \| null` | 是 | `null` 或 `>= 0.0` 浮点数 |
| `execution.agent_harness` | `string \| null` | 是 | `null` 或长度 `1..60` 字符串；若 `mode == "1-shot"` 则强制 `null` |
| `eval_metadata` | `object` | 是 | 可复现评测元数据（强制记录精确模型与环境，禁止包含密钥/本机路径/内网地址） |
| `eval_metadata.exact_model_id` | `string` | 是 | 精确 API/CLI 模型标识符（长度 `1..120`） |
| `eval_metadata.model_snapshot` | `string` | 是 | 模型快照版本或评测日期标记（长度 `4..40`） |
| `eval_metadata.temperature` | `number \| null` | 是 | 采样温度（`0.0..2.0` 或 `null`） |
| `eval_metadata.thinking_budget` | `string \| integer \| null` | 是 | 思考预算/推理强度（如 `"default"`、`"medium"`、`8192` 或 `null`） |
| `eval_metadata.evaluated_at` | `string` | 是 | 实测日期，合法 `YYYY-MM-DD` |
| `eval_metadata.environment` | `string` | 是 | 运行与沙箱环境摘要（长度 `3..200`，禁止硬编码机器绝对路径） |
| `eval_metadata.reproduce_command` | `string` | 是 | 脱敏后的复现命令（长度 `5..300`，禁止包含 API Key 或 `127.0.0.1`） |
| `scores` | `object` | 是 | 成绩对象 |
| `scores.auto_pass_rate` | `number` | 是 | 浮点数 `0.0 <= auto_pass_rate <= 1.0`（PR 验卷阶段由 `verify_pr.py` 沙箱实测覆写锁定） |
| `scores.rubric_scores` | `object` | 是 | 键集合必须与对应 `task.yaml -> rubric.criteria[].id` **完全一致**，每个值域为 `0.0 <= v <= 5.0` |
| `task_review` | `object` | 是 | 实测者对该题的反评价 |
| `task_review.realism` | `integer \| number` | 是 | `1.0 <= realism <= 5.0` |
| `task_review.clarity` | `integer \| number` | 是 | `1.0 <= clarity <= 5.0` |
| `task_review.anti_memorization` | `integer \| number` | 是 | `1.0 <= anti_memorization <= 5.0` |
| `task_review.comment` | `string` | 是 | 字符串，长度 `0..500` |
| `verification` | `object` | 否 | 可选 CI 签名块（`ci_verified: bool`、`verified_at: ISO-8601`、`tests_sha256: 64-hex`、`passed_tests: int >= 0`、`total_tests: int >= 1`、`test_cases: list[{name, passed, duration_ms, message}]`） |

### 4.4 `web/src/data/leaderboard.json` 输出契约

`scripts/ranking_engine.py` 输出单一标准 JSON 文件（并同步复制 `artifact/` 到 `web/public/artifacts/<task_id>/<sub_id>/`）：

```jsonc
{
  "schema_version": "1.0",
  "generated_at": "2026-11-26T02:00:00Z",
  "git_sha": "abc1234",
  "summary": {
    "total_models": 0,
    "total_tasks": 0,
    "verified_or_core_tasks": 0,
    "total_submissions": 0,
    "total_contributors": 0,
    "recent_submissions_30d": 0
  },
  "models_registry": [],
  "models_leaderboard": {
    "1-shot": {
      "overall": [
        {
          "model_id": "claude-4-5-sonnet",
          "name": "Claude 4.5 Sonnet",
          "provider": "Anthropic",
          "brand_color": "#F59E0B",
          "monogram": "C",
          "open_weights": false,
          "research_preview": false,
          "released": "2026-09",
          "api_available": true,
          "elo": 1168,
          "elo_ci": 12,
          "rank_min": 1,
          "rank_max": 2,
          "samples": 10,
          "tasks_covered": 4,
          "provisional": true,
          "avg_task_cost_usd": 0.38,
          "is_pareto_frontier": true,
          "category_scores": {
            "core-algorithm": 92.4,
            "frontend-ui": 91.8,
            "bugfix": 92.0,
            "port": 88.6
          },
          "task_breakdown": [
            {
              "task_id": "t001-mini-markdown-zero-dep",
              "task_title": "...",
              "category": "core-algorithm",
              "sub_id": "2026-11-26-claude-4-5-sonnet-alice",
              "auto_pass_rate": 0.94,
              "rubric_avg": 4.7,
              "composite": 94.0
            }
          ]
        }
      ],
      "core-algorithm": [],
      "frontend-ui": [],
      "bugfix": [],
      "port": [],
      "fullstack": []
    },
    "multi-turn": {},
    "agentic": {}
  },
  "tasks_leaderboard": [
    {
      "id": "t001-mini-markdown-zero-dep",
      "title": "...",
      "category": "core-algorithm",
      "language": "python",
      "author": "alice_dev",
      "created_at": "2026-11-26",
      "tier": "core",
      "suggested_tier": "core",
      "artifact_type": "code",
      "artifact_entrypoint": "md_parser.py",
      "samples": 6,
      "models_tested": 5,
      "tester_count": 3,
      "mean_score": 76.4,
      "stdev_score": 16.2,
      "discrimination_score": 3.24,
      "tester_rating": 4.75,
      "quality_score": 4.15,
      "elo_weight": 0.996,
      "score_histogram": [
        { "bucket": "0-20", "count": 0 },
        { "bucket": "20-40", "count": 0 },
        { "bucket": "40-60", "count": 1 },
        { "bucket": "60-80", "count": 2 },
        { "bucket": "80-100", "count": 2 }
      ],
      "starter_zip_path": "starters/t001-mini-markdown-zero-dep-starter.zip",
      "prompt_md": "...",
      "auto_test": {},
      "rubric": {},
      "reviews": []
    }
  ],
  "contributors_leaderboard": [
    {
      "handle": "alice_dev",
      "total_points": 92,
      "author_points": 70,
      "tester_points": 22,
      "tasks_authored": [],
      "submissions_count": 2,
      "submissions_evaluated": [],
      "tracks_covered": ["1-shot", "agentic"],
      "badges": ["Core Architect", "Verified Author"]
    }
  ],
  "artifacts_index": {
    "<task_id>": [
      {
        "sub_id": "2026-11-26-claude-4-5-sonnet-alice",
        "model_id": "claude-4-5-sonnet",
        "model_name": "Claude 4.5 Sonnet",
        "tester": "alice_dev",
        "submitted_at": "2026-11-26",
        "mode": "1-shot",
        "turns": 1,
        "est_cost_usd": 0.04,
        "artifact_type": "code",
        "entrypoint": "md_parser.py",
        "files": ["md_parser.py"],
        "public_base_path": "artifacts/t001-mini-markdown-zero-dep/2026-11-26-claude-4-5-sonnet-alice",
        "auto_pass_rate": 0.94,
        "rubric_scores": {},
        "composite": 94.0,
        "comment": "...",
        "test_cases": []
      }
    ]
  },
  "recent_activity_30d": [
    {
      "type": "submission",
      "date": "2026-11-26",
      "task_id": "t001-mini-markdown-zero-dep",
      "task_title": "...",
      "actor": "alice_dev",
      "model_id": "claude-4-5-sonnet",
      "model_name": "Claude 4.5 Sonnet",
      "mode": "1-shot",
      "composite": 94.0,
      "summary": "..."
    }
  ],
  "maintenance_suggestions": [
    {
      "task_id": "t005-kanban-undo-json-app",
      "title": "...",
      "current_tier": "sandbox",
      "suggested_tier": "verified",
      "reason": "...",
      "models_tested": 3,
      "tester_count": 3,
      "mean_score": 82.0,
      "quality_score": 4.35
    }
  ]
}
```

---

## 5. 技术栈与 CI/CD 安全沙箱 (Tech Stack & CI Sandbox)

### 5.1 前端技术栈 (`web/`)
- **框架与语言**：**Vite 6 + React 19 + TypeScript（`strict: true`）**
  - *架构权衡*：BenchCraft 的 5 个核心板块（Model Leaderboard、Task Packs、Artifact Arena、Contributors Hall of Fame、Submit Generator）需要高频共享筛选上下文与跨视图即时跳转（如从模型明细直达 Artifact Arena 指定对比），选用 Vite + React SPA 能以零服务端成本提供完整类型安全的客户端交互体验，并编译为纯静态资源 `web/dist/` 直出 GitHub Pages。
- **样式与可视化**：**Tailwind CSS + Recharts**（帕累托性价比散点图、考题质量四象限散点图）。
- **子路径兼容**：通过 `vite.config.ts` 读取 `process.env.VITE_BASE_PATH ?? '/'`，所有静态资源与 `public/artifacts/` 路径均使用 `import.meta.env.BASE_URL` 拼接，确保在 `https://<user>.github.io/<repo>/` 子路径下零 404。

### 5.2 后端评分与验卷引擎 (`scripts/`)
- **Python 3.11+**：严禁引入 pandas / numpy / scipy / pydantic 等重型依赖；`ranking_engine.py` 与 `schema.py` 仅使用 Python 标准库 + `PyYAML`。
- **测试运行时**：原生 `pytest --junitxml`（标准 XML 用例解析，无需额外报告插件）及考题所需的标准轻量运行时（Node.js 20+，通过 `BENCHCRAFT_RESULT_FILE` / `BENCHCRAFT_RESULT_JSON:` 输出逐条用例结果）。

### 5.3 CI/CD 工作流 (`.github/workflows/`)
1. **`pr-verify.yml`**（严格使用 `pull_request` + 最小只读/PR评论权限）：
   - **防篡改守卫**：当 PR 修改了 `submissions/**` 时，禁止同时篡改 `tasks/*/tests/**`、`tasks/*/task.yaml`、`tasks/*/starter/**`、`models/registry.yaml`、`scripts/**`、`.github/**`，并禁止删除/修改他人名下已有交卷目录。
   - **断网沙箱判卷**：调用 `scripts/verify_pr.py`（CI 默认启用 `docker run --rm --network=none --cpus=2 --memory=512m --pids-limit=64 --cap-drop=ALL --security-opt=no-new-privileges --read-only` 挂载只读卷执行单测；本地开发提供 `--local-sandbox` 与 `--dry-run`）。
   - **客观得分锁定与 PR 成绩单**：`verify_pr.py` 核验真实 `auto_pass_rate` 并输出 Markdown 实测成绩单至 PR 评论区与 Step Summary。
2. **`issue-to-pr.yml`**（由 `issues: [opened, labeled]` 触发，配套 `submit-result.yml` / `new-task.yml` / `review-task.yml`）：
   - 所有 Issue 输入一律通过环境变量传给 `scripts/issue_to_pr.py` 解析与 Schema 校验，严禁在 shell 中直接插值不可信文本；校验通过后自动创建标准化分支与 PR。
3. **`weekly-maintenance.yml`**（每周定时 Cron `0 3 * * 1` + 手动触发）：
   - 运行 `scripts/weekly_maintenance.py` 检测达到晋升门槛（`Sandbox → Verified`）或已打穿（`mean_score >= 95% → Saturated`）的考题，自动开启汇总 Issue 提醒维护者一键确认。
4. **`build-deploy.yml`**（由 `push` 到 `main`、每日 UTC `00:00` Cron `0 0 * * *`、手动 `workflow_dispatch` 触发）：
   - 运行 `python scripts/verify_pr.py --all --skip-sandbox` 与 `python scripts/ranking_engine.py`。
   - 设置 `VITE_BASE_PATH="/${{ github.event.repository.name }}/"` 并执行 `npm ci && npm run typecheck && npm test && npm run build`。
   - 生成 `.nojekyll` 并使用 `actions/upload-pages-artifact` + `actions/deploy-pages` 零成本发布至 GitHub Pages。
