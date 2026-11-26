import type { ExecutionMode, ModelLeaderboardRow, ThemeMode } from '../types/leaderboard';

function triggerPngDownload(canvas: HTMLCanvasElement, filename: string): void {
  const url = canvas.toDataURL('image/png');
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
}

function drawRoundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number
): void {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

export function exportModelShareCard(
  model: ModelLeaderboardRow,
  rank: number,
  track: ExecutionMode,
  theme: ThemeMode
): boolean {
  const canvas = document.createElement('canvas');
  const W = 960;
  const H = 520;
  canvas.width = W * 2;
  canvas.height = H * 2;
  const ctx = canvas.getContext('2d');
  if (!ctx) return false;
  ctx.scale(2, 2);

  const dark = theme === 'dark';
  ctx.fillStyle = dark ? '#020617' : '#f8fafc';
  ctx.fillRect(0, 0, W, H);

  ctx.fillStyle = dark ? '#0f172a' : '#ffffff';
  ctx.strokeStyle = dark ? '#1e293b' : '#e2e8f0';
  ctx.lineWidth = 2;
  drawRoundedRect(ctx, 28, 28, W - 56, H - 56, 16);
  ctx.fill();
  ctx.stroke();

  // Header
  ctx.fillStyle = model.brand_color || '#6366f1';
  drawRoundedRect(ctx, 56, 56, 44, 44, 10);
  ctx.fill();
  ctx.fillStyle = '#ffffff';
  ctx.font = 'bold 18px ui-monospace, monospace';
  ctx.textAlign = 'center';
  ctx.fillText(model.monogram, 78, 84);

  ctx.textAlign = 'left';
  ctx.fillStyle = dark ? '#f8fafc' : '#0f172a';
  ctx.font = 'bold 26px Inter, system-ui, sans-serif';
  ctx.fillText(model.name, 116, 76);

  ctx.fillStyle = dark ? '#94a3b8' : '#64748b';
  ctx.font = '14px ui-monospace, monospace';
  ctx.fillText(
    `${model.provider} · Track: ${track} · ${model.open_weights ? 'Open Weights' : 'Proprietary'} · Released ${model.released}`,
    116,
    98
  );

  // KPI Tiles
  const tiles = [
    { label: 'RANK', val: `#${rank} (${model.rank_min}-${model.rank_max})` },
    { label: 'WEIGHTED ELO', val: `${model.elo} ±${model.elo_ci}` },
    { label: 'SAMPLES / TASKS', val: `${model.samples} / ${model.tasks_covered}` },
    {
      label: 'AVG COST / TASK',
      val: model.avg_task_cost_usd === null ? 'Self-host' : `$${model.avg_task_cost_usd.toFixed(2)}`,
    },
  ];
  tiles.forEach((t, idx) => {
    const tx = 56 + idx * 214;
    const ty = 128;
    ctx.fillStyle = dark ? '#1e293b' : '#f1f5f9';
    drawRoundedRect(ctx, tx, ty, 200, 78, 10);
    ctx.fill();
    ctx.fillStyle = dark ? '#94a3b8' : '#64748b';
    ctx.font = 'bold 11px ui-monospace, monospace';
    ctx.fillText(t.label, tx + 14, ty + 24);
    ctx.fillStyle = dark ? '#f8fafc' : '#0f172a';
    ctx.font = 'bold 21px ui-monospace, monospace';
    ctx.fillText(t.val, tx + 14, ty + 56);
  });

  // Breakdown bars
  ctx.fillStyle = dark ? '#cbd5e1' : '#334155';
  ctx.font = 'bold 13px Inter, system-ui, sans-serif';
  ctx.fillText('Verified Benchmark Breakdown (70% CI Sandbox + 30% Rubric)', 56, 240);

  model.task_breakdown.slice(0, 4).forEach((tb, idx) => {
    const y = 262 + idx * 48;
    ctx.fillStyle = dark ? '#e2e8f0' : '#1e293b';
    ctx.font = '13px ui-monospace, monospace';
    ctx.fillText(`${tb.task_id.slice(0, 26)}`, 56, y + 18);

    ctx.fillStyle = dark ? '#1e293b' : '#e2e8f0';
    drawRoundedRect(ctx, 320, y + 6, 460, 14, 7);
    ctx.fill();

    ctx.fillStyle = model.brand_color || '#6366f1';
    drawRoundedRect(ctx, 320, y + 6, Math.max(12, (tb.composite / 100) * 460), 14, 7);
    ctx.fill();

    ctx.fillStyle = dark ? '#f8fafc' : '#0f172a';
    ctx.font = 'bold 13px ui-monospace, monospace';
    ctx.textAlign = 'right';
    ctx.fillText(`${tb.composite.toFixed(1)} pts (${Math.round(tb.auto_pass_rate * 100)}% CI)`, 900, y + 18);
    ctx.textAlign = 'left';
  });

  ctx.fillStyle = dark ? '#64748b' : '#94a3b8';
  ctx.font = '12px ui-monospace, monospace';
  ctx.fillText('BenchCraft · GitHub-Native Zero-Cost AI Benchmark · Verified by Sandbox CI', 56, 474);

  triggerPngDownload(canvas, `benchcraft-${model.model_id}-${track}.png`);
  return true;
}

export function exportPkShareCard(
  modelA: ModelLeaderboardRow,
  modelB: ModelLeaderboardRow,
  track: ExecutionMode,
  theme: ThemeMode
): boolean {
  const canvas = document.createElement('canvas');
  const W = 980;
  const H = 560;
  canvas.width = W * 2;
  canvas.height = H * 2;
  const ctx = canvas.getContext('2d');
  if (!ctx) return false;
  ctx.scale(2, 2);

  const dark = theme === 'dark';
  ctx.fillStyle = dark ? '#020617' : '#f8fafc';
  ctx.fillRect(0, 0, W, H);

  ctx.fillStyle = dark ? '#0f172a' : '#ffffff';
  ctx.strokeStyle = dark ? '#1e293b' : '#e2e8f0';
  ctx.lineWidth = 2;
  drawRoundedRect(ctx, 24, 24, W - 48, H - 48, 16);
  ctx.fill();
  ctx.stroke();

  ctx.fillStyle = dark ? '#94a3b8' : '#64748b';
  ctx.font = 'bold 12px ui-monospace, monospace';
  ctx.fillText(`BENCHCRAFT HEAD-TO-HEAD PK · TRACK: ${track.toUpperCase()}`, 52, 60);

  // Model A vs Model B header cards
  const drawSide = (m: ModelLeaderboardRow, x: number) => {
    ctx.fillStyle = dark ? '#1e293b' : '#f1f5f9';
    drawRoundedRect(ctx, x, 80, 405, 92, 12);
    ctx.fill();
    ctx.fillStyle = m.brand_color || '#3b82f6';
    drawRoundedRect(ctx, x + 16, 98, 40, 40, 8);
    ctx.fill();
    ctx.fillStyle = '#ffffff';
    ctx.font = 'bold 15px ui-monospace, monospace';
    ctx.textAlign = 'center';
    ctx.fillText(m.monogram, x + 36, 123);
    ctx.textAlign = 'left';
    ctx.fillStyle = dark ? '#f8fafc' : '#0f172a';
    ctx.font = 'bold 20px Inter, system-ui, sans-serif';
    ctx.fillText(m.name, x + 68, 116);
    ctx.fillStyle = dark ? '#cbd5e1' : '#334155';
    ctx.font = 'bold 14px ui-monospace, monospace';
    ctx.fillText(
      `Elo ${m.elo} ±${m.elo_ci} · ${m.avg_task_cost_usd === null ? 'Self-host' : `$${m.avg_task_cost_usd.toFixed(2)}/task`}`,
      x + 68,
      142
    );
  };

  drawSide(modelA, 52);
  ctx.fillStyle = dark ? '#94a3b8' : '#64748b';
  ctx.font = 'bold 18px ui-monospace, monospace';
  ctx.textAlign = 'center';
  ctx.fillText('VS', W / 2, 132);
  ctx.textAlign = 'left';
  drawSide(modelB, 523);

  // Task comparison rows
  ctx.fillStyle = dark ? '#cbd5e1' : '#334155';
  ctx.font = 'bold 13px Inter, system-ui, sans-serif';
  ctx.fillText('Task-by-Task Composite Comparison', 52, 206);

  const bMap = new Map(modelB.task_breakdown.map((t) => [t.task_id, t]));
  const shared = modelA.task_breakdown.slice(0, 5);
  shared.forEach((ta, idx) => {
    const tb = bMap.get(ta.task_id);
    const y = 224 + idx * 54;
    ctx.fillStyle = dark ? '#1e293b55' : '#f8fafc';
    drawRoundedRect(ctx, 52, y, W - 104, 44, 8);
    ctx.fill();
    ctx.fillStyle = dark ? '#e2e8f0' : '#0f172a';
    ctx.font = '13px ui-monospace, monospace';
    ctx.fillText(ta.task_id, 68, y + 27);

    const sa = ta.composite;
    const sb = tb ? tb.composite : null;
    ctx.font = 'bold 14px ui-monospace, monospace';
    ctx.fillStyle = sb === null || sa >= sb ? '#10b981' : dark ? '#94a3b8' : '#64748b';
    ctx.fillText(`${sa.toFixed(1)}`, 480, y + 27);

    ctx.fillStyle = sb !== null && sb > sa ? '#10b981' : dark ? '#94a3b8' : '#64748b';
    ctx.fillText(sb !== null ? `${sb.toFixed(1)}` : 'N/A', 620, y + 27);

    if (sb !== null) {
      const diff = sa - sb;
      ctx.fillStyle = diff > 0 ? '#10b981' : diff < 0 ? '#f43f5e' : '#94a3b8';
      ctx.textAlign = 'right';
      ctx.fillText(diff === 0 ? 'TIE' : `${diff > 0 ? '+' : ''}${diff.toFixed(1)}`, 908, y + 27);
      ctx.textAlign = 'left';
    }
  });

  ctx.fillStyle = dark ? '#64748b' : '#94a3b8';
  ctx.font = '12px ui-monospace, monospace';
  ctx.fillText('BenchCraft · Zero-Cost Community Benchmark · Artifacts & Tests Reproducible via Git', 52, 514);

  triggerPngDownload(canvas, `benchcraft-pk-${modelA.model_id}-vs-${modelB.model_id}.png`);
  return true;
}
