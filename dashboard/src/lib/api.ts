import type {
  Hypothesis,
  LiveOrder,
  Score,
  Status,
  Strategy,
  Trade,
} from "./types";

/**
 * Default API base. The dashboard talks to itself at `/api/hermes/...`, which
 * is a server-side proxy (see `src/app/api/hermes/[...path]/route.ts`) that
 * forwards to the real Hermes worker with the X-Api-Key attached. Going
 * through the proxy:
 *   • keeps the browser on the same origin (no CORS preflight)
 *   • keeps the API key on the server (never shipped to the browser bundle)
 *
 * Power-users can still bypass the proxy by setting NEXT_PUBLIC_HERMES_API
 * (or `?api=https://…` at runtime) to call the worker directly. Direct mode
 * requires the worker to allow CORS for the dashboard origin.
 */
const DEFAULT_API = process.env.NEXT_PUBLIC_HERMES_API ?? "/api/hermes";

/**
 * Optional client-side fallback key. Only used in *direct* mode (i.e. when
 * the dashboard is configured to call the worker without the proxy). The
 * proxy mode pulls the key from the server-side HERMES_API_KEY instead.
 */
const DEFAULT_KEY = process.env.NEXT_PUBLIC_HERMES_KEY ?? "";

export const REFRESH_MS = 60_000;

const LS_KEY_API = "hermes.apiHost";
const LS_KEY_KEY = "hermes.apiKey";

function isAbsoluteUrl(s: string): boolean {
  return /^https?:\/\//i.test(s);
}

/**
 * Resolve the API host. Allow `?api=https://...` URL override at runtime
 * (used to point the dashboard at staging without rebuilding). Persisted
 * to localStorage so the override sticks across reloads. A relative path
 * like `/api/hermes` (the default) is returned unchanged.
 */
export function getApiHost(): string {
  if (typeof window === "undefined") return DEFAULT_API;
  try {
    const u = new URL(window.location.href);
    const override = u.searchParams.get("api");
    if (override) {
      const clean = override.replace(/\/+$/, "");
      window.localStorage.setItem(LS_KEY_API, clean);
      return clean;
    }
    const stored = window.localStorage.getItem(LS_KEY_API);
    if (stored) return stored;
  } catch {
    /* noop */
  }
  return DEFAULT_API;
}

/**
 * Resolve the API key for *direct* mode. Precedence:
 *   1. `?key=...` URL param (persisted to localStorage)
 *   2. localStorage `hermes.apiKey`
 *   3. NEXT_PUBLIC_HERMES_KEY build-time default
 *   4. empty (proxy mode handles this server-side)
 */
export function getApiKey(): string {
  if (typeof window === "undefined") return DEFAULT_KEY;
  try {
    const u = new URL(window.location.href);
    const override = u.searchParams.get("key");
    if (override) {
      window.localStorage.setItem(LS_KEY_KEY, override);
      // Strip the key from the URL so it doesn't linger in browser history.
      u.searchParams.delete("key");
      window.history.replaceState({}, "", u.toString());
      return override;
    }
    const stored = window.localStorage.getItem(LS_KEY_KEY);
    if (stored) return stored;
  } catch {
    /* noop */
  }
  return DEFAULT_KEY;
}

export function setApiKey(key: string): void {
  if (typeof window === "undefined") return;
  try {
    if (key) window.localStorage.setItem(LS_KEY_KEY, key);
    else window.localStorage.removeItem(LS_KEY_KEY);
  } catch {
    /* noop */
  }
}

export class HttpError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = "HttpError";
  }
}

async function fetchJSON<T>(
  host: string,
  path: string,
  apiKey: string,
): Promise<T> {
  const headers: Record<string, string> = {};
  // Only attach X-Api-Key when calling the worker directly. In proxy mode
  // the host is a same-origin path, and adding a custom header would force
  // a CORS preflight against ourselves (same origin → still fine, but we
  // gain nothing and let the server-side route inject the key instead).
  if (apiKey && isAbsoluteUrl(host)) headers["X-Api-Key"] = apiKey;

  const r = await fetch(host + path, { cache: "no-store", headers });
  if (!r.ok) throw new HttpError(r.status, `HTTP ${r.status}`);
  return (await r.json()) as T;
}

export interface DashboardSnapshot {
  trades: Trade[];
  status: Status;
  score: Score;
  strategy: Strategy;
  hypotheses: Hypothesis[];
  orders: LiveOrder[];
  errors: string[];
  /** True if any individual call failed with HTTP 401. Drives the "Enter API key" banner. */
  needsAuth: boolean;
}

/**
 * Fetch all five endpoints in parallel and return a snapshot.
 * Individual endpoint failures are isolated — the rest of the dashboard
 * still renders with stale/empty fallback values.
 */
export async function fetchSnapshot(
  host: string,
  apiKey: string,
): Promise<DashboardSnapshot> {
  const settle = <T,>(p: Promise<T>, fallback: T) =>
    p.then(
      (v) => ({ ok: true as const, v, status: 200 }),
      (e: unknown) => ({
        ok: false as const,
        v: fallback,
        err: e instanceof Error ? e.message : String(e),
        status: e instanceof HttpError ? e.status : 0,
      }),
    );

  const [trades, status, score, strategy, hyps, orders] = await Promise.all([
    settle(fetchJSON<{ trades: Trade[] }>(host, "/trades?limit=200", apiKey), {
      trades: [] as Trade[],
    }),
    settle(fetchJSON<Status>(host, "/status", apiKey), {} as Status),
    settle(fetchJSON<Score>(host, "/score?limit=200", apiKey), {} as Score),
    settle(fetchJSON<Strategy>(host, "/strategy", apiKey), {} as Strategy),
    settle(
      fetchJSON<{ hypotheses: Hypothesis[] }>(
        host,
        "/hypotheses?limit=50",
        apiKey,
      ),
      { hypotheses: [] as Hypothesis[] },
    ),
    settle(
      fetchJSON<{ orders: LiveOrder[] }>(host, "/orders?limit=100", apiKey),
      { orders: [] as LiveOrder[] },
    ),
  ]);

  const all = [trades, status, score, strategy, hyps, orders];
  const errors: string[] = [];
  let needsAuth = false;
  for (const r of all) {
    if (!r.ok) {
      if (r.status === 401) needsAuth = true;
      if ("err" in r && r.err) errors.push(r.err);
    }
  }

  return {
    trades: trades.v.trades ?? [],
    status: status.v,
    score: score.v,
    strategy: strategy.v,
    hypotheses: hyps.v.hypotheses ?? [],
    orders: orders.v.orders ?? [],
    errors,
    needsAuth,
  };
}
