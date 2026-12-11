# BenchCraft — Zero-Cost, GitHub-Native Dual AI Benchmark

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24932678.svg)](https://doi.org/10.5281/zenodo.24932678)
[![Release](https://img.shields.io/github/v/release/yangdw2024/BenchCraft?style=flat-square&color=2563eb&label=Release)](https://github.com/yangdw2024/BenchCraft/releases) [![CI](https://img.shields.io/github/actions/workflow/status/yangdw2024/BenchCraft/ci.yml?branch=main&style=flat-square&logo=githubactions&logoColor=white&label=CI)](https://github.com/yangdw2024/BenchCraft/actions/workflows/ci.yml) [![License](https://img.shields.io/github/license/yangdw2024/BenchCraft?style=flat-square)](LICENSE) [![Platform](https://img.shields.io/badge/platform-Windows_%7C_macOS_%7C_Linux-475569?style=flat-square)](https://yangdw2024.github.io/BenchCraft/)

**Live Leaderboard:** https://yangdw2024.github.io/BenchCraft/

![BenchCraft Automated Verification Harness Demo](docs/media/demo.gif)

**BenchCraft** 是一个**全链路零服务器费用（\$0/月）**、**Git-as-a-Database**、完全自动化的双边 AI 模型实战评测平台。通过 GitHub Repo + GitHub Actions 断网容器沙箱（`--network=none`）+ GitHub Pages，实现**「模型天梯榜 × 跨领域高区分度题库 × 贡献者荣誉榜 × 产物实景对比（Artifact Arena）」**的闭环治理。

---

## 核心特性

1. **32 道跨领域硬核题库（30 道认证题 + 1 沙盒 + 1 饱和归档，全部参考答案 100% 校验）**
   - 覆盖五大工程赛道：核心算法（Markdown+ReDoS、Cron+DST、RGA CRDT、B+Tree+MVCC+WAL、Hindley-Milner 类型推导、DRed 分层 Datalog、CDCL+差分 SMT、Merkle Patricia Trie、SSA+SCCP 编译器优化、富文本 OT Delta）、工程修 Bug（异步队列死锁、Raft 共识、HTTP/2+HPACK、PikeVM 正则、LSM-Tree 存储引擎、Cahill/Fekete SSI 数据库、QUIC RFC 9002 拥塞控制）、跨语言 Rust 移植（LogSlice / Unified Diff / mini-`jq` / 闭包+GC 字节码 VM / WebAssembly WAT 解释器）、全栈工程（脏数据清洗、内存 SQL、多维资源 DAG、层级精确整数 GCRA 配额网格）、以及前端单文件交互（2D 物理引擎、公式电子表格、2D 矢量 CAD 布尔内核、程序化 Shader 节点图工作室）。
   - 每道题均附带独立 `tests/`（15–22 项真实自动化测试 + 随机差分 Fuzz + `pytest-timeout` 单用例超时隔离）与经 CI 断网沙箱验证 100% 通过的 `reference_solution/`。
2. **自定义评分逻辑与专属竞技场工坊（Custom Scoring & Arena Studio）**
   - 基于同一份断网 Docker 真实实测数据，在浏览器本地实时切换 **SWE-bench 严苛 Pass@1**、**去饱和高难 Crucible**、**Artificial Analysis 性价比优先**、**系统可靠性**、**前端 WebDev** 或完全自定义权重/公式/题集，实时查看 `Δ Rank` 波动、逐题热力矩阵，并支持一键分享专属规则链接与 JSON 导入导出。
3. **AI 评测生态与模型聚合导航（Benchmarks & Aggregators Hub）**
   - 由 `resources/ecosystem.yaml` 驱动，收录 14 家全球权威模型评测榜单站与 12 家 OpenAI 兼容聚合路由平台，便于交叉对照外部基准与接入实测数据源。
2. **强制可复现评测元数据（`eval_metadata`）与隐私防泄漏校验**
   - 每份 `submission.yaml` 强制记录 `exact_model_id`、`model_snapshot`、`temperature`、`thinking_budget`、`evaluated_at`、`environment` 与脱敏 `reproduce_command`。
   - `scripts/schema.py` 在本地与 CI 双端自动拦截 API Key、Token、内网地址及本机绝对路径，确保仓库零敏感信息泄漏。
3. **双边排行榜与 Artifact Arena**
   - 加权 Bradley-Terry Elo + 100 次确定性 Bootstrap 95% 置信区间（`random.Random(42)`）+ 对数成本帕累托前沿图。
   - `html-single` 题目支持双栏 `<iframe sandbox="allow-scripts">` 实时互动对比；`code` 题目支持多文件代码高亮、并排 Diff 与逐条单测通过状态对比。
4. **Zero-Touch GitHub Actions 流水线**
   - [`pr-verify.yml`](.github/workflows/pr-verify.yml)：基于 `scripts/Dockerfile.sandbox`（Python 3.11 + Node.js 20 + Rust + `tzdata`）在 `--network=none` 断网容器内重跑全部单测并核验 `reference_solution/`。
   - [`ci.yml`](.github/workflows/ci.yml)：覆盖 `main` 分支 `push`/`pull_request` 的 Python `pytest`、Rust `cargo check` 与前端 `typecheck / vitest / build`。
   - [`issue-to-pr.yml`](.github/workflows/issue-to-pr.yml) & [`weekly-maintenance.yml`](.github/workflows/weekly-maintenance.yml) & [`build-deploy.yml`](.github/workflows/build-deploy.yml)。

---

## 1 分钟本地运行与复现

```bash
# 1. 安装 Python 与前端依赖
pip install -r requirements.txt
cd web && npm ci && cd ..

# 2. 复现单模型实测（通过环境变量传入您的 OpenAI 兼容接口与密钥，绝不写入仓库）
export BENCHCRAFT_API_BASE="https://your-endpoint/v1"
export BENCHCRAFT_API_KEY="your-api-key"
python scripts/run_real_eval.py --model claude-sonnet-5-5 --task t001-mini-markdown-zero-dep --temperature 0.0

# 3. 本地沙箱校验所有考题参考答案与交卷记录，并生成排行榜 JSON
python scripts/verify_pr.py --all --local-sandbox --verify-references
python scripts/ranking_engine.py

# 4. 运行平台单元测试与前端子路径端到端巡检
python -m pytest tests/ -v
cd web && VITE_BASE_PATH=/BenchCraft/ npm run build && cd ..
python scripts/e2e_check.py --base-path /BenchCraft/
```

---

## 仓库目录结构

```text
BenchCraft/
├── .github/
│   ├── ISSUE_TEMPLATE/        # 免 Git 网页交卷 / 出题 / 评题表单
│   └── workflows/             # ci / pr-verify / issue-to-pr / weekly-maintenance / build-deploy
├── models/registry.yaml       # 真实评测模型注册表 (is_demo_dataset: false)
├── tasks/<task_id>/           # 32 道考题（task.yaml, prompt.md, starter/, tests/, reference_solution/）
├── submissions/<task_id>/     # 真实模型交卷记录（submission.yaml + eval_metadata + artifact/）
├── scripts/                   # 零重型依赖 Python 引擎、沙箱校验、实测执行器与 E2E 巡检
├── tests/                     # 平台引擎、Schema、安全与工作流 pytest 测试
├── web/                       # React + TypeScript + Tailwind + Recharts 纯静态前端
└── SPEC.md / AGENTS.md / ACCEPTANCE_CRITERIA.md / LICENSE
```

---

## License

[MIT](./LICENSE)

---

## Governance & Resources

- **Interactive Website**: [https://yangdw2024.github.io/BenchCraft/](https://yangdw2024.github.io/BenchCraft/)
- **Trust & Policies**: [Security Policy](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [Changelog](CHANGELOG.md)
