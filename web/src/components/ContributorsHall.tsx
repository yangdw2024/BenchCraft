import React, { useMemo, useState } from 'react';
import { Award, ChevronDown, ExternalLink } from 'lucide-react';
import type { ContributorRow } from '../types/leaderboard';

interface ContributorsHallProps {
  contributors: ContributorRow[];
  onOpenTaskWorkbench: (taskId: string) => void;
}

const BADGE_LABELS: Record<string, string> = {
  'Core Architect': '核心出题官 · Core Architect',
  'Verified Author': '认证出题人 · Verified Author',
  'Dedicated Tester': '高频测手 · Dedicated Tester',
  'Multi-Track Evaluator': '多赛道评审 · Multi-Track',
};

export const ContributorsHall: React.FC<ContributorsHallProps> = ({
  contributors,
  onOpenTaskWorkbench,
}) => {
  const [boardMode, setBoardMode] = useState<'all' | 'authors' | 'testers'>('all');
  const [expandedHandle, setExpandedHandle] = useState<string>('');

  const rows = useMemo(() => {
    const filtered = contributors.filter((c) => {
      if (boardMode === 'authors') return c.tasks_authored.length > 0;
      if (boardMode === 'testers') return c.submissions_count > 0;
      return true;
    });
    return [...filtered].sort((a, b) => {
      if (boardMode === 'authors') return b.author_points - a.author_points || b.total_points - a.total_points;
      if (boardMode === 'testers') return b.tester_points - a.tester_points || b.total_points - a.total_points;
      return b.total_points - a.total_points;
    });
  }, [contributors, boardMode]);

  return (
    <div className="space-y-4">
      <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900/70 p-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-bold text-slate-900 dark:text-white flex items-center gap-2">
            <Award className="w-4 h-4 text-amber-500" />
            贡献者与出题人荣誉榜 (Contributors Hall of Fame)
          </h2>
          <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
            出题积分（Core +50 / Verified +30 / Sandbox +10 + 质量奖励）与实测积分（每次校验交卷 +10，有效评语 +2）全自动统计。
          </p>
        </div>

        <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900 p-0.5 text-xs">
          {(
            [
              { id: 'all', label: '综合积分榜' },
              { id: 'authors', label: '出题贡献榜' },
              { id: 'testers', label: '实测贡献榜' },
            ] as const
          ).map((tab) => (
            <button
              key={tab.id}
              type="button"
              onClick={() => setBoardMode(tab.id)}
              className={`px-3 py-1.5 rounded-md font-medium transition-all ${
                boardMode === tab.id
                  ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-white shadow-sm font-semibold'
                  : 'text-slate-500 dark:text-slate-400'
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>
      </div>

      <div className="border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden bg-white dark:bg-slate-900/70">
        <div className="overflow-x-auto thin-scroll">
          <table className="w-full text-left border-collapse min-w-[820px]">
            <thead>
              <tr className="bg-slate-50 dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 text-[11.5px] font-semibold text-slate-600 dark:text-slate-300">
                <th className="py-2.5 pl-4 pr-2 w-12 text-center">#</th>
                <th className="py-2.5 px-3">GitHub Handle &amp; Badges</th>
                <th className="py-2.5 px-3 text-right">出题分</th>
                <th className="py-2.5 px-3 text-right">实测分</th>
                <th className="py-2.5 px-3 text-right">总积分</th>
                <th className="py-2.5 px-3 text-right">考题 / 交卷</th>
                <th className="py-2.5 pl-3 pr-4 text-right">GitHub</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-800 text-[13px]">
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={7} className="py-10 text-center text-xs text-slate-500">
                    暂无匹配的社区贡献者记录。
                  </td>
                </tr>
              ) : (
                rows.map((c, idx) => {
                  const isExp = expandedHandle === c.handle;
                  return (
                    <React.Fragment key={c.handle}>
                      <tr
                        onClick={() => setExpandedHandle(isExp ? '' : c.handle)}
                        className="cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/40 transition-colors"
                      >
                        <td className="py-3 pl-4 pr-2 text-center font-mono font-bold">{idx + 1}</td>
                        <td className="py-3 px-3">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-mono font-semibold text-slate-900 dark:text-white">
                              @{c.handle}
                            </span>
                            {c.badges.map((b) => (
                              <span
                                key={b}
                                className="px-1.5 py-0.5 rounded bg-indigo-50 dark:bg-indigo-950/60 border border-indigo-200 dark:border-indigo-800 text-indigo-700 dark:text-indigo-300 text-[10.5px] font-medium"
                              >
                                {BADGE_LABELS[b] || b}
                              </span>
                            ))}
                            <ChevronDown
                              className={`w-3.5 h-3.5 text-slate-400 transition-transform ${
                                isExp ? 'rotate-180' : ''
                              }`}
                            />
                          </div>
                        </td>
                        <td className="py-3 px-3 text-right font-mono tabular-nums text-slate-600 dark:text-slate-300">
                          {c.author_points}
                        </td>
                        <td className="py-3 px-3 text-right font-mono tabular-nums text-slate-600 dark:text-slate-300">
                          {c.tester_points}
                        </td>
                        <td className="py-3 px-3 text-right font-mono font-bold tabular-nums text-indigo-600 dark:text-indigo-400">
                          {c.total_points}
                        </td>
                        <td className="py-3 px-3 text-right font-mono text-xs tabular-nums">
                          {c.tasks_authored.length} 题 / {c.submissions_count} 测
                        </td>
                        <td
                          className="py-3 pl-3 pr-4 text-right"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <a
                            href={`https://github.com/${encodeURIComponent(c.handle)}`}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-medium"
                          >
                            主页 <ExternalLink className="w-3 h-3" />
                          </a>
                        </td>
                      </tr>

                      {isExp && (
                        <tr className="bg-slate-50/90 dark:bg-slate-900/90">
                          <td colSpan={7} className="px-5 py-4 border-t border-slate-200 dark:border-slate-800 text-xs">
                            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                              <div>
                                <div className="font-bold mb-2">出题贡献 ({c.tasks_authored.length})</div>
                                {c.tasks_authored.length === 0 ? (
                                  <p className="text-slate-400">暂未出题</p>
                                ) : (
                                  <ul className="space-y-1.5">
                                    {c.tasks_authored.map((t) => (
                                      <li
                                        key={t.task_id}
                                        className="flex items-center justify-between p-2 rounded bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-800"
                                      >
                                        <button
                                          type="button"
                                          onClick={() => onOpenTaskWorkbench(t.task_id)}
                                          className="font-mono text-indigo-600 dark:text-indigo-400 hover:underline text-left"
                                        >
                                          {t.task_id} · {t.title}
                                        </button>
                                        <span className="font-mono font-semibold text-emerald-600 dark:text-emerald-400">
                                          +{t.points}
                                        </span>
                                      </li>
                                    ))}
                                  </ul>
                                )}
                              </div>

                              <div>
                                <div className="font-bold mb-2">实测交卷记录 ({c.submissions_evaluated.length})</div>
                                {c.submissions_evaluated.length === 0 ? (
                                  <p className="text-slate-400">暂无交卷记录</p>
                                ) : (
                                  <ul className="space-y-1.5 max-h-48 overflow-y-auto thin-scroll">
                                    {c.submissions_evaluated.map((s) => (
                                      <li
                                        key={`${s.task_id}-${s.sub_id}`}
                                        className="flex items-center justify-between p-2 rounded bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-800"
                                      >
                                        <span className="truncate">
                                          <strong className="font-mono">{s.task_id}</strong> · {s.model_name} ({s.mode})
                                        </span>
                                        <span className="font-mono text-slate-500 shrink-0 ml-2">
                                          {s.composite.toFixed(1)} pts
                                        </span>
                                      </li>
                                    ))}
                                  </ul>
                                )}
                              </div>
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
    </div>
  );
};
