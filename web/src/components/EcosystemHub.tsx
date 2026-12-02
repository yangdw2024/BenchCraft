import React, { useMemo, useState } from 'react';
import {
  Compass,
  Copy,
  ExternalLink,
  Globe,
  Layers,
  PlusCircle,
  Search,
  Server,
  Trophy,
} from 'lucide-react';
import type { EcosystemDirectory, EcosystemEntry } from '../types/leaderboard';
import { resolveRepoSlug } from '../utils/repoLink';

interface EcosystemHubProps {
  directory: EcosystemDirectory;
  onNotify: (msg: string) => void;
}

const DATA_ACCESS_LABELS: Record<EcosystemEntry['data_access'], string> = {
  'open-dataset': '开源数据集',
  'openai-compatible-api': 'OpenAI 兼容 API',
  'public-api': '公开 API',
  'web-leaderboard': '网页公开榜',
};

const PRICING_LABELS: Record<EcosystemEntry['pricing'], string> = {
  free: '免费开放',
  freemium: '含免费额度',
  'pay-as-you-go': '按量付费',
};

export const EcosystemHub: React.FC<EcosystemHubProps> = ({ directory, onNotify }) => {
  const [kindFilter, setKindFilter] = useState<'all' | 'benchmark' | 'aggregator'>('all');
  const [regionFilter, setRegionFilter] = useState<'all' | 'cn-friendly' | 'global'>('all');
  const [accessFilter, setAccessFilter] = useState<'all' | EcosystemEntry['data_access']>('all');
  const [query, setQuery] = useState('');

  const entries = directory?.entries || [];
  const repoSlug = useMemo(() => resolveRepoSlug(), []);

  const stats = useMemo(() => {
    const benchmarks = entries.filter((e) => e.kind === 'benchmark').length;
    const aggregators = entries.filter((e) => e.kind === 'aggregator').length;
    const openApiOrData = entries.filter(
      (e) => e.data_access === 'open-dataset' || e.data_access === 'openai-compatible-api' || e.data_access === 'public-api'
    ).length;
    const cnFriendly = entries.filter((e) => e.region === 'cn-friendly').length;
    return { total: entries.length, benchmarks, aggregators, openApiOrData, cnFriendly };
  }, [entries]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return entries.filter((e) => {
      if (kindFilter !== 'all' && e.kind !== kindFilter) return false;
      if (regionFilter !== 'all' && e.region !== regionFilter) return false;
      if (accessFilter !== 'all' && e.data_access !== accessFilter) return false;
      if (q) {
        const hay = `${e.name} ${e.tagline} ${e.methodology} ${e.benchcraft_note} ${e.tags.join(' ')}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [entries, kindFilter, regionFilter, accessFilter, query]);

  const handleCopyUrl = async (entry: EcosystemEntry) => {
    try {
      await navigator.clipboard.writeText(entry.url);
      onNotify(`已复制 ${entry.name} 链接`);
    } catch {
      onNotify('剪贴板受限，请直接点击外链访问');
    }
  };

  const suggestIssueUrl = repoSlug
    ? `https://github.com/${repoSlug}/issues/new?title=${encodeURIComponent(
        '[Ecosystem] 推荐模型评测站 / 模型聚合平台'
      )}&body=${encodeURIComponent(
        '站点名称：\n站点类型（benchmark / aggregator）：\n官网链接：\n特点与信息源价值：\n'
      )}`
    : 'https://github.com/';

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/70 p-4 sm:p-5">
        <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Compass className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
              <h2 className="text-base font-bold tracking-tight">
                AI 评测生态与模型聚合导航 (Benchmarks & Aggregators Hub)
              </h2>
            </div>
            <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
              收录全球权威模型评测基准站与主流 OpenAI 兼容聚合路由平台，数据维护于{' '}
              <code className="px-1 py-0.5 rounded bg-slate-100 dark:bg-slate-800 font-mono text-[11px]">
                resources/ecosystem.yaml
              </code>
              ，方便交叉对照榜单与接入实测数据源。
            </p>
          </div>
          <a
            href={suggestIssueUrl}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-900 dark:bg-indigo-600 text-white hover:opacity-90 text-xs font-medium self-start md:self-auto"
          >
            <PlusCircle className="w-3.5 h-3.5" />
            推荐新信息源
          </a>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 mt-4">
          <div className="rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/60 p-3">
            <div className="text-[11px] text-slate-500 dark:text-slate-400">已收录信息源</div>
            <div className="text-xl font-bold font-mono mt-0.5">{stats.total}</div>
          </div>
          <div className="rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/60 p-3">
            <div className="text-[11px] text-slate-500 dark:text-slate-400">权威评测榜单站</div>
            <div className="text-xl font-bold font-mono text-indigo-600 dark:text-indigo-400 mt-0.5">
              {stats.benchmarks}
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/60 p-3">
            <div className="text-[11px] text-slate-500 dark:text-slate-400">模型聚合 / API 路由</div>
            <div className="text-xl font-bold font-mono text-emerald-600 dark:text-emerald-400 mt-0.5">
              {stats.aggregators}
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/60 p-3">
            <div className="text-[11px] text-slate-500 dark:text-slate-400">含开源数据 / 可接 API</div>
            <div className="text-xl font-bold font-mono text-amber-600 dark:text-amber-400 mt-0.5">
              {stats.openApiOrData}
            </div>
          </div>
        </div>
      </div>

      {/* Filters */}
      <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/70 p-3 flex flex-wrap items-center gap-2">
        <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-800 p-0.5 bg-slate-50 dark:bg-slate-950">
          {(
            [
              { id: 'all', label: `全部 (${stats.total})`, icon: <Layers className="w-3.5 h-3.5" /> },
              { id: 'benchmark', label: `评测榜单站 (${stats.benchmarks})`, icon: <Trophy className="w-3.5 h-3.5" /> },
              { id: 'aggregator', label: `模型聚合站 (${stats.aggregators})`, icon: <Server className="w-3.5 h-3.5" /> },
            ] as const
          ).map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setKindFilter(item.id)}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-xs font-medium transition-colors ${
                kindFilter === item.id
                  ? 'bg-slate-900 dark:bg-indigo-600 text-white'
                  : 'text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              {item.icon}
              <span>{item.label}</span>
            </button>
          ))}
        </div>

        <select
          aria-label="按地区与访问方式筛选"
          value={regionFilter}
          onChange={(e) => setRegionFilter(e.target.value as 'all' | 'cn-friendly' | 'global')}
          className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-xs"
        >
          <option value="all">全部访问区</option>
          <option value="cn-friendly">国内直连友好 ({stats.cnFriendly})</option>
          <option value="global">全球站点</option>
        </select>

        <select
          aria-label="按数据或接口开放度筛选"
          value={accessFilter}
          onChange={(e) => setAccessFilter(e.target.value as 'all' | EcosystemEntry['data_access'])}
          className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-xs"
        >
          <option value="all">全部开放形式</option>
          <option value="open-dataset">开源数据集</option>
          <option value="openai-compatible-api">OpenAI 兼容 API</option>
          <option value="public-api">公开 API</option>
          <option value="web-leaderboard">网页公开榜</option>
        </select>

        <div className="relative flex-1 min-w-[200px]">
          <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索站点名、方法论、标签（如 防污染 / OpenAI兼容 / SWE-bench）..."
            className="w-full pl-8 pr-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-xs focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
          />
        </div>
      </div>

      {/* Cards Grid */}
      {filtered.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 dark:border-slate-700 p-8 text-center text-xs text-slate-500 dark:text-slate-400">
          没有匹配当前筛选条件的信息源，请放宽筛选或清空搜索关键词。
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {filtered.map((entry) => (
            <article
              key={entry.id}
              className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/70 p-4 flex flex-col justify-between gap-3 hover:border-indigo-300 dark:hover:border-indigo-700 transition-colors"
            >
              <div className="space-y-2">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className={`px-2 py-0.5 rounded text-[10px] font-mono font-semibold ${
                          entry.kind === 'benchmark'
                            ? 'bg-indigo-50 dark:bg-indigo-950/70 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800'
                            : 'bg-emerald-50 dark:bg-emerald-950/70 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800'
                        }`}
                      >
                        {entry.kind === 'benchmark' ? '评测榜单' : '模型聚合'}
                      </span>
                      <span className="px-2 py-0.5 rounded text-[10px] font-mono bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
                        {DATA_ACCESS_LABELS[entry.data_access]}
                      </span>
                      <span className="px-2 py-0.5 rounded text-[10px] font-mono bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
                        {PRICING_LABELS[entry.pricing]}
                      </span>
                      {entry.region === 'cn-friendly' && (
                        <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] bg-amber-50 dark:bg-amber-950/60 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-800">
                          <Globe className="w-2.5 h-2.5" /> 国内直连
                        </span>
                      )}
                    </div>
                    <h3 className="text-sm font-bold mt-1.5 text-slate-900 dark:text-white">
                      {entry.name}
                    </h3>
                    <p className="text-xs text-slate-600 dark:text-slate-300 mt-0.5">
                      {entry.tagline}
                    </p>
                  </div>
                </div>

                <p className="text-[11px] leading-relaxed text-slate-500 dark:text-slate-400">
                  {entry.methodology}
                </p>

                <div className="rounded-lg bg-slate-50 dark:bg-slate-950/70 border border-slate-200/80 dark:border-slate-800 px-2.5 py-2 text-[11px] text-slate-700 dark:text-slate-300">
                  <span className="font-semibold text-indigo-600 dark:text-indigo-400">BenchCraft 联动：</span>
                  {entry.benchcraft_note}
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100 dark:border-slate-800/80">
                <div className="flex flex-wrap gap-1">
                  {entry.tags.map((tag) => (
                    <span
                      key={tag}
                      className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-[10px] text-slate-600 dark:text-slate-300"
                    >
                      #{tag}
                    </span>
                  ))}
                </div>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => handleCopyUrl(entry)}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 text-[11px]"
                  >
                    <Copy className="w-3 h-3" /> 复制链接
                  </button>
                  <a
                    href={entry.url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-slate-900 dark:bg-indigo-600 text-white hover:opacity-90 text-[11px] font-medium"
                  >
                    访问官网 <ExternalLink className="w-3 h-3" />
                  </a>
                </div>
              </div>
            </article>
          ))}
        </div>
      )}
    </div>
  );
};
