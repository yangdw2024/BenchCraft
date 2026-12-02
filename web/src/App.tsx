import React, { useEffect, useMemo, useState } from 'react';
import {
  Award,
  BarChart3,
  BookOpen,
  Compass,
  ExternalLink,
  FilePlus2,
  FlaskConical,
  Moon,
  Share2,
  Sliders,
  Sparkles,
  Sun,
  Swords,
  X,
} from 'lucide-react';
import { resolveRepoSlug } from './utils/repoLink';
import rawLeaderboard from './data/leaderboard.json';
import type {
  CategoryFilter,
  ExecutionMode,
  LeaderboardPayload,
  TabId,
} from './types/leaderboard';
import { readInitialQueryState, syncUrlToState, type AppQueryState } from './utils/urlSync';
import { ModelLeaderboard } from './components/ModelLeaderboard';
import { CustomArenaStudio } from './components/CustomArenaStudio';
import { HeadToHeadArena } from './components/HeadToHeadArena';
import { TaskWorkbench } from './components/TaskWorkbench';
import { ContributorsHall } from './components/ContributorsHall';
import { EcosystemHub } from './components/EcosystemHub';
import { SubmitWizard } from './components/SubmitWizard';

const data = rawLeaderboard as unknown as LeaderboardPayload;

export const App: React.FC = () => {
  const [state, setState] = useState<AppQueryState>(() => readInitialQueryState());
  const [toast, setToast] = useState<string | null>(null);
  const [submitSeedTask, setSubmitSeedTask] = useState<string>('');
  const [demoBannerDismissed, setDemoBannerDismissed] = useState(false);
  const repoSlug = useMemo(() => resolveRepoSlug(), []);

  useEffect(() => {
    const rootEl = document.documentElement;
    if (state.theme === 'dark') rootEl.classList.add('dark');
    else rootEl.classList.remove('dark');
    try {
      window.localStorage.setItem('benchcraft_theme', state.theme);
    } catch {
      // ignore storage errors in restricted environments
    }
    syncUrlToState(state);
  }, [state]);

  useEffect(() => {
    window.scrollTo({ top: 0 });
  }, [state.tab]);

  const notify = (msg: string) => {
    setToast(msg);
    window.setTimeout(() => {
      setToast((cur) => (cur === msg ? null : cur));
    }, 2600);
  };

  const trackRows = useMemo(
    () => data.models_leaderboard?.[state.track]?.[state.category] || [],
    [state.track, state.category]
  );

  const trackOverallRows = useMemo(
    () => data.models_leaderboard?.[state.track]?.overall || [],
    [state.track]
  );

  const pkPair: [string, string] = [state.pkA, state.pkB];

  const handleTogglePkModel = (modelId: string) => {
    setState((prev) => {
      if (prev.pkA === modelId) return { ...prev, pkA: prev.pkB, pkB: '' };
      if (prev.pkB === modelId) return { ...prev, pkB: '' };
      if (!prev.pkA) return { ...prev, pkA: modelId };
      if (!prev.pkB) return { ...prev, pkB: modelId };
      return { ...prev, pkA: prev.pkB, pkB: modelId };
    });
  };

  const handleInspectArtifact = (taskId: string, modelId: string) => {
    setState((prev) => ({
      ...prev,
      tab: 'arena',
      pkA: modelId,
      pkTask: taskId,
    }));
  };

  const handleCopyShareUrl = async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      notify('已复制当前视图分享链接（含所有筛选条件）');
    } catch {
      notify('剪贴板受限，请从地址栏复制链接');
    }
  };

  const navTabs: Array<{ id: TabId; label: string; icon: React.ReactNode; badge?: string }> = [
    { id: 'models', label: '模型天梯榜', icon: <BarChart3 className="w-3.5 h-3.5" /> },
    { id: 'custom-arena', label: '自定义竞技场', icon: <Sliders className="w-3.5 h-3.5" />, badge: 'NEW' },
    { id: 'arena', label: '正面 PK & 产物馆', icon: <Swords className="w-3.5 h-3.5" /> },
    { id: 'tasks', label: '神题工作台', icon: <BookOpen className="w-3.5 h-3.5" /> },
    { id: 'contributors', label: '贡献者荣誉榜', icon: <Award className="w-3.5 h-3.5" /> },
    { id: 'ecosystem', label: '评测生态 & 聚合站', icon: <Compass className="w-3.5 h-3.5" /> },
    { id: 'submit', label: '交卷 / 出题向导', icon: <FilePlus2 className="w-3.5 h-3.5" /> },
  ];

  const topModel = trackOverallRows[0] || null;
  const eloSpread =
    trackOverallRows.length >= 2
      ? trackOverallRows[0].elo - trackOverallRows[trackOverallRows.length - 1].elo
      : 0;
  const pkSelectedCount = pkPair.filter(Boolean).length;

  return (
    <div className="min-h-screen bg-slate-50/70 dark:bg-slate-950 bc-grid-bg text-slate-900 dark:text-slate-100 transition-colors">
      <header className="border-b border-slate-200/80 dark:border-slate-800/90 bg-white/85 dark:bg-slate-950/85 bc-glass sticky top-0 z-40">
        <div className="max-w-[1360px] mx-auto px-4 sm:px-6 pt-3.5 pb-2.5">
          <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-3">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-slate-900 via-indigo-700 to-sky-500 flex items-center justify-center text-white font-mono text-xs font-bold shadow-sm">
                  BC
                </div>
                <h1 className="text-lg sm:text-xl font-extrabold tracking-tight bg-gradient-to-r from-slate-900 via-indigo-900 to-slate-700 dark:from-white dark:via-indigo-200 dark:to-sky-300 bg-clip-text text-transparent">
                  BenchCraft
                </h1>
                <span className="px-2 py-0.5 rounded-full bg-slate-100 dark:bg-slate-900 border border-slate-200 dark:border-slate-800 text-[10.5px] font-mono text-slate-600 dark:text-slate-300">
                  GitHub-Native · --network=none
                </span>
                <span className="px-2 py-0.5 rounded-full bg-emerald-50 dark:bg-emerald-950/60 border border-emerald-200/80 dark:border-emerald-800/80 text-[10.5px] font-mono text-emerald-700 dark:text-emerald-300">
                  {data.summary.total_submissions} 实测 · {data.summary.total_tasks} 考题 · {data.summary.total_contributors} 贡献者
                </span>
              </div>
              <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
                社区众测驱动的双边实战评测平台 · 支持自定义评分竞技场与产物实景验货 ({data.generated_at.slice(0, 10)})
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {repoSlug && (
                <a
                  href={`https://github.com/${repoSlug}`}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-mono font-medium transition-colors"
                >
                  GitHub <ExternalLink className="w-3 h-3" />
                </a>
              )}
              <button
                type="button"
                onClick={handleCopyShareUrl}
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-medium transition-colors"
              >
                <Share2 className="w-3.5 h-3.5" /> 复制当前视图链接
              </button>
              <button
                type="button"
                aria-label="切换主题"
                onClick={() =>
                  setState((prev) => ({ ...prev, theme: prev.theme === 'dark' ? 'light' : 'dark' }))
                }
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-medium transition-colors"
              >
                {state.theme === 'dark' ? (
                  <>
                    <Sun className="w-3.5 h-3.5 text-amber-400" /> 亮色
                  </>
                ) : (
                  <>
                    <Moon className="w-3.5 h-3.5 text-indigo-600" /> 暗色
                  </>
                )}
              </button>
            </div>
          </div>

          <nav className="mt-3 flex items-center gap-1 overflow-x-auto thin-scroll pb-0.5" aria-label="主导航">
            {navTabs.map((t) => {
              const active = state.tab === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setState((prev) => ({ ...prev, tab: t.id }))}
                  className={`whitespace-nowrap inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-semibold transition-all ${
                    active
                      ? 'bg-slate-900 dark:bg-indigo-600 text-white shadow-sm'
                      : 'text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800/80 hover:text-slate-900 dark:hover:text-white'
                  }`}
                >
                  {t.icon}
                  <span>{t.label}</span>
                  {t.badge && (
                    <span
                      className={`px-1.5 py-0.2 rounded-full text-[9px] font-mono font-bold ${
                        active
                          ? 'bg-white/20 text-white'
                          : 'bg-indigo-100 dark:bg-indigo-950 text-indigo-700 dark:text-indigo-300'
                      }`}
                    >
                      {t.badge}
                    </span>
                  )}
                </button>
              );
            })}
          </nav>
        </div>
      </header>

      <main className="max-w-[1360px] mx-auto px-4 sm:px-6 py-5">
        {data.is_demo_dataset && !demoBannerDismissed && (
          <div
            role="note"
            data-testid="demo-seed-banner"
            className="mb-4 px-4 py-2.5 rounded-xl border border-amber-200 dark:border-amber-800/80 bg-amber-50/90 dark:bg-amber-950/40 text-amber-950 dark:text-amber-200 flex flex-wrap items-center justify-between gap-2 text-xs"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-amber-200/80 dark:bg-amber-900/80 text-amber-900 dark:text-amber-100 font-mono font-semibold text-[11px]">
                <FlaskConical className="w-3.5 h-3.5" />
                演示种子数据 · Synthetic Seed Data
              </span>
              <span>
                当前榜单为内置本地沙箱实测示例，用于展示全流程能力。切换真实跑分前可运行{' '}
                <code className="px-1.5 py-0.5 rounded bg-amber-100 dark:bg-amber-900/70 font-mono text-[11px]">
                  python scripts/reset_demo_data.py --apply
                </code>{' '}
                一键清空示例交卷并将 <code className="font-mono text-[11px]">is_demo_dataset</code> 设为{' '}
                <code className="font-mono text-[11px]">false</code>。
              </span>
            </div>
            <button
              type="button"
              aria-label="隐藏演示数据提示"
              onClick={() => setDemoBannerDismissed(true)}
              className="p-1 rounded-md hover:bg-amber-200/60 dark:hover:bg-amber-900/60 text-amber-800 dark:text-amber-300"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        )}
        {state.tab === 'models' && (
          <div className="space-y-4">
            {/* Executive Hero Telemetry Strip */}
            <section className="relative overflow-hidden rounded-2xl border border-slate-200/90 dark:border-slate-800 bg-white dark:bg-slate-900/80 bc-hero-mesh p-4 sm:p-5 shadow-sm">
              <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
                <div className="space-y-1">
                  <div className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-indigo-50 dark:bg-indigo-950/70 border border-indigo-200/80 dark:border-indigo-800 text-[10.5px] font-mono font-semibold text-indigo-700 dark:text-indigo-300">
                    <Sparkles className="w-3 h-3" />
                    可复现 · 零假数据 · 断网容器实测
                  </div>
                  <h2 className="text-base sm:text-lg font-extrabold tracking-tight text-slate-900 dark:text-white">
                    真实工程实战天梯榜 · 用代码与单测说话
                  </h2>
                  <p className="text-xs text-slate-600 dark:text-slate-300 max-w-2xl">
                    每一分均来自 GitHub Actions <code className="font-mono text-[11px]">--network=none</code> 沙箱实跑与全量产物留档。觉得默认口径不合胃口？一键切到自定义竞技场用你自己的规则重算！
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  <button
                    type="button"
                    onClick={() => setState((p) => ({ ...p, tab: 'custom-arena' }))}
                    className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-gradient-to-r from-indigo-600 to-sky-600 text-white hover:opacity-95 text-xs font-semibold shadow-sm"
                  >
                    <Sliders className="w-3.5 h-3.5" />
                    用我的规则自定义重算
                  </button>
                  <button
                    type="button"
                    onClick={() => setState((p) => ({ ...p, tab: 'ecosystem' }))}
                    className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white/90 dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-medium"
                  >
                    <Compass className="w-3.5 h-3.5" /> 评测生态 & 聚合站
                  </button>
                </div>
              </div>

              <div className="grid grid-cols-2 lg:grid-cols-4 gap-2.5 mt-4">
                <div className="rounded-xl border border-slate-200/80 dark:border-slate-800 bg-white/80 dark:bg-slate-950/60 p-3">
                  <div className="text-[11px] text-slate-500 dark:text-slate-400">当前领跑模型 ({state.track})</div>
                  <div className="text-sm font-bold text-slate-900 dark:text-white truncate mt-0.5">
                    {topModel ? topModel.name : '—'}
                  </div>
                  <div className="text-[11px] font-mono text-indigo-600 dark:text-indigo-400 mt-0.5">
                    {topModel ? `Elo ${topModel.elo} ± ${topModel.elo_ci}` : '等待交卷'}
                  </div>
                </div>
                <div className="rounded-xl border border-slate-200/80 dark:border-slate-800 bg-white/80 dark:bg-slate-950/60 p-3">
                  <div className="text-[11px] text-slate-500 dark:text-slate-400">认证考题规模</div>
                  <div className="text-lg font-extrabold font-mono tabular-nums mt-0.5">
                    {data.summary.verified_or_core_tasks}
                    <span className="text-xs font-normal text-slate-400 ml-1">/ {data.summary.total_tasks} 总题库</span>
                  </div>
                  <div className="text-[10.5px] text-slate-500">5 大跨领域工程赛道</div>
                </div>
                <div className="rounded-xl border border-slate-200/80 dark:border-slate-800 bg-white/80 dark:bg-slate-950/60 p-3">
                  <div className="text-[11px] text-slate-500 dark:text-slate-400">沙箱实测交卷</div>
                  <div className="text-lg font-extrabold font-mono tabular-nums text-emerald-600 dark:text-emerald-400 mt-0.5">
                    {data.summary.total_submissions}
                  </div>
                  <div className="text-[10.5px] text-slate-500">100% 附源码与单测明细</div>
                </div>
                <div className="rounded-xl border border-slate-200/80 dark:border-slate-800 bg-white/80 dark:bg-slate-950/60 p-3">
                  <div className="text-[11px] text-slate-500 dark:text-slate-400">首尾 Elo 区分跨度</div>
                  <div className="text-lg font-extrabold font-mono tabular-nums text-sky-600 dark:text-sky-400 mt-0.5">
                    {eloSpread > 0 ? `+${eloSpread}` : '—'}
                  </div>
                  <div className="text-[10.5px] text-slate-500">
                    生态收录 {data.ecosystem_directory?.entries?.length || 0} 权威信息源
                  </div>
                </div>
              </div>
            </section>

            <ModelLeaderboard
              track={state.track}
              category={state.category}
              openness={state.openness}
              query={state.q}
              hidePreview={state.hidePreview}
              hideProvisional={state.hideProvisional}
              rows={trackRows}
              totalTrackCount={trackOverallRows.length}
              theme={state.theme}
              pkPair={pkPair}
              onTrackChange={(track: ExecutionMode) => setState((p) => ({ ...p, track }))}
              onCategoryChange={(category: CategoryFilter) => setState((p) => ({ ...p, category }))}
              onOpennessChange={(openness) => setState((p) => ({ ...p, openness }))}
              onQueryChange={(q) => setState((p) => ({ ...p, q }))}
              onHidePreviewChange={(hidePreview) => setState((p) => ({ ...p, hidePreview }))}
              onHideProvisionalChange={(hideProvisional) => setState((p) => ({ ...p, hideProvisional }))}
              onTogglePkModel={handleTogglePkModel}
              onLaunchPk={() => setState((p) => ({ ...p, tab: 'arena' }))}
              onInspectArtifact={handleInspectArtifact}
              onOpenTaskWorkbench={(taskId) => setState((p) => ({ ...p, tab: 'tasks', task: taskId }))}
              onNotify={notify}
            />
          </div>
        )}

        {state.tab === 'custom-arena' && (
          <CustomArenaStudio
            payload={data}
            track={state.track}
            theme={state.theme}
            initialEncodedRule={state.rule}
            onTrackChange={(track) => setState((p) => ({ ...p, track }))}
            onRuleEncodedChange={(rule) => setState((p) => ({ ...p, rule }))}
            onInspectArtifact={handleInspectArtifact}
            onLaunchPkPair={(pkA, pkB) => setState((p) => ({ ...p, tab: 'arena', pkA, pkB }))}
            onNotify={notify}
          />
        )}

        {state.tab === 'arena' && (
          <HeadToHeadArena
            track={state.track}
            models={trackOverallRows}
            tasks={data.tasks_leaderboard}
            artifactsIndex={data.artifacts_index}
            pkA={state.pkA}
            pkB={state.pkB}
            pkTask={state.pkTask}
            theme={state.theme}
            onChangePkA={(pkA) => setState((p) => ({ ...p, pkA }))}
            onChangePkB={(pkB) => setState((p) => ({ ...p, pkB }))}
            onChangePkTask={(pkTask) => setState((p) => ({ ...p, pkTask }))}
            onNotify={notify}
          />
        )}

        {state.tab === 'tasks' && (
          <TaskWorkbench
            tasks={data.tasks_leaderboard}
            selectedTaskId={state.task}
            theme={state.theme}
            onSelectTask={(task) => setState((p) => ({ ...p, task }))}
            onInspectArtifact={handleInspectArtifact}
            onGoSubmitForTask={(tid) => {
              setSubmitSeedTask(tid);
              setState((p) => ({ ...p, tab: 'submit' }));
            }}
            onNotify={notify}
          />
        )}

        {state.tab === 'contributors' && (
          <ContributorsHall
            contributors={data.contributors_leaderboard}
            onOpenTaskWorkbench={(taskId) => setState((p) => ({ ...p, tab: 'tasks', task: taskId }))}
          />
        )}

        {state.tab === 'ecosystem' && (
          <EcosystemHub
            directory={data.ecosystem_directory || { updated_at: '', entries: [] }}
            onNotify={notify}
          />
        )}

        {state.tab === 'submit' && (
          <SubmitWizard
            models={data.models_registry}
            tasks={data.tasks_leaderboard}
            initialTaskId={submitSeedTask}
            onNotify={notify}
          />
        )}
      </main>

      {state.tab === 'models' && pkSelectedCount > 0 && (
        <div className="fixed bottom-5 left-1/2 -translate-x-1/2 z-40 px-4 py-2.5 rounded-2xl border border-indigo-200 dark:border-indigo-800 bg-white/95 dark:bg-slate-900/95 bc-glass shadow-xl flex items-center gap-3 text-xs">
          <span className="font-semibold text-slate-700 dark:text-slate-200">
            已选 PK 模型 ({pkSelectedCount}/2)
          </span>
          <button
            type="button"
            disabled={pkSelectedCount < 2}
            onClick={() => setState((p) => ({ ...p, tab: 'arena' }))}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-indigo-600 disabled:opacity-50 text-white font-semibold hover:bg-indigo-700 transition-colors"
          >
            <Swords className="w-3.5 h-3.5" /> 进入正面 PK 对比
          </button>
          <button
            type="button"
            onClick={() => setState((p) => ({ ...p, pkA: '', pkB: '' }))}
            aria-label="清空已选 PK 模型"
            className="p-1 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-400"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {toast && (
        <div
          role="status"
          className="fixed bottom-5 right-5 z-50 px-4 py-2.5 rounded-lg bg-slate-900 dark:bg-indigo-600 text-white text-xs font-medium shadow-xl"
        >
          {toast}
        </div>
      )}
    </div>
  );
};

export default App;
