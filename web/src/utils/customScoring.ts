import type {
  ArtifactEntry,
  ExecutionMode,
  LeaderboardPayload,
  ModelLeaderboardRow,
  TaskCategory,
  TaskLeaderboardRow,
} from '../types/leaderboard';

export type ScoringMethod = 'elo' | 'strict-pass1' | 'quadratic' | 'composite';

export interface CustomScoringConfig {
  id: string;
  name: string;
  method: ScoringMethod;
  /** Weight of automated tests (0..1); rubric gets (1 - autoWeight). Ignored in strict-pass1/quadratic. */
  autoWeight: number;
  /** Multipliers per category (0..3). Setting 0 excludes that category. */
  categoryWeights: Record<TaskCategory, number>;
  /** Exclude easy/saturated tasks whose average auto_pass_rate across models exceeds this % (50..100). 100 = keep all. */
  maxTaskMeanPassPct: number;
  /** Include non-verified (sandbox / saturated) tasks? */
  includeNonVerified: boolean;
  /** Extra score penalty (0..30 pts) per task where auto_pass_rate === 0 (timeout / total failure). */
  catastrophicPenalty: number;
  /** Cost penalty weight (0..100) subtracted as costPenalty * log10(cost / minCost). */
  costPenalty: number;
  /** Explicitly excluded task IDs for custom mini-arenas. */
  excludedTaskIds: string[];
}

export interface CustomScoringPreset {
  id: string;
  name: string;
  badge: string;
  description: string;
  config: CustomScoringConfig;
}

export interface CustomRankedModel {
  model_id: string;
  name: string;
  provider: string;
  brand_color: string;
  monogram: string;
  open_weights: boolean;
  research_preview: boolean;
  avg_task_cost_usd: number | null;
  customRank: number;
  defaultRank: number | null;
  /** Positive means model rose in rank under custom rules (e.g., +2). */
  rankDelta: number;
  score: number;
  rawScore: number;
  scoreUnit: 'Elo' | '%';
  strictPass1Pct: number;
  strictPassedCount: number;
  avgPassRatePct: number;
  catastrophicCount: number;
  tasksEvaluated: number;
  isPareto: boolean;
  categoryMeans: Record<TaskCategory, number | null>;
  taskScores: Record<string, { rawPass: number; customTaskScore: number }>;
}

export interface CustomArenaResult {
  rows: CustomRankedModel[];
  activeTasks: TaskLeaderboardRow[];
  filteredOutBySaturation: number;
  spread: number;
  topScore: number;
  bottomScore: number;
}

export const ALL_CATEGORIES: TaskCategory[] = [
  'core-algorithm',
  'bugfix',
  'fullstack',
  'port',
  'frontend-ui',
];

export const DEFAULT_CUSTOM_CONFIG: CustomScoringConfig = {
  id: 'benchcraft-default',
  name: 'BenchCraft 标准加权 Elo',
  method: 'elo',
  autoWeight: 0.7,
  categoryWeights: {
    'core-algorithm': 1,
    bugfix: 1,
    fullstack: 1,
    port: 1,
    'frontend-ui': 1,
  },
  maxTaskMeanPassPct: 100,
  includeNonVerified: false,
  catastrophicPenalty: 0,
  costPenalty: 0,
  excludedTaskIds: [],
};

export const SCORING_PRESETS: CustomScoringPreset[] = [
  {
    id: 'swebench-pass1',
    name: 'SWE-bench 严苛 Pass@1',
    badge: '零容错',
    description: '全过才算 100%，差 1 条单测直接记 0%（0% 人工分），彻底撕开“差不多对”与“生产级零缺陷”的差距。',
    config: {
      ...DEFAULT_CUSTOM_CONFIG,
      id: 'swebench-pass1',
      name: 'SWE-bench 严苛 Pass@1',
      method: 'strict-pass1',
      autoWeight: 1.0,
      maxTaskMeanPassPct: 100,
    },
  },
  {
    id: 'hard-only',
    name: '去饱和高难 Crucible 榜',
    badge: '强区分度',
    description: '自动剔除均分 > 95% 的已饱和题，仅保留高区分度硬核题，采用平方精度惩罚（pass_rate²）。',
    config: {
      ...DEFAULT_CUSTOM_CONFIG,
      id: 'hard-only',
      name: '去饱和高难 Crucible 榜',
      method: 'quadratic',
      autoWeight: 1.0,
      maxTaskMeanPassPct: 95,
      catastrophicPenalty: 10,
    },
  },
  {
    id: 'benchcraft-default',
    name: 'BenchCraft 默认加权 Elo',
    badge: '官方口径',
    description: '70% 自动化单测 + 30% 工程规范 Rubric，按题目区分度加权计算 Bradley-Terry Elo。',
    config: { ...DEFAULT_CUSTOM_CONFIG },
  },
  {
    id: 'value-first',
    name: 'Artificial Analysis 性价比优先',
    badge: '成本敏感',
    description: '结合综合得分与对数成本惩罚，衡量真实生产预算下的“单位美元最高智力产出”。',
    config: {
      ...DEFAULT_CUSTOM_CONFIG,
      id: 'value-first',
      name: 'Artificial Analysis 性价比优先',
      method: 'composite',
      autoWeight: 0.85,
      costPenalty: 14,
    },
  },
  {
    id: 'prod-reliability',
    name: '后端与系统可靠性专榜',
    badge: '系统工程',
    description: '双倍权重考察修 Bug、全栈与跨语言 Rust 移植，对超时/零分事故施加重罚（-20 分）。',
    config: {
      ...DEFAULT_CUSTOM_CONFIG,
      id: 'prod-reliability',
      name: '后端与系统可靠性专榜',
      method: 'composite',
      autoWeight: 0.9,
      categoryWeights: {
        'core-algorithm': 1.2,
        bugfix: 2.5,
        fullstack: 2.0,
        port: 2.0,
        'frontend-ui': 0.3,
      },
      catastrophicPenalty: 20,
    },
  },
  {
    id: 'frontend-craft',
    name: '前端交互与可视化美学榜',
    badge: 'WebDev',
    description: '对标 LMArena WebDev Arena：重仓前端单文件交互沙盒题，并将架构与交互 Rubric 提升至 45%。',
    config: {
      ...DEFAULT_CUSTOM_CONFIG,
      id: 'frontend-craft',
      name: '前端交互与可视化美学榜',
      method: 'composite',
      autoWeight: 0.55,
      categoryWeights: {
        'core-algorithm': 0.4,
        bugfix: 0.5,
        fullstack: 1.0,
        port: 0.2,
        'frontend-ui': 3.0,
      },
    },
  },
];

function median(nums: number[]): number {
  if (nums.length === 0) return 0;
  const s = [...nums].sort((a, b) => a - b);
  const mid = Math.floor(s.length / 2);
  return s.length % 2 === 0 ? (s[mid - 1] + s[mid]) / 2 : s[mid];
}

function fitBradleyTerryElo(
  modelIds: string[],
  taskMatrix: Record<string, Record<string, number>>,
  taskWeights: Record<string, number>
): Record<string, number> {
  const n = modelIds.length;
  if (n === 0) return {};
  const idxMap = new Map(modelIds.map((m, i) => [m, i]));
  const wins = new Float64Array(n);
  const pairTotal: number[][] = Array.from({ length: n }, () => new Array(n).fill(0));

  for (const [tid, scores] of Object.entries(taskMatrix)) {
    const w = Math.max(0.05, taskWeights[tid] ?? 1.0);
    const present = Object.keys(scores).filter((m) => idxMap.has(m));
    for (let i = 0; i < present.length; i++) {
      for (let j = i + 1; j < present.length; j++) {
        const ma = present[i];
        const mb = present[j];
        const ia = idxMap.get(ma)!;
        const ib = idxMap.get(mb)!;
        const sa = scores[ma];
        const sb = scores[mb];
        let winA = 0.5;
        if (Math.abs(sa - sb) > 1e-6) {
          winA = sa > sb ? 1.0 : 0.0;
        }
        wins[ia] += w * winA;
        wins[ib] += w * (1.0 - winA);
        pairTotal[ia][ib] += w;
        pairTotal[ib][ia] += w;
      }
    }
  }

  // MM iterations with mild Laplace prior (0.05) for stability on sparse subsets
  const p = new Float64Array(n).fill(1.0);
  const prior = 0.05;
  for (let iter = 0; iter < 120; iter++) {
    for (let i = 0; i < n; i++) {
      let denom = prior * (n - 1);
      for (let j = 0; j < n; j++) {
        if (i === j || pairTotal[i][j] === 0) continue;
        denom += pairTotal[i][j] / (p[i] + p[j]);
      }
      if (denom > 0) {
        p[i] = Math.max(1e-6, (wins[i] + prior * 0.5 * (n - 1)) / denom);
      }
    }
    // Geometric mean normalization
    let logSum = 0;
    for (let i = 0; i < n; i++) logSum += Math.log(p[i]);
    const scale = Math.exp(logSum / n);
    for (let i = 0; i < n; i++) p[i] /= scale;
  }

  const out: Record<string, number> = {};
  for (let i = 0; i < n; i++) {
    out[modelIds[i]] = Math.round(1100 + (400 / Math.LN10) * Math.log(p[i]));
  }
  return out;
}

export function evaluateCustomArena(
  payload: LeaderboardPayload,
  track: ExecutionMode,
  config: CustomScoringConfig
): CustomArenaResult {
  const excludedSet = new Set(config.excludedTaskIds);
  const defaultRows: ModelLeaderboardRow[] = payload.models_leaderboard?.[track]?.overall || [];
  const defaultRankMap = new Map<string, number>();
  defaultRows.forEach((r, idx) => defaultRankMap.set(r.model_id, idx + 1));

  const registryMap = new Map(payload.models_registry.map((m) => [m.id, m]));
  const artifactsIndex = payload.artifacts_index || {};

  // 1. Gather per-task per-model best/median artifact entries in this track
  const eligibleBaseTasks = payload.tasks_leaderboard.filter((t) => {
    if (!config.includeNonVerified && t.tier !== 'verified' && t.tier !== 'core') return false;
    if ((config.categoryWeights[t.category] ?? 1) <= 0) return false;
    if (excludedSet.has(t.id)) return false;
    return true;
  });

  // Compute each task's mean raw pass rate across models in this track for anti-saturation filter
  const taskEntriesByModel = new Map<string, Map<string, ArtifactEntry[]>>();
  for (const t of eligibleBaseTasks) {
    const entries = (artifactsIndex[t.id] || []).filter((e) => e.mode === track);
    const byModel = new Map<string, ArtifactEntry[]>();
    for (const e of entries) {
      const list = byModel.get(e.model_id) || [];
      list.push(e);
      byModel.set(e.model_id, list);
    }
    taskEntriesByModel.set(t.id, byModel);
  }

  let filteredOutBySaturation = 0;
  const activeTasks: TaskLeaderboardRow[] = [];
  for (const t of eligibleBaseTasks) {
    const byModel = taskEntriesByModel.get(t.id);
    if (!byModel || byModel.size === 0) continue;
    const modelPassPcts: number[] = [];
    for (const list of byModel.values()) {
      modelPassPcts.push(median(list.map((e) => e.auto_pass_rate * 100)));
    }
    const meanPct = modelPassPcts.reduce((a, b) => a + b, 0) / modelPassPcts.length;
    if (config.maxTaskMeanPassPct < 100 && meanPct > config.maxTaskMeanPassPct + 1e-6) {
      filteredOutBySaturation += 1;
      continue;
    }
    activeTasks.push(t);
  }

  // 2. Compute custom per-task scores per model
  const activeModelIds = new Set<string>();
  const taskMatrix: Record<string, Record<string, number>> = {};
  const taskWeights: Record<string, number> = {};
  const modelTaskScores = new Map<string, Record<string, { rawPass: number; customTaskScore: number }>>();
  const modelCosts = new Map<string, number[]>();
  const modelStrictCount = new Map<string, number>();
  const modelCatastrophic = new Map<string, number>();
  const modelRawPasses = new Map<string, number[]>();
  const modelCatAcc = new Map<string, Record<TaskCategory, number[]>>();

  for (const t of activeTasks) {
    const byModel = taskEntriesByModel.get(t.id)!;
    const catW = config.categoryWeights[t.category] ?? 1.0;
    taskWeights[t.id] = catW * Math.max(0.2, t.quality_score / 5.0);
    taskMatrix[t.id] = {};

    for (const [mid, list] of byModel.entries()) {
      activeModelIds.add(mid);
      const rawPass = median(list.map((e) => e.auto_pass_rate));
      const rubricAvgs = list.map((e) => {
        const vals = Object.values(e.rubric_scores || {});
        return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : rawPass * 5.0;
      });
      const rubricPct = (median(rubricAvgs) / 5.0) * 100.0;

      let customTaskScore = 0;
      if (config.method === 'strict-pass1') {
        customTaskScore = rawPass >= 0.9999 ? 100.0 : 0.0;
      } else if (config.method === 'quadratic') {
        customTaskScore = rawPass * rawPass * 100.0;
      } else {
        customTaskScore = config.autoWeight * (rawPass * 100.0) + (1 - config.autoWeight) * rubricPct;
      }

      if (rawPass <= 0.0001 && config.catastrophicPenalty > 0) {
        customTaskScore = Math.max(-30, customTaskScore - config.catastrophicPenalty);
      }

      taskMatrix[t.id][mid] = customTaskScore;

      const tsMap = modelTaskScores.get(mid) || {};
      tsMap[t.id] = { rawPass, customTaskScore: Number(customTaskScore.toFixed(1)) };
      modelTaskScores.set(mid, tsMap);

      const rp = modelRawPasses.get(mid) || [];
      rp.push(rawPass * 100.0);
      modelRawPasses.set(mid, rp);

      if (rawPass >= 0.9999) {
        modelStrictCount.set(mid, (modelStrictCount.get(mid) || 0) + 1);
      }
      if (rawPass <= 0.0001) {
        modelCatastrophic.set(mid, (modelCatastrophic.get(mid) || 0) + 1);
      }

      const cMap = modelCatAcc.get(mid) || {
        'core-algorithm': [],
        bugfix: [],
        fullstack: [],
        port: [],
        'frontend-ui': [],
      };
      cMap[t.category].push(customTaskScore);
      modelCatAcc.set(mid, cMap);

      for (const e of list) {
        if (typeof e.est_cost_usd === 'number' && Number.isFinite(e.est_cost_usd)) {
          const cl = modelCosts.get(mid) || [];
          cl.push(e.est_cost_usd);
          modelCosts.set(mid, cl);
        }
      }
    }
  }

  const sortedModels = Array.from(activeModelIds).sort();
  const eloScores = config.method === 'elo' ? fitBradleyTerryElo(sortedModels, taskMatrix, taskWeights) : {};

  // Compute min positive cost for cost-penalty baseline
  const avgCostMap = new Map<string, number | null>();
  let minPositiveCost = Infinity;
  for (const mid of sortedModels) {
    const cs = modelCosts.get(mid) || [];
    const avg = cs.length ? Number((cs.reduce((a, b) => a + b, 0) / cs.length).toFixed(4)) : null;
    avgCostMap.set(mid, avg);
    if (avg !== null && avg > 0 && avg < minPositiveCost) minPositiveCost = avg;
  }
  if (!Number.isFinite(minPositiveCost)) minPositiveCost = 0.001;

  const rows: CustomRankedModel[] = sortedModels.map((mid) => {
    const reg = registryMap.get(mid);
    const tsMap = modelTaskScores.get(mid) || {};
    const tasksEvaluated = Object.keys(tsMap).length;
    const strictPassedCount = modelStrictCount.get(mid) || 0;
    const strictPass1Pct = tasksEvaluated ? Number(((strictPassedCount / tasksEvaluated) * 100).toFixed(1)) : 0;
    const rp = modelRawPasses.get(mid) || [];
    const avgPassRatePct = rp.length ? Number((rp.reduce((a, b) => a + b, 0) / rp.length).toFixed(1)) : 0;

    let rawScore = 0;
    if (config.method === 'elo') {
      rawScore = eloScores[mid] ?? 1100;
    } else {
      let weightedSum = 0;
      let weightTotal = 0;
      for (const t of activeTasks) {
        const entry = tsMap[t.id];
        if (!entry) continue;
        const w = config.categoryWeights[t.category] ?? 1.0;
        weightedSum += entry.customTaskScore * w;
        weightTotal += w;
      }
      rawScore = weightTotal > 0 ? weightedSum / weightTotal : 0;
    }

    const avgCost = avgCostMap.get(mid) ?? null;
    let adjustedScore = rawScore;
    if (config.costPenalty > 0 && avgCost !== null && avgCost > 0) {
      const logRatio = Math.max(0, Math.log10(avgCost / minPositiveCost));
      const scale = config.method === 'elo' ? 4.0 : 1.0;
      adjustedScore = rawScore - config.costPenalty * scale * logRatio;
    }

    const cAcc = modelCatAcc.get(mid);
    const categoryMeans: Record<TaskCategory, number | null> = {
      'core-algorithm': null,
      bugfix: null,
      fullstack: null,
      port: null,
      'frontend-ui': null,
    };
    for (const cat of ALL_CATEGORIES) {
      const vals = cAcc?.[cat] || [];
      categoryMeans[cat] = vals.length
        ? Number((vals.reduce((a, b) => a + b, 0) / vals.length).toFixed(1))
        : null;
    }

    return {
      model_id: mid,
      name: reg?.name || mid,
      provider: reg?.provider || 'Unknown',
      brand_color: reg?.brand_color || '#6366F1',
      monogram: reg?.monogram || mid.slice(0, 2).toUpperCase(),
      open_weights: reg?.open_weights ?? false,
      research_preview: reg?.research_preview ?? false,
      avg_task_cost_usd: avgCost,
      customRank: 1,
      defaultRank: defaultRankMap.get(mid) ?? null,
      rankDelta: 0,
      score: config.method === 'elo' ? Math.round(adjustedScore) : Number(adjustedScore.toFixed(1)),
      rawScore: config.method === 'elo' ? Math.round(rawScore) : Number(rawScore.toFixed(1)),
      scoreUnit: config.method === 'elo' ? 'Elo' : '%',
      strictPass1Pct,
      strictPassedCount,
      avgPassRatePct,
      catastrophicCount: modelCatastrophic.get(mid) || 0,
      tasksEvaluated,
      isPareto: false,
      categoryMeans,
      taskScores: tsMap,
    };
  });

  rows.sort((a, b) => b.score - a.score || b.strictPass1Pct - a.strictPass1Pct || a.name.localeCompare(b.name));
  rows.forEach((r, i) => {
    r.customRank = i + 1;
    r.rankDelta = r.defaultRank !== null ? r.defaultRank - r.customRank : 0;
  });

  // Pareto frontier on custom score vs avg cost
  const paid = rows
    .filter((r) => r.avg_task_cost_usd !== null && r.avg_task_cost_usd > 0)
    .sort((a, b) => (a.avg_task_cost_usd as number) - (b.avg_task_cost_usd as number) || b.score - a.score);
  let bestSoFar = -Infinity;
  for (const r of paid) {
    if (r.score > bestSoFar) {
      r.isPareto = true;
      bestSoFar = r.score;
    }
  }

  const topScore = rows.length ? rows[0].score : 0;
  const bottomScore = rows.length ? rows[rows.length - 1].score : 0;

  return {
    rows,
    activeTasks,
    filteredOutBySaturation,
    spread: Number((topScore - bottomScore).toFixed(1)),
    topScore,
    bottomScore,
  };
}

export function encodeCustomRule(config: CustomScoringConfig): string {
  try {
    const compact = {
      m: config.method,
      a: config.autoWeight,
      c: config.categoryWeights,
      s: config.maxTaskMeanPassPct,
      n: config.includeNonVerified ? 1 : 0,
      p: config.catastrophicPenalty,
      $: config.costPenalty,
      x: config.excludedTaskIds,
    };
    const json = JSON.stringify(compact);
    return btoa(unescape(encodeURIComponent(json)));
  } catch {
    return '';
  }
}

export function decodeCustomRule(encoded: string): CustomScoringConfig | null {
  if (!encoded) return null;
  try {
    const json = decodeURIComponent(escape(atob(encoded)));
    const obj = JSON.parse(json);
    const validMethods: ScoringMethod[] = ['elo', 'strict-pass1', 'quadratic', 'composite'];
    const method: ScoringMethod = validMethods.includes(obj.m) ? obj.m : 'elo';
    return {
      id: 'custom-shared',
      name: '已导入自定义规则',
      method,
      autoWeight: typeof obj.a === 'number' ? Math.max(0, Math.min(1, obj.a)) : 0.7,
      categoryWeights: {
        'core-algorithm': Number(obj.c?.['core-algorithm'] ?? 1),
        bugfix: Number(obj.c?.bugfix ?? 1),
        fullstack: Number(obj.c?.fullstack ?? 1),
        port: Number(obj.c?.port ?? 1),
        'frontend-ui': Number(obj.c?.['frontend-ui'] ?? 1),
      },
      maxTaskMeanPassPct: typeof obj.s === 'number' ? Math.max(50, Math.min(100, obj.s)) : 100,
      includeNonVerified: Boolean(obj.n),
      catastrophicPenalty: typeof obj.p === 'number' ? Math.max(0, Math.min(30, obj.p)) : 0,
      costPenalty: typeof obj.$ === 'number' ? Math.max(0, Math.min(50, obj.$)) : 0,
      excludedTaskIds: Array.isArray(obj.x) ? obj.x.filter((v: unknown) => typeof v === 'string') : [],
    };
  } catch {
    return null;
  }
}
