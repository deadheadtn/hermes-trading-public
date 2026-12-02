// Pure formatting helpers — ported from the legacy dashboard, no DOM access.

export function fmtDate(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "—";
  return (
    d.toLocaleDateString("en-GB", { day: "2-digit", month: "short" }) +
    " " +
    d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
  );
}

export function fmtAge(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "—";
  const s = Math.floor((Date.now() - d.getTime()) / 1000);
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function fmtDuration(open?: string | null, close?: string | null): string {
  if (!open || !close) return "—";
  const ms = new Date(close).getTime() - new Date(open).getTime();
  if (isNaN(ms) || ms < 0) return "—";
  const m = Math.floor(ms / 60000);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${m % 60}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}

export function fmtPrice(v: number | string | null | undefined, asset?: string): string {
  if (v == null || v === "") return "—";
  const n = Number(v);
  if (!Number.isFinite(n)) return "—";
  if (asset && asset.indexOf("DOGE") === 0) return n.toFixed(5);
  if (n < 1) return n.toFixed(5);
  if (n < 100) return n.toFixed(3);
  return n.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

export function pnlCls(v: number): string {
  return v >= 0 ? "text-green font-bold" : "text-red font-bold";
}

export function pnlSgn(v: number, d = 3): string {
  return (v >= 0 ? "+" : "") + Number(v).toFixed(d) + "%";
}
