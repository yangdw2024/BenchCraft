import React, { useMemo, useState } from 'react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { Copy, Download, ExternalLink, X } from 'lucide-react';
import type { TaskLeaderboardRow, TaskTier, ThemeMode } from '../types/leaderboard';

interface TaskWorkbenchProps {
  tasks: TaskLeaderboardRow[];
  selectedTaskId: string;
  theme: ThemeMode;
  onSelectTask: (taskId: string) => void;
  onInspectArtifact: (taskId: string, modelId: string) => void;
  onGoSubmitForTask: (taskId: string) => void;
  onNotify: (msg: string) => void;
}

const TIER_META: Record<TaskTier, { label: string; badge: string; color: string }> = {
  core: {
    label: 'Core 镇站题',
    badge: 'bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-300 border-indigo-200 dark:border-indigo-800',
    color: '#6366f1',
  },
  verified: {
    label: 'Verified 认证题',
    badge: 'bg-emerald-50 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800',
    color: '#10b981',
  },
  sandbox: {
    label: 'Sandbox 沙盒池',
    badge: 'bg-amber-50 dark:bg-amber-950/60 text-amber-800 dark:text-amber-300 border-amber-200 dark:border-amber-800',
    color: '#f59e0b',
  },
  saturated: {
    label: 'Saturated 已退役',
    badge: 'bg-rose-50 dark:bg-rose-950/60 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-800',
    color: '#f43f5e',
  },
};

const LIFECYCLE_STEPS: TaskTier[] = ['sandbox', 'verified', 'core', 'saturated'];

export const TaskWorkbench: React.FC<TaskWorkbenchProps> = ({
  tasks,
  selectedTaskId,
  theme,
  onSelectTask,
  onInspectArtifact,
  onGoSubmitForTask,
  onNotify,
}) => {
  const [tierFilter, setTierFilter] = useState<'all' | TaskTier>('all');

  const filteredTasks = useMemo(
    () => tasks.filter((t) => tierFilter === 'all' || t.tier === tierFilter),
    [tasks, tierFilter]
  );

  const activeTask = useMemo(
    () => tasks.find((t) => t.id === selectedTaskId) || null,
    [tasks, selectedTaskId]
  );

  const base = import.meta.env.BASE_URL || '/';
  const dark = theme === 'dark';

  const copyPrompt = async (prompt: string, taskId: string) => {
    try {
      await navigator.clipboard.writeText(prompt);
      onNotify(`已复制 ${taskId} 的标准 prompt.md`);
    } catch {
      onNotify('剪贴板受限，请手动选中复制');
    }
  };

  return (
    <div className="space-y-4">
      {/* Tier Pills + Quadrant Scatter */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-5 border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900/70 p-4 flex flex-col justify-between gap-3">
          <div>
            <h2 className="text-sm font-bold text-slate-900 dark:text-white mb-1">
              神题精选榜 · 生命周期治理
            </h2>
            <p className="text-xs text-slate-500 dark:text-slate-400 leading-relaxed">
              新题从 Sandbox 起步；累计 ≥3 模型且 ≥3 实测者且质量分 ≥4.0 自动建议晋升 Verified；均分 ≥95% 自动标记 Saturated 退役。
            </p>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {(['all', 'core', 'verified', 'sandbox', 'saturated'] as const).map((tier) => {
              const count = tier === 'all' ? tasks.length : tasks.filter((t) => t.tier === tier).length;
              return (
                <button
                  key={tier}
                  type="button"
                  onClick={() => setTierFilter(tier)}
                  className={`px-2.5 py-1.5 rounded-lg text-xs font-medium border transition-colors ${
                    tierFilter === tier
                      ? 'bg-slate-900 dark:bg-indigo-600 text-white border-transparent'
                      : 'bg-slate-50 dark:bg-slate-900 border-slate-200 dark:border-slate-800 text-slate-700 dark:text-slate-300'
                  }`}
                >
                  {tier === 'all' ? '全部' : TIER_META[tier].label} ({count})
                </button>
              );
            })}
          </div>
        </div>

        <div className="lg:col-span-7 border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900/70 p-4">
          <div className="text-xs font-bold text-slate-900 dark:text-white mb-2">
            考题质量四象限 (区分度 Discrimination vs 实测评分 Tester Rating)
          </div>
          <div className="h-44 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <ScatterChart margin={{ top: 8, right: 18, bottom: 12, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke={dark ? '#1e293b' : '#e2e8f0'} />
                <XAxis
                  type="number"
                  dataKey="discrimination_score"
                  name="区分度"
                  domain={[0, 5]}
                  tick={{ fontSize: 11, fill: dark ? '#94a3b8' : '#64748b' }}
                />
                <YAxis
                  type="number"
                  dataKey="tester_rating"
                  name="实测评分"
                  domain={[0, 5]}
                  tick={{ fontSize: 11, fill: dark ? '#94a3b8' : '#64748b' }}
                />
                <Tooltip
                  formatter={(value: number, name: string) => [value.toFixed(2), name]}
                  labelFormatter={(_, payload) => payload?.[0]?.payload?.title || ''}
                />
                <Scatter
                  data={filteredTasks}
                  onClick={(item: { payload?: TaskLeaderboardRow }) => {
                    if (item?.payload?.id) onSelectTask(item.payload.id);
                  }}
                >
                  {filteredTasks.map((t) => (
                    <Cell key={t.id} fill={TIER_META[t.tier].color} />
                  ))}
                </Scatter>
              </ScatterChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>

      {/* Tasks Table */}
      <div className="border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden bg-white dark:bg-slate-900/70">
        <div className="overflow-x-auto thin-scroll">
          <table className="w-full text-left border-collapse min-w-[860px]">
            <thead>
              <tr className="bg-slate-50 dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 text-[11.5px] font-semibold text-slate-600 dark:text-slate-300">
                <th className="py-2.5 pl-4 pr-2 w-12 text-center">#</th>
                <th className="py-2.5 px-2 w-32">Tier</th>
                <th className="py-2.5 px-3">Task &amp; Category</th>
                <th className="py-2.5 px-3 w-64">Quality Score (0–5.0)</th>
                <th className="py-2.5 px-3 w-40">Mean ± StdDev</th>
                <th className="py-2.5 px-3 w-32 text-right">Coverage</th>
                <th className="py-2.5 pl-3 pr-4 w-36 text-right">Workbench</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-800 text-[13px]">
              {filteredTasks.map((t, idx) => {
                const tm = TIER_META[t.tier];
                const qPct = Math.min(100, (t.quality_score / 5) * 100);
                return (
                  <tr
                    key={t.id}
                    onClick={() => onSelectTask(t.id)}
                    className="cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/40 transition-colors"
                  >
                    <td className="py-3.5 pl-4 pr-2 text-center font-mono font-bold">{idx + 1}</td>
                    <td className="py-3.5 px-2">
                      <span className={`inline-flex px-2 py-0.5 rounded border text-[11px] font-semibold ${tm.badge}`}>
                        {tm.label}
                      </span>
                    </td>
                    <td className="py-3.5 px-3">
                      <div className="font-semibold text-slate-900 dark:text-white">{t.title}</div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] font-mono text-slate-500">
                        <span>{t.id}</span>
                        <span>· @{t.author}</span>
                        <span>· {t.language}</span>
                        <span>· {t.category}</span>
                      </div>
                      {t.tier === 'sandbox' && (
                        <div className="mt-1.5 flex items-center gap-2 max-w-xs">
                          <div className="flex-1 h-1.5 bg-amber-100 dark:bg-amber-950 rounded-full overflow-hidden">
                            <div
                              className="h-full bg-amber-500"
                              style={{ width: `${Math.min(100, (t.tester_count / 3) * 100)}%` }}
                            />
                          </div>
                          <span className="font-mono text-[10.5px] text-amber-700 dark:text-amber-300">
                            Verified 进度: {t.tester_count}/3 实测者
                          </span>
                        </div>
                      )}
                    </td>
                    <td className="py-3.5 px-3">
                      <div className="flex items-center gap-2">
                        <div className="flex-1 h-2 bg-slate-100 dark:bg-slate-800 rounded-full overflow-hidden">
                          <div
                            className="h-full rounded-full"
                            style={{ width: `${qPct}%`, backgroundColor: tm.color }}
                          />
                        </div>
                        <span className="font-mono font-bold tabular-nums w-10 text-right">
                          {t.quality_score.toFixed(2)}
                        </span>
                      </div>
                      <div className="mt-1 text-[10.5px] font-mono text-slate-500">
                        区分度 {t.discrimination_score.toFixed(2)} · 实测 {t.tester_rating.toFixed(2)}
                      </div>
                    </td>
                    <td className="py-3.5 px-3 font-mono tabular-nums text-xs">
                      {t.mean_score.toFixed(1)}%{' '}
                      <span className="text-slate-400">±{t.stdev_score.toFixed(1)}</span>
                    </td>
                    <td className="py-3.5 px-3 text-right font-mono text-xs tabular-nums">
                      <div>{t.models_tested} models</div>
                      <div className="text-slate-400">
                        {t.samples} runs · {t.tester_count} testers
                      </div>
                    </td>
                    <td className="py-3.5 pl-3 pr-4 text-right">
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onSelectTask(t.id);
                        }}
                        className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-900 hover:text-white dark:hover:bg-indigo-600 text-xs font-semibold transition-colors"
                      >
                        打开工作台
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Task Detail Workbench Drawer */}
      {activeTask && (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-black/50 backdrop-blur-[1px]"
          onClick={(e) => {
            if (e.target === e.currentTarget) onSelectTask('');
          }}
        >
          <div className="w-full max-w-3xl bg-white dark:bg-slate-950 h-full overflow-y-auto thin-scroll border-l border-slate-200 dark:border-slate-800 shadow-2xl p-5 sm:p-6 space-y-5">
            <div className="flex items-start justify-between gap-4 border-b border-slate-200 dark:border-slate-800 pb-4">
              <div>
                <div className="flex flex-wrap items-center gap-2 mb-1">
                  <span className={`px-2 py-0.5 rounded border text-[11px] font-semibold ${TIER_META[activeTask.tier].badge}`}>
                    {TIER_META[activeTask.tier].label}
                  </span>
                  <span className="font-mono text-xs font-bold">{activeTask.id}</span>
                  <span className="font-mono text-xs text-slate-500">by @{activeTask.author}</span>
                </div>
                <h3 className="text-lg font-bold text-slate-900 dark:text-white">{activeTask.title}</h3>
              </div>
              <button
                type="button"
                aria-label="关闭工作台"
                onClick={() => onSelectTask('')}
                className="p-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {/* Lifecycle Stepper */}
            <div className="p-3.5 rounded-xl bg-slate-50 dark:bg-slate-900 border border-slate-200 dark:border-slate-800">
              <div className="flex items-center justify-between text-xs font-semibold mb-2">
                <span>考题生命周期阶段 (Lifecycle Progress)</span>
                <span className="font-mono text-indigo-600 dark:text-indigo-400">
                  Models: {activeTask.models_tested}/3 · Testers: {activeTask.tester_count}/3 · Quality: {activeTask.quality_score.toFixed(2)}/4.00
                </span>
              </div>
              <div className="grid grid-cols-4 gap-2 text-center text-[11px]">
                {LIFECYCLE_STEPS.map((st) => {
                  const isCurrent = activeTask.tier === st;
                  const idxCur = LIFECYCLE_STEPS.indexOf(activeTask.tier);
                  const idxStep = LIFECYCLE_STEPS.indexOf(st);
                  const passed = activeTask.tier !== 'saturated' ? idxStep <= idxCur : st === 'saturated';
                  return (
                    <div
                      key={st}
                      className={`py-1.5 px-2 rounded-md border font-mono ${
                        isCurrent
                          ? 'bg-indigo-600 text-white border-indigo-600 font-bold'
                          : passed
                            ? 'bg-emerald-50 dark:bg-emerald-950/50 border-emerald-200 dark:border-emerald-800 text-emerald-700 dark:text-emerald-300'
                            : 'bg-white dark:bg-slate-950 border-slate-200 dark:border-slate-800 text-slate-400'
                      }`}
                    >
                      {st.toUpperCase()}
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Action Buttons: Copy prompt, Download Starter Zip, Submit */}
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => copyPrompt(activeTask.prompt_md, activeTask.id)}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-slate-900 dark:bg-indigo-600 text-white text-xs font-semibold"
              >
                <Copy className="w-3.5 h-3.5" /> 一键复制 prompt.md
              </button>
              <a
                href={`${base}${activeTask.starter_zip_path}`}
                download={`${activeTask.id}-starter.zip`}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-semibold"
              >
                <Download className="w-3.5 h-3.5" /> 下载 Starter 模板 (.zip)
              </a>
              <button
                type="button"
                onClick={() => {
                  onSelectTask('');
                  onGoSubmitForTask(activeTask.id);
                }}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-indigo-200 dark:border-indigo-800 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300 text-xs font-semibold"
              >
                用此题去交卷
              </button>
            </div>

            {/* Prompt Preview */}
            <div>
              <div className="text-xs font-bold mb-1.5">标准提示词 (prompt.md)</div>
              <pre className="p-3.5 rounded-lg bg-slate-50 dark:bg-slate-900 border border-slate-200 dark:border-slate-800 font-mono text-[11.5px] whitespace-pre-wrap max-h-56 overflow-y-auto thin-scroll">
                {activeTask.prompt_md}
              </pre>
            </div>

            {/* Score Distribution Histogram + Top Artifacts */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="p-3.5 rounded-xl border border-slate-200 dark:border-slate-800">
                <div className="text-xs font-bold mb-2">得分分布直方图 (模型中位数区间)</div>
                <div className="h-44">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={activeTask.score_histogram}>
                      <CartesianGrid strokeDasharray="3 3" stroke={dark ? '#1e293b' : '#e2e8f0'} />
                      <XAxis dataKey="bucket" tick={{ fontSize: 11 }} />
                      <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Bar dataKey="count" fill="#6366f1" radius={[4, 4, 0, 0]} isAnimationActive={false} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              </div>

              <div className="p-3.5 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
                <div className="text-xs font-bold">历史 Top 产物 (点击直达 Arena 验货)</div>
                <div className="space-y-1.5">
                  {activeTask.top_submissions.map((sub) => (
                    <div
                      key={sub.sub_id}
                      className="flex items-center justify-between gap-2 p-2 rounded-lg bg-slate-50 dark:bg-slate-900 text-xs"
                    >
                      <div className="min-w-0">
                        <div className="font-semibold truncate">{sub.model_name}</div>
                        <div className="text-[10.5px] font-mono text-slate-500">
                          {sub.mode} · @{sub.tester} · CI {Math.round(sub.auto_pass_rate * 100)}%
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => {
                          onSelectTask('');
                          onInspectArtifact(activeTask.id, sub.model_id);
                        }}
                        className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-[11px] font-mono font-semibold shrink-0"
                      >
                        {sub.composite.toFixed(1)} <ExternalLink className="w-3 h-3" />
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            </div>

            {/* CI Command & Rubric + Reviews */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
              <div className="p-3.5 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
                <div className="font-bold">CI 沙箱验收命令 ({Math.round(activeTask.auto_test.weight * 100)}%)</div>
                <code className="block p-2 rounded bg-slate-900 text-emerald-400 font-mono text-[11px]">
                  {activeTask.auto_test.command} (timeout {activeTask.auto_test.timeout_seconds}s)
                </code>
                <div className="font-bold pt-1">Rubric 量表 ({Math.round(activeTask.rubric.weight * 100)}%)</div>
                <ul className="space-y-1 text-slate-600 dark:text-slate-300">
                  {activeTask.rubric.criteria.map((c) => (
                    <li key={c.id}>
                      <strong>{c.label}</strong>: {c.description}
                    </li>
                  ))}
                </ul>
              </div>

              <div className="p-3.5 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
                <div className="font-bold">社区实测者评语 ({activeTask.reviews.length})</div>
                <div className="space-y-2 max-h-44 overflow-y-auto thin-scroll">
                  {activeTask.reviews.map((r) => (
                    <div key={r.sub_id} className="p-2 rounded bg-slate-50 dark:bg-slate-900 text-[11.5px]">
                      <div className="flex justify-between font-mono text-[10.5px] text-slate-500 mb-0.5">
                        <span>@{r.tester} · {r.model_name}</span>
                        <span>R:{r.realism} C:{r.clarity} A:{r.anti_memorization}</span>
                      </div>
                      <p className="text-slate-700 dark:text-slate-300">{r.comment}</p>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
