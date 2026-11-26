import React, { useMemo, useState } from 'react';
import {
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Scatter,
  Tooltip,
  XAxis,
  YAxis,
  ZAxis,
} from 'recharts';
import { ChevronDown, Sparkles } from 'lucide-react';
import { ChevronUp } from 'lucide-react';
import type { ModelLeaderboardRow, ThemeMode } from '../types/leaderboard';
import { computeParetoPoints, type ParetoPoint } from '../utils/pareto';

interface ParetoChartPanelProps {
  rows: ModelLeaderboardRow[];
  theme: ThemeMode;
  onSelectModelForPk: (modelId: string) => void;
}

interface CustomTooltipProps {
  active?: boolean;
  payload?: Array<{ payload?: ParetoPoint }>;
}

const ParetoTooltip: React.FC<CustomTooltipProps> = ({ active, payload }) => {
  if (!active || !payload || !payload.length || !payload[0].payload) return null;
  const pt = payload[0].payload;
  return (
    <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 p-3 shadow-xl text-xs min-w-[210px]">
      <div className="flex items-center justify-between gap-2 mb-1">
        <span className="font-bold text-slate-900 dark:text-slate-100">{pt.name}</span>
        {pt.isSelfHosted ? (
          <span className="px-1.5 py-0.5 rounded bg-sky-50 dark:bg-sky-950/60 border border-sky-300 dark:border-sky-700 text-sky-700 dark:text-sky-300 text-[10px] font-semibold">
            Self-host ($0 API)
          </span>
        ) : (
          pt.isPareto && (
            <span className="px-1.5 py-0.5 rounded bg-amber-50 dark:bg-amber-950/60 border border-amber-300 dark:border-amber-700 text-amber-700 dark:text-amber-300 text-[10px] font-semibold">
              Pareto 最优
            </span>
          )
        )}
      </div>
      <div className="text-slate-500 dark:text-slate-400 mb-2">
        {pt.provider} · {pt.open_weights ? 'Open Weights' : 'Proprietary'}
      </div>
      <div className="grid grid-cols-2 gap-1.5 font-mono tabular-nums">
        <div className="text-slate-500 dark:text-slate-400">Weighted Elo:</div>
        <div className="text-right font-semibold text-slate-900 dark:text-slate-100">
          {pt.elo} ±{pt.elo_ci}
        </div>
        <div className="text-slate-500 dark:text-slate-400">Avg Cost / Task:</div>
        <div className="text-right font-semibold text-emerald-600 dark:text-emerald-400">
          {pt.actualCost === null ? 'Self-host ($0 API)' : `$${pt.actualCost.toFixed(3)}`}
        </div>
        <div className="text-slate-500 dark:text-slate-400">Samples:</div>
        <div className="text-right text-slate-800 dark:text-slate-200">{pt.samples}</div>
      </div>
    </div>
  );
};

export const ParetoChartPanel: React.FC<ParetoChartPanelProps> = ({
  rows,
  theme,
  onSelectModelForPk,
}) => {
  const [collapsed, setCollapsed] = useState(false);

  const {
    paidPoints,
    selfHostedPoints,
    allPoints,
    frontier,
    selfHosted,
    xDomain,
    separatorX,
  } = useMemo(() => computeParetoPoints(rows), [rows]);

  const openPoints = useMemo(() => paidPoints.filter((p) => p.open_weights), [paidPoints]);
  const closedPoints = useMemo(() => paidPoints.filter((p) => !p.open_weights), [paidPoints]);

  const dark = theme === 'dark';
  const gridColor = dark ? '#1e293b' : '#e2e8f0';
  const axisColor = dark ? '#94a3b8' : '#64748b';

  const eloBounds = useMemo(() => {
    if (allPoints.length === 0) return [900, 1250] as [number, number];
    const minE = Math.min(...allPoints.map((p) => p.elo));
    const maxE = Math.max(...allPoints.map((p) => p.elo));
    return [Math.floor((minE - 30) / 10) * 10, Math.ceil((maxE + 30) / 10) * 10] as [number, number];
  }, [allPoints]);

  return (
    <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900/70 overflow-hidden">
      <div className="px-4 py-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-900">
        <div className="flex items-center gap-2">
          <Sparkles className="w-4 h-4 text-indigo-500" />
          <h2 className="text-xs sm:text-sm font-bold text-slate-900 dark:text-slate-100">
            帕累托性价比前沿 (Weighted Elo vs 单题平均成本 · 对数坐标)
          </h2>
          <span className="hidden md:inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-mono bg-amber-50 dark:bg-amber-950/60 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-800">
            {frontier.length} Pareto API + {selfHosted.length} Self-host
          </span>
        </div>

        <div className="flex items-center gap-3 text-[11px]">
          <span className="hidden sm:inline-flex items-center gap-1.5 text-slate-600 dark:text-slate-300">
            <span className="w-2.5 h-2.5 rotate-45 bg-sky-500 inline-block" /> Self-host ($0)
          </span>
          <span className="hidden sm:inline-flex items-center gap-1.5 text-slate-600 dark:text-slate-300">
            <span className="w-2.5 h-2.5 rounded-full bg-emerald-500 inline-block" /> Open Weights
          </span>
          <span className="hidden sm:inline-flex items-center gap-1.5 text-slate-600 dark:text-slate-300">
            <span className="w-2.5 h-2.5 rounded-full bg-indigo-500 inline-block" /> Proprietary
          </span>
          <button
            type="button"
            onClick={() => setCollapsed((v) => !v)}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-700 font-medium transition-colors"
          >
            {collapsed ? (
              <>
                展开图表 <ChevronDown className="w-3.5 h-3.5" />
              </>
            ) : (
              <>
                收起图表 <ChevronUp className="w-3.5 h-3.5" />
              </>
            )}
          </button>
        </div>
      </div>

      {!collapsed && (
        <div className="p-4 space-y-3">
          {allPoints.length === 0 ? (
            <div className="h-44 flex items-center justify-center text-xs text-slate-500 dark:text-slate-400">
              当前筛选条件下暂无模型数据可用于绘制性价比散点图。
            </div>
          ) : (
            <div className="h-64 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart margin={{ top: 16, right: 24, bottom: 16, left: 6 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke={gridColor} />
                  <XAxis
                    type="number"
                    dataKey="cost"
                    name="Avg Cost / Task"
                    scale="log"
                    domain={xDomain}
                    allowDataOverflow={false}
                    tickFormatter={(v: number) => {
                      if (!Number.isFinite(v)) return '';
                      if (selfHostedPoints.length > 0 && v <= separatorX * 0.9) return 'Self-host';
                      return `$${v < 0.1 ? v.toFixed(3) : v.toFixed(2)}`;
                    }}
                    tick={{ fontSize: 11, fill: axisColor }}
                    stroke={axisColor}
                    label={{
                      value: 'Avg Cost / Task (USD, Log Scale; Left Anchor = Self-host $0 API)',
                      position: 'insideBottom',
                      offset: -8,
                      fontSize: 11,
                      fill: axisColor,
                    }}
                  />
                  <YAxis
                    type="number"
                    dataKey="elo"
                    name="Weighted Elo"
                    domain={eloBounds}
                    tick={{ fontSize: 11, fill: axisColor }}
                    stroke={axisColor}
                  />
                  <ZAxis type="number" range={[70, 140]} />
                  <Tooltip content={<ParetoTooltip />} cursor={{ strokeDasharray: '3 3' }} />
                  {selfHostedPoints.length > 0 && (
                    <ReferenceLine
                      x={separatorX}
                      stroke={dark ? '#38bdf8' : '#0284c7'}
                      strokeDasharray="4 4"
                      label={{
                        value: 'Self-host | Paid API →',
                        position: 'insideTopRight',
                        fill: dark ? '#38bdf8' : '#0369a1',
                        fontSize: 10,
                      }}
                    />
                  )}
                  {frontier.length >= 2 && (
                    <Line
                      data={frontier}
                      type="monotone"
                      dataKey="elo"
                      stroke="#f59e0b"
                      strokeWidth={2}
                      strokeDasharray="5 4"
                      dot={{ r: 6, stroke: '#f59e0b', strokeWidth: 2, fill: dark ? '#0f172a' : '#ffffff' }}
                      isAnimationActive={false}
                      name="Pareto Frontier"
                    />
                  )}
                  {selfHostedPoints.length > 0 && (
                    <Scatter
                      name="Self-hosted ($0 API)"
                      data={selfHostedPoints}
                      fill="#0ea5e9"
                      shape="diamond"
                      isAnimationActive={false}
                      onClick={(item: { payload?: ParetoPoint }) => {
                        if (item?.payload?.model_id) onSelectModelForPk(item.payload.model_id);
                      }}
                    />
                  )}
                  <Scatter
                    name="Open Weights"
                    data={openPoints}
                    fill="#10b981"
                    isAnimationActive={false}
                    onClick={(item: { payload?: ParetoPoint }) => {
                      if (item?.payload?.model_id) onSelectModelForPk(item.payload.model_id);
                    }}
                  />
                  <Scatter
                    name="Proprietary"
                    data={closedPoints}
                    fill="#6366f1"
                    isAnimationActive={false}
                    onClick={(item: { payload?: ParetoPoint }) => {
                      if (item?.payload?.model_id) onSelectModelForPk(item.payload.model_id);
                    }}
                  />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-slate-100 dark:border-slate-800 text-[11px] text-slate-500 dark:text-slate-400">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-semibold text-slate-700 dark:text-slate-300">Pareto 前沿模型:</span>
              {frontier.map((f) => (
                <button
                  key={f.model_id}
                  type="button"
                  onClick={() => onSelectModelForPk(f.model_id)}
                  className="px-2 py-0.5 rounded bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 text-amber-800 dark:text-amber-300 font-mono hover:bg-amber-100 dark:hover:bg-amber-900/50 transition-colors"
                >
                  {f.name} ({f.elo} / ${f.cost.toFixed(2)})
                </button>
              ))}
            </div>

            {selfHosted.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-semibold text-sky-700 dark:text-sky-300">自托管 ($0 API):</span>
                {selfHosted.map((m) => (
                  <button
                    key={m.model_id}
                    type="button"
                    onClick={() => onSelectModelForPk(m.model_id)}
                    className="px-2 py-0.5 rounded bg-sky-50 dark:bg-sky-950/50 border border-sky-200 dark:border-sky-800 text-sky-800 dark:text-sky-300 font-mono hover:bg-sky-100 dark:hover:bg-sky-900/50 transition-colors"
                  >
                    {m.name} ({m.elo})
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
