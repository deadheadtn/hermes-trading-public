"use client";

import { computeAdvancedStats } from "@/lib/stats";
import { pnlSgn } from "@/lib/format";
import type { Score, Status, Trade } from "@/lib/types";

interface Props {
  trades: Trade[];
  status: Status;
  score: Score;
}

export default function StatsGrid({ trades, status, score }: Props) {
  const closed = trades.filter((t) => t.closed_at && t.pnl_pct != null);
  const s = computeAdvancedStats(closed);
  const goal = score?.goal ?? {};
  const ddLimit = (goal.max_drawdown ?? 0.08) * 100;
  const minSharpe = goal.min_sharpe ?? 2;
  const sharpeBar = Math.min(s.sharpe / minSharpe, 1.5);
  const ddBar = Math.min(s.maxDd / ddLimit, 1.5);

  // Composite score is only meaningful when /score returned a number.
  const compositeNum =
    score && typeof score.composite === "number" ? score.composite : null;

  const compositeColor =
    compositeNum == null
      ? "text-text-faint"
      : compositeNum >= 0
        ? "text-green"
        : "text-red";

  const ddColor =
    s.maxDd < ddLimit * 0.5
      ? "text-green"
      : s.maxDd < ddLimit
        ? "text-yellow"
        : "text-red";

  const ddBarColor =
    s.maxDd < ddLimit * 0.5
      ? "bg-green"
      : s.maxDd < ddLimit
        ? "bg-yellow"
        : "bg-red";

  const sharpeColor =
    s.sharpe >= minSharpe
      ? "text-green"
      : s.sharpe >= 1
        ? "text-yellow"
        : "text-red";

  const sharpeBarColor =
    s.sharpe >= minSharpe
      ? "bg-green"
      : s.sharpe >= 1
        ? "bg-yellow"
        : "bg-red";

  return (
    <div className="grid grid-cols-[repeat(auto-fit,minmax(160px,1fr))] gap-3.5 mb-5">
      <Card label="Total PnL">
        <div className={`text-[24px] font-bold leading-tight ${s.tot >= 0 ? "text-green" : "text-red"}`}>
          {pnlSgn(s.tot, 2)}
        </div>
        <div className="text-[11px] text-text-faint mt-1.5">
          {s.n} closed · {s.wins}W/{s.losses}L
        </div>
      </Card>

      <Card label="Win Rate">
        <div className={`text-[24px] font-bold leading-tight ${s.wr >= 50 ? "text-green" : "text-yellow"}`}>
          {s.wr.toFixed(0)}%
        </div>
        <div className="text-[11px] text-text-faint mt-1.5">
          avg win +{s.aw.toFixed(2)}% / loss {s.al.toFixed(2)}%
        </div>
      </Card>

      <Card label="R:R Ratio">
        <div className={`text-[24px] font-bold leading-tight ${s.rr >= 2 ? "text-green" : s.rr >= 1.5 ? "text-yellow" : "text-red"}`}>
          {s.rr.toFixed(2)}
        </div>
        <div className="text-[11px] text-text-faint mt-1.5">avg win / avg loss</div>
      </Card>

      <Card label="Max Drawdown" tip={`Peak-to-trough equity decline. Goal cap: ${ddLimit.toFixed(1)}%`}>
        <div className={`text-[24px] font-bold leading-tight ${ddColor}`}>
          -{s.maxDd.toFixed(2)}%
        </div>
        <Progress pct={Math.min(ddBar * 100, 100)} barClass={ddBarColor} />
      </Card>

      <Card label="Sharpe" tip={`Annualised Sharpe ratio (per-trade). Goal: ≥${minSharpe}`}>
        <div className={`text-[24px] font-bold leading-tight ${sharpeColor}`}>
          {s.sharpe.toFixed(2)}
        </div>
        <Progress pct={Math.min(sharpeBar * 66, 100)} barClass={sharpeBarColor} />
      </Card>

      <Card label="Best / Worst">
        <div className="text-[18px] font-bold leading-tight">
          <span className="text-green">+{s.best.toFixed(2)}%</span>{" "}
          <span className="text-text-faint">/</span>{" "}
          <span className="text-red">{s.worst.toFixed(2)}%</span>
        </div>
        <div className="text-[11px] text-text-faint mt-1.5">
          avg duration{" "}
          {s.avgDur < 60 ? `${s.avgDur.toFixed(0)}m` : `${(s.avgDur / 60).toFixed(1)}h`}
        </div>
      </Card>

      <Card label="Open Now">
        <div className="text-[24px] font-bold leading-tight text-accent">
          {status.open_positions ?? 0}
        </div>
        <div className="text-[11px] text-text-faint mt-1.5">
          {status.trades_since_reflection ?? 0} since last reflect
        </div>
      </Card>

      <Card label="Composite Score">
        <div className={`text-[24px] font-bold leading-tight ${compositeColor}`}>
          {compositeNum != null ? compositeNum.toFixed(3) : "—"}
        </div>
        <div className="text-[11px] text-text-faint mt-1.5">
          [-1, +1] reflection signal
        </div>
      </Card>
    </div>
  );
}

function Card({
  label,
  tip,
  children,
}: {
  label: string;
  tip?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="bg-panel border border-border rounded-[14px] p-4 transition-colors hover:border-accent/30">
      <div
        className="text-[10px] uppercase tracking-wider text-text-faint mb-1.5"
        {...(tip ? { "data-tip": tip } : {})}
      >
        {label}
      </div>
      {children}
    </div>
  );
}

function Progress({ pct, barClass }: { pct: number; barClass: string }) {
  return (
    <div className="h-[3px] bg-border rounded-full mt-2 overflow-hidden">
      <div
        className={`h-full rounded-full transition-[width] duration-300 ${barClass}`}
        style={{ width: `${pct}%` }}
      />
    </div>
  );
}
