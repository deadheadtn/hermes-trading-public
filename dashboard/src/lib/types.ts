// Mirrors the JSON shapes returned by hermes_trading/api.py.
// Optional everywhere — the API can omit fields when state is sparse.

export type Direction = "long" | "short" | "none";

export interface Trade {
  asset: string;
  direction: Direction;
  entry_price?: number | null;
  exit_price?: number | null;
  stop_loss?: number | null;
  take_profit?: number | null;
  pnl_pct?: number | null;
  exit_reason?: string | null;
  signal_summary?: string | null;
  regime?: string | null;
  created_at?: string | null;
  closed_at?: string | null;
  // Allow unknown extra fields without losing type safety on the known ones.
  [key: string]: unknown;
}

export interface Status {
  ts?: number;
  mode?: string;
  strategy_version?: string;
  open_positions?: number;
  trades_since_reflection?: number;
  last_regime?: Record<string, string>;
  last_heartbeat_at?: string;
  iteration?: number;
  goal_summary?: GoalSummary;
}

export interface GoalSummary {
  asset?: string;
  exchange?: string;
  target_return_30d?: number;
  max_drawdown?: number;
  min_sharpe?: number;
  reflection_every?: unknown;
}

export interface Score {
  composite?: number;
  components?: Record<string, number>;
  regime_scores?: Record<string, number>;
  trade_count?: number;
  goal?: GoalSummary;
}

export interface StrategyEntry {
  confluence_required?: number;
  short_confluence_required?: number;
  [key: string]: unknown;
}

export interface StrategyExit {
  stop_loss_pct?: number;
  take_profit_r?: number;
  [key: string]: unknown;
}

export interface StrategyOverride {
  direction?: Direction;
  entry?: StrategyEntry;
  exit?: StrategyExit;
  blocked_regimes?: string[] | string;
  [key: string]: unknown;
}

export interface Strategy {
  version?: string;
  direction?: Direction;
  entry?: StrategyEntry;
  exit?: StrategyExit;
  per_asset_overrides?: Record<string, StrategyOverride>;
  [key: string]: unknown;
}

export type OrderEvent =
  | "entry_request"
  | "entry_filled"
  | "entry_error"
  | string;

/** A raw live-execution audit record from state/live_orders.jsonl. */
export interface LiveOrder {
  ts?: string;
  event?: OrderEvent;
  symbol?: string;
  direction?: Direction;
  side?: string;
  amount?: number | null;
  filled?: number | null;
  average?: number | null;
  order_id?: string | number;
  status?: string;
  error?: string;
  // Event-specific fields vary; keep the rest loosely typed.
  [key: string]: unknown;
}

export interface Hypothesis {
  created_at?: string;
  strategy_version_from?: string;
  strategy_version_to?: string;
  variable_changed?: string;
  old_value?: string;
  new_value?: string;
  reasoning?: string;
  regime_at_reflection?: string;
  mode?: string;
}

// ── Strategy Lab / Backtest types ───────────────────────────────────────────

export interface BacktestMetrics {
  total_trades: number;
  win_rate: number;
  wins: number;
  losses: number;
  avg_win_pct: number;
  avg_loss_pct: number;
  total_return_pct: number;
  max_drawdown_pct: number;
  sharpe: number;
  composite_score: number;
  final_equity: number;
  exit_reasons: Record<string, number>;
}

export interface EquityPoint {
  ts: string;
  equity: number;
}

export interface BacktestResult {
  trades: Trade[];
  equity_curve: EquityPoint[];
  metrics: BacktestMetrics;
  error?: string;
}

export interface OptimResult {
  params: Record<string, number>;
  metrics: BacktestMetrics;
}

export interface StrategyTemplate {
  name: string;
  description: string;
}

export interface AdvancedStats {
  tot: number;
  wr: number;
  wins: number;
  losses: number;
  aw: number;
  al: number;
  rr: number;
  maxDd: number;
  sharpe: number;
  best: number;
  worst: number;
  avgDur: number;
  n: number;
}
