"use client";

/**
 * Smaller renderers ported 1:1 from the legacy dashboard.
 * Co-located here so they can share the small helper components below.
 */

import { computeAdvancedStats } from "@/lib/stats";
import { fmtAge, pnlSgn } from "@/lib/format";
import { regimeClass, dirClass } from "@/lib/styles";
import type {
  GoalSummary,
  Hypothesis,
  Score,
  Status,
  Strategy,
  Trade,
} from "@/lib/types";

// ─── Layout primitives ──────────────────────────────────────────────────────

export function Card({
  title,
  meta,
  children,
  className = "",
  bodyClass = "p-[18px]",
}: {
  title: React.ReactNode;
  meta?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
  bodyClass?: string;
}) {
  return (
    <div className={`bg-panel border border-border rounded-[14px] overflow-hidden ${className}`}>
      <div className="flex items-center justify-between gap-2.5 flex-wrap px-[18px] py-3.5 border-b border-border">
        <span className="text-[13px] font-semibold text-text">{title}</span>
        {meta != null && <span className="text-[11px] text-text-faint">{meta}</span>}
      </div>
      <div className={bodyClass}>{children}</div>
    </div>
  );
}

// ─── Goal Progress ──────────────────────────────────────────────────────────

export function GoalProgress({
  trades,
  score,
  status,
}: {
  trades: Trade[];
  score: Score;
  status: Status;
}) {
  const goal: GoalSummary = score?.goal ?? status?.goal_summary ?? {};
  const closed = trades.filter((t) => t.closed_at && t.pnl_pct != null);
  const s = computeAdvancedStats(closed);
  const targetPct = (goal.target_return_30d ?? 0.1) * 100;
  const ddPct = (goal.max_drawdown ?? 0.08) * 100;
  const minSh = goal.min_sharpe ?? 2.0;

  return (
    <Card
      title="Goal Progress"
      meta={`target return ${targetPct.toFixed(0)}% · DD cap ${ddPct.toFixed(0)}% · Sharpe ≥ ${minSh}`}
      className="mb-[22px]"
    >
      <GoalRow
        label="30d Return"
        curr={s.tot}
        target={targetPct}
        unit="%"
        format={(v) => (v >= 0 ? "+" : "") + v.toFixed(2)}
        goodHigher
        tip="Sum of closed-trade PnL%"
      />
      <GoalRow
        label="Max Drawdown"
        curr={s.maxDd}
        target={ddPct}
        unit="%"
        format={(v) => v.toFixed(2)}
        goodHigher={false}
        tip="Lower is better"
      />
      <GoalRow
        label="Sharpe"
        curr={s.sharpe}
        target={minSh}
        unit=""
        format={(v) => v.toFixed(2)}
        goodHigher
        tip="Annualised per-trade"
      />
    </Card>
  );
}

function GoalRow({
  label,
  curr,
  target,
  unit,
  format,
  goodHigher,
  tip,
}: {
  label: string;
  curr: number;
  target: number;
  unit: string;
  format: (v: number) => string;
  goodHigher: boolean;
  tip?: string;
}) {
  const ratio = Math.max(0, Math.min(curr / target, 1.5));
  const pct = ratio * 66.67;
  const color = goodHigher
    ? curr >= target
      ? "bg-green"
      : curr >= target * 0.5
        ? "bg-yellow"
        : "bg-red"
    : curr <= target * 0.5
      ? "bg-green"
      : curr <= target
        ? "bg-yellow"
        : "bg-red";

  return (
    <div className="flex items-center gap-2.5 my-2 text-xs">
      <div
        className="flex-[0_0_110px] text-text-dim text-[11px]"
        {...(tip ? { "data-tip": tip } : {})}
      >
        {label}
      </div>
      <div className="flex-1 h-1.5 bg-border rounded-full overflow-hidden">
        <div
          className={`h-full rounded-full transition-[width] duration-300 ${color}`}
          style={{ width: `${Math.min(pct, 100)}%` }}
        />
      </div>
      <div
        className={`flex-[0_0_95px] text-right font-bold text-xs font-mono ${
          curr >= 0 ? "text-green" : "text-red"
        }`}
      >
        {format(curr)}
        {unit}
      </div>
      <div className="flex-[0_0_75px] text-left text-[10px] text-text-faintest font-mono">
        / {format(target)}
        {unit}
      </div>
    </div>
  );
}

// ─── Pair filter tabs ───────────────────────────────────────────────────────

export function PairTabs({
  trades,
  active,
  onSelect,
}: {
  trades: Trade[];
  active: string;
  onSelect: (p: string) => void;
}) {
  const perPair: Record<string, { pnl: number; n: number }> = {};
  trades.forEach((t) => {
    if (t.pnl_pct == null) return;
    if (!perPair[t.asset]) perPair[t.asset] = { pnl: 0, n: 0 };
    perPair[t.asset].pnl += t.pnl_pct;
    perPair[t.asset].n++;
  });
  const pairs = ["ALL", ...Object.keys(perPair).sort()];

  return (
    <div className="flex gap-2 mb-5 flex-wrap items-center">
      <span className="text-[11px] text-text-faint uppercase tracking-wider mr-1">
        Filter:
      </span>
      {pairs.map((p) => {
        const pp = perPair[p];
        const isActive = p === active;
        return (
          <button
            key={p}
            onClick={() => onSelect(p)}
            className={`rounded-lg px-3.5 py-1.5 text-xs font-semibold border transition-colors ${
              isActive
                ? "bg-[#1a2340] border-accent text-accent"
                : "bg-panel border-border text-text-faint hover:border-accent/30 hover:text-text"
            }`}
          >
            {p.replace("/USDT", "")}
            {pp && (
              <span
                className={`text-[10px] font-medium ml-1.5 opacity-85 ${
                  pp.pnl >= 0 ? "text-green" : "text-red"
                }`}
              >
                {pnlSgn(pp.pnl, 1)}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

// ─── Pair performance & regime breakdown share the same row layout ──────────

function PerfBar({
  name,
  pnl,
  wr,
  n,
  max,
  badge,
}: {
  name: React.ReactNode;
  pnl: number;
  wr: number;
  n: number;
  max: number;
  badge?: boolean;
}) {
  return (
    <div className="flex items-center justify-between py-2.5 border-b border-border/40 last:border-b-0">
      <div className={`text-[13px] font-semibold min-w-[90px] ${badge ? "" : ""}`}>
        {name}
      </div>
      <div className="flex-1 mx-3 h-[5px] bg-border rounded-full overflow-hidden">
        <div
          className={`h-full rounded-full transition-[width] duration-300 ${pnl >= 0 ? "bg-green" : "bg-red"}`}
          style={{ width: `${(Math.abs(pnl) / max) * 100}%` }}
        />
      </div>
      <div className="text-right min-w-[78px]">
        <div className={`text-[13px] font-bold ${pnl >= 0 ? "text-green" : "text-red"}`}>
          {pnlSgn(pnl, 2)}
        </div>
        <div className="text-[10px] text-text-faint">
          {wr.toFixed(0)}% WR · {n}t
        </div>
      </div>
    </div>
  );
}

export function PairPerf({ trades }: { trades: Trade[] }) {
  const seen = new Set<string>();
  const pairs: string[] = [];
  trades.forEach((t) => {
    if (!seen.has(t.asset)) {
      seen.add(t.asset);
      pairs.push(t.asset);
    }
  });
  const rows = pairs
    .map((p) => {
      const pt = trades.filter((t) => t.asset === p && t.pnl_pct != null);
      const pnl = pt.reduce((s, t) => s + (t.pnl_pct ?? 0), 0);
      const wr = pt.length
        ? (pt.filter((t) => (t.pnl_pct ?? 0) > 0).length / pt.length) * 100
        : 0;
      return { p, pnl, wr, n: pt.length };
    })
    .sort((a, b) => b.pnl - a.pnl);

  if (!rows.length) {
    return (
      <Card title="Pair Performance" meta="">
        <Empty>No trades yet</Empty>
      </Card>
    );
  }

  const max = Math.max(...rows.map((r) => Math.abs(r.pnl))) || 1;

  return (
    <Card title="Pair Performance" meta={`${rows.length} pairs`}>
      {rows.map((r) => (
        <PerfBar
          key={r.p}
          name={
            <>
              {r.p.replace("/USDT", "")}
              <span className="text-text-faintest text-[10px] font-normal">/USDT</span>
            </>
          }
          pnl={r.pnl}
          wr={r.wr}
          n={r.n}
          max={max}
        />
      ))}
    </Card>
  );
}

export function RegimeBreakdown({
  trades,
  status,
}: {
  trades: Trade[];
  status: Status;
}) {
  const by: Record<string, { pnl: number; n: number; w: number }> = {};
  trades.forEach((t) => {
    if (!t.regime || t.pnl_pct == null) return;
    if (!by[t.regime]) by[t.regime] = { pnl: 0, n: 0, w: 0 };
    by[t.regime].pnl += t.pnl_pct;
    by[t.regime].n++;
    if (t.pnl_pct > 0) by[t.regime].w++;
  });
  const rows = Object.entries(by)
    .map(([r, v]) => ({ r, pnl: v.pnl, n: v.n, wr: v.n ? (v.w / v.n) * 100 : 0 }))
    .sort((a, b) => b.pnl - a.pnl);
  const max = Math.max(...rows.map((r) => Math.abs(r.pnl))) || 1;
  const lastRegime = status.last_regime ?? {};
  const liveAssets = Object.keys(lastRegime);

  return (
    <Card title="Regime Breakdown" meta={`${rows.length} regimes`}>
      {liveAssets.length > 0 && (
        <div className="mb-3.5 pb-3 border-b border-border">
          <div className="text-[10px] uppercase text-text-faintest tracking-wider mb-2">
            Live regime
          </div>
          {liveAssets.map((asset) => (
            <div
              key={asset}
              className="flex justify-between text-xs py-1"
            >
              <span className="text-text-dim">{asset.replace("/USDT", "")}</span>
              <span
                className={`text-[10px] px-1.5 py-0.5 rounded whitespace-nowrap ${regimeClass(lastRegime[asset])}`}
              >
                {lastRegime[asset]}
              </span>
            </div>
          ))}
        </div>
      )}
      {rows.length ? (
        rows.map((r) => (
          <PerfBar
            key={r.r}
            name={
              <span className={`text-[10px] px-1.5 py-0.5 rounded ${regimeClass(r.r)}`}>
                {r.r}
              </span>
            }
            pnl={r.pnl}
            wr={r.wr}
            n={r.n}
            max={max}
            badge
          />
        ))
      ) : (
        <Empty>No regime-tagged trades yet</Empty>
      )}
    </Card>
  );
}

// ─── Per-asset strategy ─────────────────────────────────────────────────────

export function AssetConfig({ strategy }: { strategy: Strategy }) {
  const meta = `v${strategy?.version ?? "—"}`;
  const ov = strategy?.per_asset_overrides;

  if (!ov) {
    return (
      <Card title="Per-Asset Strategy" meta={meta}>
        <Empty>No per-asset overrides</Empty>
      </Card>
    );
  }

  const sEntry = strategy.entry ?? {};
  const sExit = strategy.exit ?? {};

  const rows = Object.entries(ov).map(([asset, c]) => {
    const cEntry = c?.entry ?? {};
    const cExit = c?.exit ?? {};
    const paused =
      c?.direction === "none" ||
      (cEntry.confluence_required != null && cEntry.confluence_required >= 20);
    const dir = c?.direction ?? strategy.direction ?? "—";
    const sl = cExit.stop_loss_pct ?? sExit.stop_loss_pct;
    const tp = cExit.take_profit_r ?? sExit.take_profit_r;
    const confL = cEntry.confluence_required ?? sEntry.confluence_required;
    const confS =
      cEntry.short_confluence_required ?? sEntry.short_confluence_required;
    const blocked = c?.blocked_regimes;

    return (
      <div
        key={asset}
        className="py-2.5 border-b border-border/30 last:border-b-0 text-xs"
      >
        <div className="flex justify-between items-center mb-1">
          <span className="font-bold">
            {asset.replace("/USDT", "")}
            <span className="text-text-faint font-normal">/USDT</span>
          </span>
          {paused ? (
            <span className="bg-zinc-700/30 text-zinc-400 text-[9px] px-1.5 py-0.5 rounded font-bold tracking-wider">
              PAUSED
            </span>
          ) : (
            <span
              className={`text-[10px] px-2 py-0.5 rounded font-bold tracking-wider uppercase ${dirClass(dir)}`}
            >
              {dir}
            </span>
          )}
        </div>
        <div className="text-[10px] text-text-faint font-mono">
          {paused
            ? `no entries — ${blocked ? "all regimes blocked" : `confluence ≥ ${cEntry.confluence_required ?? "—"}`}`
            : `SL ${sl ?? "—"}% · TP ${tp ?? "—"}R · confluence ${confL ?? "—"}L/${confS ?? "—"}S`}
        </div>
      </div>
    );
  });

  return (
    <Card title="Per-Asset Strategy" meta={meta}>
      {rows.length ? rows : <Empty>—</Empty>}
    </Card>
  );
}

// ─── Hypotheses (mutation log) ──────────────────────────────────────────────

export function HypothesesLog({ hyps }: { hyps: Hypothesis[] }) {
  const meta =
    hyps.length === 0 ? "0 changes" : `${hyps.length} changes · most recent first`;

  if (!hyps.length) {
    return (
      <Card title={<>Strategy Mutations <span className="text-text-faint font-normal">(reflection log)</span></>} meta={meta} className="mb-5" bodyClass="p-0">
        <Empty>No mutations logged yet</Empty>
      </Card>
    );
  }

  const sorted = [...hyps].sort(
    (a, b) =>
      new Date(b.created_at ?? 0).getTime() -
      new Date(a.created_at ?? 0).getTime(),
  );

  return (
    <Card
      title={
        <>
          Strategy Mutations{" "}
          <span className="text-text-faint font-normal">(reflection log)</span>
        </>
      }
      meta={meta}
      className="mb-5"
      bodyClass="p-0 scroll-body"
    >
      {sorted.map((h, i) => (
        <div
          key={i}
          className="px-3.5 py-3 border-b border-border/30 last:border-b-0 text-xs"
        >
          <div className="flex justify-between gap-2.5 mb-1 items-baseline">
            <span className="font-mono text-[11px] text-blue font-semibold">
              {h.variable_changed ?? "?"}
            </span>
            <span
              className="text-[10px] text-text-faintest whitespace-nowrap"
              title={h.created_at ?? ""}
            >
              {fmtAge(h.created_at)}{" "}
              <span className="text-text-faintest font-mono">
                v{h.strategy_version_from ?? "?"}→v{h.strategy_version_to ?? "?"}
              </span>
            </span>
          </div>
          <div className="text-[11px] text-text-dim font-mono mb-1">
            <span className="text-red line-through decoration-red/40">
              {h.old_value || "∅"}
            </span>
            <span className="text-text-faintest mx-1.5">→</span>
            <span className="text-green">{h.new_value || "∅"}</span>
            <span className="text-text-faint text-[10px] ml-1">
              [{h.mode || h.regime_at_reflection || "—"}]
            </span>
          </div>
          {h.reasoning && (
            <div className="text-[11px] text-text-faint italic leading-relaxed">
              &ldquo;{h.reasoning}&rdquo;
            </div>
          )}
        </div>
      ))}
    </Card>
  );
}

// ─── Misc ───────────────────────────────────────────────────────────────────

export function Empty({ children }: { children: React.ReactNode }) {
  return (
    <div className="text-center py-7 text-text-faintest text-[13px]">{children}</div>
  );
}
