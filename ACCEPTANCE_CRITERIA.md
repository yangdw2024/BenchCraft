# BenchCraft 分阶段验收清单 (`ACCEPTANCE_CRITERIA.md`)

本清单将 BenchCraft 开发拆分为 4 个递进批次（Batch 1 – Batch 4）。每个批次均配有**明确的交付物清单**与**可由命令行/脚本自动判定的机器验证条目**；当前批次全部条目全绿通过后，方可进入下一批次。

---

## Batch 1：数据引擎与全自动 CI (Data Engine & Zero-Touch CI)

### 交付物清单
- `requirements.txt`（仅声明 `PyYAML`、`pytest`、`pytest-json-report`）
- `models/registry.yaml`（涵盖主流闭源与开源模型注册表）
- `scripts/schema.py`（实现 `SPEC.md` 第 4 节全量 Schema、正则、范围与跨文件引用校验）
- `scripts/ranking_engine.py`（升级支持：双榜核心算法、赛道隔离、分类真实重算 Elo、100x Bootstrap CI、贡献者荣誉榜积分与徽章、Artifact 安全拷贝与索引导出）
- `scripts/verify_pr.py`（PR 准入校验：变更文件防篡改检查、Schema 检查、Docker 断网沙箱 / `--local-sandbox` 执行、`auto_pass_rate` 强制核验与 `--lock` 覆写、PR Markdown 报告输出）
- `tests/`（平台引擎与校验器单元测试套件）
- `.github/workflows/pr-verify.yml`、`.github/workflows/build-deploy.yml`
- `.github/ISSUE_TEMPLATE/submit-result.yml`、`.github/ISSUE_TEMPLATE/new-task.yml`

### 可机器验证条目
| 编号 | 验证目标 | 机器验证命令与通过断言 |
| :--- | :--- | :--- |
| **B1-01** | 零重型依赖合规 | 解析 `requirements.txt` 及 `scripts/*.py` import 列表：仅允许 Python 标准库、`yaml`、`pytest`；不含 `numpy`/`pandas`/`scipy`/`pydantic` 等重型库（退出码 `0`）。 |
| **B1-02** | 引擎与校验单元测试全绿 | 运行 `python -m pytest tests/ -v`，退出码为 `0` 且测试用例数 `>= 20`，覆盖：Schema 正/负向用例、权重和校验、Elo 单调性与居中、Bootstrap 确定性、Saturated 自动判定、赛道隔离、贡献者计分、防路径穿越与 `tests/` 防篡改。 |
| **B1-03** | 引擎输出契约与确定性 | 连续两次运行 `python scripts/ranking_engine.py` 生成 `web/src/data/leaderboard.json`，退出码 `0`；校验 JSON 包含 `schema_version`、`summary`、`models_registry`、`models_leaderboard`、`tasks_leaderboard`、`contributors_leaderboard`、`artifacts_index`，且两次输出除 `generated_at`/`git_sha` 外字节级一致。 |
| **B1-04** | PR 校验器负向拦截 | 单元测试或临时夹具调用 `scripts/verify_pr.py` 验证以下场景均返回**非 0 退出码**：篡改 `tasks/*/tests/`、`1-shot` 且 `turns != 1`、`rubric_scores` 键不匹配、权重和不等于 `1.0`、超 `512 KB` 或包含 `.exe`/符号链接的 artifact、虚报高于实测的 `auto_pass_rate`。 |
| **B1-05** | CI 工作流与表单 YAML 合法性 | 使用 `python -c` + `yaml.safe_load` 校验 `.github/workflows/*.yml` 与 `.github/ISSUE_TEMPLATE/*.yml` 全部合法；断言 `pr-verify.yml` 包含 `--network=none`，`build-deploy.yml` 包含 `schedule` Cron 与 `deploy-pages`。 |

---

## Batch 2：高密度可视化前端与核心交互 (High-Density Visual Frontend & Core Interactions)

### 交付物清单
- `web/` 完整前端工程（`package.json`、`tsconfig.json`、`vite.config.ts`、`tailwind.config.*`、`index.html`）
- `web/src/types/leaderboard.ts`（与 `leaderboard.json` 严格对应的 TypeScript 接口定义）
- 五大核心业务组件与完整交互：
  1. `ModelLeaderboard`：赛道切换、真实分类筛选、开源/预览/Provisional 筛选、表头双向排序、Elo 误差棒表格、行展开考题明细 + 跳转 Arena、Recharts 帕累托性价比散点图
  2. `TaskBenchmarks`：Tier 筛选 Pills、质量分/区分度排行表、Recharts 质量四象限散点图、Task Detail Modal（`prompt.md` 一键复制、CI 与 Rubric 细则、实测评论、评分模拟预演、跳去交卷）
  3. `ArtifactArena`：考题与双提交选择器、指标对比栏、`html-single` 双栏安全沙盒 `<iframe sandbox="allow-scripts">`（含重载/源码切换）、`code` 双栏多文件与行级 Diff 查看器
  4. `ContributorsHall`：综合/出题/实测榜单切换、积分拆解、荣誉徽章、点击展开贡献明细
  5. `SubmitGenerator`：4 步 Zero-Touch CI 流水线图解、`submission.yaml` / `task.yaml` 实时表单（下拉项取自 `leaderboard.json`）、前端实时 Schema 校验、复制 YAML 与预填 GitHub Issue 链接生成

### 可机器验证条目
| 编号 | 验证目标 | 机器验证命令与通过断言 |
| :--- | :--- | :--- |
| **B2-01** | TypeScript 严格类型检查 | 运行 `cd web && npm run typecheck`（`tsc --noEmit`），退出码 `0`，零类型错误与隐式 `any`。 |
| **B2-02** | 生产环境静态打包成功 | 运行 `cd web && npm run build`，退出码 `0`，产出 `web/dist/index.html` 与 JS/CSS 静态 bundle。 |
| **B2-03** | 防偷懒静态代码扫描 | 对 `web/src/` 执行正则扫描：`TODO`、`FIXME`、`Coming Soon`、`categoryOffset`、`() => {}` 匹配行数为 `0`。 |
| **B2-04** | 安全隔离静态断言 | 扫描 `web/src/` 中所有 `<iframe` 标签：全部包含 `sandbox="allow-scripts"` 且 `allow-same-origin` 出现次数为 `0`。 |
| **B2-05** | 数据 100% 驱动验证 | 使用合成测试数据或切换仓库数据集重新运行 `ranking_engine.py` 后，不修改任何 `web/src/*.ts(x)` 代码直接执行 `npm run build`，断言页面逻辑动态读取 `leaderboard.json` 中模型数与考题数且无硬编码常量。 |
| **B2-06** | 组件渲染与空状态测试 | 运行 `cd web && npm test`（Vitest / React Testing Library），退出码 `0`：覆盖 5 个 Tab 渲染、空数据集渲染不崩溃、筛选器联动及 Artifact Arena 对比切换。 |

---

## Batch 3：首批 5 道高质量考题与真实沙箱单测 (Initial 5 Tasks & Real Sandbox Submissions)

### 交付物清单
- `tasks/` 下 **5 道**结构完整、包含真实可运行 `tests/` 的高质量考题：
  1. `t001-mini-markdown-zero-dep`（`core-algorithm`, `python`, `core`）：零依赖 GFM 子集 Markdown 解析器（含嵌套引用、围栏代码块、表格、ReDoS 性能与反 XSS 单测）
  2. `t002-html-2d-rigid-physics`（`frontend-ui`, `html-single`, `core`）：单文件 HTML5 Canvas 2D 刚体碰撞物理沙盒（含 Node.js 逻辑/DOM 验证单测，供 Artifact Arena 实景渲染）
  3. `t003-async-queue-deadlock-fix`（`bugfix`, `python`, `core`）：微型异步任务队列并发死锁与内存泄漏修复（含带缺陷 `starter/` 与并发 pytest 压测）
  4. `t004-logslice-cli-port`（`port`, `typescript`, `verified`）：将 `starter/` 中的结构化日志切片 Python CLI 无损移植为 Node/TypeScript CLI（含多组黑盒 stdout/stderr/exit-code 差分验证）
  5. `t005-kanban-undo-json-app`（`frontend-ui`, `html-single`, `sandbox`）：带 30 步撤销栈与损坏 JSON 拦截的单文件极简看板应用（展示 `sandbox` 晋升进度条并提供第二组 HTML 沙盒对比）
- `submissions/` 下的首批社区实测交卷：
  - 覆盖至少 **5 个模型**、至少 **3 位独立测试者**、涵盖 **`1-shot` / `multi-turn` / `agentic` 三条赛道**。
  - 每份提交均含真实可运行 `artifact/` 源码，且不同模型实现对边界条件存在真实差异（如部分模型未处理 ReDoS、部分漏掉特定边界用例），使分数呈现自然梯度。

### 可机器验证条目
| 编号 | 验证目标 | 机器验证命令与通过断言 |
| :--- | :--- | :--- |
| **B3-01** | 考题规模与分布达标 | 校验 `tasks/*/task.yaml` 数量 `>= 5`，覆盖 `core`、`verified`、`sandbox` 至少 3 种 tier 与 `>= 4` 种 category，每道题均存在非空 `prompt.md` 与 `tests/`。 |
| **B3-02** | 全量真实沙箱判卷一致 | 运行 `python scripts/verify_pr.py --all --local-sandbox`，退出码 `0`：真实执行每一份提交的 `auto_test.command`，断言每份 `submission.yaml` 的 `auto_pass_rate` 与实测通过率误差 `< 0.001`。 |
| **B3-03** | 真实区分度反造假检查 | 读取 `leaderboard.json -> tasks_leaderboard`：所有 `core` 考题满足 `models_tested >= 3`、`stdev_score > 5.0`、`mean_score < 95.0`，不存在全员 100% 虚高或零区分度题。 |
| **B3-04** | 双榜与 Artifact 导出完整 | 运行 `python scripts/ranking_engine.py`，退出码 `0`：三条赛道 `models_leaderboard` 均有有效排名数据、`contributors_leaderboard` 非空、`artifacts_index` 中列出的每一份文件在 `web/public/artifacts/` 下真实存在。 |

---

## Batch 4：GitHub Pages 部署与端到端自检 (GitHub Pages Deployment & E2E Self-Check)

### 交付物清单
- 生产级 `.github/workflows/build-deploy.yml`（含 `permissions`、子路径 `VITE_BASE_PATH` 注入、`.nojekyll` 生成、`deploy-pages` 步骤）
- `scripts/e2e_check.py`（自动化启动本地静态 HTTP 服务 + 端到端巡检脚本）
- 根目录 `README.md` 与 `.gitignore`
- 归档或清理根目录早期草稿文件（`benchcraft_v1_0.html`、`folder.txt`、`models_registry.yaml`、`tasks-id.yaml`、`submissions_task-id.yaml`）

### 可机器验证条目
| 编号 | 验证目标 | 机器验证命令与通过断言 |
| :--- | :--- | :--- |
| **B4-01** | 冷启动全链路构建通过 | 单条串联命令退出码 `0`：`python -m pytest tests/ -v && python scripts/verify_pr.py --all --local-sandbox && python scripts/ranking_engine.py && cd web && npm run typecheck && npm test && npm run build`。 |
| **B4-02** | GitHub Pages 子路径兼容 | 执行 `VITE_BASE_PATH=/BenchCraft/ npm run build`（于 `web/` 下），退出码 `0`；检查 `web/dist/index.html` 中资源引用均以 `/BenchCraft/` 开头，且子路径部署下 Artifact 预览路径正确解析。 |
| **B4-03** | 端到端浏览器零报错巡检 | 运行 `python scripts/e2e_check.py`，退出码 `0`：本地静态服务托管 `web/dist/`，自动巡检全部 5 个 Tab、筛选切换、Task Detail Modal、Artifact Arena 双栏 iframe 与代码 Diff、YAML 生成器，断言控制台 `console.error == 0`、`pageerror == 0`、HTTP `>= 400` 响应数为 `0`。 |
| **B4-04** | 仓库卫生与忽略规则 | 检查根目录无临时测试残余；`.gitignore` 覆盖 `web/node_modules/`、`web/dist/`、`__pycache__/`、`.pytest_cache/`、`.venv/`。 |

---

## 总验收门禁矩阵 (Summary Gate Matrix)

| 批次 | 核心门禁命令 | 阻塞条件 |
| :--- | :--- | :--- |
| **Batch 1** | `python -m pytest tests/ -v && python scripts/ranking_engine.py` | 任意测试失败、出现重型依赖、防篡改校验失效 |
| **Batch 2** | `cd web && npm run typecheck && npm test && npm run build` | 存在 `TODO`/假数据/空按钮/不安全 iframe 属性 |
| **Batch 3** | `python scripts/verify_pr.py --all --local-sandbox && python scripts/ranking_engine.py` | 实测通过率与 YAML 不符、全员满分无区分度、产物文件缺失 |
| **Batch 4** | `python scripts/e2e_check.py` + 全链路冷构建 | 浏览器控制台报错、子路径 404、静态导出资源缺失 |
