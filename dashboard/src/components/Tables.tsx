"use client";

import { useState } from "react";
import { Card, Empty } from "./Cards";
import { fmtAge, fmtDate, fmtDuration, fmtPrice, pnlCls, pnlSgn } from "@/lib/format";
import {
  dirClass,
  orderEventMetaFor,
  reasonClass,
  regimeClass,
} from "@/lib/styles";
import type { LiveOrder, Trade } from "@/lib/types";

// ─── Open positions ─────────────────────────────────────────────────────────

export function OpenPositions({ trades }: { trades: Trade[] }) {
  const open = trades.filter((t) => !t.closed_at);

  return (
    <Card
      title="Open Positions"
      meta={`${open.length} open`}
      className="mb-5"
      bodyClass="p-0"
    >
      {!open.length ? (
        <Empty>No open positions right now</Empty>
      ) : (
        <div className="table-wrap">
          <table className="w-full border-collapse text-xs">
            <thead>
              <tr>
                {["Pair", "Dir", "Entry", "Stop Loss", "Take Profit", "R-multiple", "Signal", "Regime", "Age"].map(
                  (h) => (
                    <th
                      key={h}
                      className="text-left px-3 py-2 text-text-faintest text-[10px] uppercase tracking-wider border-b border-border whitespace-nowrap"
                    >
                      {h}
                    </th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {open.map((t, i) => {
                let rMult: string = "—";
                if (t.entry_price && t.stop_loss && t.take_profit) {
                  const risk = Math.abs(t.entry_price - t.stop_loss);
                  const reward = Math.abs(t.take_profit - t.entry_price);
                  if (risk > 0) rMult = (reward / risk).toFixed(2) + "R";
                }
                return (
                  <tr
                    key={i}
                    className="border-b border-border/30 hover:bg-white/5 transition-colors"
                  >
                    <td className="px-3 py-2.5 font-semibold whitespace-nowrap">{t.asset}</td>
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      <span className={`text-[10px] px-2 py-0.5 rounded font-bold tracking-wider ${dirClass(t.direction)}`}>
                        {t.direction.toUpperCase()}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap">{fmtPrice(t.entry_price, t.asset)}</td>
                    <td className="px-3 py-2.5 whitespace-nowrap text-red">{fmtPrice(t.stop_loss, t.asset)}</td>
                    <td className="px-3 py-2.5 whitespace-nowrap text-green">{fmtPrice(t.take_profit, t.asset)}</td>
                    <td className="px-3 py-2.5 whitespace-nowrap text-text-faint">{rMult}</td>
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      <span className="text-[10px] bg-[#1a2340] border border-accent/20 text-blue px-1.5 py-0.5 rounded">
                        {t.signal_summary || "—"}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      <span className={`text-[10px] px-1.5 py-0.5 rounded ${regimeClass(t.regime)}`}>
                        {t.regime || "—"}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap text-text-faint text-[11px]">
                      {fmtAge(t.created_at)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

// ─── Trade history (sortable) ───────────────────────────────────────────────

type SortDir = "asc" | "desc";

const COLS: { key: string; label: string }[] = [
  { key: "asset", label: "Pair" },
  { key: "direction", label: "Dir" },
  { key: "entry_price", label: "Entry" },
  { key: "exit_price", label: "Exit" },
  { key: "stop_loss", label: "SL" },
  { key: "take_profit", label: "TP" },
  { key: "pnl_pct", label: "PnL%" },
  { key: "duration", label: "Duration" },
  { key: "exit_reason", label: "Reason" },
  { key: "signal_summary", label: "Signal" },
  { key: "regime", label: "Regime" },
  { key: "created_at", label: "Opened" },
  { key: "closed_at", label: "Closed" },
];

function sortTrades(trades: Trade[], key: string, dir: SortDir): Trade[] {
  const copy = [...trades];
  copy.sort((a, b) => {
    let av: unknown;
    let bv: unknown;
    if (key === "duration") {
      av = new Date(a.closed_at ?? 0).getTime() - new Date(a.created_at ?? 0).getTime();
      bv = new Date(b.closed_at ?? 0).getTime() - new Date(b.created_at ?? 0).getTime();
    } else {
      av = (a as unknown as Record<string, unknown>)[key];
      bv = (b as unknown as Record<string, unknown>)[key];
    }
    if (av == null) av = dir === "asc" ? Infinity : -Infinity;
    if (bv == null) bv = dir === "asc" ? Infinity : -Infinity;

    if (typeof av === "string" && isNaN(Date.parse(av))) {
      return dir === "asc"
        ? (av as string).localeCompare(bv as string)
        : (bv as string).localeCompare(av as string);
    }
    const na = +new Date(av as string) || +(av as number);
    const nb = +new Date(bv as string) || +(bv as number);
    return dir === "asc" ? na - nb : nb - na;
  });
  return copy;
}

export function TradeHistory({
  trades,
  activePair,
}: {
  trades: Trade[];
  activePair: string;
}) {
  const [sortKey, setSortKey] = useState<string>("pnl_pct");
  const [sortDir, setSortDir] = useState<SortDir>("desc");

  const filtered =
    activePair === "ALL" ? trades : trades.filter((t) => t.asset === activePair);
  const closed = filtered.filter((t) => t.closed_at);
  const sorted = sortTrades(closed, sortKey, sortDir);

  function clickHeader(k: string) {
    if (sortKey === k) {
      setSortDir(sortDir === "asc" ? "desc" : "asc");
    } else {
      setSortKey(k);
      setSortDir(k === "asset" || k === "direction" ? "asc" : "desc");
    }
  }

  return (
    <Card title="Trade History" meta={`${sorted.length} trades`} bodyClass="p-0">
      <div className="table-wrap">
        <table className="w-full border-collapse text-xs">
          <thead>
            <tr>
              {COLS.map((c) => {
                const isSorted = c.key === sortKey;
                return (
                  <th
                    key={c.key}
                    onClick={() => clickHeader(c.key)}
                    className={`text-left px-3 py-2 text-[10px] uppercase tracking-wider border-b border-border whitespace-nowrap ${
                      isSorted ? "text-accent" : "text-text-faintest hover:text-text-dim"
                    }`}
                  >
                    {c.label}
                    {isSorted && (
                      <span className="ml-1 text-[9px]">
                        {sortDir === "asc" ? "▲" : "▼"}
                      </span>
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {!sorted.length ? (
              <tr>
                <td colSpan={COLS.length}>
                  <Empty>No closed trades for this filter</Empty>
                </td>
              </tr>
            ) : (
              sorted.map((t, i) => (
                <tr
                  key={i}
                  className="border-b border-border/30 hover:bg-white/5 transition-colors"
                >
                  <td className="px-3 py-2.5 font-semibold whitespace-nowrap">{t.asset}</td>
                  <td className="px-3 py-2.5 whitespace-nowrap">
                    <span className={`text-[10px] px-2 py-0.5 rounded font-bold tracking-wider ${dirClass(t.direction)}`}>
                      {t.direction.toUpperCase()}
                    </span>
                  </td>
                  <td className="px-3 py-2.5 whitespace-nowrap">{fmtPrice(t.entry_price, t.asset)}</td>
                  <td className="px-3 py-2.5 whitespace-nowrap">{fmtPrice(t.exit_price, t.asset)}</td>
                  <td className="px-3 py-2.5 whitespace-nowrap text-red/60 text-[11px]">{fmtPrice(t.stop_loss, t.asset)}</td>
                  <td className="px-3 py-2.5 whitespace-nowrap text-green/60 text-[11px]">{fmtPrice(t.take_profit, t.asset)}</td>
                  <td className={`px-3 py-2.5 whitespace-nowrap ${pnlCls(t.pnl_pct ?? 0)}`}>
                    {pnlSgn(t.pnl_pct ?? 0)}
                  </td>
                  <td className="px-3 py-2.5 whitespace-nowrap text-text-faint text-[11px]">
                    {fmtDuration(t.created_at, t.closed_at)}
                  </td>
                  <td className="px-3 py-2.5 whitespace-nowrap">
                    <span className={`text-[10px] px-2 py-0.5 rounded ${reasonClass(t.exit_reason)}`}>
                      {t.exit_reason || "—"}
                    </span>
                  </td>
                  <td className="px-3 py-2.5 whitespace-nowrap">
                    <span className="text-[10px] bg-[#1a2340] border border-accent/20 text-blue px-1.5 py-0.5 rounded">
                      {t.signal_summary || "—"}
                    </span>
                  </td>
                  <td className="px-3 py-2.5 whitespace-nowrap">
                    <span className={`text-[10px] px-1.5 py-0.5 rounded ${regimeClass(t.regime)}`}>
                      {t.regime || "—"}
                    </span>
                  </td>
                  <td className="px-3 py-2.5 whitespace-nowrap text-text-faint text-[11px]">{fmtDate(t.created_at)}</td>
                  <td className="px-3 py-2.5 whitespace-nowrap text-text-faint text-[11px]">{fmtDate(t.closed_at)}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

// ─── Live execution feed ────────────────────────────────────────────────────

// Filters match an event-name suffix so they cover both entry_* and exit_*.
const ORDER_FILTERS: { key: string; label: string; suffix?: string }[] = [
  { key: "ALL", label: "All" },
  { key: "filled", label: "Fills", suffix: "_filled" },
  { key: "request", label: "Requests", suffix: "_request" },
  { key: "error", label: "Errors", suffix: "_error" },
];

export function LiveOrders({ orders }: { orders: LiveOrder[] }) {
  const [filter, setFilter] = useState<string>("ALL");

  const errorCount = orders.filter((o) => o.event?.endsWith("_error")).length;
  const filledCount = orders.filter((o) => o.event?.endsWith("_filled")).length;

  const active = ORDER_FILTERS.find((f) => f.key === filter);
  const rows =
    !active?.suffix
      ? orders
      : orders.filter((o) => o.event?.endsWith(active.suffix!));

  return (
    <Card
      title={
        <>
          Live Execution{" "}
          <span className="text-text-faint font-normal">(exchange orders)</span>
        </>
      }
      meta={
        <span>
          <span className="text-green">{filledCount} filled</span>
          {errorCount > 0 && (
            <>
              {" · "}
              <span className="text-red">{errorCount} errors</span>
            </>
          )}
        </span>
      }
      bodyClass="p-0"
    >
      <div className="flex gap-2 px-3.5 pt-3.5 pb-2 flex-wrap items-center">
        {ORDER_FILTERS.map((f) => {
          const isActive = f.key === filter;
          return (
            <button
              key={f.key}
              onClick={() => setFilter(f.key)}
              className={`rounded-md px-2.5 py-1 text-[11px] font-semibold border transition-colors ${
                isActive
                  ? "bg-[#1a2340] border-accent text-accent"
                  : "bg-panel border-border text-text-faint hover:border-accent/30 hover:text-text"
              }`}
            >
              {f.label}
            </button>
          );
        })}
      </div>
      {!rows.length ? (
        <Empty>No live orders {filter === "ALL" ? "yet" : "for this filter"}</Empty>
      ) : (
        <div className="table-wrap">
          <table className="w-full border-collapse text-xs">
            <thead>
              <tr>
                {["Time", "Event", "Pair", "Dir", "Amount", "Avg Price", "Detail"].map(
                  (h) => (
                    <th
                      key={h}
                      className="text-left px-3 py-2 text-text-faintest text-[10px] uppercase tracking-wider border-b border-border whitespace-nowrap"
                    >
                      {h}
                    </th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {rows.map((o, i) => {
                const ev = orderEventMetaFor(o.event);
                const isError = o.event?.endsWith("_error") ?? false;
                const ts = typeof o.ts === "string" ? o.ts : undefined;
                return (
                  <tr
                    key={i}
                    className="border-b border-border/30 hover:bg-white/5 transition-colors"
                  >
                    <td
                      className="px-3 py-2.5 whitespace-nowrap text-text-faint text-[11px]"
                      title={ts}
                    >
                      {fmtAge(ts)}
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      <span className={`text-[10px] px-2 py-0.5 rounded font-bold tracking-wider ${ev.cls}`}>
                        {ev.label}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 font-semibold whitespace-nowrap">
                      {o.symbol ?? "—"}
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      {o.direction ? (
                        <span className={`text-[10px] px-2 py-0.5 rounded font-bold tracking-wider ${dirClass(o.direction)}`}>
                          {o.direction.toUpperCase()}
                        </span>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap text-text-dim">
                      {o.filled != null
                        ? Number(o.filled)
                        : o.amount != null
                          ? Number(o.amount)
                          : "—"}
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      {o.average != null ? fmtPrice(o.average, o.symbol) : "—"}
                    </td>
                    <td
                      className={`px-3 py-2.5 max-w-[280px] truncate ${isError ? "text-red" : "text-text-faint"}`}
                      title={o.error ?? (o.status ? `status: ${o.status}` : "")}
                    >
                      {isError ? o.error : o.status ?? (o.order_id ? `#${o.order_id}` : "—")}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
