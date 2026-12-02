"""
backtest.py — bar-by-bar backtesting engine with realistic execution simulation.

Reuses evaluate_entry() and calc_supertrend() from loop.py so live and backtest
signals are always identical to what runs in production.

Key features
────────────
• Fee + slippage applied to every entry and exit
• Execution delay (enter N bars after signal fires — simulates latency)
• Spike filter (skip entry on bars where H-L > X% of close)
• ATR-based and fixed-% stop-loss + take-profit
• Trailing stop mirroring the live loop implementation
• Parameter optimiser: pre-fetches OHLCV once, grid-searches exit params
"""
import asyncio
import copy
import itertools
import logging
import os
import random
import time
from typing import Any

import numpy as np
import pandas as pd

logger = logging.getLogger("hermes_trading.backtest")


# ── Strategy templates ────────────────────────────────────────────────────────

def _base_signals(overrides: dict | None = None) -> dict:
    """Return a full signals dict with all indicators off, then apply overrides."""
    base = {
        "rsi":       {"enabled": False, "threshold_long": 30, "threshold_short": 70},
        "volume":    {"enabled": False, "spike_multiplier": 1.5},
        "structure": {"enabled": False, "lookback_bars": 20, "short_enabled": False},
        "bbands":    {"enabled": False, "period": 20, "std_mult": 2.0},
        "supertrend":{"enabled": False, "period": 10, "multiplier": 3.0},
        "macd":      {"enabled": False, "fast": 12, "slow": 26, "signal": 9},
        "ma_bounce": {"short_enabled": False, "long_enabled": False},
        "pin_bar":   {"short_enabled": False, "long_enabled": False},
        # ── New indicators ───────────────────────────────────────────────────
        "ema_cross": {"enabled": False, "fast": 9,  "slow": 21, "mode": "trend"},
        "stoch":     {"enabled": False, "k_period": 14, "d_period": 3, "overbought": 80, "oversold": 20},
        "adx":       {"enabled": False, "period": 14, "threshold": 25},
        "keltner":   {"enabled": False, "period": 20, "atr_mult": 2.0, "mode": "reversion"},
        "vwap":      {"enabled": False, "period": 20},
        "cci":       {"enabled": False, "period": 20, "overbought": 100, "oversold": -100},
        "psar":      {"enabled": False, "step": 0.02, "max_step": 0.2},
    }
    if overrides:
        for k, v in overrides.items():
            if k in base and isinstance(v, dict):
                base[k] = {**base[k], **v}
            else:
                base[k] = v
    return base


def _tpl(name, desc, signals_override, entry_extra=None, exit_cfg=None, risk=2.0):
    """Build a template dict from signal overrides."""
    entry = {
        "timeframes_required": 2,
        "confluence_required": 2,
        "short_confluence_required": 2,
        "signals": _base_signals(signals_override),
        **(entry_extra or {}),
    }
    default_exit = {
        "stop_loss_pct": 2.0, "take_profit_r": 2.0,
        "trailing_stop_enabled": True, "trailing_stop_atr_mult": 1.75,
        "use_dynamic_sl": True, "dynamic_sl_atr_mult": 1.5,
    }
    return {
        "name": name,
        "description": desc,
        "config": {
            "direction": "both",
            "regime_filter": {"enabled": False},
            "entry": entry,
            "exit": {**default_exit, **(exit_cfg or {})},
            "position_sizing": {"method": "fixed_fractional", "base_risk_pct": risk},
        },
    }


STRATEGY_TEMPLATES: dict[str, dict] = {

    # ── Original templates (preserved, now using _tpl helper) ─────────────────

    "momentum_macd": _tpl(
        "Momentum MACD",
        "MACD + SuperTrend trend-following. Best in sustained trending markets.",
        {"supertrend": {"enabled": True}, "macd": {"enabled": True},
         "structure": {"enabled": True, "lookback_bars": 20, "short_enabled": True}},
    ),

    "mean_reversion": _tpl(
        "Mean Reversion",
        "RSI + Bollinger Bands + SuperTrend filter. Best in ranging / oscillating markets.",
        {"rsi": {"enabled": True}, "bbands": {"enabled": True}, "supertrend": {"enabled": True}},
        exit_cfg={"stop_loss_pct": 1.5, "take_profit_r": 1.5,
                  "trailing_stop_enabled": False, "use_dynamic_sl": False},
    ),

    "trend_breakout": _tpl(
        "Trend Breakout",
        "Structure breakout + Volume spike + SuperTrend. High-volatility markets.",
        {"volume": {"enabled": True, "spike_multiplier": 1.3},
         "structure": {"enabled": True, "lookback_bars": 20, "short_enabled": True},
         "supertrend": {"enabled": True, "multiplier": 2.5}},
        exit_cfg={"stop_loss_pct": 2.5, "take_profit_r": 2.5,
                  "trailing_stop_enabled": True, "trailing_stop_atr_mult": 2.0},
    ),

    "scalp_rsi": _tpl(
        "RSI Scalp",
        "RSI extremes + volume spike. Tight stops, quick exits, high frequency.",
        {"rsi": {"enabled": True, "threshold_long": 25, "threshold_short": 75},
         "volume": {"enabled": True, "spike_multiplier": 2.0}},
        entry_extra={"timeframes_required": 1, "confluence_required": 1,
                     "short_confluence_required": 1},
        exit_cfg={"stop_loss_pct": 0.8, "take_profit_r": 1.5,
                  "trailing_stop_enabled": False, "use_dynamic_sl": False},
        risk=1.0,
    ),

    # ── New templates using the new indicators ────────────────────────────────

    "ema_adx_trend": _tpl(
        "EMA + ADX Trend",
        "EMA trend alignment gated by ADX strength (>25). Low noise, requires real trend.",
        {"ema_cross": {"enabled": True, "fast": 9, "slow": 21, "mode": "trend"},
         "adx": {"enabled": True, "period": 14, "threshold": 25},
         "macd": {"enabled": True}},
    ),

    "stoch_keltner": _tpl(
        "Stoch + Keltner Mean Reversion",
        "Stochastic oversold/overbought + Keltner Channel reversion. Oscillating markets.",
        {"stoch": {"enabled": True, "k_period": 14, "d_period": 3},
         "keltner": {"enabled": True, "period": 20, "atr_mult": 1.5, "mode": "reversion"},
         "rsi": {"enabled": True, "threshold_long": 35, "threshold_short": 65}},
        exit_cfg={"stop_loss_pct": 1.5, "take_profit_r": 1.8,
                  "trailing_stop_enabled": False, "use_dynamic_sl": False},
    ),

    "vwap_psar": _tpl(
        "VWAP + PSAR Momentum",
        "VWAP crossover confirmed by Parabolic SAR direction. Volume-anchored trend entries.",
        {"vwap": {"enabled": True, "period": 24},
         "psar": {"enabled": True, "step": 0.02, "max_step": 0.2},
         "ema_cross": {"enabled": True, "fast": 12, "slow": 26, "mode": "trend"}},
    ),

    "cci_bbands": _tpl(
        "CCI + Bollinger Bands",
        "CCI extreme + price outside BBands. Double mean-reversion confirmation.",
        {"cci": {"enabled": True, "period": 20, "overbought": 100, "oversold": -100},
         "bbands": {"enabled": True, "period": 20, "std_mult": 2.0},
         "supertrend": {"enabled": True}},
        exit_cfg={"stop_loss_pct": 1.2, "take_profit_r": 1.5,
                  "trailing_stop_enabled": False, "use_dynamic_sl": False},
    ),

    "multi_confirm": _tpl(
        "Multi-Confirm (5 families)",
        "SuperTrend + MACD + ADX + EMA + PSAR. High confluence required — very selective.",
        {"supertrend": {"enabled": True}, "macd": {"enabled": True},
         "adx": {"enabled": True, "threshold": 20},
         "ema_cross": {"enabled": True, "mode": "trend"},
         "psar": {"enabled": True}},
        entry_extra={"timeframes_required": 2, "confluence_required": 3,
                     "short_confluence_required": 3},
        exit_cfg={"stop_loss_pct": 2.5, "take_profit_r": 2.5},
    ),

    "full_ensemble": _tpl(
        "Full Ensemble (all on)",
        "Every indicator enabled. High confluence (3) filters noise. Best with optimiser.",
        {k: {"enabled": True} for k in [
            "rsi", "volume", "bbands", "supertrend",
            "macd", "ema_cross", "stoch", "adx", "keltner", "vwap", "cci", "psar",
        ]} | {"structure": {"enabled": True, "lookback_bars": 20, "short_enabled": True}},
        entry_extra={"timeframes_required": 2, "confluence_required": 3,
                     "short_confluence_required": 3},
    ),
}


# ── Historical OHLCV fetch ─────────────────────────────────────────────────────

async def fetch_historical_ohlcv(
    asset: str,
    exchange: str = "binance",
    days: int = 90,
) -> dict[str, pd.DataFrame]:
    """
    Fetch 1h, 4h, and daily OHLCV for the specified number of past days.
    Uses ccxt with pagination so we can get more than the live-trading 200-bar window.
    Falls back to Binance.US on geo-block (HTTP 451).
    """
    import ccxt.async_support as ccxt

    since_ms = int((time.time() - days * 86400) * 1000)
    use_us = os.getenv("BINANCE_USE_US", "").lower() in ("1", "true", "yes")

    def _make_exch(us: bool = False):
        # No credentials needed — OHLCV is a public endpoint.
        # Passing the live API key triggers IP-whitelist checks and causes -2015.
        cls = ccxt.binanceus if us else ccxt.binance
        return cls({
            "enableRateLimit": True,
            "options": {"defaultType": "spot"},
        })

    exch = _make_exch(us=use_us)

    async def _fetch_tf(tf_ccxt: str, max_bars: int) -> pd.DataFrame:
        nonlocal exch
        all_rows: list = []
        current_since = since_ms
        for _ in range(15):
            try:
                chunk = await exch.fetch_ohlcv(asset, tf_ccxt, since=current_since, limit=1000)
            except ccxt.PermissionDenied as e:
                if "451" in str(e) or "restricted" in str(e).lower():
                    logger.info("Backtest: geo-blocked on binance.com, switching to Binance.US")
                    try:
                        await exch.close()
                    except Exception:
                        pass
                    exch = _make_exch(us=True)
                    chunk = await exch.fetch_ohlcv(asset, tf_ccxt, since=current_since, limit=1000)
                else:
                    raise
            if not chunk:
                break
            all_rows.extend(chunk)
            if len(chunk) < 1000 or len(all_rows) >= max_bars:
                break
            current_since = chunk[-1][0] + 1
            await asyncio.sleep(0.25)
        tail = all_rows[-max_bars:] if len(all_rows) > max_bars else all_rows
        return _to_df(tail)

    try:
        df_1h = await _fetch_tf("1h", days * 24)
        df_4h = await _fetch_tf("4h", days * 6)
        df_daily = await _fetch_tf("1d", days + 10)
    finally:
        try:
            await exch.close()
        except Exception:
            pass

    return {"1h": df_1h, "4h": df_4h, "daily": df_daily}


def _to_df(rows: list) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df.index = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    return df.drop(columns=["timestamp"])


# ── ATR helper ────────────────────────────────────────────────────────────────

def _atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14) -> float:
    n = len(close)
    if n < 2:
        return 0.0
    tr = np.zeros(n)
    tr[0] = high[0] - low[0]
    tr[1:] = np.maximum.reduce([
        high[1:] - low[1:],
        np.abs(high[1:] - close[:-1]),
        np.abs(low[1:] - close[:-1]),
    ])
    return float(np.mean(tr[-min(period, n):]))


# ── Nested-dict helpers ────────────────────────────────────────────────────────

def _set_nested(d: dict, dotpath: str, value: Any) -> None:
    keys = dotpath.split(".")
    ref = d
    for k in keys[:-1]:
        ref = ref.setdefault(k, {})
    ref[keys[-1]] = value


# ── Core backtest engine ───────────────────────────────────────────────────────

def run_backtest(
    asset: str,
    strategy_config: dict,
    ohlcv: dict[str, pd.DataFrame],
    fee_pct: float = 0.1,
    slippage_pct: float = 0.05,
    exec_delay_bars: int = 1,
    spike_filter_pct: float = 0.0,
) -> dict:
    """
    Bar-by-bar backtest using the live evaluate_entry() logic.

    Parameters
    ----------
    asset           : trading pair, e.g. "BTC/USDC"
    strategy_config : strategy dict (same shape as strategy.yaml)
    ohlcv           : {"1h": df, "4h": df, "daily": df}
    fee_pct         : maker/taker fee per trade in % (applied on entry AND exit)
    slippage_pct    : market-order slippage per trade in %
    exec_delay_bars : bars between signal and fill (0 = same bar, 1 = next bar)
    spike_filter_pct: skip new entries on bars where (H-L)/close*100 > this value

    Returns
    -------
    {
      "trades":       list[dict]          — every closed trade with pnl_pct, closed_at, …
      "equity_curve": list[{ts, equity}]  — normalised equity (starts at 1.0), max 1 000 pts
      "metrics":      dict                — win_rate, sharpe, drawdown, composite_score, …
    }
    """
    from hermes_trading.loop import evaluate_entry

    df1 = ohlcv.get("1h")
    df4 = ohlcv.get("4h")
    dfd = ohlcv.get("daily")

    if df1 is None or len(df1) < 50:
        return {"trades": [], "equity_curve": [], "metrics": {},
                "error": "Insufficient 1h data — need at least 50 bars"}

    bt = copy.deepcopy(strategy_config)
    bt.setdefault("regime_filter", {})["enabled"] = False  # no live regime in backtest

    fee = fee_pct / 100
    slip = slippage_pct / 100

    trades: list[dict] = []
    equity = 1.0
    equity_curve: list[dict] = []
    pos: dict | None = None
    warmup = 30
    n = len(df1)
    idx1 = df1.index

    idx4 = df4.index if df4 is not None and len(df4) > 0 else None
    idxd = dfd.index if dfd is not None and len(dfd) > 0 else None

    for i in range(warmup, n):
        ts = idx1[i].isoformat()
        row = df1.iloc[i]
        close = float(row["close"])
        high  = float(row["high"])
        low   = float(row["low"])

        # Rolling 200-bar window for signals
        s1 = df1.iloc[max(0, i - 199): i + 1]

        # Align 4h / daily to current bar (no future leakage)
        s4 = None
        if idx4 is not None:
            cut4 = df4[idx4 <= idx1[i]]
            if len(cut4) >= 10:
                s4 = cut4.iloc[-100:]

        sd = None
        if idxd is not None:
            cutd = dfd[idxd <= idx1[i]]
            if len(cutd) >= 5:
                sd = cutd.iloc[-60:]

        multi: dict = {"1h": s1, "schema_version": "2"}
        if s4 is not None:
            multi["4h"] = s4
        if sd is not None:
            multi["daily"] = sd

        # ── Monitor open position ─────────────────────────────────────────────
        if pos is not None:
            ep   = pos["entry_price"]
            dr   = pos["direction"]
            sl   = pos["sl_price"]
            tp   = pos["tp_price"]
            trl  = pos.get("trail_price", sl)

            # Update trailing stop
            exit_cfg = bt.get("exit", {})
            if exit_cfg.get("trailing_stop_enabled", False):
                cur_atr = _atr(s1["high"].values, s1["low"].values, s1["close"].values)
                tm = exit_cfg.get("trailing_stop_atr_mult", 1.75)
                if dr == "long":
                    new_trl = close - cur_atr * tm
                    if new_trl > trl:
                        pos["trail_price"] = trl = new_trl
                else:
                    new_trl = close + cur_atr * tm
                    if new_trl < trl:
                        pos["trail_price"] = trl = new_trl

            # Activate trailing once 0.3 % in profit
            if not pos.get("trail_active"):
                if dr == "long"  and close > ep * 1.003:
                    pos["trail_active"] = True
                elif dr == "short" and close < ep * 0.997:
                    pos["trail_active"] = True

            exit_raw, reason = None, None
            if dr == "long":
                if   low  <= sl:                               exit_raw, reason = sl, "stop_loss"
                elif high >= tp:                               exit_raw, reason = tp, "take_profit"
                elif pos.get("trail_active") and low <= trl:  exit_raw, reason = trl, "trailing_stop"
            else:
                if   high >= sl:                               exit_raw, reason = sl, "stop_loss"
                elif low  <= tp:                               exit_raw, reason = tp, "take_profit"
                elif pos.get("trail_active") and high >= trl: exit_raw, reason = trl, "trailing_stop"

            if exit_raw is not None:
                ax = exit_raw * (1 - slip) if dr == "long" else exit_raw * (1 + slip)
                gross = (ax - ep) / ep * (1 if dr == "long" else -1)
                net   = gross - 2 * fee - 2 * slip
                equity *= (1 + net)
                trades.append({
                    "asset":       asset,
                    "direction":   dr,
                    "entry_price": round(ep, 8),
                    "exit_price":  round(ax, 8),
                    "pnl_pct":     round(net * 100, 4),
                    "exit_reason": reason,
                    "regime":      "backtest",
                    "created_at":  pos["entry_ts"],
                    "closed_at":   ts,
                    "signals_fired": pos.get("signals_fired", []),
                })
                pos = None
                equity_curve.append({"ts": ts, "equity": round(equity, 6)})
                continue

        # ── Evaluate new entry ────────────────────────────────────────────────
        if pos is None:
            spike = spike_filter_pct > 0 and close > 0 and (high - low) / close * 100 > spike_filter_pct
            if not spike:
                try:
                    sig = evaluate_entry(multi, bt, asset)
                except Exception as exc:
                    logger.debug("evaluate_entry error at bar %d: %s", i, exc)
                    sig = {"signal": False}

                if sig.get("signal"):
                    dr = sig["direction"]
                    ei = min(i + exec_delay_bars, n - 1)
                    ec_row = df1.iloc[ei]
                    raw_e = float(ec_row["close"])
                    ae = raw_e * (1 + slip) if dr == "long" else raw_e * (1 - slip)

                    ex = bt.get("exit", {})
                    sl_pct = ex.get("stop_loss_pct", 2.0) / 100
                    tp_r   = ex.get("take_profit_r", 2.0)

                    cur_atr = _atr(s1["high"].values, s1["low"].values, s1["close"].values)
                    if ex.get("use_dynamic_sl", False) and cur_atr > 0:
                        sl_dist = cur_atr * ex.get("dynamic_sl_atr_mult", 1.5)
                    else:
                        sl_dist = ae * sl_pct

                    if dr == "long":
                        sl_p = ae - sl_dist
                        tp_p = ae + sl_dist * tp_r
                        trl0 = ae - cur_atr * ex.get("trailing_stop_atr_mult", 1.75)
                    else:
                        sl_p = ae + sl_dist
                        tp_p = ae - sl_dist * tp_r
                        trl0 = ae + cur_atr * ex.get("trailing_stop_atr_mult", 1.75)

                    pos = {
                        "entry_price":   ae,
                        "entry_ts":      ts,
                        "direction":     dr,
                        "sl_price":      sl_p,
                        "tp_price":      tp_p,
                        "trail_price":   trl0,
                        "trail_active":  False,
                        "signals_fired": sig.get("signals_fired", []),
                    }

        equity_curve.append({"ts": ts, "equity": round(equity, 6)})

    # Force-close any still-open position at last bar
    if pos is not None:
        last = df1.iloc[-1]
        raw_e = float(last["close"])
        dr = pos["direction"]
        ax = raw_e * (1 - slip) if dr == "long" else raw_e * (1 + slip)
        gross = (ax - pos["entry_price"]) / pos["entry_price"] * (1 if dr == "long" else -1)
        net   = gross - 2 * fee - 2 * slip
        equity *= (1 + net)
        trades.append({
            "asset":       asset,
            "direction":   dr,
            "entry_price": round(pos["entry_price"], 8),
            "exit_price":  round(ax, 8),
            "pnl_pct":     round(net * 100, 4),
            "exit_reason": "end_of_data",
            "regime":      "backtest",
            "created_at":  pos["entry_ts"],
            "closed_at":   idx1[-1].isoformat(),
            "signals_fired": pos.get("signals_fired", []),
        })

    metrics = _metrics(trades, equity)

    # Downsample equity curve to keep response size reasonable
    ec = equity_curve
    if len(ec) > 1000:
        step = max(1, len(ec) // 1000)
        ec = ec[::step]

    return {"trades": trades, "equity_curve": ec, "metrics": metrics}


def _metrics(trades: list[dict], final_equity: float) -> dict:
    from hermes_trading.score import score as _score

    goal = {"target_return_30d": 0.1, "max_drawdown": 0.08, "min_sharpe": 2.0}
    s = _score(trades, goal)
    comp = getattr(s, "components", {})

    n = len(trades)
    wins   = [t for t in trades if t.get("pnl_pct", 0) > 0]
    losses = [t for t in trades if t.get("pnl_pct", 0) <= 0]

    exit_reasons: dict[str, int] = {}
    for t in trades:
        r = t.get("exit_reason", "unknown")
        exit_reasons[r] = exit_reasons.get(r, 0) + 1

    return {
        "total_trades":     n,
        "win_rate":         round(len(wins) / n * 100 if n else 0, 1),
        "wins":             len(wins),
        "losses":           len(losses),
        "avg_win_pct":      round(sum(t["pnl_pct"] for t in wins)   / len(wins)   if wins   else 0, 3),
        "avg_loss_pct":     round(sum(t["pnl_pct"] for t in losses) / len(losses) if losses else 0, 3),
        "total_return_pct": round(comp.get("realised_return", 0) * 100, 2),
        "max_drawdown_pct": round(comp.get("max_drawdown", 0) * 100, 2),
        "sharpe":           round(comp.get("realised_sharpe", 0), 2),
        "composite_score":  round(float(s), 3),
        "final_equity":     round(final_equity, 4),
        "exit_reasons":     exit_reasons,
    }


# ── Parameter optimiser ────────────────────────────────────────────────────────

def run_optimization(
    asset: str,
    strategy_config: dict,
    ohlcv: dict[str, pd.DataFrame],
    param_grid: dict[str, list],
    fee_pct: float = 0.1,
    slippage_pct: float = 0.05,
    exec_delay_bars: int = 1,
    max_combos: int = 25,
) -> list[dict]:
    """
    Grid-search over param_grid.  Each key is a dotpath into strategy_config
    (e.g. "exit.stop_loss_pct").  OHLCV is fetched once and reused for every
    combo so the HTTP cost is paid only once.

    Returns results sorted by composite_score descending.
    """
    keys = list(param_grid.keys())
    values = list(param_grid.values())
    all_combos = list(itertools.product(*values))

    if len(all_combos) > max_combos:
        random.seed(42)
        combos: list = random.sample(all_combos, max_combos)
    else:
        combos = all_combos

    results: list[dict] = []
    for combo in combos:
        cfg = copy.deepcopy(strategy_config)
        params: dict[str, Any] = {}
        for key, val in zip(keys, combo):
            _set_nested(cfg, key, val)
            params[key] = val

        bt = run_backtest(
            asset, cfg, ohlcv,
            fee_pct=fee_pct, slippage_pct=slippage_pct,
            exec_delay_bars=exec_delay_bars,
        )
        results.append({"params": params, "metrics": bt.get("metrics", {})})

    results.sort(key=lambda r: r["metrics"].get("composite_score", -999), reverse=True)
    return results
