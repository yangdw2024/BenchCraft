import type { ModelLeaderboardRow } from '../types/leaderboard';

export interface ParetoPoint {
  model_id: string;
  name: string;
  provider: string;
  elo: number;
  elo_ci: number;
  cost: number;
  actualCost: number | null;
  open_weights: boolean;
  samples: number;
  brand_color: string;
  isPareto: boolean;
  isSelfHosted: boolean;
}

export interface ParetoComputation {
  points: ParetoPoint[];
  paidPoints: ParetoPoint[];
  selfHostedPoints: ParetoPoint[];
  allPoints: ParetoPoint[];
  frontier: ParetoPoint[];
  selfHosted: ModelLeaderboardRow[];
  xDomain: [number, number];
  separatorX: number;
  selfHostAnchor: number;
}

/**
 * Computes the non-dominated Pareto Frontier (lower cost, higher Elo) over paid API models,
 * and maps self-hosted / $0 API models (`avg_task_cost_usd === null || <= 0`) to a dedicated
 * finite positive anchor on the left side of the log axis so no node produces NaN or drops out.
 */
export function computeParetoPoints(rows: ModelLeaderboardRow[]): ParetoComputation {
  const selfHosted = rows.filter((r) => r.avg_task_cost_usd === null || r.avg_task_cost_usd <= 0);
  const paid: ParetoPoint[] = rows
    .filter((r): r is ModelLeaderboardRow & { avg_task_cost_usd: number } =>
      typeof r.avg_task_cost_usd === 'number' && Number.isFinite(r.avg_task_cost_usd) && r.avg_task_cost_usd > 0
    )
    .map((r) => ({
      model_id: r.model_id,
      name: r.name,
      provider: r.provider,
      elo: r.elo,
      elo_ci: r.elo_ci,
      cost: r.avg_task_cost_usd,
      actualCost: r.avg_task_cost_usd,
      open_weights: r.open_weights,
      samples: r.samples,
      brand_color: r.brand_color,
      isPareto: false,
      isSelfHosted: false,
    }))
    .sort((a, b) => a.cost - b.cost || b.elo - a.elo);

  let bestEloSoFar = -Infinity;
  const frontier: ParetoPoint[] = [];
  for (const pt of paid) {
    if (pt.elo > bestEloSoFar) {
      pt.isPareto = true;
      bestEloSoFar = pt.elo;
      frontier.push(pt);
    }
  }

  const minPaid = paid.length > 0 ? Math.min(...paid.map((p) => p.cost)) : 0.05;
  const maxPaid = paid.length > 0 ? Math.max(...paid.map((p) => p.cost)) : 0.5;
  const selfHostAnchor = Number(Math.max(0.001, minPaid * 0.42).toPrecision(2));
  const separatorX = Number(Math.max(0.0015, minPaid * 0.65).toPrecision(2));
  const xMin = Number(
    Math.max(0.0005, (selfHosted.length > 0 ? selfHostAnchor * 0.72 : minPaid * 0.75)).toPrecision(2)
  );
  const xMax = Number((maxPaid * 1.35).toPrecision(2));

  const selfHostedPoints: ParetoPoint[] = selfHosted.map((r) => ({
    model_id: r.model_id,
    name: r.name,
    provider: r.provider,
    elo: r.elo,
    elo_ci: r.elo_ci,
    cost: selfHostAnchor,
    actualCost: null,
    open_weights: r.open_weights,
    samples: r.samples,
    brand_color: r.brand_color,
    isPareto: false,
    isSelfHosted: true,
  }));

  return {
    points: paid,
    paidPoints: paid,
    selfHostedPoints,
    allPoints: [...selfHostedPoints, ...paid],
    frontier,
    selfHosted,
    xDomain: [xMin, Math.max(xMin * 2, xMax)],
    separatorX,
    selfHostAnchor,
  };
}
