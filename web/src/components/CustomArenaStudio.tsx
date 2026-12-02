import React, { useMemo, useState } from 'react';
import {
  ArrowDownRight,
  ArrowUpRight,
  Check,
  Download,
  Filter,
  Flame,
  Minus,
  RotateCcw,
  Share2,
  Sliders,
  Sparkles,
  Swords,
  Upload,
} from 'lucide-react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type {
  ExecutionMode,
  LeaderboardPayload,
  TaskCategory,
  ThemeMode,
} from '../types/leaderboard';
import {
  ALL_CATEGORIES,
  DEFAULT_CUSTOM_CONFIG,
  SCORING_PRESETS,
  decodeCustomRule,
  encodeCustomRule,
  evaluateCustomArena,
  type CustomScoringConfig,
  type ScoringMethod,
} from '../utils/customScoring';

interface CustomArenaStudioProps {
  payload: LeaderboardPayload;
  track: ExecutionMode;
  theme: ThemeMode;
  initialEncodedRule?: string;
  onTrackChange: (track: ExecutionMode) => void;
  onRuleEncodedChange: (encoded: string) => void;
  onInspectArtifact: (taskId: string, modelId: string) => void;
  onLaunchPkPair: (modelA: string, modelB: string) => void;
  onNotify: (msg: string) => void;
}

const CAT_LABELS: Record<TaskCategory, string> = {
  'core-algorithm': '核心算法',
  bugfix: '工程修 Bug',
  fullstack: '全栈工程',
  port: '跨语言移植',
  'frontend-ui': '前端交互',
};

const METHOD_OPTIONS: Array<{ id: ScoringMethod; label: string; hint: string }> = [
  { id: 'strict-pass1', label: '严苛 Pass@1', hint: '全过=100，差1条=0' },
  { id: 'quadratic', label: '平方精度 r²', hint: '放大高分段区分度' },
  { id: 'elo', label: '加权 Elo', hint: 'Bradley-Terry 对战' },
  { id: 'composite', label: '加权综合 %', hint: '单测+Rubric加权均值' },
];

export const CustomArenaStudio: React.FC<CustomArenaStudioProps> = ({
  payload,
  track,
  theme,
  initialEncodedRule,
  onTrackChange,
  onRuleEncodedChange,
  onInspectArtifact,
  onLaunchPkPair,
  onNotify,
}) => {
  const [config, setConfig] = useState<CustomScoringConfig>(() => {
    if (initialEncodedRule) {
      const decoded = decodeCustomRule(initialEncodedRule);
      if (decoded) return decoded;
    }
    return { ...SCORING_PRESETS[0].config };
  });
  const [showTaskPicker, setShowTaskPicker] = useState(false);
  const [showJsonModal, setShowJsonModal] = useState(false);
  const [jsonDraft, setJsonDraft] = useState('');

  const updateConfig = (next: CustomScoringConfig) => {
    setConfig(next);
    onRuleEncodedChange(encodeCustomRule(next));
  };

  const result = useMemo(
    () => evaluateCustomArena(payload, track, config),
    [payload, track, config]
  );

  const chartData = useMemo(
    () =>
      result.rows.map((r) => ({
        name: r.name.replace(' (Low)', ''),
        score: r.score,
        strictPass1: r.strictPass1Pct,
        color: r.brand_color,
      })),
    [result.rows]
  );

  const handleCopyArenaLink = async () => {
    const encoded = encodeCustomRule(config);
    onRuleEncodedChange(encoded);
    const url = new URL(window.location.href);
    url.searchParams.set('tab', 'custom-arena');
    url.searchParams.set('rule', encoded);
    try {
      await navigator.clipboard.writeText(url.toString());
      onNotify('已复制自定义竞技场专属链接（含完整评分规则）');
    } catch {
      onNotify('剪贴板受限，请直接复制浏览器地址栏链接');
    }
  };

  const handleExportJson = () => {
    const blob = new Blob([JSON.stringify(config, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `benchcraft-rule-${config.id || 'custom'}.json`;
    a.click();
    URL.revokeObjectURL(url);
    onNotify('已导出自定义评分规则 JSON');
  };

  const handleApplyJsonImport = () => {
    try {
      const parsed = JSON.parse(jsonDraft);
      const next: CustomScoringConfig = {
        ...DEFAULT_CUSTOM_CONFIG,
        ...parsed,
        id: typeof parsed.id === 'string' ? parsed.id : 'custom-imported',
        name: typeof parsed.name === 'string' ? parsed.name : '导入自定义规则',
        categoryWeights: {
          ...DEFAULT_CUSTOM_CONFIG.categoryWeights,
          ...(parsed.categoryWeights || {}),
        },
        excludedTaskIds: Array.isArray(parsed.excludedTaskIds) ? parsed.excludedTaskIds : [],
      };
      updateConfig(next);
      setShowJsonModal(false);
      onNotify('已加载导入的自定义规则并实时重算榜单');
    } catch {
      onNotify('JSON 格式无效，请检查后重试');
    }
  };

  const toggleExcludeTask = (tid: string) => {
    const exists = config.excludedTaskIds.includes(tid);
    const nextExcluded = exists
      ? config.excludedTaskIds.filter((x) => x !== tid)
      : [...config.excludedTaskIds, tid];
    updateConfig({ ...config, id: 'custom', name: '自定义规则', excludedTaskIds: nextExcluded });
  };

  const eligibleTasksForPicker = useMemo(
    () =>
      payload.tasks_leaderboard.filter(
        (t) => config.includeNonVerified || t.tier === 'verified' || t.tier === 'core'
      ),
    [payload.tasks_leaderboard, config.includeNonVerified]
  );

  const isDark = theme === 'dark';

  return (
    <div className="space-y-5">
      {/* Hero Banner */}
      <section className="relative overflow-hidden rounded-2xl border border-slate-200/80 dark:border-slate-800 bg-white dark:bg-slate-900/80 bc-hero-mesh p-5 sm:p-6">
        <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
          <div className="space-y-1.5 max-w-2xl">
            <div className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-indigo-50 dark:bg-indigo-950/70 border border-indigo-200/80 dark:border-indigo-800/80 text-[11px] font-semibold text-indigo-700 dark:text-indigo-300">
              <Sparkles className="w-3 h-3" />
              自定义评分引擎 · Bring Your Own Benchmark Rules
            </div>
            <h2 className="text-lg sm:text-xl font-bold tracking-tight text-slate-900 dark:text-white">
              自定义评分逻辑与专属竞技场工坊
            </h2>
            <p className="text-xs sm:text-sm text-slate-600 dark:text-slate-300 leading-relaxed">
              基于同一套断网 Docker 实测原始通过率，在浏览器本地实时切换 <strong>SWE-bench 严苛 Pass@1</strong>、<strong>去饱和高难 Crucible</strong>、<strong>成本敏感价值榜</strong> 或完全自定义权重与题集，零延迟重排并一键分享专属链接。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={handleCopyArenaLink}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-slate-900 dark:bg-indigo-600 text-white hover:opacity-90 text-xs font-semibold shadow-sm"
            >
              <Share2 className="w-3.5 h-3.5" />
              分享我的竞技场链接
            </button>
            <button
              type="button"
              onClick={handleExportJson}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white/80 dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-medium"
            >
              <Download className="w-3.5 h-3.5" /> 导出规则
            </button>
            <button
              type="button"
              onClick={() => {
                setJsonDraft(JSON.stringify(config, null, 2));
                setShowJsonModal((v) => !v);
              }}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white/80 dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-medium"
            >
              <Upload className="w-3.5 h-3.5" /> 导入 JSON
            </button>
          </div>
        </div>

        {/* Preset Cards */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5 mt-5">
          {SCORING_PRESETS.map((preset) => {
            const active = config.id === preset.id;
            return (
              <button
                key={preset.id}
                type="button"
                onClick={() => updateConfig({ ...preset.config, categoryWeights: { ...preset.config.categoryWeights }, excludedTaskIds: [...preset.config.excludedTaskIds] })}
                className={`text-left rounded-xl border p-3 transition-all ${
                  active
                    ? 'border-indigo-500 dark:border-indigo-400 bg-indigo-50/80 dark:bg-indigo-950/50 shadow-sm ring-1 ring-indigo-500/30'
                    : 'border-slate-200/80 dark:border-slate-800 bg-white/80 dark:bg-slate-950/60 hover:border-slate-300 dark:hover:border-slate-700'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-bold text-slate-900 dark:text-white">{preset.name}</span>
                  <span
                    className={`px-1.5 py-0.5 rounded text-[10px] font-mono font-semibold ${
                      active
                        ? 'bg-indigo-600 text-white'
                        : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300'
                    }`}
                  >
                    {preset.badge}
                  </span>
                </div>
                <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-1 line-clamp-2">
                  {preset.description}
                </p>
              </button>
            );
          })}
        </div>
      </section>

      {showJsonModal && (
        <div className="rounded-xl border border-indigo-200 dark:border-indigo-800 bg-white dark:bg-slate-900 p-4 space-y-2.5">
          <div className="flex items-center justify-between">
            <span className="text-xs font-bold">导入自定义规则 JSON（兼容导出格式）</span>
            <button
              type="button"
              onClick={() => setShowJsonModal(false)}
              className="text-xs text-slate-500 hover:text-slate-900 dark:hover:text-white"
            >
              关闭
            </button>
          </div>
          <textarea
            value={jsonDraft}
            onChange={(e) => setJsonDraft(e.target.value)}
            rows={8}
            className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 p-2.5 font-mono text-[11px]"
          />
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={handleApplyJsonImport}
              className="px-3 py-1.5 rounded-lg bg-indigo-600 text-white text-xs font-semibold hover:bg-indigo-700"
            >
              应用规则并重算
            </button>
          </div>
        </div>
      )}

      {/* Main Split Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
        {/* Left Controls (4 cols) */}
        <aside className="lg:col-span-4 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/75 p-4 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-xs font-bold">
              <Sliders className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400" />
              评分参数调优台
            </div>
            <button
              type="button"
              onClick={() => updateConfig({ ...DEFAULT_CUSTOM_CONFIG })}
              className="inline-flex items-center gap-1 text-[11px] text-slate-500 hover:text-slate-900 dark:hover:text-white"
            >
              <RotateCcw className="w-3 h-3" /> 重置默认
            </button>
          </div>

          {/* Track Switch */}
          <div className="space-y-1.5">
            <label className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">评测赛道</label>
            <div className="grid grid-cols-3 gap-1 rounded-lg bg-slate-100 dark:bg-slate-950 p-1">
              {(['1-shot', 'multi-turn', 'agentic'] as ExecutionMode[]).map((tr) => (
                <button
                  key={tr}
                  type="button"
                  onClick={() => onTrackChange(tr)}
                  className={`py-1.5 rounded-md text-[11px] font-mono font-semibold transition-colors ${
                    track === tr
                      ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-white shadow-sm'
                      : 'text-slate-500 hover:text-slate-800 dark:hover:text-slate-200'
                  }`}
                >
                  {tr}
                </button>
              ))}
            </div>
          </div>

          {/* Scoring Formula */}
          <div className="space-y-1.5">
            <label className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">底层计分算法</label>
            <div className="grid grid-cols-2 gap-1.5">
              {METHOD_OPTIONS.map((opt) => {
                const active = config.method === opt.id;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => updateConfig({ ...config, id: 'custom', name: '自定义规则', method: opt.id })}
                    className={`rounded-lg border px-2.5 py-2 text-left transition-colors ${
                      active
                        ? 'border-indigo-500 bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-200'
                        : 'border-slate-200 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800/50'
                    }`}
                  >
                    <div className="text-xs font-bold">{opt.label}</div>
                    <div className="text-[10px] opacity-75 mt-0.5">{opt.hint}</div>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Sliders */}
          {(config.method === 'elo' || config.method === 'composite') && (
            <div className="space-y-1">
              <div className="flex justify-between text-[11px]">
                <span className="font-medium text-slate-600 dark:text-slate-300">自动化单测权重 vs Rubric</span>
                <span className="font-mono font-bold text-indigo-600 dark:text-indigo-400">
                  {Math.round(config.autoWeight * 100)}% / {Math.round((1 - config.autoWeight) * 100)}%
                </span>
              </div>
              <input
                type="range"
                min={0}
                max={100}
                step={5}
                value={Math.round(config.autoWeight * 100)}
                onChange={(e) =>
                  updateConfig({
                    ...config,
                    id: 'custom',
                    name: '自定义规则',
                    autoWeight: Number(e.target.value) / 100,
                  })
                }
                className="w-full accent-indigo-600"
              />
            </div>
          )}

          <div className="space-y-1">
            <div className="flex justify-between text-[11px]">
              <span className="font-medium text-slate-600 dark:text-slate-300">
                去饱和过滤阈值（剔除均分 &gt; X% 简单题）
              </span>
              <span className="font-mono font-bold text-amber-600 dark:text-amber-400">
                {config.maxTaskMeanPassPct >= 100 ? '关闭 (全保留)' : `≤ ${config.maxTaskMeanPassPct}%`}
              </span>
            </div>
            <input
              type="range"
              min={60}
              max={100}
              step={1}
              value={config.maxTaskMeanPassPct}
              onChange={(e) =>
                updateConfig({
                  ...config,
                  id: 'custom',
                  name: '自定义规则',
                  maxTaskMeanPassPct: Number(e.target.value),
                })
              }
              className="w-full accent-amber-500"
            />
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <div className="flex justify-between text-[11px]">
                <span className="text-slate-600 dark:text-slate-300">零分/超时重罚</span>
                <span className="font-mono font-bold text-rose-600 dark:text-rose-400">
                  -{config.catastrophicPenalty}
                </span>
              </div>
              <input
                type="range"
                min={0}
                max={30}
                step={5}
                value={config.catastrophicPenalty}
                onChange={(e) =>
                  updateConfig({
                    ...config,
                    id: 'custom',
                    name: '自定义规则',
                    catastrophicPenalty: Number(e.target.value),
                  })
                }
                className="w-full accent-rose-500"
              />
            </div>
            <div className="space-y-1">
              <div className="flex justify-between text-[11px]">
                <span className="text-slate-600 dark:text-slate-300">对数成本惩罚</span>
                <span className="font-mono font-bold text-emerald-600 dark:text-emerald-400">
                  λ={config.costPenalty}
                </span>
              </div>
              <input
                type="range"
                min={0}
                max={30}
                step={2}
                value={config.costPenalty}
                onChange={(e) =>
                  updateConfig({
                    ...config,
                    id: 'custom',
                    name: '自定义规则',
                    costPenalty: Number(e.target.value),
                  })
                }
                className="w-full accent-emerald-600"
              />
            </div>
          </div>

          {/* Category Weight Sliders */}
          <div className="pt-2 border-t border-slate-100 dark:border-slate-800 space-y-2">
            <div className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
              五大赛道权重倍率（设为 0× 即排除该赛道）
            </div>
            {ALL_CATEGORIES.map((cat) => (
              <div key={cat} className="flex items-center gap-2.5 text-xs">
                <span className="w-20 shrink-0 text-[11px] text-slate-600 dark:text-slate-300">
                  {CAT_LABELS[cat]}
                </span>
                <input
                  type="range"
                  min={0}
                  max={3}
                  step={0.5}
                  value={config.categoryWeights[cat]}
                  onChange={(e) =>
                    updateConfig({
                      ...config,
                      id: 'custom',
                      name: '自定义规则',
                      categoryWeights: {
                        ...config.categoryWeights,
                        [cat]: Number(e.target.value),
                      },
                    })
                  }
                  className="flex-1 accent-indigo-600"
                />
                <span className="w-9 text-right font-mono text-[11px] font-semibold tabular-nums">
                  {config.categoryWeights[cat].toFixed(1)}×
                </span>
              </div>
            ))}
          </div>

          {/* Task Subset Picker Toggle */}
          <div className="pt-2 border-t border-slate-100 dark:border-slate-800 space-y-2">
            <div className="flex items-center justify-between">
              <button
                type="button"
                onClick={() => setShowTaskPicker((v) => !v)}
                className="inline-flex items-center gap-1.5 text-xs font-semibold text-indigo-600 dark:text-indigo-400 hover:underline"
              >
                <Filter className="w-3.5 h-3.5" />
                自定义考题子集 ({eligibleTasksForPicker.length - config.excludedTaskIds.length}/{eligibleTasksForPicker.length})
              </button>
              {config.excludedTaskIds.length > 0 && (
                <button
                  type="button"
                  onClick={() => updateConfig({ ...config, excludedTaskIds: [] })}
                  className="text-[11px] text-slate-500 hover:text-slate-900 dark:hover:text-white"
                >
                  全选
                </button>
              )}
            </div>
            {showTaskPicker && (
              <div className="max-h-56 overflow-y-auto thin-scroll space-y-1 pr-1">
                {eligibleTasksForPicker.map((t) => {
                  const checked = !config.excludedTaskIds.includes(t.id);
                  return (
                    <label
                      key={t.id}
                      className="flex items-center gap-2 px-2 py-1 rounded-md hover:bg-slate-50 dark:hover:bg-slate-800/60 cursor-pointer text-[11px]"
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleExcludeTask(t.id)}
                        className="rounded accent-indigo-600"
                      />
                      <span className="font-mono text-slate-400 shrink-0">{t.id.slice(0, 4)}</span>
                      <span className="truncate text-slate-700 dark:text-slate-200">{t.title}</span>
                    </label>
                  );
                })}
              </div>
            )}
          </div>
        </aside>

        {/* Right Live Results (8 cols) */}
        <div className="lg:col-span-8 space-y-4">
          {/* Telemetry KPI Strip */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/75 p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-slate-400">当前入榜有效题</div>
              <div className="text-xl font-bold font-mono tabular-nums mt-0.5">
                {result.activeTasks.length}
                <span className="text-xs font-normal text-slate-400 ml-1">题</span>
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/75 p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-slate-400">已剔除饱和题</div>
              <div className="text-xl font-bold font-mono tabular-nums text-amber-600 dark:text-amber-400 mt-0.5">
                {result.filteredOutBySaturation}
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/75 p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-slate-400">首尾区分度跨度</div>
              <div className="text-xl font-bold font-mono tabular-nums text-indigo-600 dark:text-indigo-400 mt-0.5">
                {result.spread}
                <span className="text-xs font-normal text-slate-400 ml-1">
                  {result.rows[0]?.scoreUnit || '%'}
                </span>
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/75 p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-slate-400">当前规则榜首</div>
              <div className="text-sm font-bold truncate mt-1 text-emerald-600 dark:text-emerald-400">
                {result.rows[0]?.name || '无样本'}
              </div>
            </div>
          </div>

          {/* Live Ranked Table */}
          {result.rows.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-slate-300 dark:border-slate-700 p-10 text-center text-xs text-slate-500">
              当前规则下没有满足条件的考题或交卷样本（可适当调高“去饱和过滤阈值”或切换赛道）。
            </div>
          ) : (
            <>
              <div className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/75 overflow-hidden">
                <div className="px-4 py-3 border-b border-slate-100 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Flame className="w-4 h-4 text-orange-500" />
                    <span className="text-xs font-bold">
                      实时重排结果 — {config.name}
                    </span>
                  </div>
                  {result.rows.length >= 2 && (
                    <button
                      type="button"
                      onClick={() => onLaunchPkPair(result.rows[0].model_id, result.rows[1].model_id)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-indigo-50 dark:bg-indigo-950/70 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-900/60 text-[11px] font-semibold"
                    >
                      <Swords className="w-3 h-3" /> Top 2 直接进产物 PK
                    </button>
                  )}
                </div>

                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="border-b border-slate-100 dark:border-slate-800 text-[11px] font-mono text-slate-500 dark:text-slate-400 bg-slate-50/70 dark:bg-slate-950/50">
                        <th className="py-2.5 px-3">名次 / Δ</th>
                        <th className="py-2.5 px-3">模型</th>
                        <th className="py-2.5 px-3 text-right">自定义得分</th>
                        <th className="py-2.5 px-3 text-right">严苛 Pass@1</th>
                        <th className="py-2.5 px-3 text-right">平均通过率</th>
                        <th className="py-2.5 px-3 text-right">单题均价</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 dark:divide-slate-800/70 text-xs">
                      {result.rows.map((r) => (
                        <tr
                          key={r.model_id}
                          className="hover:bg-slate-50/80 dark:hover:bg-slate-800/40 transition-colors"
                        >
                          <td className="py-3 px-3 whitespace-nowrap">
                            <div className="flex items-center gap-1.5">
                              <span
                                className={`w-6 h-6 rounded-full inline-flex items-center justify-center font-mono text-[11px] font-bold ${
                                  r.customRank === 1
                                    ? 'bg-amber-100 dark:bg-amber-900/60 text-amber-800 dark:text-amber-200 ring-1 ring-amber-400/60'
                                    : r.customRank === 2
                                    ? 'bg-slate-200 dark:bg-slate-700 text-slate-800 dark:text-slate-100'
                                    : r.customRank === 3
                                    ? 'bg-orange-100 dark:bg-orange-950/80 text-orange-800 dark:text-orange-200'
                                    : 'bg-slate-100 dark:bg-slate-800 text-slate-500'
                                }`}
                              >
                                {r.customRank}
                              </span>
                              {r.rankDelta > 0 ? (
                                <span className="inline-flex items-center text-[10px] font-mono font-bold text-emerald-600 dark:text-emerald-400">
                                  <ArrowUpRight className="w-3 h-3" />+{r.rankDelta}
                                </span>
                              ) : r.rankDelta < 0 ? (
                                <span className="inline-flex items-center text-[10px] font-mono font-bold text-rose-500">
                                  <ArrowDownRight className="w-3 h-3" />
                                  {r.rankDelta}
                                </span>
                              ) : (
                                <span className="inline-flex items-center text-[10px] text-slate-400">
                                  <Minus className="w-2.5 h-2.5" />
                                </span>
                              )}
                            </div>
                          </td>
                          <td className="py-3 px-3">
                            <div className="flex items-center gap-2">
                              <span
                                className="w-6 h-6 rounded-md inline-flex items-center justify-center text-[10px] font-mono font-bold text-white shrink-0"
                                style={{ backgroundColor: r.brand_color }}
                              >
                                {r.monogram}
                              </span>
                              <div className="min-w-0">
                                <div className="font-semibold text-slate-900 dark:text-white flex items-center gap-1.5">
                                  <span className="truncate">{r.name}</span>
                                  {r.isPareto && (
                                    <span className="px-1.5 py-0.2 rounded bg-emerald-50 dark:bg-emerald-950/70 border border-emerald-200 dark:border-emerald-800 text-[9px] font-mono text-emerald-700 dark:text-emerald-300">
                                      Pareto
                                    </span>
                                  )}
                                </div>
                                <div className="text-[10px] text-slate-500">
                                  {r.provider} · {r.tasksEvaluated} 题 · {r.catastrophicCount} 零分事故
                                </div>
                              </div>
                            </div>
                          </td>
                          <td className="py-3 px-3 text-right font-mono font-bold tabular-nums text-indigo-700 dark:text-indigo-300">
                            {r.score}
                            <span className="text-[10px] font-normal text-slate-400 ml-0.5">
                              {r.scoreUnit}
                            </span>
                          </td>
                          <td className="py-3 px-3 text-right font-mono tabular-nums">
                            <span className="font-semibold">{r.strictPass1Pct.toFixed(1)}%</span>
                            <span className="text-[10px] text-slate-400 ml-1">
                              ({r.strictPassedCount}/{r.tasksEvaluated})
                            </span>
                          </td>
                          <td className="py-3 px-3 text-right font-mono tabular-nums text-slate-600 dark:text-slate-300">
                            {r.avgPassRatePct.toFixed(1)}%
                          </td>
                          <td className="py-3 px-3 text-right font-mono tabular-nums text-slate-500">
                            {r.avg_task_cost_usd !== null ? `$${r.avg_task_cost_usd.toFixed(3)}` : 'Self-host'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>

              {/* Comparison Chart */}
              <div className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/75 p-4">
                <div className="text-xs font-bold mb-2">自定义得分横向柱状图</div>
                <div className="h-52 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={chartData} layout="vertical" margin={{ left: 10, right: 24, top: 4, bottom: 4 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke={isDark ? '#1e293b' : '#e2e8f0'} />
                      <XAxis
                        type="number"
                        tick={{ fontSize: 11, fill: isDark ? '#94a3b8' : '#64748b' }}
                        domain={config.method === 'elo' ? ['dataMin - 40', 'dataMax + 30'] : [0, 100]}
                      />
                      <YAxis
                        type="category"
                        dataKey="name"
                        width={120}
                        tick={{ fontSize: 11, fill: isDark ? '#cbd5e1' : '#334155' }}
                      />
                      <Tooltip
                        contentStyle={{
                          backgroundColor: isDark ? '#0f172a' : '#ffffff',
                          borderColor: isDark ? '#334155' : '#e2e8f0',
                          borderRadius: '10px',
                          fontSize: '12px',
                        }}
                      />
                      <Bar dataKey="score" name="自定义得分" radius={[0, 6, 6, 0]}>
                        {chartData.map((entry, idx) => (
                          <Cell key={idx} fill={entry.color} />
                        ))}
                      </Bar>
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              </div>

              {/* Per-Task Discrimination Heatmap */}
              <div className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/75 overflow-hidden">
                <div className="px-4 py-3 border-b border-slate-100 dark:border-slate-800 flex items-center justify-between">
                  <span className="text-xs font-bold">
                    逐题通过率热力矩阵（点击任意格子直接进入 Artifact 验货）
                  </span>
                  <span className="text-[11px] font-mono text-slate-400">
                    {result.activeTasks.length} 题 × {result.rows.length} 模型
                  </span>
                </div>
                <div className="overflow-x-auto thin-scroll">
                  <table className="w-full text-left border-collapse text-[11px]">
                    <thead>
                      <tr className="border-b border-slate-100 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/50 font-mono text-slate-500">
                        <th className="py-2 px-3 sticky left-0 bg-slate-50 dark:bg-slate-950 z-10 min-w-[180px]">
                          考题
                        </th>
                        {result.rows.map((m) => (
                          <th key={m.model_id} className="py-2 px-2.5 text-center whitespace-nowrap">
                            {m.monogram} · {m.name.replace('Gemini ', 'G').replace(' (Low)', '')}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 dark:divide-slate-800/70">
                      {result.activeTasks.map((t) => (
                        <tr key={t.id} className="hover:bg-slate-50/60 dark:hover:bg-slate-800/30">
                          <td className="py-2 px-3 sticky left-0 bg-white dark:bg-slate-900 z-10">
                            <div className="font-mono text-[10px] text-slate-400">{t.id}</div>
                            <div className="truncate max-w-[230px] font-medium text-slate-800 dark:text-slate-200">
                              {t.title}
                            </div>
                          </td>
                          {result.rows.map((m) => {
                            const cell = m.taskScores[t.id];
                            if (!cell) {
                              return (
                                <td key={m.model_id} className="py-2 px-2 text-center text-slate-300 dark:text-slate-700 font-mono">
                                  —
                                </td>
                              );
                            }
                            const pct = Math.round(cell.rawPass * 100);
                            const colorCls =
                              pct === 100
                                ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30'
                                : pct >= 80
                                ? 'bg-sky-500/15 text-sky-700 dark:text-sky-300 border-sky-500/30'
                                : pct >= 40
                                ? 'bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30'
                                : 'bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30';
                            return (
                              <td key={m.model_id} className="py-1.5 px-1.5 text-center">
                                <button
                                  type="button"
                                  onClick={() => onInspectArtifact(t.id, m.model_id)}
                                  title={`${m.name} @ ${t.id}: 原始通过率 ${pct}% | 自定义分 ${cell.customTaskScore}`}
                                  className={`w-full px-2 py-1 rounded-md border font-mono font-semibold tabular-nums hover:scale-[1.03] transition-transform ${colorCls}`}
                                >
                                  {pct === 100 ? (
                                    <span className="inline-flex items-center gap-0.5 justify-center">
                                      <Check className="w-3 h-3" /> 100%
                                    </span>
                                  ) : (
                                    `${pct}%`
                                  )}
                                </button>
                              </td>
                            );
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
};
