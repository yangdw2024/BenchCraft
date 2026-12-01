import React, { useEffect, useMemo, useState } from 'react';
import { CheckCircle2, Copy, Download, ExternalLink, AlertCircle } from 'lucide-react';
import type {
  ExecutionMode,
  ModelRegistryEntry,
  TaskCategory,
  TaskLeaderboardRow,
} from '../types/leaderboard';
import { buildZipBlob } from '../utils/zipBuilder';
import { resolveRepoSlug } from '../utils/repoLink';

interface SubmitWizardProps {
  models: ModelRegistryEntry[];
  tasks: TaskLeaderboardRow[];
  initialTaskId?: string;
  onNotify: (msg: string) => void;
}

export const SubmitWizard: React.FC<SubmitWizardProps> = ({
  models,
  tasks,
  initialTaskId,
  onNotify,
}) => {
  const [wizardMode, setWizardMode] = useState<'submission' | 'task'>('submission');

  // Submission state
  const [subTaskId, setSubTaskId] = useState(initialTaskId || tasks[0]?.id || '');
  const [subModelId, setSubModelId] = useState(models[0]?.id || '');
  const [tester, setTester] = useState('community_dev');
  const [execMode, setExecMode] = useState<ExecutionMode>('1-shot');
  const [turns, setTurns] = useState(1);
  const [estCost, setEstCost] = useState('0.04');
  const [harness, setHarness] = useState('');
  const [rubricScores, setRubricScores] = useState<Record<string, number>>({});
  const [revRealism, setRevRealism] = useState(5);
  const [revClarity, setRevClarity] = useState(5);
  const [revAnti, setRevAnti] = useState(5);
  const [comment, setComment] = useState('边界用例区分度高，沙箱单测一次性精准验证。');
  const [artifactCode, setArtifactCode] = useState('# Paste or write model generated artifact code here\n');

  // New Task state
  const [taskSlug, setTaskSlug] = useState('t008-mini-cron-parser');
  const [taskAuthor, setTaskAuthor] = useState('your_github_id');
  const [taskTitle, setTaskTitle] = useState('零依赖实现带时区与夏令时支持的 Cron 调度器');
  const [taskCategory, setTaskCategory] = useState<TaskCategory>('core-algorithm');
  const [taskLanguage, setTaskLanguage] = useState<'python' | 'typescript' | 'rust' | 'html-single'>('python');
  const [taskCmd, setTaskCmd] = useState('pytest tests/');
  const [taskTimeout, setTaskTimeout] = useState(20);
  const [autoWeightPct, setAutoWeightPct] = useState(70);
  const [rubricDesc, setRubricDesc] = useState('闰年、月末 31 日与夏令时边界无死循环');
  const [taskPrompt, setTaskPrompt] = useState(
    '# BenchCraft New Task\n\n## 硬性约束\n1. 零第三方依赖。\n2. 通过全部边界时间测试。\n'
  );

  useEffect(() => {
    if (initialTaskId && tasks.some((t) => t.id === initialTaskId)) {
      setSubTaskId(initialTaskId);
      setWizardMode('submission');
    }
  }, [initialTaskId, tasks]);

  const selectedTask = useMemo(
    () => tasks.find((t) => t.id === subTaskId) || tasks[0] || null,
    [tasks, subTaskId]
  );

  useEffect(() => {
    if (!selectedTask) return;
    const init: Record<string, number> = {};
    for (const c of selectedTask.rubric.criteria) {
      init[c.id] = 4.5;
    }
    setRubricScores(init);
  }, [selectedTask?.id]);

  useEffect(() => {
    if (execMode === '1-shot') {
      setTurns(1);
      setHarness('');
    }
  }, [execMode]);

  const today = new Date().toISOString().slice(0, 10);
  const cleanTester = tester.trim().replace(/[^a-zA-Z0-9_-]/g, '') || 'anonymous';
  const cleanSlug = taskSlug.trim().replace(/[^a-z0-9-]/g, '') || 't006-new-task';

  const generated = useMemo(() => {
    if (wizardMode === 'submission') {
      const subId = `${today}-${subModelId}-${cleanTester}`;
      const path = `submissions/${subTaskId}/${subId}/submission.yaml`;
      const rubricYaml = Object.entries(rubricScores)
        .map(([k, v]) => `    ${k}: ${v.toFixed(1)}`)
        .join('\n');
      const costVal = Number.isFinite(Number(estCost)) && estCost.trim() !== '' ? Number(estCost).toFixed(2) : 'null';
      const yaml = `task_id: "${subTaskId}"
model_id: "${subModelId}"
tester: "${cleanTester}"
submitted_at: "${today}"

execution:
  mode: "${execMode}"
  turns: ${execMode === '1-shot' ? 1 : Math.max(1, turns)}
  est_cost_usd: ${costVal}
  agent_harness: ${execMode === '1-shot' || !harness.trim() ? 'null' : `"${harness.trim()}"`}

eval_metadata:
  exact_model_id: "${subModelId}"
  model_snapshot: "${today}"
  temperature: 0.0
  thinking_budget: "default"
  evaluated_at: "${today}"
  environment: "Python 3.11 / Node 20 / Rust stable"
  reproduce_command: "python scripts/run_real_eval.py --model ${subModelId} --task ${subTaskId} --temperature 0.0"

scores:
  # CI 断网沙箱运行 tests/ 后将自动覆写锁定该字段
  auto_pass_rate: 0.0
  rubric_scores:
${rubricYaml || '    code_clarity: 4.5'}

task_review:
  realism: ${revRealism}
  clarity: ${revClarity}
  anti_memorization: ${revAnti}
  comment: "${comment.replace(/"/g, '\\"')}"
`;
      const errors: string[] = [];
      if (!subTaskId) errors.push('请选择考题');
      if (!subModelId) errors.push('请选择模型');
      if (!/^[a-zA-Z0-9](?:[a-zA-Z0-9_-]{0,37}[a-zA-Z0-9])?$/.test(cleanTester)) {
        errors.push('GitHub ID 格式不合法');
      }
      return {
        folderRoot: `submissions/${subTaskId}/${subId}`,
        filePath: path,
        yaml,
        errors,
        issueTemplate: 'submit-result.yml',
        issueTitle: `[Submission] ${subModelId} on ${subTaskId} (${execMode})`,
      };
    } else {
      const autoW = (autoWeightPct / 100).toFixed(2);
      const rubW = ((100 - autoWeightPct) / 100).toFixed(2);
      const yaml = `id: "${cleanSlug}"
title: "${taskTitle.replace(/"/g, '\\"')}"
author: "${taskAuthor.trim() || 'contributor'}"
created_at: "${today}"
category: "${taskCategory}"
language: "${taskLanguage}"
tier: "sandbox"

auto_test:
  command: "${taskCmd.replace(/"/g, '\\"')}"
  timeout_seconds: ${taskTimeout}
  weight: ${autoW}

rubric:
  weight: ${rubW}
  criteria:
    - id: core_boundary
      label: "核心边界与容错"
      description: "${rubricDesc.replace(/"/g, '\\"')}"
    - id: code_clarity
      label: "结构与可读性"
      description: "模块化清晰，无冗余 hack 代码"
`;
      const errors: string[] = [];
      if (!/^t\d{3}-[a-z0-9]+(?:-[a-z0-9]+)*$/.test(cleanSlug)) {
        errors.push('Task ID 须匹配 t006-xxx-yyy 格式');
      }
      if (/[;|&`]|\$\(/.test(taskCmd)) {
        errors.push('CI 命令禁止包含 shell 注入字符');
      }
      return {
        folderRoot: `tasks/${cleanSlug}`,
        filePath: `tasks/${cleanSlug}/task.yaml`,
        yaml,
        errors,
        issueTemplate: 'new-task.yml',
        issueTitle: `[New Task] ${cleanSlug}: ${taskTitle}`,
      };
    }
  }, [
    wizardMode,
    today,
    subTaskId,
    subModelId,
    cleanTester,
    execMode,
    turns,
    estCost,
    harness,
    rubricScores,
    revRealism,
    revClarity,
    revAnti,
    comment,
    cleanSlug,
    taskTitle,
    taskAuthor,
    taskCategory,
    taskLanguage,
    taskCmd,
    taskTimeout,
    autoWeightPct,
    rubricDesc,
  ]);

  const handleCopyYaml = async () => {
    try {
      await navigator.clipboard.writeText(generated.yaml);
      onNotify('已复制标准 YAML 至剪贴板');
    } catch {
      onNotify('剪贴板受限，请手动复制右侧代码框');
    }
  };

  const handleDownloadZip = () => {
    const entries =
      wizardMode === 'submission'
        ? [
            { path: `${generated.folderRoot}/submission.yaml`, content: generated.yaml },
            {
              path: `${generated.folderRoot}/artifact/${selectedTask?.artifact_entrypoint || 'solution.txt'}`,
              content: artifactCode,
            },
          ]
        : [
            { path: `${generated.folderRoot}/task.yaml`, content: generated.yaml },
            { path: `${generated.folderRoot}/prompt.md`, content: taskPrompt },
            {
              path: `${generated.folderRoot}/tests/test_sample.py`,
              content: 'def test_placeholder_edge():\n    assert 1 + 1 == 2\n',
            },
          ];
    const blob = buildZipBlob(entries);
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${wizardMode === 'submission' ? subModelId : cleanSlug}-bundle.zip`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    onNotify(`已打包下载完整 PR 目录结构 (${entries.length} 个文件)`);
  };

  const defaultSlug = useMemo(() => resolveRepoSlug(), []);
  const [customRepoSlug, setCustomRepoSlug] = useState(defaultSlug);
  const activeRepoSlug = customRepoSlug.trim();
  const hasValidRepoSlug = /^[^/\s]+\/[^/\s]+$/.test(activeRepoSlug);
  const issueUrl = hasValidRepoSlug
    ? `https://github.com/${activeRepoSlug}/issues/new?template=${encodeURIComponent(
        generated.issueTemplate
      )}&title=${encodeURIComponent(generated.issueTitle)}&body=${encodeURIComponent(
        `\`\`\`yaml\n${generated.yaml}\n\`\`\``
      )}`
    : '';

  return (
    <div className="space-y-5">
      {/* 4-Step Pipeline Overview */}
      <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-slate-50/70 dark:bg-slate-900/70 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div>
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">
              Zero-Touch GitHub Actions 全自动闭环流水线
            </h2>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              零运维成本（$0/mo）：既可下载完整目录提 PR，也可一键跳转预填 GitHub Issue Form 自动生成 PR。
            </p>
          </div>
          <span className="px-2 py-0.5 rounded bg-emerald-50 dark:bg-emerald-950/60 border border-emerald-200 dark:border-emerald-800 text-emerald-700 dark:text-emerald-300 font-mono text-[11px]">
            Git-as-a-Database
          </span>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
          {[
            ['1', '向导填表 / Issue', '生成标准目录结构与 YAML，零合并冲突'],
            ['2', '断网 Docker 沙箱', 'pr-verify.yml 执行隐藏单测，客观计分'],
            ['3', 'Hash 防篡改锁定', '锁定 auto_pass_rate 与 tests SHA-256'],
            ['4', '每日重算 & Pages', 'ranking_engine.py 重算双榜并部署静态站'],
          ].map(([step, title, desc]) => (
            <div
              key={step}
              className="p-3 rounded-lg bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-800"
            >
              <div className="flex items-center gap-2 mb-1">
                <span className="w-5 h-5 rounded bg-slate-900 dark:bg-indigo-600 text-white font-mono text-[11px] font-bold flex items-center justify-center">
                  {step}
                </span>
                <span className="font-semibold text-slate-900 dark:text-white">{title}</span>
              </div>
              <p className="text-[11.5px] text-slate-500 dark:text-slate-400">{desc}</p>
            </div>
          ))}
        </div>
      </div>

      {/* Interactive Dual-Mode Wizard */}
      <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900/70 overflow-hidden">
        <div className="px-4 py-3 bg-slate-50 dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2">
          <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setWizardMode('submission')}
              className={`px-3 py-1.5 rounded-md font-semibold transition-colors ${
                wizardMode === 'submission'
                  ? 'bg-slate-900 dark:bg-indigo-600 text-white'
                  : 'text-slate-500 dark:text-slate-400'
              }`}
            >
              提交实测成绩 (submission.yaml)
            </button>
            <button
              type="button"
              onClick={() => setWizardMode('task')}
              className={`px-3 py-1.5 rounded-md font-semibold transition-colors ${
                wizardMode === 'task'
                  ? 'bg-slate-900 dark:bg-indigo-600 text-white'
                  : 'text-slate-500 dark:text-slate-400'
              }`}
            >
              贡献新考题 (task.yaml)
            </button>
          </div>

          {generated.errors.length === 0 ? (
            <span className="inline-flex items-center gap-1 text-xs font-medium text-emerald-600 dark:text-emerald-400">
              <CheckCircle2 className="w-4 h-4" /> Schema Valid
            </span>
          ) : (
            <span className="inline-flex items-center gap-1 text-xs font-medium text-rose-600 dark:text-rose-400">
              <AlertCircle className="w-4 h-4" /> {generated.errors[0]}
            </span>
          )}
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-12 divide-y lg:divide-y-0 lg:divide-x divide-slate-200 dark:divide-slate-800">
          {/* Left Form */}
          <div className="lg:col-span-6 p-4 sm:p-5 space-y-3.5 text-xs">
            {wizardMode === 'submission' ? (
              <>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block font-semibold mb-1">考题 (Task)</label>
                    <select
                      value={subTaskId}
                      onChange={(e) => setSubTaskId(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-900 px-2.5 py-1.5"
                    >
                      {tasks.map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.id} · {t.title}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="block font-semibold mb-1">测试模型 (Model)</label>
                    <select
                      value={subModelId}
                      onChange={(e) => setSubModelId(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-900 px-2.5 py-1.5"
                    >
                      {models.map((m) => (
                        <option key={m.id} value={m.id}>
                          {m.name} ({m.provider})
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                  <div>
                    <label className="block font-semibold mb-1">GitHub ID</label>
                    <input
                      type="text"
                      value={tester}
                      onChange={(e) => setTester(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 font-mono"
                    />
                  </div>
                  <div>
                    <label className="block font-semibold mb-1">执行赛道</label>
                    <select
                      value={execMode}
                      onChange={(e) => setExecMode(e.target.value as ExecutionMode)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-900 px-2.5 py-1.5 font-mono"
                    >
                      <option value="1-shot">1-shot</option>
                      <option value="multi-turn">multi-turn</option>
                      <option value="agentic">agentic</option>
                    </select>
                  </div>
                  <div>
                    <label className="block font-semibold mb-1">交互轮数</label>
                    <input
                      type="number"
                      min={1}
                      max={50}
                      disabled={execMode === '1-shot'}
                      value={turns}
                      onChange={(e) => setTurns(Number(e.target.value) || 1)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 font-mono disabled:opacity-50"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block font-semibold mb-1">估算 API 成本 (USD)</label>
                    <input
                      type="text"
                      value={estCost}
                      onChange={(e) => setEstCost(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 font-mono"
                    />
                  </div>
                  <div>
                    <label className="block font-semibold mb-1">Agent Harness (非 1-shot 可填)</label>
                    <input
                      type="text"
                      disabled={execMode === '1-shot'}
                      value={harness}
                      placeholder="claude-code / cursor"
                      onChange={(e) => setHarness(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 font-mono disabled:opacity-50"
                    />
                  </div>
                </div>

                {selectedTask && (
                  <div className="p-3 rounded-lg bg-slate-50 dark:bg-slate-900 border border-slate-200 dark:border-slate-800 space-y-2">
                    <div className="font-semibold">人工 Rubric 评分 (0–5)</div>
                    {selectedTask.rubric.criteria.map((c) => (
                      <div key={c.id}>
                        <div className="flex justify-between text-[11px] mb-0.5">
                          <span>{c.label}</span>
                          <span className="font-mono font-bold">
                            {(rubricScores[c.id] ?? 4.5).toFixed(1)}
                          </span>
                        </div>
                        <input
                          type="range"
                          min={0}
                          max={5}
                          step={0.5}
                          value={rubricScores[c.id] ?? 4.5}
                          onChange={(e) =>
                            setRubricScores((prev) => ({ ...prev, [c.id]: Number(e.target.value) }))
                          }
                          className="w-full"
                        />
                      </div>
                    ))}
                  </div>
                )}

                <div className="p-3 rounded-lg bg-slate-50 dark:bg-slate-900 border border-slate-200 dark:border-slate-800 space-y-2">
                  <div className="font-semibold">考题反评价 (1–5)</div>
                  <div className="grid grid-cols-3 gap-2">
                    {[
                      { label: '真实性', val: revRealism, set: setRevRealism },
                      { label: '清晰度', val: revClarity, set: setRevClarity },
                      { label: '防背题', val: revAnti, set: setRevAnti },
                    ].map((r) => (
                      <div key={r.label}>
                        <div className="flex justify-between text-[11px]">
                          <span>{r.label}</span>
                          <span className="font-mono font-bold">{r.val}</span>
                        </div>
                        <input
                          type="range"
                          min={1}
                          max={5}
                          step={1}
                          value={r.val}
                          onChange={(e) => r.set(Number(e.target.value))}
                          className="w-full"
                        />
                      </div>
                    ))}
                  </div>
                  <input
                    type="text"
                    value={comment}
                    onChange={(e) => setComment(e.target.value)}
                    placeholder="填写实测短评..."
                    className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5"
                  />
                </div>

                <div>
                  <label className="block font-semibold mb-1">
                    产物源码 ({selectedTask?.artifact_entrypoint || 'solution'}) — 用于一键打包 .zip
                  </label>
                  <textarea
                    rows={3}
                    value={artifactCode}
                    onChange={(e) => setArtifactCode(e.target.value)}
                    className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 p-2 font-mono text-[11px]"
                  />
                </div>
              </>
            ) : (
              <>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block font-semibold mb-1">考题 Slug (ID)</label>
                    <input
                      type="text"
                      value={taskSlug}
                      onChange={(e) => setTaskSlug(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 font-mono"
                    />
                  </div>
                  <div>
                    <label className="block font-semibold mb-1">出题人 GitHub ID</label>
                    <input
                      type="text"
                      value={taskAuthor}
                      onChange={(e) => setTaskAuthor(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 font-mono"
                    />
                  </div>
                </div>
                <div>
                  <label className="block font-semibold mb-1">考题标题</label>
                  <input
                    type="text"
                    value={taskTitle}
                    onChange={(e) => setTaskTitle(e.target.value)}
                    className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5"
                  />
                </div>
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="block font-semibold mb-1">分类</label>
                    <select
                      value={taskCategory}
                      onChange={(e) => setTaskCategory(e.target.value as TaskCategory)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-900 px-2.5 py-1.5 font-mono"
                    >
                      <option value="core-algorithm">core-algorithm</option>
                      <option value="frontend-ui">frontend-ui</option>
                      <option value="bugfix">bugfix</option>
                      <option value="port">port</option>
                      <option value="fullstack">fullstack</option>
                    </select>
                  </div>
                  <div>
                    <label className="block font-semibold mb-1">语言</label>
                    <select
                      value={taskLanguage}
                      onChange={(e) =>
                        setTaskLanguage(e.target.value as 'python' | 'typescript' | 'rust' | 'html-single')
                      }
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-900 px-2.5 py-1.5 font-mono"
                    >
                      <option value="python">python</option>
                      <option value="typescript">typescript</option>
                      <option value="rust">rust</option>
                      <option value="html-single">html-single</option>
                    </select>
                  </div>
                </div>
                <div className="grid grid-cols-3 gap-3">
                  <div className="col-span-2">
                    <label className="block font-semibold mb-1">CI 验收命令</label>
                    <input
                      type="text"
                      value={taskCmd}
                      onChange={(e) => setTaskCmd(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 font-mono"
                    />
                  </div>
                  <div>
                    <label className="block font-semibold mb-1">超时 (秒)</label>
                    <input
                      type="number"
                      min={5}
                      max={300}
                      value={taskTimeout}
                      onChange={(e) => setTaskTimeout(Number(e.target.value) || 20)}
                      className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 font-mono"
                    />
                  </div>
                </div>
                <div>
                  <div className="flex justify-between text-[11px] mb-1">
                    <span className="font-semibold">权重配比 (Auto / Rubric)</span>
                    <span className="font-mono font-bold">
                      {autoWeightPct}% / {100 - autoWeightPct}%
                    </span>
                  </div>
                  <input
                    type="range"
                    min={40}
                    max={90}
                    step={10}
                    value={autoWeightPct}
                    onChange={(e) => setAutoWeightPct(Number(e.target.value))}
                    className="w-full"
                  />
                </div>
                <div>
                  <label className="block font-semibold mb-1">人工 Rubric 考察点</label>
                  <input
                    type="text"
                    value={rubricDesc}
                    onChange={(e) => setRubricDesc(e.target.value)}
                    className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5"
                  />
                </div>
                <div>
                  <label className="block font-semibold mb-1">prompt.md 模板</label>
                  <textarea
                    rows={3}
                    value={taskPrompt}
                    onChange={(e) => setTaskPrompt(e.target.value)}
                    className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 p-2 font-mono text-[11px]"
                  />
                </div>
              </>
            )}
          </div>

          {/* Right YAML Preview + Actions */}
          <div className="lg:col-span-6 p-4 sm:p-5 bg-slate-50/70 dark:bg-slate-950/60 flex flex-col justify-between gap-4">
            <div className="space-y-2">
              <div className="px-2.5 py-1 rounded bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 text-[11px] font-mono truncate">
                {generated.filePath}
              </div>
              <pre className="p-4 rounded-xl bg-slate-900 text-slate-100 font-mono text-[11.5px] leading-relaxed overflow-auto max-h-[430px] thin-scroll border border-slate-800">
                {generated.yaml}
              </pre>
            </div>

            <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-slate-200 dark:border-slate-800">
              <button
                type="button"
                onClick={handleCopyYaml}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-slate-900 dark:bg-indigo-600 text-white text-xs font-semibold"
              >
                <Copy className="w-3.5 h-3.5" /> 复制 YAML
              </button>
              <button
                type="button"
                onClick={handleDownloadZip}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-semibold"
              >
                <Download className="w-3.5 h-3.5" /> 下载完整文件夹 (.zip)
              </button>
              {!defaultSlug && (
                <input
                  type="text"
                  aria-label="目标 GitHub 仓库 (owner/repo)"
                  placeholder="owner/repo (例如 yourname/BenchCraft)"
                  value={customRepoSlug}
                  onChange={(e) => setCustomRepoSlug(e.target.value)}
                  className="px-2.5 py-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-xs font-mono w-56"
                />
              )}
              {hasValidRepoSlug ? (
                <a
                  href={issueUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-indigo-200 dark:border-indigo-800 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300 text-xs font-semibold"
                >
                  打开预填 GitHub Issue <ExternalLink className="w-3.5 h-3.5" />
                </a>
              ) : (
                <button
                  type="button"
                  onClick={() => onNotify('请填写 target owner/repo 或在 GitHub Actions 构建中注入 VITE_REPO_SLUG')}
                  className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 text-xs font-semibold"
                >
                  打开预填 GitHub Issue <ExternalLink className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
