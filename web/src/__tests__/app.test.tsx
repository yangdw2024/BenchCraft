import { render, screen, fireEvent } from '@testing-library/react';
import App from '../App';
import { computeParetoPoints } from '../utils/pareto';
import { buildZipBlob } from '../utils/zipBuilder';
import { buildQueryString, readInitialQueryState } from '../utils/urlSync';
import rawLeaderboard from '../data/leaderboard.json';
import type { LeaderboardPayload, ModelLeaderboardRow } from '../types/leaderboard';

const data = rawLeaderboard as unknown as LeaderboardPayload;

describe('BenchCraft Frontend Core Modules', () => {
  it('renders Model Leaderboard driven by real leaderboard.json data', () => {
    window.history.replaceState(null, '', '/');
    render(<App />);
    expect(screen.getByText('BenchCraft')).toBeInTheDocument();
    const rows = data.models_leaderboard['1-shot'].overall;
    expect(rows.length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText(rows[0].name).length).toBeGreaterThanOrEqual(1);
    if (data.is_demo_dataset) {
      expect(screen.getByTestId('demo-seed-banner')).toBeInTheDocument();
    } else {
      expect(screen.queryByTestId('demo-seed-banner')).not.toBeInTheDocument();
    }
  });

  it('switches across all 5 main tabs without errors', () => {
    window.history.replaceState(null, '', '/');
    render(<App />);

    fireEvent.click(screen.getByText('正面 PK & 产物馆'));
    expect(screen.getByText('Head-to-Head PK')).toBeInTheDocument();

    fireEvent.click(screen.getByText('神题工作台'));
    expect(screen.getByText(/神题精选榜/)).toBeInTheDocument();

    fireEvent.click(screen.getByText('贡献者荣誉榜'));
    expect(screen.getByText(/贡献者与出题人荣誉榜/)).toBeInTheDocument();

    fireEvent.click(screen.getByText('评测生态 & 聚合站'));
    expect(screen.getByText(/Benchmarks & Aggregators Hub/)).toBeInTheDocument();

    fireEvent.click(screen.getByText('交卷 / 出题向导'));
    expect(screen.getByText(/Zero-Touch GitHub Actions/)).toBeInTheDocument();
  });

  it('toggles dark theme and syncs URL query parameters', () => {
    window.history.replaceState(null, '', '/');
    render(<App />);
    const themeBtn = screen.getByLabelText('切换主题');
    fireEvent.click(themeBtn);
    expect(document.documentElement.classList.contains('dark')).toBe(true);
    expect(window.location.search).toContain('theme=dark');
  });

  it('computes Pareto frontier accurately and plots self-hosted models without NaN', () => {
    const baseRows = data.models_leaderboard['1-shot'].overall;
    const syntheticSelfHost: ModelLeaderboardRow = {
      ...baseRows[0],
      model_id: 'self-hosted-fixture',
      name: 'Self Hosted Fixture',
      avg_task_cost_usd: null,
      open_weights: true,
    };
    const { frontier, selfHosted, selfHostedPoints, allPoints, xDomain } = computeParetoPoints([
      ...baseRows,
      syntheticSelfHost,
    ]);
    expect(frontier.length).toBeGreaterThanOrEqual(1);
    for (let i = 1; i < frontier.length; i++) {
      expect(frontier[i].elo).toBeGreaterThan(frontier[i - 1].elo);
      expect(frontier[i].cost).toBeGreaterThanOrEqual(frontier[i - 1].cost);
    }
    expect(selfHosted.some((m) => m.avg_task_cost_usd === null)).toBe(true);
    expect(selfHostedPoints.length).toBe(selfHosted.length);
    expect(xDomain[0]).toBeGreaterThan(0);
    expect(xDomain[1]).toBeGreaterThan(xDomain[0]);
    for (const pt of allPoints) {
      expect(Number.isFinite(pt.cost)).toBe(true);
      expect(pt.cost).toBeGreaterThan(0);
    }
  });

  it('builds valid PKZIP blob and URL query roundtrip', () => {
    const blob = buildZipBlob([{ path: 'test/hello.txt', content: 'benchcraft' }]);
    expect(blob.size).toBeGreaterThan(50);

    const qs = buildQueryString({
      tab: 'arena',
      track: 'agentic',
      category: 'port',
      openness: 'open',
      q: 'gemini',
      hidePreview: false,
      hideProvisional: true,
      pkA: 'claude-opus-5-5',
      pkB: 'gemini-4-neon',
      pkTask: 't001-mini-markdown-zero-dep',
      task: '',
      theme: 'dark',
    });
    window.history.replaceState(null, '', `/${qs}`);
    const parsed = readInitialQueryState();
    expect(parsed.tab).toBe('arena');
    expect(parsed.track).toBe('agentic');
    expect(parsed.category).toBe('port');
    expect(parsed.openness).toBe('open');
    expect(parsed.q).toBe('gemini');
    expect(parsed.hideProvisional).toBe(true);
    expect(parsed.theme).toBe('dark');
  });
});
