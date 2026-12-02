// Maps regime/exit-reason strings to the colored badge classes used by the
// legacy CSS so the new components keep the same visual identity.

export const regimeClasses: Record<string, string> = {
  high_vol: "bg-orange/20 text-orange",
  trending_down: "bg-red/20 text-red",
  trending_up: "bg-green/20 text-green",
  ranging: "bg-panel-2 text-blue",
};

export function regimeClass(r?: string | null): string {
  return r && regimeClasses[r]
    ? regimeClasses[r]
    : "bg-panel-2 text-text-dim";
}

export const reasonClasses: Record<string, string> = {
  stop_loss: "bg-red/20 text-red/80",
  take_profit: "bg-green/20 text-green/80",
  trailing_stop: "bg-blue/20 text-blue/80",
  max_bars: "bg-panel-2 text-text-faint",
};

export function reasonClass(r?: string | null): string {
  if (!r) return "bg-panel-2 text-text-dim";
  const key = r.replace(/\s/g, "_");
  return reasonClasses[key] ?? "bg-panel-2 text-text-dim";
}

export function dirClass(d?: string | null): string {
  if (d === "long") return "bg-green/20 text-green border border-green/30";
  if (d === "short") return "bg-red/20 text-red border border-red/30";
  return "bg-panel-2 text-text-dim";
}

// Live-execution event → badge classes + human label.
export const orderEventMeta: Record<string, { cls: string; label: string }> = {
  entry_filled: { cls: "bg-green/20 text-green", label: "ENTRY FILL" },
  entry_request: { cls: "bg-blue/20 text-blue", label: "ENTRY REQ" },
  entry_error: { cls: "bg-red/20 text-red", label: "ERROR" },
  exit_filled: { cls: "bg-green/20 text-green/80", label: "EXIT FILL" },
  exit_request: { cls: "bg-blue/20 text-blue/80", label: "EXIT REQ" },
};

export function orderEventMetaFor(e?: string | null): {
  cls: string;
  label: string;
} {
  if (e && orderEventMeta[e]) return orderEventMeta[e];
  return { cls: "bg-panel-2 text-text-dim", label: (e ?? "—").toUpperCase() };
}
