# BenchCraft — Zero-Cost, GitHub-Native Dual AI Benchmark

> **Notice — Demo Dataset Active (`is_demo_dataset: true`):** The seed leaderboard currently bundled in `models/registry.yaml` and `submissions/` uses **synthetic/demo entries** solely to verify the platform pipeline and UI. It is **not** a live ranking of real model capabilities. See [Switching to Real Benchmark Data](#切换真实评测数据清理内置示例提交) to reset to production mode.

**BenchCraft** 是一个**全链路零服务器费用（\$0/月）**、**Git-as-a-Database**、完全自动化的双边 AI 模型实战评测平台。通过 GitHub Repo + GitHub Actions 断网沙箱 + GitHub Pages，实现**「模型天梯榜 × 神题精选榜 × 贡献者荣誉榜 × 产物实景对比（Artifact Arena）」**的闭环治理。

---

## 核心特性

1. **双边排行榜与防刷榜引擎**（[`scripts/ranking_engine.py`](scripts/ranking_engine.py)）
   - **模型天梯榜**：`1-shot` / `Multi-turn` / `Agentic` 三条赛道完全隔离，采用加权 Bradley-Terry Elo + 100 次确定性 Bootstrap 95% 置信区间（`random.Random(42)`）。
   - **帕累托性价比前沿**：对数成本散点图自动标记同价位最优解，并将自部署/零 API 成本模型（`avg_task_cost_usd: null`）单独锚定在左侧安全区，彻底避免对数坐标 NaN 或节点丢失。
   - **神题精选榜与生命周期状态机**：`Sandbox` → `Verified` → `Core`（1.2x 权重）→ `Saturated`（均分 ≥ 95% 自动建议退役移出计分池）。
2. **Head-to-Head 产物实景对比（Artifact Arena）**
   - `html-single` 题目支持**双栏隔离沙盒** `<iframe sandbox="allow-scripts">`（严格禁止 `allow-same-origin`）实时互动对比与盲测模式。
   - `code` 题目支持多文件代码高亮、行级 Diff 以及 CI 单测用例逐条通过率对比。
   - 支持导出模型详情与双模型 PK 战报图（PNG）及双向 URL Query 分享链接。
3. **Zero-Touch GitHub Actions 流水线**
   - [`pr-verify.yml`](.github/workflows/pr-verify.yml)：PR 校验防篡改 + `scripts/Dockerfile.sandbox` 断网（`--network=none`）重跑 `tests/` 核验与锁定 `auto_pass_rate` + 验证所有考题 `reference_solution/` 100% 通过。
   - [`issue-to-pr.yml`](.github/workflows/issue-to-pr.yml)：零门槛 GitHub Issue Form 自动解析并创建标准化 PR。
   - [`weekly-maintenance.yml`](.github/workflows/weekly-maintenance.yml)：每周自动巡检并提示 `Sandbox → Verified` 晋升与 `Saturated` 退役。
   - [`build-deploy.yml`](.github/workflows/build-deploy.yml)：合并 `main` 或每日 UTC 00:00 重算榜单 JSON、打包静态资源并发布至 GitHub Pages。

---

## 仓库目录结构

```text
BenchCraft/
├── .github/
│   ├── ISSUE_TEMPLATE/        # 免 Git 网页交卷 / 出题 / 评题表单
│   └── workflows/             # pr-verify / issue-to-pr / weekly-maintenance / build-deploy
├── models/registry.yaml       # 模型注册表与 is_demo_dataset 演示开关
├── tasks/<task_id>/           # 考题目录（task.yaml, prompt.md, starter/, tests/, reference_solution/）
├── submissions/<task_id>/     # 模型交卷记录（submission.yaml + artifact/）
├── scripts/                   # 零重型依赖 Python 引擎、沙箱校验、Demo 清理与 E2E 巡检
├── tests/                     # 平台引擎、Schema 与自动化工作流 pytest 测试
├── web/                       # React + TypeScript + Tailwind + Recharts 纯静态前端
└── SPEC.md / AGENTS.md / ACCEPTANCE_CRITERIA.md
```

---

## 1 分钟本地运行与校验

### 前置条件
- Python 3.11+（`PyYAML`、`pytest`、`pytest-json-report`）
- Node.js 20+
- Rust `rustc`（可选，用于本地运行 `t004` Rust 移植题差分单测）

### 运行全链路引擎与前端构建

```bash
# 1. 安装 Python 与前端依赖
pip install -r requirements.txt
cd web && npm ci && cd ..

# 2. 本地沙箱校验所有考题参考答案与交卷记录，并生成排行榜 JSON
python scripts/verify_pr.py --all --local-sandbox --verify-references
python scripts/ranking_engine.py
python scripts/weekly_maintenance.py --dry-run

# 3. 运行后端单元测试
python -m pytest tests/ -v

# 4. 构建前端（模拟 GitHub Pages 子路径）并执行端到端浏览器巡检
cd web && VITE_BASE_PATH=/BenchCraft/ npm run build && cd ..
python scripts/e2e_check.py --base-path /BenchCraft/
```

---

## 切换真实评测数据（清理内置示例提交）

当前仓库预设了 `is_demo_dataset: true`（在 [`models/registry.yaml`](models/registry.yaml) 中配置）以及 7 道示例考题的种子提交，用于验证平台完整交互。切换为您的真实评测结果时：

```bash
# 预览将清理的文件与配置变更（不会删除任何文件）
python scripts/reset_demo_data.py --dry-run

# 确认执行：清空示例提交、导出空白榜单并将 is_demo_dataset 置为 false
python scripts/reset_demo_data.py --apply
```

---

## 提交实测结果或贡献新考题

- **网页零门槛参与**：访问 **「交卷 / 出题向导」** 页面填写表单，点击一键生成预填好的 GitHub Issue 链接，提交后由 `issue-to-pr.yml` 自动生成标准 PR。
- **开发者 PR 参与**：向 `submissions/<task_id>/<YYYY-MM-DD>-<model_id>-<tester>/` 添加 `submission.yaml` 与 `artifact/`，本地可先运行 `python scripts/verify_pr.py --submission <path> --local-sandbox --lock` 自检后发起 PR。

---

## GitHub 上线配置检查清单（首次启用）

1. 在仓库 **Settings → Pages → Build and deployment** 中将 Source 设为 **GitHub Actions**。
2. 在 **Settings → Actions → General → Workflow permissions** 中开启 **Read and write permissions** 并勾选 **Allow GitHub Actions to create and approve pull requests**（供 `issue-to-pr.yml` 自动开 PR）。
3. 将全部改动推送至 `main` 分支，等待 **Build & Deploy BenchCraft Pages** 工作流完成即自动发布上线。

---

## License

[MIT](./LICENSE)
