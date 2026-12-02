"use client";

/**
 * StrategyLab — backtest, optimise, and deploy trading strategies from the dashboard.
 *
 * Backtest tab  : runs a single strategy over historical data with realistic fees /
 *                 slippage / execution delay, shows equity curve + trade metrics.
 * Optimise tab  : grid-searches SL % and TP R to find the best param combo.
 * Deploy button : pushes the selected strategy or optimised params to the live worker.
 */

import { useEffect, useRef, useState } from "react";
import {
  Chart,
  LineController,
  LineElement,
  PointElement,
  LinearScale,
  CategoryScale,
  Filler,
  Tooltip,
  type ChartConfiguration,
} from "chart.js";
import { Card, Empty } from "./Cards";
import { pnlCls, pnlSgn, fmtDate } from "@/lib/format";
import type {
  BacktestMetrics,
  BacktestResult,
  EquityPoint,
  OptimResult,
} from "@/lib/types";

Chart.register(
  LineController, LineElement, PointElement,
  LinearScale, CategoryScale, Filler, Tooltip,
);

// ─── Constants ───────────────────────────────────────────────────────────────

const TEMPLATES: Record<string, string> = {
  current:          "Current live strategy",
  // ── Original ───────────────────────────────────────────────────────────
  momentum_macd:    "Momentum MACD",
  mean_reversion:   "Mean Reversion",
  trend_breakout:   "Trend Breakout",
  scalp_rsi:        "RSI Scalp",
  // ── New indicator templates ───────────────────────────────────────────
  ema_adx_trend:    "EMA + ADX Trend",
  stoch_keltner:    "Stoch + Keltner Reversion",
  vwap_psar:        "VWAP + PSAR Momentum",
  cci_bbands:       "CCI + BBands",
  multi_confirm:    "Multi-Confirm (5 families)",
  full_ensemble:    "Full Ensemble (all on)",
};

const TEMPLATE_DESCRIPTIONS: Record<string, string> = {
  current:          "Runs the current strategy.yaml exactly as the live worker sees it.",
  momentum_macd:    "MACD + SuperTrend. Best in sustained trending markets.",
  mean_reversion:   "RSI + Bollinger Bands + SuperTrend filter. Ranging markets.",
  trend_breakout:   "Structure breakout + Volume spike. High-volatility markets.",
  scalp_rsi:        "RSI extremes + volume. Tight stops, high frequency.",
  ema_adx_trend:    "EMA trend alignment gated by ADX strength (>25). Low-noise trend entries.",
  stoch_keltner:    "Stochastic oversold/overbought + Keltner Channel. Oscillating markets.",
  vwap_psar:        "VWAP crossover + Parabolic SAR. Volume-anchored trend entries.",
  cci_bbands:       "CCI extreme + price outside BBands. Double mean-reversion confirmation.",
  multi_confirm:    "SuperTrend + MACD + ADX + EMA + PSAR. Needs 3 families — very selective.",
  full_ensemble:    "All 13 indicators on, confluence ≥ 3. Run the optimiser on this one.",
};

const ASSETS = [
  "BTC/USDC", "ETH/USDC", "BNB/USDC", "DOGE/USDC",
  "SOL/USDC", "BTC/USDT", "ETH/USDT",
];

const OPT_PARAM_PRESETS: Record<string, Record<string, number[]>> = {
  "SL × TP (default)": {
    "exit.stop_loss_pct": [1.0, 1.5, 2.0, 2.5, 3.0],
    "exit.take_profit_r": [1.5, 2.0, 2.5],
  },
  "SL × TP × Confluence": {
    "exit.stop_loss_pct": [1.0, 1.5, 2.0, 2.5],
    "exit.take_profit_r": [1.5, 2.0, 2.5],
    "entry.confluence_required": [1, 2, 3],
  },
  "ADX threshold sweep": {
    "entry.signals.adx.threshold": [15, 20, 25, 30, 35],
    "exit.stop_loss_pct": [1.5, 2.0, 2.5],
  },
  "EMA periods": {
    "entry.signals.ema_cross.fast": [5, 9, 12],
    "entry.signals.ema_cross.slow": [21, 26, 50],
    "exit.take_profit_r": [1.5, 2.0, 2.5],
  },
  "Keltner mult sweep": {
    "entry.signals.keltner.atr_mult": [1.0, 1.5, 2.0, 2.5],
    "exit.stop_loss_pct": [1.0, 1.5, 2.0, 2.5],
  },
  "CCI levels sweep": {
    "entry.signals.cci.overbought": [80, 100, 120],
    "entry.signals.cci.oversold":   [-120, -100, -80],
    "exit.take_profit_r": [1.5, 2.0, 2.5],
  },
  "Wide grid (exit only)": {
    "exit.stop_loss_pct": [0.8, 1.0, 1.5, 2.0, 2.5, 3.0],
    "exit.take_profit_r": [1.0, 1.5, 2.0, 2.5, 3.0],
  },
};

// ─── Mini equity chart ────────────────────────────────────────────────────────

function MiniEquityChart({ curve }: { curve: EquityPoint[] }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const chart = useRef<Chart | null>(null);

  useEffect(() => {
    if (!ref.current || !curve.length) return;
    chart.current?.destroy();

    const labels = curve.map((p) => fmtDate(p.ts));
    const data   = curve.map((p) => +(p.equity * 100 - 100).toFixed(3));
    const last   = data[data.length - 1] ?? 0;
    const color  = last >= 0 ? "#22c55e" : "#ef4444";

    const cfg: ChartConfiguration<"line"> = {
      type: "line",
      data: {
        labels,
        datasets: [{
          data,
          borderColor: color,
          borderWidth: 1.5,
          pointRadius: 0,
          fill: true,
          backgroundColor: (ctx) => {
            const g = ctx.chart.ctx.createLinearGradient(0, 0, 0, 200);
            g.addColorStop(0, last >= 0 ? "rgba(34,197,94,.15)" : "rgba(239,68,68,.15)");
            g.addColorStop(1, "rgba(0,0,0,0)");
            return g;
          },
          tension: 0.3,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: "#12151d",
            borderColor: "#1e2330",
            borderWidth: 1,
            titleColor: "#94a3b8",
            bodyColor: "#e2e8f0",
            callbacks: { label: (c) => " " + pnlSgn(Number(c.raw), 2) },
          },
        },
        scales: {
          x: { display: false },
          y: {
            grid: { color: "#1e233033" },
            ticks: { color: "#475569", font: { size: 9 }, callback: (v) => pnlSgn(Number(v), 1) },
          },
        },
      },
    };
    chart.current = new Chart(ref.current, cfg);
    return () => { chart.current?.destroy(); chart.current = null; };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(curve.map((p) => [p.ts, p.equity]))]);

  if (!curve.length) return <Empty>No equity data</Empty>;
  return <div className="h-[180px] relative"><canvas ref={ref} /></div>;
}

// ─── Metrics summary row ──────────────────────────────────────────────────────

function MetricsBand({ m }: { m: BacktestMetrics }) {
  const stats: [string, string, string][] = [
    ["Trades",    String(m.total_trades), "text-text"],
    ["Win rate",  m.win_rate.toFixed(1) + "%", m.win_rate >= 50 ? "text-green" : "text-red"],
    ["Return",    pnlSgn(m.total_return_pct, 2), m.total_return_pct >= 0 ? "text-green" : "text-red"],
    ["Drawdown",  "-" + m.max_drawdown_pct.toFixed(1) + "%", "text-red"],
    ["Sharpe",    m.sharpe.toFixed(2), m.sharpe >= 1 ? "text-green" : "text-yellow"],
    ["Equity",    "×" + m.final_equity.toFixed(3), m.final_equity >= 1 ? "text-green" : "text-red"],
    ["Score",     m.composite_score.toFixed(3), m.composite_score >= 0 ? "text-accent" : "text-red"],
  ];
  return (
    <div className="grid grid-cols-4 gap-2 sm:grid-cols-7">
      {stats.map(([label, val, cls]) => (
        <div key={label} className="bg-panel-2 rounded-lg px-3 py-2 flex flex-col gap-0.5">
          <span className="text-[10px] text-text-faint">{label}</span>
          <span className={`text-[13px] font-semibold font-mono ${cls}`}>{val}</span>
        </div>
      ))}
    </div>
  );
}

// ─── Main component ───────────────────────────────────────────────────────────

type LabMode = "backtest" | "optimize";
type LoadState = "idle" | "loading" | "done" | "error";

export function StrategyLab() {
  // ── Config controls ─────────────────────────────────────────────────────────
  const [template,    setTemplate]    = useState("momentum_macd");
  const [asset,       setAsset]       = useState("BTC/USDC");
  const [days,        setDays]        = useState(90);
  const [feePct,      setFeePct]      = useState(0.1);
  const [slipPct,     setSlipPct]     = useState(0.05);
  const [execDelay,   setExecDelay]   = useState(1);
  const [spikeFilter, setSpikeFilter] = useState(0.0);
  const [optPreset,   setOptPreset]   = useState("SL × TP (default)");

  // ── UI state ─────────────────────────────────────────────────────────────────
  const [mode,       setMode]       = useState<LabMode>("backtest");
  const [loadState,  setLoadState]  = useState<LoadState>("idle");
  const [btResult,   setBtResult]   = useState<BacktestResult | null>(null);
  const [optResults, setOptResults] = useState<OptimResult[] | null>(null);
  const [errorMsg,   setErrorMsg]   = useState<string | null>(null);
  const [deploying,  setDeploying]  = useState(false);
  const [deployMsg,  setDeployMsg]  = useState<string | null>(null);
  const [showTrades, setShowTrades] = useState(false);

  const isLoading = loadState === "loading";

  // ── Backtest run ─────────────────────────────────────────────────────────────
  async function handleBacktest() {
    setMode("backtest");
    setLoadState("loading");
    setErrorMsg(null);
    setBtResult(null);
    setDeployMsg(null);
    try {
      const res = await fetch("/api/hermes/backtest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          asset,
          exchange: "binance",
          strategy_template: template === "current" ? null : template,
          days,
          fee_pct:         feePct,
          slippage_pct:    slipPct,
          exec_delay_bars: execDelay,
          spike_filter_pct: spikeFilter,
        }),
      });
      const data = await res.json() as BacktestResult & { detail?: string };
      if (!res.ok) throw new Error(data.detail ?? `HTTP ${res.status}`);
      if (data.error) throw new Error(data.error);
      setBtResult(data);
      setLoadState("done");
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : String(e));
      setLoadState("error");
    }
  }

  // ── Optimise run ─────────────────────────────────────────────────────────────
  async function handleOptimize() {
    setMode("optimize");
    setLoadState("loading");
    setErrorMsg(null);
    setOptResults(null);
    setDeployMsg(null);
    try {
      const paramGrid = OPT_PARAM_PRESETS[optPreset] ?? OPT_PARAM_PRESETS["SL × TP (default)"];
      const res = await fetch("/api/hermes/backtest/optimize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          asset,
          exchange: "binance",
          strategy_template: template === "current" ? null : template,
          days: Math.min(days, 60),
          fee_pct:         feePct,
          slippage_pct:    slipPct,
          exec_delay_bars: execDelay,
          param_grid:      paramGrid,
          max_combos:      25,
        }),
      });
      const data = await res.json() as { results: OptimResult[]; detail?: string };
      if (!res.ok) throw new Error(data.detail ?? `HTTP ${res.status}`);
      setOptResults(data.results);
      setLoadState("done");
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : String(e));
      setLoadState("error");
    }
  }

  // ── Deploy ────────────────────────────────────────────────────────────────────
  async function handleDeploy(patches?: Record<string, number>) {
    if (!confirm(
      patches
        ? `Apply optimised params to live strategy? (effect in ≤60 s)`
        : `Deploy "${TEMPLATES[template]}" strategy to live worker? (effect in ≤60 s)`
    )) return;

    setDeploying(true);
    setDeployMsg(null);
    try {
      const body: Record<string, unknown> = {
        label: "backtest_deploy",
        reasoning: `Deployed from Strategy Lab: ${TEMPLATES[template]} on ${asset} (${days}d)`,
      };
      if (patches) {
        body.patches = patches;
      } else {
        body.template = template === "current" ? null : template;
        if (!body.template) {
          // "current" mode — no-op deploy (already running)
          setDeployMsg("Already running the current live strategy.");
          return;
        }
      }
      const res = await fetch("/api/hermes/strategy/deploy", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json() as { strategy_version?: string; detail?: string };
      if (!res.ok) throw new Error(data.detail ?? `HTTP ${res.status}`);
      setDeployMsg(`Deployed → strategy v${data.strategy_version ?? "?"} (live in ≤60 s)`);
    } catch (e) {
      setDeployMsg(`Deploy failed: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setDeploying(false);
    }
  }

  // ─── Render ──────────────────────────────────────────────────────────────────

  return (
    <Card title="Strategy Lab" meta="Backtest · Optimise · Deploy">
      <div className="p-[18px] flex flex-col gap-5">

        {/* ── Controls grid ───────────────────────────────────────────────── */}
        <div className="flex flex-col gap-3">

          {/* Row 1 — strategy + pair + days */}
          <div className="flex flex-wrap gap-3">
            <div className="flex flex-col gap-1.5 flex-1 min-w-[160px]">
              <span className="text-[11px] text-text-faint font-medium">Strategy</span>
              <select
                value={template}
                onChange={(e) => setTemplate(e.target.value)}
                className="bg-panel-2 border border-border-strong rounded-md px-3 py-1.5 text-sm text-text focus:outline-none focus:border-accent"
              >
                {Object.entries(TEMPLATES).map(([k, name]) => (
                  <option key={k} value={k}>{name}</option>
                ))}
              </select>
              <span className="text-[10px] text-text-faintest leading-tight">
                {TEMPLATE_DESCRIPTIONS[template]}
              </span>
            </div>

            <div className="flex flex-col gap-1.5 flex-1 min-w-[120px]">
              <span className="text-[11px] text-text-faint font-medium">Pair</span>
              <select
                value={asset}
                onChange={(e) => setAsset(e.target.value)}
                className="bg-panel-2 border border-border-strong rounded-md px-3 py-1.5 text-sm text-text focus:outline-none focus:border-accent"
              >
                {ASSETS.map((a) => <option key={a} value={a}>{a}</option>)}
              </select>
            </div>

            <div className="flex flex-col gap-1.5">
              <span className="text-[11px] text-text-faint font-medium">Days</span>
              <input
                type="number" min={14} max={365} value={days}
                onChange={(e) => setDays(Number(e.target.value))}
                className="w-20 bg-panel-2 border border-border-strong rounded-md px-3 py-1.5 text-sm text-text focus:outline-none focus:border-accent"
              />
            </div>
          </div>

          {/* Row 2 — realistic execution params */}
          <div className="flex flex-wrap gap-3 items-end">
            <NumInput label="Fee %" value={feePct}  step={0.01} min={0} max={1}   onChange={setFeePct} />
            <NumInput label="Slip %" value={slipPct} step={0.01} min={0} max={1}   onChange={setSlipPct} />
            <NumInput label="Exec delay (bars)" value={execDelay} step={1} min={0} max={10} onChange={setExecDelay} />
            <NumInput label="Spike filter %" value={spikeFilter} step={0.5} min={0} max={20} onChange={setSpikeFilter}
              tip="Skip entries on candles where (High−Low)/Close exceeds this %"
            />

            {/* Optimise preset selector */}
            <div className="flex flex-col gap-1.5 flex-1 min-w-[160px]">
              <span className="text-[11px] text-text-faint font-medium">Param grid (optimise)</span>
              <select
                value={optPreset}
                onChange={(e) => setOptPreset(e.target.value)}
                className="bg-panel-2 border border-border-strong rounded-md px-3 py-1.5 text-sm text-text focus:outline-none focus:border-accent"
              >
                {Object.keys(OPT_PARAM_PRESETS).map((k) => (
                  <option key={k} value={k}>{k}</option>
                ))}
              </select>
            </div>
          </div>

          {/* Row 3 — action buttons */}
          <div className="flex gap-3 flex-wrap items-center">
            <button
              onClick={handleBacktest}
              disabled={isLoading}
              className="rounded-md border border-accent/40 bg-accent/10 px-4 py-2 text-sm text-accent hover:bg-accent/20 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
            >
              {isLoading && mode === "backtest" ? "Running…" : "▶ Run Backtest"}
            </button>
            <button
              onClick={handleOptimize}
              disabled={isLoading}
              className="rounded-md border border-yellow/40 bg-yellow/10 px-4 py-2 text-sm text-yellow hover:bg-yellow/20 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
            >
              {isLoading && mode === "optimize" ? "Optimising…" : "⚡ Optimise Params"}
            </button>

            {isLoading && (
              <span className="text-xs text-text-dim animate-pulse">
                {mode === "backtest"
                  ? "Fetching data & running backtest… (~15–30 s)"
                  : "Testing parameter combos… (~60–120 s)"}
              </span>
            )}
          </div>

          {loadState === "error" && errorMsg && (
            <div className="rounded-md bg-red/10 border border-red/30 px-3 py-2 text-sm text-red">
              {errorMsg}
            </div>
          )}
        </div>

        {/* ── Backtest results ─────────────────────────────────────────────── */}
        {loadState === "done" && mode === "backtest" && btResult && (
          <div className="border-t border-border pt-5 flex flex-col gap-4">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <span className="text-xs font-semibold text-text-dim uppercase tracking-wide">
                Backtest results · {asset} · {days}d
              </span>
              <div className="flex gap-2 items-center flex-wrap">
                {deployMsg && (
                  <span className={`text-xs ${deployMsg.startsWith("Deploy failed") ? "text-red" : "text-green"}`}>
                    {deployMsg}
                  </span>
                )}
                <button
                  onClick={() => void handleDeploy()}
                  disabled={deploying || template === "current"}
                  className="rounded-md border border-green/40 bg-green/10 px-3 py-1.5 text-xs text-green hover:bg-green/20 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  {deploying ? "Deploying…" : "🚀 Deploy to live"}
                </button>
              </div>
            </div>

            <MetricsBand m={btResult.metrics} />
            <MiniEquityChart curve={btResult.equity_curve} />

            {/* Exit reason breakdown */}
            {Object.keys(btResult.metrics.exit_reasons).length > 0 && (
              <div className="flex flex-wrap gap-2">
                {Object.entries(btResult.metrics.exit_reasons).map(([r, n]) => (
                  <span key={r}
                    className="text-[11px] bg-panel-2 border border-border-strong rounded px-2 py-0.5 text-text-dim">
                    {r}: <span className="text-text font-medium">{n}</span>
                  </span>
                ))}
              </div>
            )}

            {/* Trade list toggle */}
            {btResult.trades.length > 0 && (
              <div>
                <button
                  onClick={() => setShowTrades((v) => !v)}
                  className="text-[11px] text-accent hover:underline"
                >
                  {showTrades ? "▲ Hide" : "▼ Show"} {btResult.trades.length} trades
                </button>
                {showTrades && (
                  <div className="mt-2 overflow-x-auto">
                    <table className="w-full text-xs">
                      <thead>
                        <tr className="text-text-faint border-b border-border">
                          {["Date", "Dir", "Entry", "Exit", "PnL%", "Reason"].map((h) => (
                            <th key={h} className="text-left pb-2 pr-3 font-medium">{h}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {btResult.trades.slice(-50).map((t, i) => (
                          <tr key={i} className="border-b border-border/40">
                            <td className="py-1 pr-3 text-text-dim">{fmtDate(t.closed_at)}</td>
                            <td className={`py-1 pr-3 font-medium ${t.direction === "long" ? "text-green" : "text-red"}`}>
                              {t.direction}
                            </td>
                            <td className="py-1 pr-3 text-text font-mono">{fmtPrice(t.entry_price)}</td>
                            <td className="py-1 pr-3 text-text font-mono">{fmtPrice(t.exit_price)}</td>
                            <td className={`py-1 pr-3 font-mono font-semibold ${pnlCls(t.pnl_pct ?? 0)}`}>
                              {pnlSgn(t.pnl_pct ?? 0, 2)}
                            </td>
                            <td className="py-1 text-text-dim">{t.exit_reason}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    {btResult.trades.length > 50 && (
                      <div className="text-[10px] text-text-faint mt-1">
                        Showing last 50 of {btResult.trades.length} trades
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* ── Optimise results ─────────────────────────────────────────────── */}
        {loadState === "done" && mode === "optimize" && optResults && (
          <div className="border-t border-border pt-5 flex flex-col gap-3">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <span className="text-xs font-semibold text-text-dim uppercase tracking-wide">
                Optimisation results · {asset} · top {Math.min(optResults.length, 10)} combos
              </span>
              {deployMsg && (
                <span className={`text-xs ${deployMsg.startsWith("Deploy failed") ? "text-red" : "text-green"}`}>
                  {deployMsg}
                </span>
              )}
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-text-faint border-b border-border text-right">
                    <th className="text-left pb-2 pr-4 font-medium">#</th>
                    {/* param columns */}
                    {Object.keys(optResults[0]?.params ?? {}).map((k) => (
                      <th key={k} className="pb-2 pr-4 font-medium text-right">
                        {k.replace("exit.", "")}
                      </th>
                    ))}
                    <th className="pb-2 pr-4 font-medium">Return</th>
                    <th className="pb-2 pr-4 font-medium">Win%</th>
                    <th className="pb-2 pr-4 font-medium">Sharpe</th>
                    <th className="pb-2 pr-4 font-medium">DD%</th>
                    <th className="pb-2 pr-4 font-medium">Score</th>
                    <th className="pb-2 font-medium"></th>
                  </tr>
                </thead>
                <tbody>
                  {optResults.slice(0, 10).map((r, idx) => {
                    const m = r.metrics;
                    const isTop = idx === 0;
                    return (
                      <tr
                        key={idx}
                        className={`border-b border-border/40 hover:bg-panel-2 transition-colors ${isTop ? "bg-accent/5" : ""}`}
                      >
                        <td className={`py-1.5 pr-4 font-medium ${isTop ? "text-accent" : "text-text-faint"}`}>
                          {idx + 1}
                        </td>
                        {Object.values(r.params).map((v, pi) => (
                          <td key={pi} className="py-1.5 pr-4 text-right text-text font-mono">
                            {typeof v === "number" ? v.toFixed(2) : v}
                          </td>
                        ))}
                        <td className={`py-1.5 pr-4 text-right font-mono ${m.total_return_pct >= 0 ? "text-green" : "text-red"}`}>
                          {pnlSgn(m.total_return_pct, 1)}
                        </td>
                        <td className={`py-1.5 pr-4 text-right font-mono ${m.win_rate >= 50 ? "text-green" : "text-red"}`}>
                          {m.win_rate.toFixed(0)}%
                        </td>
                        <td className={`py-1.5 pr-4 text-right font-mono ${m.sharpe >= 1 ? "text-green" : "text-yellow"}`}>
                          {m.sharpe.toFixed(2)}
                        </td>
                        <td className="py-1.5 pr-4 text-right font-mono text-red">
                          {m.max_drawdown_pct.toFixed(1)}%
                        </td>
                        <td className={`py-1.5 pr-4 text-right font-mono font-semibold ${m.composite_score >= 0 ? "text-accent" : "text-red"}`}>
                          {m.composite_score.toFixed(3)}
                        </td>
                        <td className="py-1.5 text-right">
                          {isTop && (
                            <button
                              onClick={() => void handleDeploy(r.params)}
                              disabled={deploying}
                              className="text-[10px] border border-green/30 rounded px-2 py-0.5 text-green hover:bg-green/10 transition-colors disabled:opacity-40"
                            >
                              {deploying ? "…" : "Deploy"}
                            </button>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div className="text-[10px] text-text-faintest">
              Score = composite of return / drawdown / Sharpe vs. goal. Higher is better. Sorted descending.
            </div>
          </div>
        )}
      </div>
    </Card>
  );
}

// ─── Small helpers ─────────────────────────────────────────────────────────────

function NumInput({
  label, value, step, min, max, onChange, tip,
}: {
  label: string; value: number; step: number; min: number; max: number;
  onChange: (v: number) => void; tip?: string;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <span
        className="text-[11px] text-text-faint font-medium"
        {...(tip ? { "data-tip": tip } : {})}
      >
        {label}
      </span>
      <input
        type="number" min={min} max={max} step={step} value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="w-20 bg-panel-2 border border-border-strong rounded-md px-3 py-1.5 text-sm text-text focus:outline-none focus:border-accent"
      />
    </div>
  );
}

function fmtPrice(v: number | null | undefined): string {
  if (v == null) return "—";
  if (v > 1000) return v.toLocaleString(undefined, { maximumFractionDigits: 2 });
  if (v > 1)    return v.toFixed(4);
  return v.toFixed(6);
}
