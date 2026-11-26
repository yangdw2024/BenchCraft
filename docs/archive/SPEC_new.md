# BenchCraft 技术与产品规格说明书（SPEC.md）

> 版本：v1.0  
> 定位：零成本、全自动、GitHub-Native 的社区双边 AI 模型与考题评测平台（Git-as-a-Database）

---

## 1. 核心目标与架构铁律

### 1.1 产品定位
BenchCraft 不自建昂贵的算力盲测考场，而是建立一套透明、可复现、社区自治的双边评测标准系统：
1. **模型天梯榜（Model Leaderboard）**：聚合社区实测产物与自动化单测结果，按测试模式严格分赛道排名，提供带置信区间的加权 Elo 与帕累托性价比分析。
2. **神题精选榜（Task Leaderboard）**：开放社区提交高区分度实战考题，仅由提交过有效实测记录的用户反向打分，结合机器计算的得分区分度自动筛选好题、淘汰被刷穿的旧题。
3. **产物实景对比（Artifact Arena）**：支持前端单文件 HTML 产物双栏隔离实时预览，以及后端代码产物的语法高亮、并排 Diff 与单测通过明细对比。

### 1.2 不可违背的工程约束
- **零服务器费用**：全链路仅依赖 `GitHub Public Repo + GitHub Actions + GitHub Pages`，禁止引入付费数据库、常驻后端服务或第三方托管依赖。
- **单一数据源（Single Source of Truth）**：所有模型定义、考题卡带、实测记录均以 YAML/Markdown/源码形式存储在仓库中；前端站点严禁硬编码展示数据，必须 100% 消费 `scripts/ranking_engine.py` 编译输出的静态 JSON 与产物文件。
- **禁止占位敷衍**：前端所有按钮、筛选器、弹窗、导出与对比功能必须具备完整可用逻辑，严禁残留 `TODO`、无响应控件或假数据回退。
- **默认安全隔离**：所有外部社区代码判卷必须在断网、限内存、限 CPU、无仓库写权限的沙箱中运行。

---

## 2. 仓库目录拓扑

遵循“一题一目录、一测一目录”原则，彻底避免多人并发提 PR 时的 Git 合并冲突：

```text
benchcraft/
├── SPEC.md                              # 本规格说明书
├── AGENTS.md                            # Agent 协作与质量红线
├── ACCEPTANCE_CRITERIA.md               # 分批次可机验验收标准
├── models/
│   └── registry.yaml                    # 模型元数据主表（唯一合法 model_id 来源）
├── tasks/                               # 考题卡带库（官方 + 社区 UGC）
│   └── <task-id>/                       # 命名规范：t001-kebab-case
│       ├── task.yaml                    # 考题元数据、生命周期、测试配置与人工量表
│       ├── prompt.md                    # 标准化专业提示词
│       ├── starter/                     # 可选：初始工程骨架
│       ├── tests/                       # 自动化验收测试套件（CI 锁定，交卷 PR 禁改）
│       └── reference_solution/          # 参考答案（用于 CI 验证考题本身无 Bug）
├── submissions/                         # 社区实测提交记录
│   └── <task-id>/
│       └── <YYYY-MM-DD>-<model-id>-<tester>/
│           ├── submission.yaml          # 成绩元数据 + 执行模式 + 实测者对题目的评分
│           └── artifact/                # 模型生成的完整源码或可预览单文件
├── scripts/
│   ├── schema.py                        # 统一 YAML Schema 校验器
│   ├── verify_pr.py                     # PR 路径检查 + 沙箱跑单测 + 反作弊校验
│   ├── ranking_engine.py                # 双榜/帕累托/贡献者聚合引擎
│   ├── issue_to_pr.py                   # 解析 Issue Form 自动生成标准化文件
│   ├── weekly_maintenance.py            # 检测题目晋升/饱和并生成维护报告
│   └── tests/                           # Python 引擎与校验器的 pytest 单元测试
├── web/                                 # 纯静态前端工程（Vite + React + TS + Tailwind）
│   ├── public/
│   │   └── artifacts/                   # 构建期同步的产物预览文件（供 iframe / Diff 读取）
│   └── src/
│       └── data/
│           └── leaderboard.json         # 由 ranking_engine.py 生成的唯一前端数据包
└── .github/
    ├── ISSUE_TEMPLATE/
    │   ├── submit-result.yml            # 零门槛提交模型实测结果表单
    │   ├── propose-task.yml             # 零门槛提交新考题表单
    │   └── config.yml
    └── workflows/
        ├── pr-verify.yml                # PR 自动判卷与评论回报
        ├── issue-to-pr.yml              # 合规 Issue 自动转 PR
        ├── weekly-maintenance.yml       # 每周题目生命周期巡检
        └── build-deploy.yml             # 合并 main + 每日定时重算并发布 Pages
```

---

## 3. 核心数据协议（YAML & JSON Schemas）

### 3.1 `models/registry.yaml`
```yaml
models:
  - id: string                  # 必填，唯一 kebab-case，如 "claude-4-5-sonnet"
    name: string                # 必填，展示名称
    provider: string            # 必填，厂商名，如 "Anthropic" / "DeepSeek"
    open_weights: boolean       # 必填，是否开源权重
    research_preview: boolean   # 必填，是否实验预览版
    derived_model: boolean      # 必填，是否为微调/蒸馏衍生版
    released: string            # 必填，YYYY-MM 格式
    api_available: boolean      # 必填，是否提供公开 API
    est_cost_per_1m_tokens_usd: number | null  # 参考综合均价（美元/百万 tokens）
```

### 3.2 `tasks/<task-id>/task.yaml`
```yaml
id: string                      # 必填，必须与目录名一致，如 "t001-mini-markdown"
title: string                   # 必填，简洁中文标题
summary: string                 # 必填，一句话说明考察核心与区分度来源
author: string                  # 必填，出题人 GitHub ID
created_at: string              # 必填，YYYY-MM-DD
category: "frontend-ui" | "bugfix" | "core-algorithm" | "port" | "data-pipeline" | "fullstack"
language: "html-single" | "python" | "typescript" | "rust" | "go"
difficulty: "medium" | "hard" | "extreme"
tier: "sandbox" | "verified" | "core" | "saturated"

artifact_preview:
  type: "html-iframe" | "code-diff"  # 前端渲染方式
  entry_file: string                 # 产物入口相对路径，如 "index.html" 或 "solution.py"

auto_test:
  runtime: "python:3.11" | "node:20" | "rust:1.82"
  command: string               # 在沙箱中执行的验收命令
  timeout_seconds: integer      # 10 ~ 120
  total_cases: integer          # 验收用例总数（用于前端展示 X/N 通过）
  weight: number                # 默认 0.70

rubric:
  weight: number                # 默认 0.30（auto_test.weight + rubric.weight == 1.0）
  criteria:
    - id: string                # 如 "code_clarity"
      label: string             # 如 "代码结构与可读性"
      description: string       # 0-5 分判定说明
```

### 3.3 `submissions/<task-id>/<sub-id>/submission.yaml`
将“交模型成绩”与“反向给考题打分”绑定在同一份记录中，确保只有通过 CI 验收的真实测试者才能影响神题榜排名：

```yaml
task_id: string                 # 必填，必须存在于 tasks/
model_id: string                # 必填，必须存在于 models/registry.yaml
tester: string                  # 必填，测试者 GitHub ID
submitted_at: string            # 必填，YYYY-MM-DD

execution:
  mode: "1-shot" | "multi-turn" | "agentic"
  turns: integer                # >= 1（1-shot 模式必须为 1）
  est_cost_usd: number | null   # 单次完成该题估算成本（美元）
  agent_harness: string | null  # 如 "claude-code" / "cursor" / null
  notes: string                 # 可选，测试备注或翻车点记录

scores:
  auto_passed: integer          # 通过的单测数量（CI 强制核验）
  auto_total: integer           # 总单测数量（须等于 task.yaml 的 total_cases）
  auto_pass_rate: number        # 0.0 ~ 1.0（CI 强制核验）
  case_results:                 # 可选，用于前端逐条对比单测状态
    - name: string
      passed: boolean
  rubric_scores:                # 键必须与 task.yaml 的 rubric.criteria.id 一致，值 0.0 ~ 5.0
    <criterion_id>: number

task_review:                    # 必填，实测者对考题本身的公开打分（1 ~ 5 整数）
  realism: integer              # 真实工程贴合度
  clarity: integer              # 提示词与标准清晰度
  anti_memorization: integer    # 反背题/区分度体感
  comment: string               # 短评
```

### 3.4 编译产物契约：`web/src/data/leaderboard.json`
由 `scripts/ranking_engine.py` 生成，必须包含以下顶层字段：
```json
{
  "generated_at": "ISO-8601 UTC timestamp",
  "summary": {
    "total_models": 0,
    "total_tasks": 0,
    "verified_or_core_tasks": 0,
    "total_submissions": 0,
    "recent_30d_models": 0,
    "recent_30d_submissions": 0,
    "recent_activity": []
  },
  "models_leaderboard": {
    "1-shot": [ /* ModelRankEntry[] */ ],
    "multi-turn": [ /* ModelRankEntry[] */ ],
    "agentic": [ /* ModelRankEntry[] */ ]
  },
  "tasks_leaderboard": [ /* TaskRankEntry[]，含 prompt_markdown、score_histogram、top_submissions */ ],
  "contributors": [ /* ContributorEntry[] */ ],
  "submissions_index": [ /* SubmissionDetail[]，含 artifact_url 指向 /artifacts/... */ ]
}
```

---

## 4. 核心算法与双榜治理规则

### 4.1 单次提交综合得分（0–100）
$$\text{Score} = 100 \times \left( w_{\text{auto}} \cdot \text{auto\_pass\_rate} + w_{\text{rubric}} \cdot \frac{\overline{\text{rubric\_scores}}}{5.0} \right)$$

### 4.2 神题评分与四阶段生命周期
每道题由**机器区分度分（40%）+ 实测者三维均分（60%）**决定：
- **模型级得分聚合**：对同一道题下同一模型的多次提交取中位数，得到该题在各模型上的得分分布 $\{s_1, \dots, s_k\}$，均值 $\mu$，标准差 $\sigma$。
- **区分度分（0–5 分）**：
  $$\text{Discrimination} = 5.0 \times \min\left(1, \frac{\sigma}{25}\right) \times \left(1 - \max\left(0, \frac{\mu - 90}{10}\right)\right) \times \mathbb{I}_{\text{not\_broken}}$$
  （当已测模型数 $\ge 3$ 且 $\mu < 5$ 时判定考题可能存在 Bug，$\mathbb{I}_{\text{not\_broken}} = 0$，否则为 $1$。）
- **实测者均分（0–5 分）**：取该题所有有效提交的 `task_review` 三项均值，同一测试者多次提交仅保留最新一条防刷票。
- **综合质量分**：$\text{Quality} = 0.40 \times \text{Discrimination} + 0.60 \times \text{TesterRating}$。
- **生命周期流转**：
  - `sandbox`（默认）：可展示、可测，**不计入模型总榜**。
  - `verified`（晋升建议条件）：已测不同模型数 $\ge 3$，不同测试者数 $\ge 3$，且 $\text{Quality} \ge 4.0$。晋升后计入模型总榜。
  - `core`：由管理员从 `verified` 中精选的 Top 15–20 镇站题，Elo 聚合权重乘以 $1.2$。
  - `saturated`（自动退役建议条件）：已测不同模型数 $\ge 3$ 且最近模型均分 $\mu \ge 95.0$，移出总榜计分。

### 4.3 模型总榜：分赛道加权 Elo + 置信区间
- **严格分赛道**：`1-shot`、`multi-turn`、`agentic` 独立计算，互不污染；仅采纳 `verified` 与 `core` 池中的题目。
- **稀疏矩阵求解（软胜率 Bradley-Terry / Pairwise Elo）**：
  - 在每道题内部，对任意一对均测过该题的模型 $(A, B)$，按中位分差计算软胜率：
    $$S_{AB} = \frac{1}{1 + e^{-(s_A - s_B)/10}}$$
  - 结合当前 Elo 期望胜率 $E_{AB} = \frac{1}{1 + 10^{(R_B - R_A)/400}}$，以任务权重 $W_t = \frac{\text{Quality}_t}{5.0} \times (1.2 \text{ if core else } 1.0)$ 进行 80 轮批量梯度迭代，每轮重中心化至均值 `1100`。
- **Bootstrap 置信区间与波动排名**：固定随机种子对有效考题进行 100 次有放回重采样，输出 95% 置信半宽（`elo_ci`）及 5%–95% 排名区间（`rank_min` ~ `rank_max`）。
- **样本不足保护**：若模型在当前赛道覆盖的认证题数 `< 5`，标记 `provisional: true`（前端支持一键隐藏或置底折叠）。
- **类别子榜**：除 `overall` 总榜外，需同时按 `category` 计算模型各维度均分，供雷达图与类别筛选使用。

### 4.4 帕累托性价比前沿（Pareto Frontier）
对当前赛道所有具备 `avg_task_cost_usd` 的模型，若不存在其他模型同时满足 `elo >= 当前模型` 且 `cost <= 当前模型`（且至少一项严格更优），则标记 `is_pareto_optimal: true`。

### 4.5 贡献者信誉体系
基于已合并提交自动统计：
- 每通过 1 条有效实测提交：`+10 分`
- 贡献的考题处于 `sandbox`：`+15 分`；晋升 `verified`：`+50 分`；入选 `core`：`+120 分`
- 自动授予徽章：`Core Author`（含 core 题）、`Verified Author`（含 verified 题）、`Top Tester`（提交数 $\ge 5$）。

---

## 5. 前端技术栈与功能规格（`web/`）

### 5.1 技术选型与设计语言
- **技术栈**：`Vite + React 18/19 + TypeScript + Tailwind CSS + Recharts + Lucide Icons + Prism/Shiki（代码高亮） + html-to-image（导出 PNG）`。
- **Base Path 兼容**：支持通过环境变量 `VITE_BASE_PATH` 配置 GitHub Pages 子路径（如 `/benchcraft/`），所有产物链接与路由均使用相对/基础路径安全拼接。
- **视觉规范**：参考 Linear / Vercel / Artificial Analysis 的克制高密度工程风；完整支持 **Light / Dark 主题切换**（持久化至 `localStorage`）；数值、分数、金额、通过率统一使用等宽数字字体（`font-mono tabular-nums`）；移动端与桌面端响应式自适应。

### 5.2 六大必做功能模块
1. **顶部导航与全局状态栏**
   - 展示全站核心指标（认证题数、总样本数、近 30 天新增模型数与动态条）、全局搜索框、亮暗主题切换、GitHub 仓库直达链接。
   - **URL Query 双向同步**：当前 Tab、赛道（`track`）、类别（`cat`）、开源/预览/样本不足开关、搜索词、PK 模型对（`compare=m1,m2`）全部同步至 URL 参数，刷新不丢失、链接可直接分享。
2. **模型天梯榜 + 帕累托性价比散点图**
   - 顶部提供可折叠的 **Elo vs 单题平均成本（对数 X 轴）** 交互散点图：按开源/闭源着色、连线高亮帕累托最优前沿、悬停展示模型详情、点击节点定位表格行。
   - 筛选工具栏：赛道切换（`1-shot` / `Multi-turn` / `Agentic`）、考题类别下拉、全部/仅开源权重切换、隐藏预览版/衍生版/样本不足复选框、排序列切换（Elo / 样本数 / 发布时间 / 单题成本）。
   - 表格行特性：带 `±CI` 误差棒的横向 Elo 比例色条、波动排名范围（如 `1-3`）、开源/No API/Provisional 徽章、复选框勾选加入「双模型 PK」；点击任意行展开该模型各题得分明细与产物跳转。
3. **双模型正面 PK 与产物画廊（Head-to-Head Arena）**
   - 任意选择 2 个模型进入正面对比页：
     - 顶部：**分维度能力雷达图** + 综合 Elo/成本/胜率差值卡片 + **逐题胜负对比表**。
     - 下部：**Artifact Arena**：
       - 若考题 `artifact_preview.type == "html-iframe"`：提供**双栏沙箱 iframe（`sandbox="allow-scripts"`，严禁 `allow-same-origin`）实时渲染对比**，支持一键开启“盲测模式（隐藏模型名）”与全屏预览。
       - 若考题 `artifact_preview.type == "code-diff"`：提供**并排代码语法高亮视图 + 单测用例逐条 Pass/Fail 对比列表**。
   - 内置**「导出评测对比图（PNG）」**按钮，使用 `html-to-image` 在纯前端生成带水印与核心数据的分享卡片图片并下载。
4. **神题精选榜与考题工作台（Tasks & Workbench）**
   - 列表支持按生命周期（`Core` / `Verified` / `Sandbox` / `Saturated`）、类别、语言筛选，展示区分度分、实测者均分、综合质量分、已测模型数与晋升状态。
   - 点击考题打开**考题工作台抽屉/页面**：
     - 完整渲染 `prompt.md` 并提供**一键复制标准 Prompt** 按钮；
     - 展示该题在各模型上的**得分分布直方图**（直观验证区分度）；
     - 展示验收测试说明、人工评分量表与生命周期晋升进度条；
     - 列出该题的历史最高分产物预览入口与实测者精选短评。
5. **贡献者荣誉榜（Contributors）**
   - 展示所有出题人与实测者的信誉积分排名、徽章、出题数、有效实测数；点击用户展开其贡献的考题与测试记录，并提供 GitHub 主页跳转。
6. **零门槛交卷与出题向导（Submit / Propose）**
   - 提供两个可视化向导 Tab：**「提交模型实测」**与**「发布新考题」**。
   - 实时校验输入并生成标准 YAML 与目录结构；同时提供两个操作按钮：
     - **一键复制/下载 YAML**（供开发者本地提 PR）；
     - **一键跳转预填 GitHub Issue Form**（供普通用户网页提交，自动触发 `issue-to-pr.yml`）。

---

## 6. 全自动 GitHub Actions 与安全规范

### 6.1 `scripts/verify_pr.py`（强制判卷与防作弊）
1. **文件改动白名单检查**：
   - 交卷 PR 仅允许新增 `submissions/<task-id>/<new-dir>/` 下的文件，**严禁修改 `tasks/`、`scripts/`、`.github/` 或他人已有提交**。
   - 新题 PR 仅允许新增 `tasks/<new-task-id>/` 下的文件，且必须同时通过 `reference_solution/` 自测（通过率必须 100%）。
2. **Schema 校验**：调用 `scripts/schema.py` 检查所有必填字段、枚举值与 `model_id` / `task_id` 引用完整性。
3. **沙箱执行**：
   - 在隔离容器内以 `--network=none --memory=512m --cpus=1 --read-only`（仅挂载临时 `/tmp`）执行 `task.yaml` 中定义的 `auto_test.command`。
   - 校验实际跑出的 `auto_passed / auto_total` 与 `submission.yaml` 中填报值完全一致，不一致直接判定失败并输出真实结果。

### 6.2 四条 GitHub Actions 工作流
| 文件 | 触发条件 | 权限原则 | 核心动作 |
| :--- | :--- | :--- | :--- |
| `pr-verify.yml` | `pull_request`（禁止 `pull_request_target`） | `contents: read`, `pull-requests: write`（仅评论） | 运行 `verify_pr.py` + `pytest`；若通过则在 PR 下贴出 Markdown 成绩核验单 |
| `issue-to-pr.yml` | `issues: [opened]`（匹配 `submit-result` / `propose-task` 标签） | `contents: write`, `pull-requests: write` | 运行 `issue_to_pr.py` 解析表单，校验安全后自动创建分支与 PR 供后续走 `pr-verify` |
| `weekly-maintenance.yml` | `schedule`（每周一 UTC 00:00）+ `workflow_dispatch` | `issues: write`, `contents: read` | 运行 `weekly_maintenance.py`，检测符合晋升或饱和退役条件的考题，自动开具周报 Issue 供管理员确认 |
| `build-deploy.yml` | `push: [main]` + `schedule`（每日 UTC 00:00）+ `workflow_dispatch` | `pages: write`, `id-token: write` | 运行 `ranking_engine.py` $\rightarrow$ 同步产物至 `web/public/artifacts/` $\rightarrow$ `npm run build` $\rightarrow$ 部署至 GitHub Pages |

---

## 7. 首批 5 道官方样板题与种子数据规格

项目上线必须自带真实可运行的题库与饱满的种子成绩，严禁空榜：

| 题号 | 类别 | 语言 | 考题内容与高区分度约束 | 预览模式 | 最低单测数 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `t001-physics-pendulum-lab` | `frontend-ui` | `html-single` | 零外部依赖单文件 HTML：双摆混沌物理模拟实验室（RK4 数值积分、能量守恒实时曲线、拖拽设初值、轨迹渐隐、60fps 帧率显示） | `html-iframe` | 15（静态/DOM/脚本结构检查） |
| `t002-zero-dep-markdown` | `core-algorithm` | `python` | 禁止使用第三方解析库，实现 GFM 子集 Markdown 转 HTML 解析器（嵌套引用、代码块转义、表格对齐、安全 XSS 过滤） | `code-diff` | 25+ 边界用例 |
| `t003-async-cache-bugfix` | `bugfix` | `python` | 给定微型异步缓存服务（含惊群击穿、TTL 竞态、LRU 内存泄漏 3 个隐蔽并发 Bug），要求最小改动修复且零回归 | `code-diff` | 20+ 并发与回归用例 |
| `t004-log-slicer-port` | `port` | `rust` | 将给定 Python 日志分析 CLI 工具等价移植为无外部重型依赖的 Rust CLI，要求流式解析、退出码与边界输出 100% 一致 | `code-diff` | 20+ 黑盒 CLI 用例 |
| `t005-dirty-ledger-pipeline` | `data-pipeline` | `python` | 给定含乱码编码、混合时区、重复流水与异常币种的脏账单 CSV，编写清洗汇总脚本输出精确对账 JSON | `code-diff` | 20+ 精度与容错用例 |

- 每道题必须配齐：`task.yaml`、`prompt.md`、`starter/`（如适用）、`tests/` 及 100% 通过测试的 `reference_solution/`。
- **种子提交数据**：覆盖至少 **8 个代表性开源/闭源模型**（跨 `1-shot` / `multi-turn` / `agentic` 赛道），共不少于 **35 条实测提交**；其中 `t001` 需包含至少 4 份真实可渲染、肉眼可见质量差距的单文件 HTML 产物，其他考题包含真实有区分度的代码产物与单测结果，同时内置 1 道 `sandbox` 状态新题和 1 道 `saturated` 状态退役题以完整验证前端全部状态。

---

## 8. 分阶段交付路线图（Batches）

- **Batch 1：核心数据引擎与自动化安全防线**
  - 完成 `models/registry.yaml`、`scripts/schema.py`、`scripts/ranking_engine.py`、`scripts/verify_pr.py`、`scripts/issue_to_pr.py`、`scripts/weekly_maintenance.py` 及全套 `pytest` 单测。
  - 完成 `.github/ISSUE_TEMPLATE/` 与 4 条 `.github/workflows/*.yml`。
- **Batch 2：首批 5 道官方考题与真实种子数据**
  - 完成 `tasks/t001`–`t005`（含 `reference_solution` 全部跑通各自单测）以及 `t006`（sandbox 示例）与 `t007`（saturated 示例）。
  - 完成 8 个模型的 35+ 条真实种子提交，运行 `ranking_engine.py` 产出真实饱满的 `leaderboard.json`。
- **Batch 3：高密度可视化前端（6 大模块全量落地）**
  - 完成 `web/` 全部 6 个核心模块、Light/Dark 主题、URL Query 双向同步、双栏沙箱 iframe 对比、代码高亮 Diff、PNG 分享图导出。
- **Batch 4：端到端验收与 GitHub Pages 上线就绪**
  - 执行全量验证（Python 单测 + 参考答案单测 + 引擎重算 + 前端 TypeScript 严格检查与生产构建 + GitHub Pages 路径冒烟测试），补齐中英文 `README.md` 与贡献指南。