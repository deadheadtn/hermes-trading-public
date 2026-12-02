"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Header from "@/components/Header";
import StatsGrid from "@/components/StatsGrid";
import EquityChart from "@/components/EquityChart";
import {
  Card,
  GoalProgress,
  PairTabs,
  PairPerf,
  RegimeBreakdown,
  AssetConfig,
  HypothesesLog,
} from "@/components/Cards";
import { LiveOrders, OpenPositions, TradeHistory } from "@/components/Tables";
import { StrategyLab } from "@/components/StrategyLab";
import {
  REFRESH_MS,
  fetchSnapshot,
  getApiHost,
  getApiKey,
  setApiKey,
  type DashboardSnapshot,
} from "@/lib/api";
import { fmtAge, fmtDate } from "@/lib/format";

const REFRESH_SEC = Math.round(REFRESH_MS / 1000);

export default function Page() {
  const [snapshot, setSnapshot] = useState<DashboardSnapshot | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [fetchFailed, setFetchFailed] = useState(false);
  const [needsAuth, setNeedsAuth] = useState(false);
  const [keyDraft, setKeyDraft] = useState("");
  const [activePair, setActivePair] = useState<string>("ALL");
  const [countdownSec, setCountdownSec] = useState<number>(REFRESH_SEC);
  const [lastFetch, setLastFetch] = useState<Date | null>(null);
  const [apiHost, setApiHostState] = useState<string>("");

  const refresh = useCallback(async () => {
    const host = getApiHost();
    const key = getApiKey();
    setApiHostState(host);
    try {
      const snap = await fetchSnapshot(host, key);
      setSnapshot(snap);
      setErrors(snap.errors);
      setNeedsAuth(snap.needsAuth);
      setFetchFailed(false);
    } catch (e) {
      setErrors([e instanceof Error ? e.message : String(e)]);
      setFetchFailed(true);
    } finally {
      setLastFetch(new Date());
      setCountdownSec(REFRESH_SEC);
    }
  }, []);

  // Initial fetch + auto refresh every REFRESH_MS.
  useEffect(() => {
    void refresh();
    const id = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void refresh();
    }, REFRESH_MS);
    return () => clearInterval(id);
  }, [refresh]);

  // 1s countdown ticker.
  useEffect(() => {
    const id = setInterval(() => {
      setCountdownSec((s) => (s > 0 ? s - 1 : 0));
    }, 1000);
    return () => clearInterval(id);
  }, []);

  const submitKey = useCallback(
    (e: React.FormEvent) => {
      e.preventDefault();
      const k = keyDraft.trim();
      if (!k) return;
      setApiKey(k);
      setKeyDraft("");
      void refresh();
    },
    [keyDraft, refresh],
  );

  const clearKey = useCallback(() => {
    setApiKey("");
    void refresh();
  }, [refresh]);

  const trades = snapshot?.trades ?? [];
  const status = snapshot?.status ?? {};
  const score = snapshot?.score ?? {};
  const strategy = snapshot?.strategy ?? {};
  const hyps = snapshot?.hypotheses ?? [];
  const orders = snapshot?.orders ?? [];

  const filteredTrades = useMemo(
    () =>
      activePair === "ALL"
        ? trades
        : trades.filter((t) => t.asset === activePair),
    [trades, activePair],
  );

  // Heartbeat freshness → header status pill.
  const heartbeatAgeSec = (() => {
    if (!status.last_heartbeat_at) return Infinity;
    const t = Date.parse(status.last_heartbeat_at);
    if (isNaN(t)) return Infinity;
    return (Date.now() - t) / 1000;
  })();

  const headerStatus: "ok" | "stale" | "error" =
    fetchFailed || needsAuth
      ? "error"
      : !snapshot || heartbeatAgeSec > 300
        ? "stale"
        : "ok";

  const mode = String(status.mode ?? "PAPER");
  const isLive = mode.toUpperCase() === "LIVE";

  return (
    <>
      <Header
        mode={mode}
        isLive={isLive}
        status={headerStatus}
        iteration={status.iteration}
        countdownSec={countdownSec}
        onRefresh={() => void refresh()}
      />

      <main className="px-7 py-6 max-w-[1600px] mx-auto flex flex-col gap-6">
        {needsAuth && (
          <div className="rounded-xl border border-yellow/40 bg-yellow/10 px-4 py-4 text-sm flex flex-col gap-3">
            <div>
              <div className="font-semibold text-yellow">
                API key required
              </div>
              <div className="text-text-dim text-xs mt-1">
                The Hermes worker is enforcing{" "}
                <code className="text-text">HERMES_READ_KEY</code>. Paste your
                read key below (sent as <code>X-Api-Key</code> header, stored in
                your browser&rsquo;s localStorage only).
              </div>
            </div>
            <form
              onSubmit={submitKey}
              className="flex items-center gap-2 flex-wrap"
            >
              <input
                type="password"
                autoComplete="off"
                placeholder="hermes-read-key"
                value={keyDraft}
                onChange={(e) => setKeyDraft(e.target.value)}
                className="flex-1 min-w-[260px] bg-panel-2 border border-border-strong rounded-md px-3 py-1.5 text-sm text-text placeholder:text-text-faint focus:outline-none focus:border-accent"
              />
              <button
                type="submit"
                className="rounded-md border border-accent/40 bg-accent/10 px-3 py-1.5 text-xs text-accent hover:bg-accent/20 transition-colors"
              >
                Save key &amp; retry
              </button>
              <button
                type="button"
                onClick={clearKey}
                className="rounded-md border border-border-strong px-3 py-1.5 text-xs text-text-dim hover:text-text transition-colors"
              >
                Clear
              </button>
            </form>
          </div>
        )}

        {!needsAuth && errors.length > 0 && (
          <div className="rounded-xl border border-red/40 bg-red/10 px-4 py-3 text-sm text-text flex items-center justify-between gap-3 flex-wrap">
            <div>
              <span className="font-semibold text-red">
                {fetchFailed ? "Failed to reach API" : "Partial data"}
              </span>
              <span className="text-text-dim">
                {" · "}
                {errors.slice(0, 3).join(" · ")}
                {errors.length > 3 ? ` · +${errors.length - 3} more` : ""}
              </span>
            </div>
            <button
              onClick={() => void refresh()}
              className="rounded-md border border-red/40 px-3 py-1 text-xs text-red hover:bg-red/20 transition-colors"
            >
              Retry
            </button>
          </div>
        )}

        <StatsGrid trades={filteredTrades} status={status} score={score} />

        <div className="grid gap-6 lg:grid-cols-[2fr_1fr]">
          <Card title="Equity curve" meta={activePair}>
            <EquityChart trades={trades} activePair={activePair} />
          </Card>
          <Card title="Goal progress">
            <GoalProgress trades={trades} score={score} status={status} />
          </Card>
        </div>

        <Card title="Per-pair filter">
          <PairTabs
            trades={trades}
            active={activePair}
            onSelect={setActivePair}
          />
        </Card>

        <div className="grid gap-6 lg:grid-cols-2">
          <Card title="Pair performance">
            <PairPerf trades={trades} />
          </Card>
          <Card title="Regime breakdown" meta={activePair}>
            <RegimeBreakdown trades={filteredTrades} status={status} />
          </Card>
        </div>

        <Card title="Open positions">
          <OpenPositions trades={trades} />
        </Card>

        <LiveOrders orders={orders} />

        <Card title="Trade history" meta={activePair}>
          <TradeHistory trades={trades} activePair={activePair} />
        </Card>

        <StrategyLab />

        <div className="grid gap-6 lg:grid-cols-2">
          <Card title="Asset configuration">
            <AssetConfig strategy={strategy} />
          </Card>
          <Card title="Mutation log" meta="Hypotheses">
            <HypothesesLog hyps={hyps} />
          </Card>
        </div>

        <footer className="mt-2 mb-8 text-xs text-text-faint flex flex-wrap items-center gap-2 justify-between">
          <div>
            Updated {lastFetch ? fmtDate(lastFetch.toISOString()) : "—"} · last
            heartbeat {fmtAge(status.last_heartbeat_at)} · strategy{" "}
            <span className="text-text-dim">
              {status.strategy_version ?? strategy.version ?? "—"}
            </span>
          </div>
          <div className="flex items-center gap-3">
            {apiHost && (
              <a
                className="text-text-faint hover:text-accent transition-colors"
                href={apiHost}
                target="_blank"
                rel="noreferrer"
              >
                API ↗
              </a>
            )}
            <a
              className="text-text-faint hover:text-accent transition-colors"
              href="https://github.com/deadheadtn/hermes-trading-public"
              target="_blank"
              rel="noreferrer"
            >
              Repo ↗
            </a>
          </div>
        </footer>
      </main>
    </>
  );
}
