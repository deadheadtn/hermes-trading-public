"""
score.py — composite trade scoring
Returns float in [-1, +1]

Components (equal weight):
1. Return component:   realised_30d_return / goal.target_return_30d, clipped [-1,1]
2. Drawdown component: 1 - (max_drawdown / goal.max_drawdown), clipped [-1,1]
3. Sharpe component:   realised_sharpe / goal.min_sharpe, clipped [-1,1]

If composite < goal.failure_below: return -1.0 (hard failure)
Also computes per-regime breakdown attached as .regime_scores dict.
"""
import math
from typing import Any


def score(trades: list[dict], goal: dict) -> Any:
    """
    Returns float in [-1, +1].
    Also attaches .regime_scores dict to the return value.
    """
    if not trades:
        result = _ScoreResult(0.0)
        result.regime_scores = {}
        return result

    target_return = goal.get("target_return_30d", 0.10)
    max_drawdown_limit = goal.get("max_drawdown", 0.08)
    min_sharpe = goal.get("min_sharpe", 2.0)
    failure_below = goal.get("failure_below", -0.04)

    # Filter closed trades (have pnl_pct)
    closed = [t for t in trades if t.get("pnl_pct") is not None]
    if not closed:
        result = _ScoreResult(0.0)
        result.regime_scores = {}
        return result

    pnls = [t["pnl_pct"] / 100 for t in closed]

    # ── Return component ──────────────────────────────────────────────────────
    total_return = sum(pnls)
    return_component = _clip(total_return / target_return if target_return != 0 else 0)

    # ── Drawdown component ────────────────────────────────────────────────────
    equity = [1.0]
    for p in pnls:
        equity.append(equity[-1] * (1 + p))
    peak = equity[0]
    max_dd = 0.0
    for e in equity:
        peak = max(peak, e)
        dd = (peak - e) / peak
        max_dd = max(max_dd, dd)
    drawdown_component = _clip(1 - (max_dd / max_drawdown_limit if max_drawdown_limit != 0 else 0))

    # ── Sharpe component ──────────────────────────────────────────────────────
    # Annualise by actual trade frequency, not by 252 daily bars.
    # sqrt(252) is only correct for daily return series; for intraday per-trade
    # returns it massively under-estimates Sharpe, causing spurious sharpe_too_low
    # reflection mutations.  We compute the observation window from the trade
    # timestamps (falling back to 30 days) then scale to trades-per-year.
    if len(pnls) > 1:
        import statistics
        from datetime import datetime as _dt
        mean_ret = statistics.mean(pnls)
        std_ret = statistics.stdev(pnls)
        if std_ret > 0:
            try:
                ts_first = trades[0].get("created_at") or trades[0].get("opened_at")
                ts_last  = trades[-1].get("created_at") or trades[-1].get("opened_at")
                if ts_first and ts_last:
                    t0 = _dt.fromisoformat(str(ts_first).replace("Z", "+00:00"))
                    t1 = _dt.fromisoformat(str(ts_last).replace("Z", "+00:00"))
                    obs_days = max((t1 - t0).total_seconds() / 86400.0, 1.0)
                else:
                    obs_days = 30.0
            except Exception:
                obs_days = 30.0
            n_per_year = len(pnls) * 365.0 / obs_days
            sharpe = mean_ret / std_ret * math.sqrt(n_per_year)
        else:
            sharpe = 0.0
    else:
        sharpe = 0.0
    sharpe_component = _clip(sharpe / min_sharpe if min_sharpe != 0 else 0)

    # ── Composite ─────────────────────────────────────────────────────────────
    composite = (return_component + drawdown_component + sharpe_component) / 3

    if composite < failure_below:
        result = _ScoreResult(-1.0)
    else:
        result = _ScoreResult(_clip(composite))

    # ── Per-regime breakdown ──────────────────────────────────────────────────
    regimes = set(t.get("regime", "unknown") for t in closed)
    regime_scores = {}
    for regime in regimes:
        regime_trades = [t for t in closed if t.get("regime") == regime]
        regime_scores[regime] = {
            "count": len(regime_trades),
            "win_rate": len([t for t in regime_trades if t.get("pnl_pct", 0) > 0]) / len(regime_trades),
            "avg_pnl_pct": sum(t.get("pnl_pct", 0) for t in regime_trades) / len(regime_trades),
            "exit_reasons": _count_exit_reasons(regime_trades),
        }

    result.regime_scores = regime_scores
    result.components = {
        "return": return_component,
        "drawdown": drawdown_component,
        "sharpe": sharpe_component,
        "realised_sharpe": sharpe,
        "realised_return": total_return,
        "max_drawdown": max_dd,
        "trade_count": len(closed),
    }
    return result


def _clip(v: float) -> float:
    return max(-1.0, min(1.0, v))


def _count_exit_reasons(trades: list[dict]) -> dict:
    counts = {}
    for t in trades:
        r = t.get("exit_reason", "unknown")
        counts[r] = counts.get(r, 0) + 1
    return counts


class _ScoreResult(float):
    """Float subclass that carries extra attributes."""
    regime_scores: dict
    components: dict
