import React, { useEffect, useMemo, useState } from 'react';
import {
  PolarAngleAxis,
  PolarGrid,
  PolarRadiusAxis,
  Radar,
  RadarChart,
  ResponsiveContainer,
  Tooltip,
} from 'recharts';
import {
  ArrowLeftRight,
  CheckCircle2,
  Code2,
  Download,
  Eye,
  EyeOff,
  FileDiff,
  RefreshCw,
  XCircle,
} from 'lucide-react';
import type {
  ArtifactEntry,
  ExecutionMode,
  ModelLeaderboardRow,
  TaskCategory,
  TaskLeaderboardRow,
  ThemeMode,
} from '../types/leaderboard';
import { computeLineDiff, highlightCodeLine, type TokenKind } from '../utils/codeDiff';

const TOKEN_CLS: Record<TokenKind, string> = {
  comment: 'text-slate-500 italic',
  string: 'text-amber-300',
  keyword: 'text-sky-300 font-medium',
  number: 'text-emerald-400',
  plain: 'text-slate-200',
};
import { exportPkShareCard } from '../utils/shareCard';

interface HeadToHeadArenaProps {
  track: ExecutionMode;
  models: ModelLeaderboardRow[];
  tasks: TaskLeaderboardRow[];
  artifactsIndex: Record<string, ArtifactEntry[]>;
  pkA: string;
  pkB: string;
  pkTask: string;
  theme: ThemeMode;
  onChangePkA: (modelId: string) => void;
  onChangePkB: (modelId: string) => void;
  onChangePkTask: (taskId: string) => void;
  onNotify: (msg: string) => void;
}

const RADAR_DIMS: Array<{ key: TaskCategory; label: string }> = [
  { key: 'core-algorithm', label: '核心算法' },
  { key: 'frontend-ui', label: '前端视觉' },
  { key: 'bugfix', label: '工程修 Bug' },
  { key: 'port', label: 'Rust 移植' },
  { key: 'fullstack', label: '数据流水线' },
];

export const HeadToHeadArena: React.FC<HeadToHeadArenaProps> = ({
  track,
  models,
  tasks,
  artifactsIndex,
  pkA,
  pkB,
  pkTask,
  theme,
  onChangePkA,
  onChangePkB,
  onChangePkTask,
  onNotify,
}) => {
  const modelA = useMemo(
    () => models.find((m) => m.model_id === pkA) || models[0] || null,
    [models, pkA]
  );
  const modelB = useMemo(
    () => models.find((m) => m.model_id === pkB && m.model_id !== modelA?.model_id) || models[1] || models[0] || null,
    [models, pkB, modelA]
  );

  const selectedTask = useMemo(
    () => tasks.find((t) => t.id === pkTask) || tasks[0] || null,
    [tasks, pkTask]
  );

  const taskSubmissions = useMemo(
    () => (selectedTask ? artifactsIndex[selectedTask.id] || [] : []),
    [artifactsIndex, selectedTask]
  );

  const [subAId, setSubAId] = useState<string>('');
  const [subBId, setSubBId] = useState<string>('');
  const [blindMode, setBlindMode] = useState(false);
  const [blindRevealed, setBlindRevealed] = useState(false);
  const [viewMode, setViewMode] = useState<'preview' | 'code' | 'diff'>('preview');
  const [activeFile, setActiveFile] = useState<string>('');
  const [reloadNonce, setReloadNonce] = useState(0);
  const [codeCache, setCodeCache] = useState<Record<string, string>>({});

  // Sync default submission choices when task or models change
  useEffect(() => {
    if (!taskSubmissions.length) {
      setSubAId('');
      setSubBId('');
      return;
    }
    const matchA = taskSubmissions.find((s) => s.model_id === modelA?.model_id) || taskSubmissions[0];
    const matchB =
      taskSubmissions.find((s) => s.model_id === modelB?.model_id && s.sub_id !== matchA.sub_id) ||
      taskSubmissions.find((s) => s.sub_id !== matchA.sub_id) ||
      taskSubmissions[0];
    setSubAId(matchA.sub_id);
    setSubBId(matchB.sub_id);
    setBlindRevealed(false);
  }, [taskSubmissions, modelA?.model_id, modelB?.model_id]);

  const subA = useMemo(
    () => taskSubmissions.find((s) => s.sub_id === subAId) || taskSubmissions[0] || null,
    [taskSubmissions, subAId]
  );
  const subB = useMemo(
    () => taskSubmissions.find((s) => s.sub_id === subBId) || taskSubmissions[1] || taskSubmissions[0] || null,
    [taskSubmissions, subBId]
  );

  useEffect(() => {
    if (selectedTask?.artifact_type === 'html-single') {
      setViewMode('preview');
    } else {
      setViewMode('code');
    }
    if (subA) {
      setActiveFile(subA.entrypoint || subA.files[0] || '');
    }
  }, [selectedTask?.id, selectedTask?.artifact_type, subA?.sub_id]);

  // Fetch source text for code / diff view
  useEffect(() => {
    const base = import.meta.env.BASE_URL || '/';
    const targets = [subA, subB].filter((x): x is ArtifactEntry => Boolean(x));
    for (const entry of targets) {
      const targetFile = entry.files.includes(activeFile) ? activeFile : entry.entrypoint;
      if (!targetFile) continue;
      const url = `${base}${entry.public_base_path}/${targetFile}`;
      if (codeCache[url] !== undefined) continue;
      fetch(url)
        .then((res) => (res.ok ? res.text() : `// Failed to load ${url} (HTTP ${res.status})`))
        .then((txt) => {
          setCodeCache((prev) => ({ ...prev, [url]: txt }));
        })
        .catch(() => {
          setCodeCache((prev) => ({ ...prev, [url]: `// Unable to fetch ${url}` }));
        });
    }
  }, [subA, subB, activeFile, codeCache]);

  const radarData = useMemo(() => {
    return RADAR_DIMS.map((d) => ({
      dimension: d.label,
      A: modelA?.category_scores[d.key] ?? 0,
      B: modelB?.category_scores[d.key] ?? 0,
    }));
  }, [modelA, modelB]);

  const winLossRows = useMemo(() => {
    if (!modelA || !modelB) return [];
    const bMap = new Map(modelB.task_breakdown.map((t) => [t.task_id, t]));
    const aMap = new Map(modelA.task_breakdown.map((t) => [t.task_id, t]));
    const allIds = Array.from(new Set([...aMap.keys(), ...bMap.keys()]));
    return allIds.map((tid) => {
      const ta = aMap.get(tid);
      const tb = bMap.get(tid);
      const sa = ta ? ta.composite : null;
      const sb = tb ? tb.composite : null;
      return {
        task_id: tid,
        title: ta?.task_title || tb?.task_title || tid,
        scoreA: sa,
        scoreB: sb,
        delta: sa !== null && sb !== null ? Number((sa - sb).toFixed(1)) : null,
      };
    });
  }, [modelA, modelB]);

  const base = import.meta.env.BASE_URL || '/';
  const fileA = subA ? (subA.files.includes(activeFile) ? activeFile : subA.entrypoint) : '';
  const fileB = subB ? (subB.files.includes(activeFile) ? activeFile : subB.entrypoint) : '';
  const urlA = subA && fileA ? `${base}${subA.public_base_path}/${fileA}` : '';
  const urlB = subB && fileB ? `${base}${subB.public_base_path}/${fileB}` : '';
  const codeA = urlA ? codeCache[urlA] ?? '// Loading source...' : '';
  const codeB = urlB ? codeCache[urlB] ?? '// Loading source...' : '';

  const diffLines = useMemo(() => {
    if (viewMode !== 'diff') return [];
    return computeLineDiff(codeA, codeB);
  }, [viewMode, codeA, codeB]);

  const testComparisonRows = useMemo(() => {
    if (!subA || !subB) return [];
    const bMap = new Map(subB.test_cases.map((tc) => [tc.name, tc]));
    const names = Array.from(
      new Set([...subA.test_cases.map((t) => t.name), ...subB.test_cases.map((t) => t.name)])
    );
    return names.map((name) => ({
      name,
      caseA: subA.test_cases.find((t) => t.name === name) || null,
      caseB: bMap.get(name) || null,
    }));
  }, [subA, subB]);

  if (!modelA || !modelB) {
    return (
      <div className="border border-slate-200 dark:border-slate-800 rounded-xl p-10 text-center text-xs text-slate-500">
        当前赛道模型不足 2 个，请切换至其他赛道进行正面 PK。
      </div>
    );
  }

  const labelA = blindMode && !blindRevealed ? '神秘选手 Alpha' : modelA.name;
  const labelB = blindMode && !blindRevealed ? '神秘选手 Beta' : modelB.name;
  const subLabelA = blindMode && !blindRevealed ? 'Candidate Alpha' : `${subA?.model_name} (${subA?.mode})`;
  const subLabelB = blindMode && !blindRevealed ? 'Candidate Beta' : `${subB?.model_name} (${subB?.mode})`;

  return (
    <div className="space-y-5">
      {/* PK Top Control Bar */}
      <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900/70 p-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-bold uppercase tracking-wider text-indigo-600 dark:text-indigo-400">
            Head-to-Head PK
          </span>
          <select
            aria-label="选择左侧模型 A"
            value={modelA.model_id}
            onChange={(e) => onChangePkA(e.target.value)}
            className="rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 px-3 py-1.5 text-xs font-semibold"
          >
            {models.map((m) => (
              <option key={m.model_id} value={m.model_id}>
                A: {m.name} (Elo {m.elo})
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={() => {
              onChangePkA(modelB.model_id);
              onChangePkB(modelA.model_id);
            }}
            aria-label="互换 PK 模型"
            className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <ArrowLeftRight className="w-3.5 h-3.5" />
          </button>

          <select
            aria-label="选择右侧模型 B"
            value={modelB.model_id}
            onChange={(e) => onChangePkB(e.target.value)}
            className="rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 px-3 py-1.5 text-xs font-semibold"
          >
            {models.map((m) => (
              <option key={m.model_id} value={m.model_id}>
                B: {m.name} (Elo {m.elo})
              </option>
            ))}
          </select>
        </div>

        <button
          type="button"
          onClick={() => {
            exportPkShareCard(modelA, modelB, track, theme);
            onNotify(`已导出 ${modelA.name} vs ${modelB.name} 对比图 (PNG)`);
          }}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-900 dark:bg-indigo-600 hover:bg-slate-800 dark:hover:bg-indigo-700 text-white text-xs font-semibold"
        >
          <Download className="w-3.5 h-3.5" />
          导出评测对比图 (PNG)
        </button>
      </div>

      {/* Upper Row: Radar Chart + Win/Loss Delta Table */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-5 border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900/70 p-4">
          <div className="flex items-center justify-between mb-2">
            <h3 className="text-xs font-bold text-slate-900 dark:text-slate-100">
              分维度能力雷达图 ({track})
            </h3>
            <span className="text-[11px] font-mono text-slate-400">0–100 Composite</span>
          </div>
          <div className="h-64 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <RadarChart data={radarData} outerRadius="64%" margin={{ top: 10, right: 28, bottom: 10, left: 28 }}>
                <PolarGrid stroke={theme === 'dark' ? '#334155' : '#e2e8f0'} />
                <PolarAngleAxis
                  dataKey="dimension"
                  tick={{ fontSize: 11, fill: theme === 'dark' ? '#cbd5e1' : '#334155' }}
                />
                <PolarRadiusAxis angle={30} domain={[0, 100]} tick={{ fontSize: 10 }} />
                <Radar
                  name={labelA}
                  dataKey="A"
                  stroke="#6366f1"
                  fill="#6366f1"
                  fillOpacity={0.28}
                  isAnimationActive={false}
                />
                <Radar
                  name={labelB}
                  dataKey="B"
                  stroke="#f59e0b"
                  fill="#f59e0b"
                  fillOpacity={0.24}
                  isAnimationActive={false}
                />
                <Tooltip />
              </RadarChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="lg:col-span-7 border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900/70 overflow-hidden flex flex-col">
          <div className="px-4 py-3 border-b border-slate-100 dark:border-slate-800 flex items-center justify-between">
            <h3 className="text-xs font-bold text-slate-900 dark:text-slate-100">
              逐题胜负差值表 (点击行切换下方 Artifact 验货)
            </h3>
            <span className="text-[11px] font-mono text-slate-400">
              Elo Δ {modelA.elo - modelB.elo >= 0 ? '+' : ''}
              {modelA.elo - modelB.elo}
            </span>
          </div>
          <div className="overflow-x-auto flex-1">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-slate-50 dark:bg-slate-900 text-slate-500 dark:text-slate-400">
                  <th className="py-2 pl-4 pr-2">考题</th>
                  <th className="py-2 px-2 text-right">{labelA}</th>
                  <th className="py-2 px-2 text-right">{labelB}</th>
                  <th className="py-2 pl-2 pr-4 text-right">差值 (A - B)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                {winLossRows.map((row) => (
                  <tr
                    key={row.task_id}
                    onClick={() => onChangePkTask(row.task_id)}
                    className={`cursor-pointer transition-colors ${
                      selectedTask?.id === row.task_id
                        ? 'bg-indigo-50/70 dark:bg-indigo-950/30'
                        : 'hover:bg-slate-50 dark:hover:bg-slate-800/40'
                    }`}
                  >
                    <td className="py-2.5 pl-4 pr-2">
                      <div className="font-mono font-semibold text-slate-900 dark:text-slate-100">
                        {row.task_id}
                      </div>
                      <div className="text-[11px] text-slate-500 truncate max-w-[240px]">
                        {row.title}
                      </div>
                    </td>
                    <td className="py-2.5 px-2 text-right font-mono tabular-nums font-semibold">
                      {row.scoreA !== null ? row.scoreA.toFixed(1) : '—'}
                    </td>
                    <td className="py-2.5 px-2 text-right font-mono tabular-nums font-semibold">
                      {row.scoreB !== null ? row.scoreB.toFixed(1) : '—'}
                    </td>
                    <td className="py-2.5 pl-2 pr-4 text-right font-mono tabular-nums font-bold">
                      {row.delta === null ? (
                        <span className="text-slate-400">N/A</span>
                      ) : row.delta > 0 ? (
                        <span className="text-emerald-600 dark:text-emerald-400">+{row.delta.toFixed(1)}</span>
                      ) : row.delta < 0 ? (
                        <span className="text-rose-600 dark:text-rose-400">{row.delta.toFixed(1)}</span>
                      ) : (
                        <span className="text-slate-400">0.0 (Tie)</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      {/* Lower Row: Artifact Arena */}
      {selectedTask && (
        <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900/70 overflow-hidden">
          <div className="px-4 py-3 bg-slate-50 dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2.5 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-bold text-slate-900 dark:text-white">Artifact Arena</span>
              <select
                aria-label="选择 Arena 考题"
                value={selectedTask.id}
                onChange={(e) => onChangePkTask(e.target.value)}
                className="rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 px-2.5 py-1 font-mono"
              >
                {tasks.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.id} · {t.title}
                  </option>
                ))}
              </select>

              {selectedTask.artifact_type === 'html-single' && (
                <>
                  <button
                    type="button"
                    onClick={() => {
                      setBlindMode((v) => !v);
                      setBlindRevealed(false);
                    }}
                    className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md border font-medium ${
                      blindMode
                        ? 'bg-amber-50 dark:bg-amber-950/60 border-amber-300 dark:border-amber-700 text-amber-800 dark:text-amber-300'
                        : 'bg-white dark:bg-slate-800 border-slate-200 dark:border-slate-700'
                    }`}
                  >
                    {blindMode ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
                    {blindMode ? '盲看对比中' : '开启盲看对比'}
                  </button>
                  {blindMode && !blindRevealed && (
                    <button
                      type="button"
                      onClick={() => setBlindRevealed(true)}
                      className="px-2.5 py-1 rounded-md bg-indigo-600 text-white font-semibold"
                    >
                      揭晓模型身份
                    </button>
                  )}
                </>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              {selectedTask.artifact_type === 'html-single' && (
                <button
                  type="button"
                  onClick={() => setViewMode('preview')}
                  className={`px-2.5 py-1 rounded-md border font-medium ${
                    viewMode === 'preview'
                      ? 'bg-slate-900 dark:bg-indigo-600 text-white border-transparent'
                      : 'bg-white dark:bg-slate-800 border-slate-200 dark:border-slate-700'
                  }`}
                >
                  实景沙盒
                </button>
              )}
              <button
                type="button"
                onClick={() => setViewMode('code')}
                className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md border font-medium ${
                  viewMode === 'code'
                    ? 'bg-slate-900 dark:bg-indigo-600 text-white border-transparent'
                    : 'bg-white dark:bg-slate-800 border-slate-200 dark:border-slate-700'
                }`}
              >
                <Code2 className="w-3.5 h-3.5" /> 源码并排
              </button>
              <button
                type="button"
                onClick={() => setViewMode('diff')}
                className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md border font-medium ${
                  viewMode === 'diff'
                    ? 'bg-slate-900 dark:bg-indigo-600 text-white border-transparent'
                    : 'bg-white dark:bg-slate-800 border-slate-200 dark:border-slate-700'
                }`}
              >
                <FileDiff className="w-3.5 h-3.5" /> 并排 Diff
              </button>
              {viewMode === 'preview' && (
                <button
                  type="button"
                  onClick={() => setReloadNonce((n) => n + 1)}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800"
                >
                  <RefreshCw className="w-3.5 h-3.5" /> 重载沙盒
                </button>
              )}
            </div>
          </div>

          {taskSubmissions.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-500">该考题暂无提交产物。</div>
          ) : (
            <div className="p-4 space-y-4">
              {/* Submission A & B selectors + metric strip */}
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                {[
                  { side: 'A', sub: subA, setSub: setSubAId, label: subLabelA },
                  { side: 'B', sub: subB, setSub: setSubBId, label: subLabelB },
                ].map(({ side, sub, setSub, label }) => (
                  <div
                    key={side}
                    className="p-3 rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-900 space-y-2"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-bold text-slate-900 dark:text-white">{label}</span>
                      {sub && !(blindMode && !blindRevealed) && (
                        <select
                          aria-label={`选择提交 ${side}`}
                          value={sub.sub_id}
                          onChange={(e) => setSub(e.target.value)}
                          className="rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 px-2 py-1 font-mono text-[11px] max-w-[230px]"
                        >
                          {taskSubmissions.map((item) => (
                            <option key={item.sub_id} value={item.sub_id}>
                              {item.model_name} · {item.mode} ({Math.round(item.auto_pass_rate * 100)}%)
                            </option>
                          ))}
                        </select>
                      )}
                      {sub && blindMode && !blindRevealed && (
                        <span className="px-2 py-0.5 rounded bg-amber-50 dark:bg-amber-950/60 border border-amber-200 dark:border-amber-800 text-amber-800 dark:text-amber-300 font-mono text-[10.5px]">
                          身份已隐藏 · 盲测中
                        </span>
                      )}
                    </div>
                    {sub && (
                      <div className="flex flex-wrap items-center gap-3 font-mono text-[11px] text-slate-600 dark:text-slate-300">
                        <span>
                          CI 通过:{' '}
                          <strong className="text-emerald-600 dark:text-emerald-400">
                            {Math.round(sub.auto_pass_rate * 100)}%
                          </strong>
                        </span>
                        <span>
                          综合分: <strong>{sub.composite.toFixed(1)}</strong>
                        </span>
                        <span>Turns: {sub.turns}</span>
                        <span>
                          Cost: {sub.est_cost_usd === null ? 'Local' : `$${sub.est_cost_usd.toFixed(2)}`}
                        </span>
                      </div>
                    )}
                    {sub?.comment && (
                      <p className="text-[11px] text-slate-500 dark:text-slate-400 line-clamp-2">
                        实测评语: “{sub.comment}”
                      </p>
                    )}
                    {sub?.eval_metadata && (
                      <div className="pt-1 border-t border-slate-200/70 dark:border-slate-800 font-mono text-[10.5px] text-slate-500 dark:text-slate-400 space-y-0.5">
                        <div className="flex flex-wrap gap-x-2.5 gap-y-0.5">
                          <span>ID: {sub.eval_metadata.exact_model_id}</span>
                          <span>Snap: {sub.eval_metadata.model_snapshot}</span>
                          <span>T={sub.eval_metadata.temperature ?? 'auto'}</span>
                          <span>Think: {String(sub.eval_metadata.thinking_budget ?? 'default')}</span>
                        </div>
                        <div className="truncate" title={sub.eval_metadata.reproduce_command}>
                          Repro: {sub.eval_metadata.reproduce_command}
                        </div>
                      </div>
                    )}
                  </div>
                ))}
              </div>

              {/* Live HTML Sandbox Side-by-Side (strict isolated scripts-only sandbox) */}
              {viewMode === 'preview' && selectedTask.artifact_type === 'html-single' && subA && subB && (
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                  {[
                    { title: subLabelA, url: urlA, key: `A-${subA.sub_id}-${reloadNonce}` },
                    { title: subLabelB, url: urlB, key: `B-${subB.sub_id}-${reloadNonce}` },
                  ].map((pane) => (
                    <div
                      key={pane.key}
                      className="border border-slate-200 dark:border-slate-700 rounded-lg overflow-hidden bg-slate-950"
                    >
                      <div className="px-3 py-1.5 bg-slate-900 text-slate-300 text-[11px] font-mono flex items-center justify-between border-b border-slate-800">
                        <span>{pane.title}</span>
                        <span className="text-emerald-400">sandbox=&quot;allow-scripts&quot;</span>
                      </div>
                      <iframe
                        title={pane.title}
                        src={pane.url}
                        sandbox="allow-scripts"
                        className="w-full h-[380px] bg-white"
                      />
                    </div>
                  ))}
                </div>
              )}

              {/* Code Side-by-Side with Syntax Highlighting */}
              {viewMode === 'code' && subA && subB && (
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                  {[
                    { title: `${subLabelA} · ${fileA}`, code: codeA },
                    { title: `${subLabelB} · ${fileB}`, code: codeB },
                  ].map((pane, idx) => (
                    <div
                      key={idx}
                      className="border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden bg-slate-950 text-slate-200"
                    >
                      <div className="px-3 py-2 bg-slate-900 border-b border-slate-800 text-[11px] font-mono flex items-center justify-between">
                        <span>{pane.title}</span>
                        <span className="text-slate-400">{pane.code.split('\n').length} lines</span>
                      </div>
                      <div className="p-2.5 font-mono text-[11.5px] leading-relaxed overflow-auto max-h-[420px] thin-scroll">
                        {pane.code.split(/\r?\n/).map((line, lIdx) => (
                          <div key={lIdx} className="flex whitespace-pre hover:bg-slate-900/70 px-1 rounded">
                            <span className="w-8 shrink-0 text-right pr-3 text-slate-600 select-none">
                              {lIdx + 1}
                            </span>
                            <span>
                              {highlightCodeLine(line).map((tok, tIdx) => (
                                <span key={tIdx} className={TOKEN_CLS[tok.kind]}>
                                  {tok.text}
                                </span>
                              ))}
                            </span>
                          </div>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {/* Line-by-line Diff */}
              {viewMode === 'diff' && (
                <div className="border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden bg-slate-950 text-slate-200">
                  <div className="px-3 py-2 bg-slate-900 border-b border-slate-800 text-[11px] font-mono flex items-center justify-between">
                    <span>
                      Diff: {subLabelA} → {subLabelB} ({fileA})
                    </span>
                    <span className="text-slate-400">{diffLines.length} lines</span>
                  </div>
                  <div className="max-h-[420px] overflow-auto thin-scroll font-mono text-[11.5px]">
                    {diffLines.map((dl, idx) => (
                      <div
                        key={idx}
                        className={`flex px-3 py-0.5 whitespace-pre ${
                          dl.type === 'add'
                            ? 'bg-emerald-950/60 text-emerald-200'
                            : dl.type === 'del'
                              ? 'bg-rose-950/60 text-rose-200'
                              : 'text-slate-300'
                        }`}
                      >
                        <span className="w-8 text-right pr-2 text-slate-500 select-none">
                          {dl.leftNum ?? ''}
                        </span>
                        <span className="w-8 text-right pr-2 text-slate-500 select-none">
                          {dl.rightNum ?? ''}
                        </span>
                        <span className="w-4 select-none">
                          {dl.type === 'add' ? '+' : dl.type === 'del' ? '-' : ' '}
                        </span>
                        <span className="flex-1">{dl.text}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Per-Test-Case Pass/Fail Side-by-Side Table */}
              {testComparisonRows.length > 0 && (
                <div className="border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden">
                  <div className="px-3 py-2 bg-slate-50 dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 text-xs font-bold">
                    CI 沙箱单测用例逐条通过状态对比 ({testComparisonRows.length} 项隐藏测试)
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full text-left border-collapse text-xs">
                      <thead>
                        <tr className="bg-slate-50/70 dark:bg-slate-900/60 text-slate-500">
                          <th className="py-2 pl-3 pr-2">Test Case</th>
                          <th className="py-2 px-3 text-center">{subLabelA}</th>
                          <th className="py-2 px-3 text-center">{subLabelB}</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                        {testComparisonRows.map((tc) => (
                          <tr key={tc.name}>
                            <td className="py-2 pl-3 pr-2 font-mono text-[11.5px] text-slate-800 dark:text-slate-200">
                              {tc.name}
                            </td>
                            <td className="py-2 px-3 text-center">
                              {tc.caseA ? (
                                tc.caseA.passed ? (
                                  <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400 font-medium">
                                    <CheckCircle2 className="w-3.5 h-3.5" /> PASS
                                  </span>
                                ) : (
                                  <span
                                    title={tc.caseA.message}
                                    className="inline-flex items-center gap-1 text-rose-600 dark:text-rose-400 font-medium"
                                  >
                                    <XCircle className="w-3.5 h-3.5" /> FAIL
                                  </span>
                                )
                              ) : (
                                '—'
                              )}
                            </td>
                            <td className="py-2 px-3 text-center">
                              {tc.caseB ? (
                                tc.caseB.passed ? (
                                  <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400 font-medium">
                                    <CheckCircle2 className="w-3.5 h-3.5" /> PASS
                                  </span>
                                ) : (
                                  <span
                                    title={tc.caseB.message}
                                    className="inline-flex items-center gap-1 text-rose-600 dark:text-rose-400 font-medium"
                                  >
                                    <XCircle className="w-3.5 h-3.5" /> FAIL
                                  </span>
                                )
                              ) : (
                                '—'
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
