"use client";

interface Props {
  mode: string;
  isLive: boolean;
  status: "ok" | "stale" | "error";
  iteration?: number;
  countdownSec: number;
  onRefresh: () => void;
}

export default function Header({
  mode,
  isLive,
  status,
  iteration,
  countdownSec,
  onRefresh,
}: Props) {
  const dotCls =
    status === "ok"
      ? "bg-green shadow-[0_0_6px_#22c55e] animate-pulse-dot"
      : status === "stale"
        ? "bg-yellow shadow-[0_0_6px_#f59e0b] animate-pulse-dot"
        : "bg-red shadow-[0_0_6px_#ef4444]";

  const statusText =
    status === "ok"
      ? `Live · iter #${iteration ?? "—"}`
      : status === "stale"
        ? "Stale"
        : "Disconnected";

  return (
    <header className="flex items-center justify-between gap-3 flex-wrap px-7 py-4 bg-panel border-b border-border sticky top-0 z-10">
      <div className="flex items-center gap-2.5 text-[19px] font-bold tracking-tight">
        ⚡ <span className="text-accent">Hermes</span>&nbsp;Trading
      </div>
      <div className="flex items-center gap-2.5 flex-wrap">
        <span
          className={`rounded-md px-2.5 py-1 text-[11px] font-bold tracking-wider border ${
            isLive
              ? "border-green/30 text-green bg-[#1e293b]"
              : "border-yellow/30 text-yellow bg-[#1e293b]"
          }`}
        >
          {(mode || "PAPER").toUpperCase()}
        </span>
        <div className="flex items-center gap-1.5 bg-panel-2 border border-border-strong rounded-full px-3 py-1 text-xs text-text-dim">
          <div className={`w-2 h-2 rounded-full ${dotCls}`} />
          <span>{statusText}</span>
        </div>
        <button
          onClick={onRefresh}
          title="Refresh now"
          className="bg-panel-2 border border-border-strong rounded-lg px-3 py-1.5 text-xs text-text-dim hover:border-accent hover:text-text transition-colors"
        >
          ⟳ {countdownSec}s
        </button>
      </div>
    </header>
  );
}
