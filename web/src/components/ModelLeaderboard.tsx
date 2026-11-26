import React, { useMemo, useState } from 'react';
import {
  ChevronDown,
  Download,
  ExternalLink,
  Search,
  Swords,
  ArrowUpDown,
} from 'lucide-react';
import type {
  CategoryFilter,
  ExecutionMode,
  ModelLeaderboardRow,
  ThemeMode,
} from '../types/leaderboard';
import { ParetoChartPanel } from './ParetoChartPanel';
import { exportModelShareCard } from '../utils/shareCard';

interface ModelLeaderboardProps {
  track: ExecutionMode;
  category: CategoryFilter;
  openness: 'all' | 'open';
  query: string;
  hidePreview: boolean;
  hideProvisional: boolean;
  rows: ModelLeaderboardRow[];
  totalTrackCount: number;
  theme: ThemeMode;
  pkPair: [string, string];
  onTrackChange: (track: ExecutionMode) => void;
  onCategoryChange: (cat: CategoryFilter) => void;
  onOpennessChange: (mode: 'all' | 'open') => void;
  onQueryChange: (q: string) => void;
  onHidePreviewChange: (v: boolean) => void;
  onHideProvisionalChange: (v: boolean) => void;
  onTogglePkModel: (modelId: string) => void;
  onLaunchPk: () => void;
  onInspectArtifact: (taskId: string, modelId: string) => void;
  onOpenTaskWorkbench: (taskId: string) => void;
  onNotify: (msg: string) => void;
}

type SortKey = 'elo' | 'rank_min' | 'name' | 'samples' | 'released' | 'cost';

const TRACK_LABELS: Array<{ id: ExecutionMode; label: string }> = [
  { id: '1-shot', label: '1-shot 单轮直出' },
  { id: 'multi-turn', label: 'Multi-turn 多轮' },
  { id: 'agentic', label: 'Agentic 工具链' },
];

const CATEGORY_OPTIONS: Array<{ id: CategoryFilter; label: string }> = [
  { id: 'overall', label: '全部认证题 (Overall)' },
  { id: 'core-algorithm', label: '核心算法 (Core Algorithm)' },
  { id: 'frontend-ui', label: '前端交互 (Frontend UI)' },
  { id: 'bugfix', label: '工程修 Bug (Bugfix)' },
  { id: 'port', label: '跨语言移植 (Port)' },
  { id: 'fullstack', label: '全栈工程 (Fullstack)' },
];

export const ModelLeaderboard: React.FC<ModelLeaderboardProps> = ({
  track,
  category,
  openness,
  query,
  hidePreview,
  hideProvisional,
  rows,
  totalTrackCount,
  theme,
  pkPair,
  onTrackChange,
  onCategoryChange,
  onOpennessChange,
  onQueryChange,
  onHidePreviewChange,
  onHideProvisionalChange,
  onTogglePkModel,
  onLaunchPk,
  onInspectArtifact,
  onOpenTaskWorkbench,
  onNotify,
}) => {
  const [sortKey, setSortKey] = useState<SortKey>('elo');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc');
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());

  const handleSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortDir((d) => (d === 'desc' ? 'asc' : 'desc'));
    } else {
      setSortKey(key);
      setSortDir(key === 'name' || key === 'rank_min' || key === 'cost' ? 'asc' : 'desc');
    }
  };

  const toggleExpand = (id: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const filteredRows = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = rows.filter((m) => {
      if (openness === 'open' && !m.open_weights) return false;
      if (hidePreview && m.research_preview) return false;
      if (hideProvisional && m.provisional) return false;
      if (q && !m.name.toLowerCase().includes(q) && !m.provider.toLowerCase().includes(q) && !m.model_id.toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });

    const mult = sortDir === 'asc' ? 1 : -1;
    return [...list].sort((a, b) => {
      if (sortKey === 'name') return a.name.localeCompare(b.name) * mult;
      if (sortKey === 'released') return a.released.localeCompare(b.released) * mult;
      if (sortKey === 'cost') {
        const ca = a.avg_task_cost_usd === null ? (sortDir === 'asc' ? -1 : 9999) : a.avg_task_cost_usd;
        const cb = b.avg_task_cost_usd === null ? (sortDir === 'asc' ? -1 : 9999) : b.avg_task_cost_usd;
        return (ca - cb) * mult;
      }
      return ((a[sortKey] ?? 0) - (b[sortKey] ?? 0)) * mult;
    });
  }, [rows, openness, hidePreview, hideProvisional, query, sortKey, sortDir]);

  const scale = useMemo(() => {
    if (filteredRows.length === 0) return { min: 1000, span: 200 };
    const lo = Math.min(...filteredRows.map((r) => r.elo - r.elo_ci)) - 20;
    const hi = Math.max(...filteredRows.map((r) => r.elo + r.elo_ci)) + 20;
    return { min: lo, span: Math.max(80, hi - lo) };
  }, [filteredRows]);

  const pkCount = pkPair.filter(Boolean).length;

  return (
    <div className="space-y-4">
      <ParetoChartPanel rows={filteredRows} theme={theme} onSelectModelForPk={onTogglePkModel} />

      {/* Filter Toolbar */}
      <div className="flex flex-wrap items-center gap-2.5 text-xs">
        <div
          className="inline-flex rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900 p-0.5"
          role="group"
          aria-label="测试赛道"
        >
          {TRACK_LABELS.map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => onTrackChange(t.id)}
              className={`px-2.5 py-1.5 rounded-md font-medium transition-all ${
                track === t.id
                  ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-white shadow-sm font-semibold'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>

        <select
          aria-label="考题类别"
          value={category}
          onChange={(e) => onCategoryChange(e.target.value as CategoryFilter)}
          className="bg-slate-50 dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 font-medium text-slate-800 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
        >
          {CATEGORY_OPTIONS.map((c) => (
            <option key={c.id} value={c.id}>
              Category: {c.label}
            </option>
          ))}
        </select>

        <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900 p-0.5">
          {(['all', 'open'] as const).map((mode) => (
            <button
              key={mode}
              type="button"
              onClick={() => onOpennessChange(mode)}
              className={`px-2.5 py-1.5 rounded-md font-medium transition-all ${
                openness === mode
                  ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-white shadow-sm font-semibold'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              {mode === 'all' ? 'All Models' : 'Open Weights'}
            </button>
          ))}
        </div>

        <div className="relative flex-1 min-w-[180px] max-w-xs">
          <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={query}
            onChange={(e) => onQueryChange(e.target.value)}
            placeholder="搜索模型或厂商..."
            aria-label="搜索模型"
            className="w-full pl-8 pr-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-slate-800 dark:text-slate-200 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
          />
        </div>

        <label className="inline-flex items-center gap-1.5 cursor-pointer select-none text-slate-700 dark:text-slate-300">
          <input
            type="checkbox"
            checked={hidePreview}
            onChange={(e) => onHidePreviewChange(e.target.checked)}
            className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
          />
          <span>隐藏研究预览版</span>
        </label>

        <label className="inline-flex items-center gap-1.5 cursor-pointer select-none text-slate-700 dark:text-slate-300">
          <input
            type="checkbox"
            checked={hideProvisional}
            onChange={(e) => onHideProvisionalChange(e.target.checked)}
            className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
          />
          <span>隐藏 Provisional (&lt;5题)</span>
        </label>

        {pkCount > 0 && (
          <button
            type="button"
            onClick={onLaunchPk}
            disabled={pkCount < 2}
            className={`ml-auto inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg font-semibold transition-all ${
              pkCount === 2
                ? 'bg-indigo-600 hover:bg-indigo-700 text-white shadow-sm'
                : 'bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800'
            }`}
          >
            <Swords className="w-3.5 h-3.5" />
            <span>{pkCount === 2 ? '进入双模型正面 PK (2/2)' : `已选 PK 模型 (${pkCount}/2)`}</span>
          </button>
        )}
      </div>

      {/* Scientific Leaderboard Table */}
      <div className="border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden bg-white dark:bg-slate-900/70">
        <div className="overflow-x-auto thin-scroll">
          <table className="w-full text-left border-collapse min-w-[900px]">
            <thead>
              <tr className="bg-slate-50 dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 text-[11.5px] font-semibold text-slate-600 dark:text-slate-300 select-none">
                <th className="py-2.5 pl-3 pr-1 w-10 text-center">PK</th>
                <th
                  className="py-2.5 px-2 w-12 text-center cursor-pointer hover:text-slate-900 dark:hover:text-white"
                  onClick={() => handleSort('elo')}
                >
                  # <ArrowUpDown className="w-3 h-3 inline opacity-60" />
                </th>
                <th
                  className="py-2.5 px-2 w-20 cursor-pointer hover:text-slate-900 dark:hover:text-white"
                  onClick={() => handleSort('rank_min')}
                >
                  Range
                </th>
                <th
                  className="py-2.5 px-3 w-[235px] cursor-pointer hover:text-slate-900 dark:hover:text-white"
                  onClick={() => handleSort('name')}
                >
                  Model
                </th>
                <th
                  className="py-2.5 px-3 cursor-pointer hover:text-slate-900 dark:hover:text-white"
                  onClick={() => handleSort('elo')}
                >
                  Weighted Elo (95% CI)
                </th>
                <th
                  className="py-2.5 px-3 w-24 text-right cursor-pointer hover:text-slate-900 dark:hover:text-white"
                  onClick={() => handleSort('samples')}
                >
                  Samples
                </th>
                <th
                  className="py-2.5 px-3 w-24 text-right cursor-pointer hover:text-slate-900 dark:hover:text-white"
                  onClick={() => handleSort('released')}
                >
                  Released
                </th>
                <th
                  className="py-2.5 pl-3 pr-4 w-36 text-right cursor-pointer hover:text-slate-900 dark:hover:text-white"
                  onClick={() => handleSort('cost')}
                >
                  Avg Cost / Task
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-800/80 text-[13px]">
              {filteredRows.length === 0 ? (
                <tr>
                  <td colSpan={8} className="py-12 text-center text-xs text-slate-500 dark:text-slate-400">
                    当前赛道或筛选条件下暂无符合要求的认证评测模型，请放宽过滤条件或切换赛道。
                  </td>
                </tr>
              ) : (
                filteredRows.map((m, idx) => {
                  const rank = idx + 1;
                  const isExp = expanded.has(m.model_id);
                  const isPkChecked = pkPair.includes(m.model_id);

                  const barPct = Math.max(8, Math.min(95, ((m.elo - scale.min) / scale.span) * 100));
                  const ciLow = Math.max(2, ((m.elo - m.elo_ci - scale.min) / scale.span) * 100);
                  const ciHigh = Math.min(98, ((m.elo + m.elo_ci - scale.min) / scale.span) * 100);
                  const innerColor = theme === 'dark' ? '#f8fafc' : '#1e293b';

                  return (
                    <React.Fragment key={m.model_id}>
                      <tr
                        onClick={() => toggleExpand(m.model_id)}
                        className={`cursor-pointer transition-colors ${
                          isExp
                            ? 'bg-slate-50 dark:bg-slate-800/50'
                            : 'hover:bg-slate-50/80 dark:hover:bg-slate-800/30'
                        }`}
                      >
                        <td
                          className="py-3 pl-3 pr-1 text-center"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <input
                            type="checkbox"
                            aria-label={`选择 ${m.name} 参与 PK`}
                            checked={isPkChecked}
                            onChange={() => onTogglePkModel(m.model_id)}
                            className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500 cursor-pointer"
                          />
                        </td>
                        <td className="py-3 px-2 text-center font-mono font-bold text-slate-900 dark:text-slate-100 tabular-nums">
                          {rank}
                        </td>
                        <td className="py-3 px-2 font-mono text-xs text-slate-400 tabular-nums">
                          {m.rank_min}-{m.rank_max}
                        </td>
                        <td className="py-3 px-3">
                          <div className="flex items-center gap-2.5">
                            <span
                              className="w-6 h-6 rounded-md text-[10px] font-mono font-bold text-white flex items-center justify-center shrink-0"
                              style={{ backgroundColor: m.brand_color }}
                            >
                              {m.monogram}
                            </span>
                            <div className="min-w-0 flex flex-wrap items-center gap-1.5">
                              <span className="font-semibold text-slate-900 dark:text-slate-100 truncate">
                                {m.name}
                              </span>
                              {m.open_weights && (
                                <span className="px-1.5 py-0.5 rounded bg-emerald-50 dark:bg-emerald-950/60 border border-emerald-200 dark:border-emerald-800 text-emerald-700 dark:text-emerald-300 text-[10px] font-medium leading-none">
                                  Open
                                </span>
                              )}
                              {m.research_preview && (
                                <span className="px-1.5 py-0.5 rounded bg-rose-50 dark:bg-rose-950/60 border border-rose-200 dark:border-rose-800 text-rose-700 dark:text-rose-300 text-[10px] font-medium leading-none">
                                  Preview
                                </span>
                              )}
                              {m.provisional && (
                                <span className="px-1.5 py-0.5 rounded bg-amber-50 dark:bg-amber-950/60 border border-amber-200 dark:border-amber-800 text-amber-800 dark:text-amber-300 text-[10px] font-mono leading-none">
                                  Prov
                                </span>
                              )}
                              {m.is_pareto_frontier && (
                                <span className="px-1.5 py-0.5 rounded bg-amber-100 dark:bg-amber-950/80 border border-amber-300 dark:border-amber-700 text-amber-900 dark:text-amber-200 text-[10px] font-mono leading-none">
                                  Pareto
                                </span>
                              )}
                            </div>
                            <ChevronDown
                              className={`w-3.5 h-3.5 text-slate-400 ml-auto shrink-0 transition-transform ${
                                isExp ? 'rotate-180 text-slate-900 dark:text-white' : ''
                              }`}
                            />
                          </div>
                        </td>
                        <td className="py-3 px-3">
                          <div className="flex items-center gap-3">
                            <div className="relative flex-1 h-4 bg-slate-100 dark:bg-slate-800 rounded min-w-[140px]">
                              <div
                                className="absolute inset-y-0 left-0 rounded transition-all"
                                style={{
                                  width: `${barPct}%`,
                                  backgroundColor: m.brand_color,
                                  opacity: 0.88,
                                }}
                              />
                              <div
                                className="absolute top-1/2 -translate-y-1/2 h-[1.5px]"
                                style={{
                                  left: `${ciLow}%`,
                                  width: `${Math.max(0, barPct - ciLow)}%`,
                                  backgroundColor: '#ffffff',
                                }}
                              />
                              <div
                                className="absolute top-1/2 -translate-y-1/2 w-[1.5px] h-2"
                                style={{ left: `${ciLow}%`, backgroundColor: '#ffffff' }}
                              />
                              <div
                                className="absolute top-1/2 -translate-y-1/2 h-[1.5px]"
                                style={{
                                  left: `${barPct}%`,
                                  width: `${Math.max(0, ciHigh - barPct)}%`,
                                  backgroundColor: innerColor,
                                }}
                              />
                              <div
                                className="absolute top-1/2 -translate-y-1/2 w-[1.5px] h-2"
                                style={{ left: `${ciHigh}%`, backgroundColor: innerColor }}
                              />
                            </div>
                            <div className="w-[76px] text-right font-mono tabular-nums whitespace-nowrap">
                              <span className="font-bold text-slate-900 dark:text-slate-100">{m.elo}</span>
                              <span className="text-[11px] text-slate-400 ml-0.5">±{m.elo_ci}</span>
                            </div>
                          </div>
                        </td>
                        <td className="py-3 px-3 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">
                          {m.samples}
                        </td>
                        <td className="py-3 px-3 text-right font-mono tabular-nums text-xs text-slate-500 dark:text-slate-400">
                          {m.released}
                        </td>
                        <td className="py-3 pl-3 pr-4 text-right font-mono tabular-nums whitespace-nowrap">
                          {m.avg_task_cost_usd === null ? (
                            <span className="inline-flex px-2 py-0.5 rounded bg-sky-50 dark:bg-sky-950/60 border border-sky-200 dark:border-sky-800 text-sky-700 dark:text-sky-300 text-[11px] font-mono">
                              Self-host ($0 API)
                            </span>
                          ) : (
                            <>
                              <span className="font-semibold text-slate-900 dark:text-slate-100">
                                ${m.avg_task_cost_usd.toFixed(2)}
                              </span>
                              <span className="text-[11px] text-slate-400"> / task</span>
                            </>
                          )}
                        </td>
                      </tr>

                      {isExp && (
                        <tr className="bg-slate-50/90 dark:bg-slate-900/90">
                          <td colSpan={8} className="px-5 py-4 border-t border-slate-200 dark:border-slate-800">
                            <div className="flex flex-wrap items-center justify-between gap-2 mb-3 text-xs">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="font-bold text-slate-900 dark:text-white">
                                  {m.name} · 认证考题明细
                                </span>
                                <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 font-mono text-[11px]">
                                  {m.provider}
                                </span>
                                <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 font-mono text-[11px]">
                                  覆盖考题: {m.tasks_covered}
                                </span>
                              </div>
                              <div className="flex items-center gap-2">
                                <button
                                  type="button"
                                  onClick={() => {
                                    exportModelShareCard(m, rank, track, theme);
                                    onNotify(`已导出 ${m.name} 评测分享图 (PNG)`);
                                  }}
                                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-xs font-semibold text-slate-800 dark:text-slate-100"
                                >
                                  <Download className="w-3.5 h-3.5" />
                                  导出评测卡 (PNG)
                                </button>
                                <button
                                  type="button"
                                  onClick={() => onTogglePkModel(m.model_id)}
                                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-semibold"
                                >
                                  <Swords className="w-3.5 h-3.5" />
                                  {isPkChecked ? '移出 PK 队列' : '加入 PK 对比'}
                                </button>
                              </div>
                            </div>

                            <div className="border border-slate-200 dark:border-slate-800 rounded-lg bg-white dark:bg-slate-950 overflow-hidden">
                              <table className="w-full text-left border-collapse text-xs">
                                <thead>
                                  <tr className="bg-slate-50 dark:bg-slate-900 text-slate-500 dark:text-slate-400">
                                    <th className="py-2 pl-3 pr-2">Task ID</th>
                                    <th className="py-2 px-2">考题名称</th>
                                    <th className="py-2 px-2">CI 单测通过率</th>
                                    <th className="py-2 px-2">Rubric 均分</th>
                                    <th className="py-2 px-2">综合分</th>
                                    <th className="py-2 pl-2 pr-3 text-right">操作</th>
                                  </tr>
                                </thead>
                                <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                                  {m.task_breakdown.map((tb) => (
                                    <tr key={`${m.model_id}-${tb.task_id}`}>
                                      <td className="py-2 pl-3 pr-2 font-mono font-semibold text-indigo-600 dark:text-indigo-400">
                                        <button
                                          type="button"
                                          onClick={() => onOpenTaskWorkbench(tb.task_id)}
                                          className="hover:underline"
                                        >
                                          {tb.task_id}
                                        </button>
                                      </td>
                                      <td className="py-2 px-2 text-slate-700 dark:text-slate-300">
                                        {tb.task_title}
                                      </td>
                                      <td className="py-2 px-2 font-mono tabular-nums">
                                        {Math.round(tb.auto_pass_rate * 100)}%
                                      </td>
                                      <td className="py-2 px-2 font-mono tabular-nums">
                                        {tb.rubric_avg.toFixed(1)} / 5.0
                                      </td>
                                      <td className="py-2 px-2 font-mono font-semibold tabular-nums">
                                        {tb.composite.toFixed(1)}
                                      </td>
                                      <td className="py-2 pl-2 pr-3 text-right">
                                        <button
                                          type="button"
                                          onClick={() => onInspectArtifact(tb.task_id, m.model_id)}
                                          className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 text-[11px] font-medium"
                                        >
                                          Artifact 验货 <ExternalLink className="w-3 h-3" />
                                        </button>
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-slate-500 dark:text-slate-400">
        <span>
          Weighted Elo 仅纳入 Core 与 Verified 认证池考题；所有分数由真实沙箱单测与 Bradley-Terry 迭代引擎生成。
        </span>
        <span className="font-mono">
          Showing {filteredRows.length} of {totalTrackCount} models · Track: {track} · Category: {category}
        </span>
      </div>
    </div>
  );
};
