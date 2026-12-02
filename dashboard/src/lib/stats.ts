import type { AdvancedStats, Trade } from "./types";

const EMPTY_STATS: AdvancedStats = {
  tot: 0,
  wr: 0,
  wins: 0,
  losses: 0,
  aw: 0,
  al: 0,
  rr: 0,
  maxDd: 0,
  sharpe: 0,
  best: 0,
  worst: 0,
  avgDur: 0,
  n: 0,
};

/**
 * Compute total return, drawdown, Sharpe, best/worst, and avg duration
 * from an array of CLOSED trades. Mirrors `computeAdvancedStats` from the
 * legacy dashboard so results stay byte-identical.
 */
export function computeAdvancedStats(closed: Trade[]): AdvancedStats {
  if (!closed.length) return { ...EMPTY_STATS };

  const sorted = [...closed].sort(
    (a, b) =>
      new Date(a.closed_at ?? 0).getTime() -
      new Date(b.closed_at ?? 0).getTime(),
  );

  const pnls = sorted.map((t) => (t.pnl_pct ?? 0) / 100);
  const tot = pnls.reduce((a, b) => a + b, 0) * 100;

  const wins = sorted.filter((t) => (t.pnl_pct ?? 0) > 0);
  const losses = sorted.filter((t) => (t.pnl_pct ?? 0) <= 0);
  const wr = closed.length ? (wins.length / closed.length) * 100 : 0;
  const aw = wins.length
    ? wins.reduce((s, t) => s + (t.pnl_pct ?? 0), 0) / wins.length
    : 0;
  const al = losses.length
    ? losses.reduce((s, t) => s + (t.pnl_pct ?? 0), 0) / losses.length
    : 0;
  const rr = al !== 0 ? Math.abs(aw / al) : 0;

  // Equity curve & max drawdown
  const eq: number[] = [1];
  let peak = 1;
  let maxDd = 0;
  pnls.forEach((p) => eq.push(eq[eq.length - 1] * (1 + p)));
  eq.forEach((e) => {
    peak = Math.max(peak, e);
    maxDd = Math.max(maxDd, (peak - e) / peak);
  });

  // Sharpe (per-trade, annualised by trade frequency)
  let sharpe = 0;
  if (pnls.length > 1) {
    const mean = pnls.reduce((a, b) => a + b, 0) / pnls.length;
    const v =
      pnls.reduce((s, p) => s + (p - mean) * (p - mean), 0) / (pnls.length - 1);
    const std = Math.sqrt(v);
    if (std > 0) {
      const t0 = new Date(sorted[0].closed_at ?? sorted[0].created_at ?? 0);
      const t1 = new Date(sorted[sorted.length - 1].closed_at ?? 0);
      const days = Math.max((t1.getTime() - t0.getTime()) / 86400000, 1);
      const nPerYear = (pnls.length * 365) / days;
      sharpe = (mean / std) * Math.sqrt(nPerYear);
    }
  }

  const pnlPcts = sorted.map((t) => t.pnl_pct ?? 0);
  const best = pnlPcts.length ? Math.max(...pnlPcts) : 0;
  const worst = pnlPcts.length ? Math.min(...pnlPcts) : 0;

  // Avg duration (minutes)
  const durs = sorted
    .map(
      (t) =>
        (new Date(t.closed_at ?? 0).getTime() -
          new Date(t.created_at ?? 0).getTime()) /
        60000,
    )
    .filter((x) => x > 0 && !isNaN(x));
  const avgDur = durs.length ? durs.reduce((a, b) => a + b, 0) / durs.length : 0;

  return {
    tot,
    wr,
    wins: wins.length,
    losses: losses.length,
    aw,
    al,
    rr,
    maxDd: maxDd * 100,
    sharpe,
    best,
    worst,
    avgDur,
    n: closed.length,
  };
}
