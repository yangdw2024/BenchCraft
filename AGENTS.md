# BenchCraft Agent 协作规范与防偷懒红线 (`AGENTS.md`)

本文件约束所有参与 BenchCraft 开发的 AI Agent 与人类维护者。任何违反下列红线的改动均视为**验收不通过**，不得提交或汇报完成。

---

## 1. 绝对红线 (Non-Negotiable Red Lines)

### 红线 1：严禁硬编码假数据 (Zero Hardcoded / Mock Data)
1. **前端零假数据**：`web/src/**` 中**严禁**出现任何硬编码的模型列表、考题列表、贡献者名单、代码片段、模拟评论或通过前端硬编码偏移量伪造分数（如原型 `benchcraft_v1_0.html` 中的 `modelsData`、`tasksData`、`categoryOffset` 仅作视觉结构参考，**绝不可**复制到 `web/src/`）。
2. **单一数据来源**：前端页面展示的每一个榜单指标、置信区间、类别 Elo、考题 Prompt、贡献者积分、Artifact 源码与 HTML 实景，必须 **100% 来源于** `scripts/ranking_engine.py` 生成的 `web/src/data/leaderboard.json` 与 `web/public/artifacts/`。
3. **测试成绩零造假**：Batch 3 及以后所有 `submissions/<task>/<sub_id>/submission.yaml` 中的 `auto_pass_rate` **严禁手写编造**。每一份交卷的 `auto_pass_rate` 必须通过 `verify_pr.py` 真实运行对应考题 `tests/` 得出，且提交目录中的 `artifact/` 必须是真实可运行代码。

### 红线 2：严禁空按钮、死链与 `TODO` 占位组件 (Zero Dead Controls & Placeholders)
1. **零占位符**：代码中严禁残留 `TODO`、`FIXME`、`Placeholder`、`Coming Soon`、`Mock` 提示卡或未接线组件。
2. **零空操作回调**：所有按钮、Tab、下拉框、复选框、排序表头、模态框、剪贴板复制、Artifact 对比选择器、沙盒 iframe 重载与 Issue 链接生成器必须全部绑定真实有效逻辑，并妥善处理空状态（Empty State）与异常边界（如无样本、复制失败、缺少产物文件）。

### 红线 3：严守零成本与安全边界 (Zero-Cost & Security Boundaries)
1. **零后端成本**：严禁引入任何需要常驻服务器进程、外部数据库、付费 API 或非 GitHub 原生托管的方案。
2. **沙盒 XSS 绝对隔离**：Artifact Arena 渲染 `html-single` 产物时，`<iframe sandbox="allow-scripts">` **严禁**包含 `allow-same-origin`、`allow-top-navigation` 或 `allow-popups-to-escape-sandbox`。
3. **引擎防注入与防穿越**：`scripts/schema.py` 与 `scripts/verify_pr.py` 必须严格校验路径（禁止 `..` 路径穿越、绝对路径、符号链接）、校验测试命令白名单（禁止 shell 元字符注入）、禁止交卷 PR 篡改 `tasks/*/tests/**`。
4. **零重型依赖与确定性**：`scripts/ranking_engine.py` 只能依赖 Python 3.11+ 标准库与 `PyYAML`（禁止引入 numpy/pandas/scipy/pydantic 等），且必须使用固定随机种子（`42`）与排序后的文件遍历顺序，保证连续运行输出确定一致。

### 红线 4：强制自检门禁 (Mandatory Verification Gate)
在每次向用户汇报阶段完成前，**必须**亲自运行所有对应检查命令并确认全部返回退出码 `0`（全绿），不得口头宣称“应该没问题”，不得跳过或放宽断言：
- **Python 引擎与数据变更**：
  ```bash
  python -m pytest tests/ -v
  python scripts/verify_pr.py --all --local-sandbox
  python scripts/ranking_engine.py
  ```
- **前端代码变更**：
  ```bash
  cd web && npm run typecheck && npm run build
  ```
  并执行静态扫描，确认 `web/src/` 内 `TODO`、`FIXME`、`Coming Soon`、`() => {}`、`allow-same-origin` 命中数为 `0`。
- **端到端验证（Batch 4）**：
  启动本地静态服务器托管 `web/dist/`，通过自动化脚本与无头浏览器巡检全部 5 个视图，确保控制台 `error == 0`、未捕获异常 `== 0`、HTTP `>= 400` 资源请求 `== 0`。

---

## 2. 开发纪律与协作工作流 (Engineering Discipline)

1. **严格按批次推进**：遵循 `ACCEPTANCE_CRITERIA.md` 中 **Batch 1 → Batch 2 → Batch 3 → Batch 4** 的顺序执行。未获得用户明确确认前，不提前偷跑下一批次业务代码。
2. **契约先行（Schema-First）**：若需调整字段或统计口径，必须同步更新：
   1. `SPEC.md` 数据协议章节
   2. `scripts/schema.py` 与 `scripts/ranking_engine.py`
   3. `tests/` 单元测试
   4. `web/src/types/leaderboard.ts` 与前端消费组件
3. **禁止破坏现有原型（直到对应迁移批次）**：在 Batch 1/2 迁移完成前，不随意删除根目录参考文件；Batch 4 收尾时统一归档或清理历史草稿文件，保持主仓库整洁。
4. **如实汇报**：最终回复中仅陈述在本会话中真实读取过的文件路径、符号名称、真实执行过的命令及完整实测结果；遇到环境缺失（如 Docker 未安装需降级为 `--local-sandbox`）必须如实说明验证范围与边界。
