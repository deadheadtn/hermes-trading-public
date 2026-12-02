"""
loop.py — async main trading loop
Runs every 60 seconds:
1. Classify market regime
2. Pull multi-timeframe OHLCV
3. Evaluate strategy entry conditions
4. Fire paper trades on confluence
5. Check exits on open positions
6. Log heartbeat
7. Trigger reflection when cadence met
"""
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import yaml
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("hermes_trading.loop")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# Pre-create yfinance cache directory to silence the "File exists" TzCache warning
try:
    _yf_cache = Path.home() / ".cache" / "py-yfinance"
    _yf_cache.mkdir(parents=True, exist_ok=True)
except Exception:
    pass

# Per-table set of columns known to be missing in the Supabase schema.
# Populated dynamically when PostgREST returns PGRST204 so we don't keep
# resending columns the database can't accept.
_SUPABASE_MISSING_COLS: dict[str, set[str]] = {}

# ── OHLCV cache ───────────────────────────────────────────────────────────────
# Keyed by "{asset}|{exch}|{tf}" → (DataFrame, fetched_at_unix_seconds)
# A timeframe is re-fetched only when its candle interval has elapsed.
# This cuts Binance REST calls from ~12/minute to ~0-1/minute once warm.
_OHLCV_CACHE: dict[str, tuple[pd.DataFrame, float]] = {}

# How long each timeframe's candle data stays fresh (seconds)
_TF_TTL: dict[str, int] = {"1h": 3600, "4h": 14400, "daily": 86400}

# Regex to extract Binance IP-ban expiry from 418 error bodies
_BAN_RE = re.compile(r"banned until (\d{10,13})", re.IGNORECASE)


BASE_DIR = Path(__file__).parent.parent
STATE_DIR = BASE_DIR / "state"
TRADES_FILE = STATE_DIR / "trades.jsonl"
HEARTBEAT_FILE = STATE_DIR / "heartbeat.json"
STRATEGY_FILE = STATE_DIR / "strategy.yaml"

LOOP_INTERVAL = 60          # seconds
MAX_ADAPTER_FAILURES = 5
CIRCUIT_BREAK_SLEEP = 300   # 5 minutes

# Daily loss circuit breaker: halt new entries if intraday PnL drops below -3%
DAILY_LOSS_HALT_PCT = -3.0  # % of notional — configurable via HERMES_DAILY_LOSS_HALT env var


def _send_telegram_alert(message: str):
    """
    Send a Telegram message to the configured chat when trade events occur.
    Requires TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID env vars to be set.
    Fails silently if either is missing (paper mode convenience).
    """
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        return
    try:
        import urllib.request, urllib.parse
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        data = urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": message,
            "parse_mode": "HTML",
        }).encode()
        req = urllib.request.Request(url, data=data)
        urllib.request.urlopen(req, timeout=5)
    except Exception as _te:
        logger.debug(f"Telegram alert failed (non-fatal): {_te}")


def load_strategy() -> dict:
    with open(STRATEGY_FILE) as f:
        return yaml.safe_load(f)


def get_supabase():
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_KEY")
    if url and key:
        try:
            from supabase import create_client
            return create_client(url, key)
        except Exception as e:
            logger.warning(f"Supabase init failed: {e} — falling back to local JSONL")
    return None


def append_local(path: Path, record: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(record) + "\n")


_MISSING_COL_RE = re.compile(r"Could not find the '([^']+)' column", re.IGNORECASE)


def _strip_known_missing(table: str, record: dict) -> dict:
    missing = _SUPABASE_MISSING_COLS.get(table)
    if not missing:
        return record
    return {k: v for k, v in record.items() if k not in missing}


def write_supabase(sb, table: str, record: dict, _depth: int = 0):
    """Insert record, auto-stripping columns the schema doesn't have.

    On PGRST204 ("Could not find the 'X' column") we remember the offending
    column for this table and retry once. Subsequent calls skip it entirely so
    we don't keep hammering Supabase with the same bad payload.
    """
    payload = _strip_known_missing(table, record)
    if not payload:
        return
    try:
        sb.table(table).insert(payload).execute()
    except Exception as e:
        msg = str(e)
        m = _MISSING_COL_RE.search(msg)
        if m and _depth < 5:
            bad = m.group(1)
            _SUPABASE_MISSING_COLS.setdefault(table, set()).add(bad)
            logger.warning(
                f"Supabase {table}: dropping missing column '{bad}' and retrying "
                f"(add it via supabase/migrations to persist this data)"
            )
            write_supabase(sb, table, record, _depth=_depth + 1)
            return
        logger.warning(f"Supabase write to {table} failed: {e}")


def update_supabase(sb, table: str, row_id: str, patch: dict, _depth: int = 0):
    """UPDATE an existing row by id, auto-stripping unknown columns.

    Used for trade exits — they only carry the closing fields and would
    violate NOT NULL constraints (asset, direction, ...) if we tried to
    insert them as a new row.
    """
    payload = _strip_known_missing(table, patch)
    if not payload:
        return
    try:
        sb.table(table).update(payload).eq("id", row_id).execute()
    except Exception as e:
        msg = str(e)
        m = _MISSING_COL_RE.search(msg)
        if m and _depth < 5:
            bad = m.group(1)
            _SUPABASE_MISSING_COLS.setdefault(table, set()).add(bad)
            logger.warning(
                f"Supabase {table}: dropping missing column '{bad}' on update and retrying"
            )
            update_supabase(sb, table, row_id, patch, _depth=_depth + 1)
            return
        logger.warning(f"Supabase update to {table} id={row_id} failed: {e}")




def _ban_sleep_seconds(error_str: str) -> float | None:
    """Return seconds to sleep for a Binance IP ban, or None if not a ban error.

    Binance 418 bodies look like:
      "Way too many requests; IP(...) banned until 1779788759364."
    The timestamp is milliseconds since epoch.
    """
    m = _BAN_RE.search(error_str)
    if m:
        ban_ms = int(m.group(1))
        return max(ban_ms / 1000 - time.time(), 0)
    return None


async def safe_fetch(coro_fn, adapter_name: str, failure_counts: dict):
    """Wrapper with 3-attempt exponential backoff and circuit breaker.

    coro_fn must be a zero-argument callable that returns a fresh coroutine each
    call — pass a lambda, not a pre-created coroutine, so retries don't hit
    'RuntimeError: cannot reuse already awaited coroutine'.

    Binance IP bans (HTTP 418) are handled specially: we parse the ban-until
    timestamp, sleep until it expires (capped at 15 minutes), then return None
    without further retries. Retrying during a ban makes the ban worse.
    """
    for attempt in range(3):
        try:
            result = await coro_fn()
            failure_counts[adapter_name] = 0
            return result
        except Exception as e:
            error_str = str(e)

            # Detect IP ban — sleep until expiry, don't retry
            ban_secs = _ban_sleep_seconds(error_str)
            if ban_secs is not None:
                sleep = min(ban_secs + 5, 900)  # +5 s buffer, cap at 15 min
                logger.error(
                    "%s: Binance IP ban — sleeping %.0f s (ban expires in %.0f s). "
                    "Tip: switch to WebSocket to avoid bans permanently.",
                    adapter_name, sleep, ban_secs,
                )
                await asyncio.sleep(sleep)
                failure_counts[adapter_name] = 0
                return None  # Signal caller to skip this cycle

            wait = 2 ** attempt
            logger.warning(
                "%s attempt %d failed: %s — retrying in %ds",
                adapter_name, attempt + 1, e, wait,
            )
            await asyncio.sleep(wait)

    failure_counts[adapter_name] = failure_counts.get(adapter_name, 0) + 1
    if failure_counts[adapter_name] >= MAX_ADAPTER_FAILURES:
        logger.error(
            "%s circuit breaker triggered — sleeping %ds",
            adapter_name, CIRCUIT_BREAK_SLEEP,
        )
        await asyncio.sleep(CIRCUIT_BREAK_SLEEP)
        failure_counts[adapter_name] = 0
    return None


async def _fetch_ohlcv_multi_cached(
    asset: str, exch: str, failure_counts: dict
) -> dict:
    """Fetch multi-TF OHLCV with per-timeframe candle-interval caching.

    Cache policy
    ────────────
    1h  data is stale after 3 600 s  — only refreshed once per 1h candle
    4h  data is stale after 14 400 s — only refreshed once per 4h candle
    daily data is stale after 86 400 s

    When all three timeframes are warm the function returns in microseconds
    with zero API calls.  When any timeframe is stale we create ONE adapter
    instance (= one aiohttp ClientSession) and fetch all stale TFs through it,
    with a 500 ms gap between requests to avoid burst patterns.

    On fetch failure the previous (stale) DataFrame is returned rather than
    None, so a transient error doesn't disrupt exit monitoring.
    """
    from hermes_trading.adapters.router import get_exchange_adapter

    now = time.time()
    result: dict = {"schema_version": "2"}
    stale_tfs: list[str] = []

    for tf in ("1h", "4h", "daily"):
        key = f"{asset}|{exch}|{tf}"
        entry = _OHLCV_CACHE.get(key)
        if entry is not None:
            df, fetched_at = entry
            if now - fetched_at < _TF_TTL[tf]:
                result[tf] = df          # cache hit — no API call
                continue
        stale_tfs.append(tf)

    if not stale_tfs:
        return result  # Fully cached — zero API calls this tick

    adapter = get_exchange_adapter(asset, exchange_override=exch)
    try:
        for i, tf in enumerate(stale_tfs):
            if i > 0:
                await asyncio.sleep(0.5)  # spread requests, avoid burst

            key = f"{asset}|{exch}|{tf}"
            df = await safe_fetch(
                lambda a=asset, t=tf: adapter.fetch_ohlcv(a, t, limit=200),
                f"ohlcv_{asset}_{tf}",
                failure_counts,
            )

            if df is not None:
                _OHLCV_CACHE[key] = (df, now)
                result[tf] = df
                logger.debug("Fetched fresh %s %s (%d rows)", asset, tf, len(df))
            else:
                # Prefer stale data over missing data
                prev = _OHLCV_CACHE.get(key)
                if prev is not None:
                    result[tf] = prev[0]
                    age = int((now - prev[1]) / 60)
                    logger.debug("Using stale %s %s (%dm old)", asset, tf, age)
    finally:
        if hasattr(adapter, "close"):
            try:
                await adapter.close()
            except Exception:
                pass

    return result


def calc_supertrend(high: np.ndarray, low: np.ndarray, close: np.ndarray,
                    period: int = 10, multiplier: float = 3.0):
    """
    Supertrend indicator using Wilder's smoothed ATR.

    Returns
    -------
    supertrend : np.ndarray  — the dynamic support/resistance line
    direction  : np.ndarray  — +1 = bullish (price above line), -1 = bearish

    Algorithm
    ---------
    1. True Range → Wilder-smoothed ATR over `period` bars
    2. Basic upper band  = (H+L)/2 + multiplier × ATR
       Basic lower band  = (H+L)/2 − multiplier × ATR
    3. Final bands carry memory: only tighten, never widen while trend holds
    4. Supertrend = lower band when bullish, upper band when bearish
       Direction flips when close crosses the *previous* supertrend value
    """
    n = len(close)
    if n < period + 1:
        return np.zeros(n), np.zeros(n, dtype=int)

    # True Range (vectorised)
    tr = np.zeros(n)
    tr[0] = high[0] - low[0]
    tr[1:] = np.maximum.reduce([
        high[1:] - low[1:],
        np.abs(high[1:] - close[:-1]),
        np.abs(low[1:]  - close[:-1]),
    ])

    # Wilder-smoothed ATR
    atr = np.zeros(n)
    atr[period - 1] = np.mean(tr[:period])
    for i in range(period, n):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period

    hl2 = (high + low) / 2.0
    basic_upper = hl2 + multiplier * atr
    basic_lower = hl2 - multiplier * atr

    final_upper = np.zeros(n)
    final_lower = np.zeros(n)
    supertrend  = np.zeros(n)
    direction   = np.zeros(n, dtype=int)

    final_upper[period - 1] = basic_upper[period - 1]
    final_lower[period - 1] = basic_lower[period - 1]
    direction  [period - 1] = 1  # seed as bullish

    for i in range(period, n):
        # Tighten upper band
        final_upper[i] = (basic_upper[i]
                          if basic_upper[i] < final_upper[i - 1] or close[i - 1] > final_upper[i - 1]
                          else final_upper[i - 1])
        # Tighten lower band
        final_lower[i] = (basic_lower[i]
                          if basic_lower[i] > final_lower[i - 1] or close[i - 1] < final_lower[i - 1]
                          else final_lower[i - 1])

        # Direction + supertrend value
        if direction[i - 1] == -1:           # was bearish
            if close[i] > final_upper[i - 1]:  # bullish flip
                direction[i]  = 1
                supertrend[i] = final_lower[i]
            else:
                direction[i]  = -1
                supertrend[i] = final_upper[i]
        else:                                # was bullish
            if close[i] < final_lower[i - 1]:  # bearish flip
                direction[i]  = -1
                supertrend[i] = final_upper[i]
            else:
                direction[i]  = 1
                supertrend[i] = final_lower[i]

    return supertrend, direction


def _calc_psar(
    high: np.ndarray, low: np.ndarray, close: np.ndarray,
    step: float = 0.02, max_step: float = 0.2,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Parabolic SAR.

    Returns
    -------
    psar  : np.ndarray  — SAR value at each bar
    trend : np.ndarray  — +1 = price above SAR (bullish), -1 = price below SAR (bearish)
    """
    n = len(close)
    psar  = np.zeros(n)
    trend = np.ones(n, dtype=int)
    if n < 3:
        return psar, trend

    psar[0] = low[0]
    trend[0] = 1
    ep = high[0]
    af = step

    for i in range(1, n):
        if trend[i - 1] == 1:  # bullish
            new_sar = psar[i - 1] + af * (ep - psar[i - 1])
            new_sar = min(new_sar, low[i - 1], low[max(0, i - 2)])
            if low[i] < new_sar:  # reversal → bearish
                trend[i] = -1
                psar[i]  = ep
                ep = low[i]
                af = step
            else:
                trend[i] = 1
                psar[i]  = new_sar
                if high[i] > ep:
                    ep = high[i]
                    af = min(af + step, max_step)
        else:  # bearish
            new_sar = psar[i - 1] + af * (ep - psar[i - 1])
            new_sar = max(new_sar, high[i - 1], high[max(0, i - 2)])
            if high[i] > new_sar:  # reversal → bullish
                trend[i] = 1
                psar[i]  = ep
                ep = high[i]
                af = step
            else:
                trend[i] = -1
                psar[i]  = new_sar
                if low[i] < ep:
                    ep = low[i]
                    af = min(af + step, max_step)

    return psar, trend


def _is_regime_allowed(asset: str, regime: str, strategy: dict) -> bool:
    """Shared regime gate — used by evaluate_entry, evaluate_pending_limit, and run_loop.

    Returns True only when the regime is not blocked at the global level
    AND not blocked by the per-asset override.  Also rejects the special
    sentinel value 'unknown' so the system never trades on stale regime data.
    """
    if regime == "unknown":
        return False

    # Global blocked_regimes list
    regime_filter = strategy.get("regime_filter", {})
    global_blocked = regime_filter.get("blocked_regimes", [])
    if regime in global_blocked:
        return False

    # Per-asset blocked_regimes override
    asset_blocked = (
        strategy.get("per_asset_overrides", {})
        .get(asset, {})
        .get("blocked_regimes", [])
    )
    if regime in asset_blocked:
        return False

    # Per-asset direction=none means all entries blocked for this asset
    asset_direction = (
        strategy.get("per_asset_overrides", {})
        .get(asset, {})
        .get("direction", strategy.get("direction", "both"))
    )
    if asset_direction == "none":
        return False

    return True


def evaluate_entry(ohlcv_multi: dict, strategy: dict, asset: str = "") -> dict:
    """
    Evaluate entry conditions against multi-timeframe OHLCV.
    Returns: {signal: bool, direction: str, signals_fired: list, confluence_count: int}

    Per-asset overrides in strategy['per_asset_overrides'][asset] take precedence
    over the global entry config for that specific pair.
    """
    # ── Regime gate (shared with evaluate_pending_limit) ─────────────────────
    # Must be called BEFORE any signal evaluation so both code paths are gated.
    # Pass current_regime=None here — caller checks regime before calling; this
    # guard is a safety net for direct calls from tests or future code paths.
    entry_cfg = strategy.get("entry", {})
    asset_overrides = strategy.get("per_asset_overrides", {}).get(asset, {})
    asset_entry = asset_overrides.get("entry", {})

    confluence_required = asset_entry.get(
        "confluence_required", entry_cfg.get("confluence_required", 2)
    )
    short_confluence_required = asset_entry.get(
        "short_confluence_required",
        entry_cfg.get("short_confluence_required", confluence_required),
    )
    timeframes_required = entry_cfg.get("timeframes_required", 2)
    signals_cfg = entry_cfg.get("signals", {})
    # Per-asset direction override — allows individual assets to be set to
    # "long", "short", or "both" independent of the global strategy direction.
    # Useful for bear-mode: set direction: short on assets in trending_down.
    direction_cfg = asset_overrides.get("direction", strategy.get("direction", "both"))

    signals_long = []
    signals_short = []
    tfs_with_data = 0

    for tf, df in ohlcv_multi.items():
        if tf == "schema_version" or df is None or len(df) < 30:
            continue
        tfs_with_data += 1

        close = df["close"].values
        high = df["high"].values
        low = df["low"].values
        volume = df["volume"].values

        # RSI signal
        if signals_cfg.get("rsi", {}).get("enabled", True):
            delta = pd.Series(close).diff()
            gain = delta.clip(lower=0).rolling(14).mean()
            loss = (-delta.clip(upper=0)).rolling(14).mean()
            rs = gain / (loss + 1e-9)
            rsi = 100 - (100 / (1 + rs))
            last_rsi = rsi.iloc[-1]
            long_thresh = signals_cfg["rsi"].get("threshold_long", 30)
            short_thresh = signals_cfg["rsi"].get("threshold_short", 70)
            if last_rsi < long_thresh:
                signals_long.append(f"rsi_oversold_{tf}")
            if last_rsi > short_thresh:
                signals_short.append(f"rsi_overbought_{tf}")

        # Volume spike signal
        if signals_cfg.get("volume", {}).get("enabled", True):
            spike_mult = signals_cfg["volume"].get("spike_multiplier", 1.5)
            avg_vol = np.mean(volume[-20:-1]) if len(volume) > 20 else np.mean(volume[:-1])
            if volume[-1] > avg_vol * spike_mult:
                signals_long.append(f"vol_spike_{tf}")
                signals_short.append(f"vol_spike_{tf}")

        # Structure signal (higher highs / lower lows)
        # GATE 4: short_enabled=False by default — breakout_low historically shows 0% WR
        # on the current bear-mode config (breakout+supertrend short combo).
        # Re-enable via signals.structure.short_enabled: true once WR data improves.
        if signals_cfg.get("structure", {}).get("enabled", True):
            lookback = signals_cfg["structure"].get("lookback_bars", 20)
            struct_short_ok = signals_cfg["structure"].get("short_enabled", False)
            if len(close) >= lookback + 2:
                recent_high = np.max(high[-lookback-1:-1])
                recent_low = np.min(low[-lookback-1:-1])
                if close[-1] > recent_high:
                    signals_long.append(f"breakout_high_{tf}")
                if struct_short_ok and close[-1] < recent_low:
                    signals_short.append(f"breakout_low_{tf}")

        # Bollinger Bands signal — fallback when RSI is disabled in ranging markets
        if signals_cfg.get("bbands", {}).get("enabled", True):
            period = signals_cfg.get("bbands", {}).get("period", 20)
            std_mult = signals_cfg.get("bbands", {}).get("std_mult", 2.0)
            if len(close) >= period:
                closes_s = pd.Series(close)
                ma = closes_s.rolling(period).mean().iloc[-1]
                std = closes_s.rolling(period).std().iloc[-1]
                if std and not np.isnan(std):
                    lower_band = ma - std_mult * std
                    upper_band = ma + std_mult * std
                    if close[-1] < lower_band:
                        signals_long.append(f"bbands_lower_{tf}")
                    if close[-1] > upper_band:
                        signals_short.append(f"bbands_upper_{tf}")

        # Supertrend signal — ATR-based dynamic trend line
        # Fires when the current bar's close aligns with the trend direction.
        # Use as a trend-confirmation filter: long only when supertrend is bullish,
        # short only when supertrend is bearish. Standard params: period=10, mult=3.0.
        if signals_cfg.get("supertrend", {}).get("enabled", True):
            st_period = signals_cfg.get("supertrend", {}).get("period", 10)
            st_mult   = signals_cfg.get("supertrend", {}).get("multiplier", 3.0)
            if len(close) >= st_period + 1:
                _, st_dir = calc_supertrend(high, low, close, st_period, st_mult)
                last_dir = st_dir[-1]
                if last_dir == 1:
                    signals_long.append(f"supertrend_bull_{tf}")
                elif last_dir == -1:
                    signals_short.append(f"supertrend_bear_{tf}")

        # MACD signal — trend-aligned momentum, independent family from supertrend.
        # In a sustained downtrend supertrend_bear has no partner (rsi isn't
        # overbought, price isn't breaking new lows every bar), so confluence
        # sticks at 1. MACD turns bearish in the same downtrend, supplying the
        # 2nd family so short_confluence can legitimately reach the threshold.
        #   short: MACD line below its signal line AND below zero (confirmed bearish)
        #   long:  MACD line above its signal line AND above zero (confirmed bullish)
        if signals_cfg.get("macd", {}).get("enabled", True):
            fast = signals_cfg.get("macd", {}).get("fast", 12)
            slow = signals_cfg.get("macd", {}).get("slow", 26)
            sig_span = signals_cfg.get("macd", {}).get("signal", 9)
            if len(close) >= slow + sig_span:
                _c = pd.Series(close)
                _macd = _c.ewm(span=fast, adjust=False).mean() - _c.ewm(span=slow, adjust=False).mean()
                _sig = _macd.ewm(span=sig_span, adjust=False).mean()
                _m, _s = _macd.iloc[-1], _sig.iloc[-1]
                if _m > _s and _m > 0:
                    signals_long.append(f"macd_bull_{tf}")
                elif _m < _s and _m < 0:
                    signals_short.append(f"macd_bear_{tf}")

        # EMA crossover — fast/slow EMA golden-cross / death-cross.
        # Fires only on the actual crossing bar (high precision, low frequency).
        # Trend-alignment mode fires whenever fast > slow (more frequent but noisier).
        # Family: "ema"
        if signals_cfg.get("ema_cross", {}).get("enabled", False):
            ema_fast = signals_cfg["ema_cross"].get("fast", 9)
            ema_slow = signals_cfg["ema_cross"].get("slow", 21)
            ema_mode = signals_cfg["ema_cross"].get("mode", "trend")  # "cross" or "trend"
            if len(close) >= ema_slow + 2:
                _c = pd.Series(close)
                _fe = _c.ewm(span=ema_fast, adjust=False).mean()
                _se = _c.ewm(span=ema_slow, adjust=False).mean()
                if ema_mode == "cross":
                    if _fe.iloc[-1] > _se.iloc[-1] and _fe.iloc[-2] <= _se.iloc[-2]:
                        signals_long.append(f"ema_cross_bull_{tf}")
                    elif _fe.iloc[-1] < _se.iloc[-1] and _fe.iloc[-2] >= _se.iloc[-2]:
                        signals_short.append(f"ema_cross_bear_{tf}")
                else:  # trend alignment
                    if _fe.iloc[-1] > _se.iloc[-1]:
                        signals_long.append(f"ema_trend_bull_{tf}")
                    else:
                        signals_short.append(f"ema_trend_bear_{tf}")

        # Stochastic %K/%D — momentum oscillator using price range.
        # Fires when %K is in extreme zone AND crossing %D (reversal confirmation).
        # Family: "stoch"
        if signals_cfg.get("stoch", {}).get("enabled", False):
            stoch_k = signals_cfg["stoch"].get("k_period", 14)
            stoch_d = signals_cfg["stoch"].get("d_period", 3)
            stoch_ob = signals_cfg["stoch"].get("overbought", 80)
            stoch_os = signals_cfg["stoch"].get("oversold", 20)
            if len(close) >= stoch_k + stoch_d:
                _h = pd.Series(high)
                _l = pd.Series(low)
                _hh = _h.rolling(stoch_k).max()
                _ll = _l.rolling(stoch_k).min()
                _k = 100 * (pd.Series(close) - _ll) / (_hh - _ll + 1e-9)
                _d = _k.rolling(stoch_d).mean()
                k_last, d_last = _k.iloc[-1], _d.iloc[-1]
                k_prev, d_prev = _k.iloc[-2], _d.iloc[-2]
                if k_last < stoch_os and k_last > d_last and k_prev <= d_prev:
                    signals_long.append(f"stoch_oversold_{tf}")
                elif k_last > stoch_ob and k_last < d_last and k_prev >= d_prev:
                    signals_short.append(f"stoch_overbought_{tf}")

        # ADX + Directional Movement — trend strength + direction.
        # ADX > threshold confirms a real trend exists; DI+/DI- gives direction.
        # Family: "adx"
        if signals_cfg.get("adx", {}).get("enabled", False):
            adx_period = signals_cfg["adx"].get("period", 14)
            adx_thresh = signals_cfg["adx"].get("threshold", 25)
            if len(close) >= adx_period * 2 + 1:
                _h = pd.Series(high)
                _l = pd.Series(low)
                _c2 = pd.Series(close)
                _up   = _h.diff()
                _down = -_l.diff()
                _dm_p = np.where((_up > _down) & (_up > 0), _up, 0.0)
                _dm_m = np.where((_down > _up) & (_down > 0), _down, 0.0)
                _tr = pd.Series(np.maximum.reduce([
                    (_h - _l).values,
                    (_h - _c2.shift(1)).abs().values,
                    (_l - _c2.shift(1)).abs().values,
                ]))
                _atr_s = _tr.rolling(adx_period).mean()
                _di_p = 100 * pd.Series(_dm_p).rolling(adx_period).mean() / (_atr_s + 1e-9)
                _di_m = 100 * pd.Series(_dm_m).rolling(adx_period).mean() / (_atr_s + 1e-9)
                _dx   = 100 * (_di_p - _di_m).abs() / (_di_p + _di_m + 1e-9)
                _adx  = _dx.rolling(adx_period).mean()
                if not np.isnan(_adx.iloc[-1]) and _adx.iloc[-1] > adx_thresh:
                    if _di_p.iloc[-1] > _di_m.iloc[-1]:
                        signals_long.append(f"adx_bull_{tf}")
                    elif _di_m.iloc[-1] > _di_p.iloc[-1]:
                        signals_short.append(f"adx_bear_{tf}")

        # Keltner Channel — ATR-based envelope around EMA.
        # "reversion" mode: price outside band → expect mean reversion.
        # "breakout" mode: price outside band → momentum continuation.
        # Family: "keltner"
        if signals_cfg.get("keltner", {}).get("enabled", False):
            kc_period = signals_cfg["keltner"].get("period", 20)
            kc_mult   = signals_cfg["keltner"].get("atr_mult", 2.0)
            kc_mode   = signals_cfg["keltner"].get("mode", "reversion")
            if len(close) >= kc_period + 14:
                _c2 = pd.Series(close)
                _h  = pd.Series(high)
                _l  = pd.Series(low)
                _ema = _c2.ewm(span=kc_period, adjust=False).mean()
                _tr  = pd.Series(np.maximum.reduce([
                    (_h - _l).values,
                    (_h - _c2.shift(1)).abs().values,
                    (_l - _c2.shift(1)).abs().values,
                ]))
                _atr_k = _tr.rolling(14).mean()
                _upper_k = _ema + kc_mult * _atr_k
                _lower_k = _ema - kc_mult * _atr_k
                if kc_mode == "reversion":
                    if close[-1] < float(_lower_k.iloc[-1]):
                        signals_long.append(f"keltner_lower_{tf}")
                    if close[-1] > float(_upper_k.iloc[-1]):
                        signals_short.append(f"keltner_upper_{tf}")
                else:  # breakout
                    if close[-1] > float(_upper_k.iloc[-1]):
                        signals_long.append(f"keltner_breakout_up_{tf}")
                    if close[-1] < float(_lower_k.iloc[-1]):
                        signals_short.append(f"keltner_breakout_dn_{tf}")

        # VWAP crossover — price crossing volume-weighted average price.
        # Uses a rolling window as proxy (crypto trades 24/7, no daily reset).
        # Family: "vwap"
        if signals_cfg.get("vwap", {}).get("enabled", False):
            vwap_period = signals_cfg["vwap"].get("period", 20)
            if len(close) >= vwap_period + 1 and len(volume) == len(close):
                _tp  = (pd.Series(high) + pd.Series(low) + pd.Series(close)) / 3
                _vol = pd.Series(volume)
                _vwap = (_tp * _vol).rolling(vwap_period).sum() / (_vol.rolling(vwap_period).sum() + 1e-9)
                vwap_now  = float(_vwap.iloc[-1])
                vwap_prev = float(_vwap.iloc[-2])
                c_now  = close[-1]
                c_prev = close[-2] if len(close) >= 2 else close[-1]
                if c_now > vwap_now and c_prev <= vwap_prev:
                    signals_long.append(f"vwap_cross_up_{tf}")
                elif c_now < vwap_now and c_prev >= vwap_prev:
                    signals_short.append(f"vwap_cross_dn_{tf}")

        # CCI — Commodity Channel Index. Measures deviation of price from its mean.
        # |CCI| > 100 signals an unusual (potentially trending) price move.
        # Family: "cci"
        if signals_cfg.get("cci", {}).get("enabled", False):
            cci_period = signals_cfg["cci"].get("period", 20)
            cci_ob     = signals_cfg["cci"].get("overbought", 100)
            cci_os     = signals_cfg["cci"].get("oversold", -100)
            if len(close) >= cci_period:
                _tp  = (pd.Series(high) + pd.Series(low) + pd.Series(close)) / 3
                _ma  = _tp.rolling(cci_period).mean()
                _md  = _tp.rolling(cci_period).apply(lambda x: np.mean(np.abs(x - x.mean())), raw=True)
                _cci = (_tp - _ma) / (0.015 * _md + 1e-9)
                cci_val = float(_cci.iloc[-1])
                if cci_val < cci_os:
                    signals_long.append(f"cci_oversold_{tf}")
                elif cci_val > cci_ob:
                    signals_short.append(f"cci_overbought_{tf}")

        # Parabolic SAR — dynamic trailing stop-and-reverse system.
        # Price above SAR = bullish; price below SAR = bearish.
        # Family: "psar"
        if signals_cfg.get("psar", {}).get("enabled", False):
            psar_step = signals_cfg["psar"].get("step", 0.02)
            psar_max  = signals_cfg["psar"].get("max_step", 0.2)
            if len(close) >= 20:
                _, _pt = _calc_psar(high, low, close, psar_step, psar_max)
                if _pt[-1] == 1:
                    signals_long.append(f"psar_bull_{tf}")
                elif _pt[-1] == -1:
                    signals_short.append(f"psar_bear_{tf}")

    long_confluence = len(set(s.split("_")[0] for s in signals_long))
    short_confluence = len(set(s.split("_")[0] for s in signals_short))

    # ── Fix #2: Block bbands+rsi without supertrend (WR=29%, -7.6% total PnL) ──────
    # The bbands+rsi 2-signal combo without supertrend fires too often in ranging
    # markets and historically underperforms. Require supertrend as a mandatory
    # 3rd signal family when bbands+rsi are the only two families.
    _long_families = set(s.split("_")[0] for s in signals_long)
    _short_families = set(s.split("_")[0] for s in signals_short)
    _bbands_rsi_only_long = _long_families == {"bbands", "rsi"} and "supertrend" not in _long_families
    _bbands_rsi_only_short = _short_families == {"bbands", "rsi"} and "supertrend" not in _short_families
    if _bbands_rsi_only_long:
        logger.debug(f"{asset}: bbands+rsi without supertrend blocked (require supertrend as 3rd family)")
        long_confluence = 0  # force no-entry
    if _bbands_rsi_only_short:
        logger.debug(f"{asset}: bbands+rsi short without supertrend blocked")
        short_confluence = 0

    go_long = (long_confluence >= confluence_required and
               tfs_with_data >= timeframes_required and
               direction_cfg in ("long", "both"))
    go_short = (short_confluence >= short_confluence_required and
                tfs_with_data >= timeframes_required and
                direction_cfg in ("short", "both"))

    if go_long and go_short:
        # Tie-break: higher raw signal count wins; equal → use 1h bar candle direction
        if len(signals_short) > len(signals_long):
            go_long = False
        elif len(signals_long) > len(signals_short):
            go_short = False
        else:
            _df1 = ohlcv_multi.get("1h")
            if _df1 is not None and len(_df1) > 0:
                _last = _df1.iloc[-1]
                if float(_last["close"]) < float(_last["open"]):
                    go_long = False   # bearish bar → prefer short
                else:
                    go_short = False  # bullish bar → prefer long
            else:
                go_short = False  # fallback

    return {
        "signal": go_long or go_short,
        "direction": "long" if go_long else ("short" if go_short else None),
        "signals_fired": signals_long if go_long else signals_short,
        "confluence_count": long_confluence if go_long else short_confluence,
    }


def evaluate_pending_limit(ohlcv_multi: dict, strategy: dict, asset: str = "") -> dict:
    """
    Detect price approaching BB bands or MA for limit-order entry.
    Returns: {signal: bool, direction: str, limit_price: float, tp_price: float,
              sl_price: float, signal_type: str, signals_fired: list}

    Signal types:
    - bb_lower_limit: price within 0.5% above lower_band -> queue limit buy AT lower_band
      TP = middle_band (MA), SL = lower_band - 0.5*ATR
    - bb_upper_limit: price within 0.5% below upper_band -> queue limit sell AT upper_band
      TP = middle_band (MA), SL = upper_band + 0.5*ATR
    - ma_bounce_long: price within 0.4% above MA + supertrend=bull -> limit buy AT MA
      TP = MA + 1.5*ATR, SL = MA - 0.75*ATR
    - ma_bounce_short: price within 0.4% below MA + supertrend=bear -> limit sell AT MA
      TP = MA - 1.5*ATR, SL = MA + 0.75*ATR
    - pin_bar_long: hammer candle (lower wick > 2x body) on 1h -> limit buy at close
      TP = close + 2*ATR, SL = candle low - 0.1*ATR
    - pin_bar_short: shooting star (upper wick > 2x body) on 1h -> limit sell at close
      TP = close - 2*ATR, SL = candle high + 0.1*ATR
    """
    entry_cfg = strategy.get("entry", {})
    signals_cfg = entry_cfg.get("signals", {})
    # Respect per-asset direction override for limit entries too
    asset_overrides_lim = strategy.get("per_asset_overrides", {}).get(asset, {})
    direction_cfg = asset_overrides_lim.get("direction", strategy.get("direction", "both"))
    # NOTE: regime is not passed here — caller in run_loop must call _is_regime_allowed
    # BEFORE calling evaluate_pending_limit. This function trusts the caller has done so.
    # Direct callers outside run_loop must perform their own regime check.

    # Use 1h as primary timeframe for limit signals
    df_1h = ohlcv_multi.get("1h")
    df_4h = ohlcv_multi.get("4h")

    if df_1h is None or len(df_1h) < 30:
        return {"signal": False}

    close_1h = df_1h["close"].values
    high_1h = df_1h["high"].values
    low_1h = df_1h["low"].values
    price = float(close_1h[-1])

    # BB on 1h
    period = signals_cfg.get("bbands", {}).get("period", 20)
    std_mult = signals_cfg.get("bbands", {}).get("std_mult", 2.0)
    closes_s = pd.Series(close_1h)
    ma = closes_s.rolling(period).mean().iloc[-1]
    std = closes_s.rolling(period).std().iloc[-1]
    if not std or np.isnan(std) or np.isnan(ma):
        return {"signal": False}

    lower_band = ma - std_mult * std
    upper_band = ma + std_mult * std

    # ATR on 1h (14-period)
    tr_arr = np.zeros(len(close_1h))
    tr_arr[0] = high_1h[0] - low_1h[0]
    tr_arr[1:] = np.maximum.reduce([
        high_1h[1:] - low_1h[1:],
        np.abs(high_1h[1:] - close_1h[:-1]),
        np.abs(low_1h[1:] - close_1h[:-1]),
    ])
    atr_1h = float(np.mean(tr_arr[-14:]))

    proximity_pct = 0.005  # 0.5% proximity threshold

    # ── BB lower band limit (long) ─────────────────────────────────────────
    if (direction_cfg in ("long", "both") and
            signals_cfg.get("bbands", {}).get("enabled", True) and
            price > lower_band and
            (price - lower_band) / price < proximity_pct):
        # Confirm RSI is not deeply oversold already (don't double-enter)
        rsi_ok = True
        if signals_cfg.get("rsi", {}).get("enabled", True):
            delta = pd.Series(close_1h).diff()
            gain = delta.clip(lower=0).rolling(14).mean()
            loss = (-delta.clip(upper=0)).rolling(14).mean()
            rs = gain / (loss + 1e-9)
            rsi = 100 - (100 / (1 + rs))
            rsi_val = float(rsi.iloc[-1])
            rsi_ok = rsi_val < 50  # approaching oversold but not already through the band
        if rsi_ok:
            sl_price = lower_band - 0.5 * atr_1h
            return {
                "signal": True, "direction": "long",
                "limit_price": round(lower_band, 8),
                "tp_price": round(float(ma), 8),
                "sl_price": round(sl_price, 8),
                "signal_type": "bb_lower_limit",
                "signals_fired": ["bb_lower_limit_1h"],
            }

    # ── BB upper band limit (short) ────────────────────────────────────────
    if (direction_cfg in ("short", "both") and
            signals_cfg.get("bbands", {}).get("enabled", True) and
            price < upper_band and
            (upper_band - price) / price < proximity_pct):
        rsi_ok = True
        if signals_cfg.get("rsi", {}).get("enabled", True):
            delta = pd.Series(close_1h).diff()
            gain = delta.clip(lower=0).rolling(14).mean()
            loss = (-delta.clip(upper=0)).rolling(14).mean()
            rs = gain / (loss + 1e-9)
            rsi = 100 - (100 / (1 + rs))
            rsi_val = float(rsi.iloc[-1])
            rsi_ok = rsi_val > 50
        if rsi_ok:
            sl_price = upper_band + 0.5 * atr_1h
            return {
                "signal": True, "direction": "short",
                "limit_price": round(upper_band, 8),
                "tp_price": round(float(ma), 8),
                "sl_price": round(sl_price, 8),
                "signal_type": "bb_upper_limit",
                "signals_fired": ["bb_upper_limit_1h"],
            }

    # ── MA bounce (long): pullback to MA + supertrend bullish ──────────────
    if (direction_cfg in ("long", "both") and
            df_4h is not None and len(df_4h) >= 30 and
            price > float(ma) and
            (price - float(ma)) / price < proximity_pct):
        # Check supertrend on 4h is bullish
        close_4h = df_4h["close"].values
        high_4h = df_4h["high"].values
        low_4h = df_4h["low"].values
        if signals_cfg.get("supertrend", {}).get("enabled", True):
            st_period = signals_cfg.get("supertrend", {}).get("period", 10)
            st_mult = signals_cfg.get("supertrend", {}).get("multiplier", 3.0)
            if len(close_4h) >= st_period + 1:
                _, st_dir = calc_supertrend(high_4h, low_4h, close_4h, st_period, st_mult)
                if st_dir[-1] == 1:  # bullish
                    tp_price = float(ma) + 1.5 * atr_1h
                    sl_price = float(ma) - 0.75 * atr_1h
                    return {
                        "signal": True, "direction": "long",
                        "limit_price": round(float(ma), 8),
                        "tp_price": round(tp_price, 8),
                        "sl_price": round(sl_price, 8),
                        "signal_type": "ma_bounce_long",
                        "signals_fired": ["ma_bounce_long_1h", "supertrend_bull_4h"],
                    }

    # ── MA bounce (short): rally to MA + supertrend bearish ───────────────
    # GATE: ma_bounce.short_enabled defaults True but set False in strategy to disable.
    # Historical WR = 19%, -1% total PnL — disabled until enough data shows improvement.
    if (direction_cfg in ("short", "both") and
            signals_cfg.get("ma_bounce", {}).get("short_enabled", True) and
            df_4h is not None and len(df_4h) >= 30 and
            price < float(ma) and
            (float(ma) - price) / price < proximity_pct):
        close_4h = df_4h["close"].values
        high_4h = df_4h["high"].values
        low_4h = df_4h["low"].values
        if signals_cfg.get("supertrend", {}).get("enabled", True):
            st_period = signals_cfg.get("supertrend", {}).get("period", 10)
            st_mult = signals_cfg.get("supertrend", {}).get("multiplier", 3.0)
            if len(close_4h) >= st_period + 1:
                _, st_dir = calc_supertrend(high_4h, low_4h, close_4h, st_period, st_mult)
                if st_dir[-1] == -1:  # bearish
                    tp_price = float(ma) - 1.5 * atr_1h
                    sl_price = float(ma) + 0.75 * atr_1h
                    return {
                        "signal": True, "direction": "short",
                        "limit_price": round(float(ma), 8),
                        "tp_price": round(tp_price, 8),
                        "sl_price": round(sl_price, 8),
                        "signal_type": "ma_bounce_short",
                        "signals_fired": ["ma_bounce_short_1h", "supertrend_bear_4h"],
                    }

    # ── Pin bar / spike reversal on 1h ─────────────────────────────────────
    if len(close_1h) >= 3:
        o = df_1h["open"].values[-1] if "open" in df_1h.columns else close_1h[-2]
        h = high_1h[-1]
        l = low_1h[-1]
        c = close_1h[-1]
        body = abs(c - o)
        upper_wick = h - max(c, o)
        lower_wick = min(c, o) - l
        min_body = atr_1h * 0.1  # avoid doji noise

        # Hammer: lower wick > 2x body, small upper wick, price near lower_band
        if (direction_cfg in ("long", "both") and
                body > min_body and
                lower_wick > 2 * body and
                upper_wick < body and
                price < float(ma)):  # below MA = mean-reversion candidate
            tp_price = c + 2.0 * atr_1h
            sl_price = l - 0.1 * atr_1h
            return {
                "signal": True, "direction": "long",
                "limit_price": round(c, 8),
                "tp_price": round(tp_price, 8),
                "sl_price": round(sl_price, 8),
                "signal_type": "pin_bar_long",
                "signals_fired": ["pin_bar_hammer_1h"],
            }

        # Shooting star: upper wick > 2x body, small lower wick, price near upper_band
        # GATE: pin_bar.short_enabled defaults True but disabled via strategy (0% WR historically).
        if (direction_cfg in ("short", "both") and
                signals_cfg.get("pin_bar", {}).get("short_enabled", True) and
                body > min_body and
                upper_wick > 2 * body and
                lower_wick < body and
                price > float(ma)):  # above MA = mean-reversion candidate
            tp_price = c - 2.0 * atr_1h
            sl_price = h + 0.1 * atr_1h
            return {
                "signal": True, "direction": "short",
                "limit_price": round(c, 8),
                "tp_price": round(tp_price, 8),
                "sl_price": round(sl_price, 8),
                "signal_type": "pin_bar_short",
                "signals_fired": ["pin_bar_shooting_star_1h"],
            }

    return {"signal": False}


def check_pending_limit_fills(pending_limits: list, current_ohlcv: dict, current_prices: dict) -> tuple:
    """
    Check if any pending limit orders have been filled based on the current bar's high/low.
    A limit buy is filled if the bar's LOW touched or went below the limit_price.
    A limit sell is filled if the bar's HIGH touched or went above the limit_price.

    Returns: (filled_positions, still_pending)
    filled_positions have entry_price set to the limit_price (maker fill).
    Orders expire after max_pending_bars bars unfilled.
    """
    MAX_PENDING_BARS = 4  # cancel unfilled limits after 4 bars (~4 hours on 1h)
    filled = []
    still_pending = []

    for order in pending_limits:
        asset = order["asset"]
        limit_price = float(order["limit_price"])
        direction = order["direction"]
        bars_pending = (order.get("bars_pending") or 0) + 1
        order["bars_pending"] = bars_pending

        # Get current bar high/low from 1h OHLCV
        ohlcv = current_ohlcv.get(asset, {})
        df_1h = ohlcv.get("1h") if ohlcv else None

        filled_this_bar = False
        if df_1h is not None and len(df_1h) > 0:
            bar_low = float(df_1h["low"].iloc[-1])
            bar_high = float(df_1h["high"].iloc[-1])

            if direction == "long" and bar_low <= limit_price:
                filled_this_bar = True
            elif direction == "short" and bar_high >= limit_price:
                filled_this_bar = True
        else:
            # Fallback: use current ticker price
            ticker_price = current_prices.get(asset)
            if ticker_price:
                if direction == "long" and ticker_price <= limit_price:
                    filled_this_bar = True
                elif direction == "short" and ticker_price >= limit_price:
                    filled_this_bar = True

        if filled_this_bar:
            # Convert pending order to an open position with maker entry price
            position = dict(order)
            position["entry_price"] = limit_price
            position["entry_type"] = "limit"
            position["bars_held"] = 0
            position.pop("bars_pending", None)
            position.pop("limit_price", None)
            position.pop("signal_type", None)
            # Use stored TP/SL from the pending order
            filled.append(position)
        elif bars_pending >= MAX_PENDING_BARS:
            pass  # Expired — drop silently
        else:
            still_pending.append(order)

    return filled, still_pending


async def _open_position_live(asset: str, exch: str, direction: str, price: float,
                              position_size_pct: float, stop_price: float, strategy: dict) -> dict:
    """
    Place a real cross-margin market entry (long=buy / short=sell), auto-borrowing
    via MARGIN_BUY. Returns {qty, leverage, order_id, stop_order_id}.

    Cross margin has no reduceOnly/closePosition stop orders, so there is no
    exchange-side protective stop — the loop's software stop (check_exits, ~60 s)
    sends the flatten order. stop_order_id is always None here.

    Dynamic, capacity-aware sizing (all USD):
        per_trade   = equity_usd × position_size_pct × leverage   (risk per trade)
        max_total   = equity_usd × max_total_exposure_mult         (aggregate short cap)
        available   = max_total − liability_usd                    (shrinks as you stack)
        notional    = min(per_trade, available, max_notional_usd)
    New entries are blocked when marginLevel < margin_level_floor, or when the
    available capacity is below min_notional_usd (nothing meaningful left to deploy).
    Raises on any failure so the caller skips recording a non-existent position.
    """
    from hermes_trading.adapters.router import get_exchange_adapter
    exec_cfg = strategy.get("execution", {})
    leverage = int(exec_cfg.get("leverage", 1))
    max_notional = float(exec_cfg.get("max_notional_usd", 20))
    max_total_mult = float(exec_cfg.get("max_total_exposure_mult", 1.0))
    margin_floor = float(exec_cfg.get("margin_level_floor", 3.0))
    min_notional = float(exec_cfg.get("min_notional_usd", 6.0))

    adapter = get_exchange_adapter(asset, exchange_override="binance_margin")
    try:
        st = await adapter.fetch_margin_state()
        equity, liab, mlevel = st["equity_usd"], st["liability_usd"], st["margin_level"]
        if equity <= 0:
            raise RuntimeError(f"Cross-margin equity is ${equity:.2f} — fund it before live trading")
        # Safety floor: refuse to add risk when the account is already stretched.
        if mlevel < margin_floor:
            raise RuntimeError(
                f"marginLevel {mlevel:.2f} < floor {margin_floor} — blocking new entry to protect account"
            )
        per_trade = equity * position_size_pct * leverage
        available = max(0.0, equity * max_total_mult - liab)
        notional = min(per_trade, available, max_notional)
        if notional < min_notional:
            raise RuntimeError(
                f"available capacity ${available:.2f} (notional ${notional:.2f} < min ${min_notional}) "
                f"— equity=${equity:.2f} liability=${liab:.2f} fully allocated"
            )
        qty = round(notional / price, 6)
        order = await adapter.open_position(asset, direction, qty, leverage=leverage)
        logger.info(
            f"LIVE ENTRY (margin): {asset} {direction} qty={qty} (~${notional:.2f}) "
            f"[equity=${equity:.0f} liab=${liab:.0f} avail=${available:.0f} mlevel={mlevel:.1f}] "
            f"order_id={order.get('id', 'n/a')}"
        )
        return {"qty": qty, "leverage": leverage,
                "order_id": order.get("id"), "stop_order_id": None}
    finally:
        if hasattr(adapter, "close"):
            await adapter.close()


async def _close_position_live(pos: dict) -> None:
    """Flatten a live cross-margin position with a market order (auto-repays loan)."""
    qty = pos.get("live_qty")
    if not qty:
        return  # paper position or no recorded fill — nothing to flatten
    from hermes_trading.adapters.router import get_exchange_adapter
    adapter = get_exchange_adapter(pos["asset"], exchange_override="binance_margin")
    try:
        await adapter.close_position(pos["asset"], pos["direction"], qty)
        logger.info(f"LIVE EXIT (margin): {pos['asset']} {pos['direction']} flattened qty={qty}")
    finally:
        if hasattr(adapter, "close"):
            await adapter.close()


def check_exits(open_positions: list, current_prices: dict, strategy: dict) -> list:
    """Check each open position for exit conditions. Returns list of closed positions."""
    exit_cfg = strategy.get("exit", {})
    stop_pct = exit_cfg.get("stop_loss_pct", 2.0) / 100
    tp_r = exit_cfg.get("take_profit_r", 2.0)
    max_bars = exit_cfg.get("max_bars", 480)
    max_bars_hours = exit_cfg.get("max_bars_hours", None)  # NEW: max hours before force-close
    trailing_enabled = exit_cfg.get("trailing_stop_enabled", False)

    closed = []
    still_open = []

    for pos in open_positions:
        asset = pos["asset"]
        price = current_prices.get(asset)
        if price is None:
            still_open.append(pos)
            continue

        entry = float(pos["entry_price"])
        direction = pos["direction"]
        bars_held = (pos.get("bars_held") or 0) + 1
        pos["bars_held"] = bars_held

        # Use stored stop/TP levels if available (set at entry with per-asset overrides).
        # Fall back to recomputing from global strategy config for legacy positions.
        if pos.get("stop_loss") and pos.get("take_profit"):
            stop_price = float(pos["stop_loss"])
            tp_price   = float(pos["take_profit"])
            risk = abs(entry - stop_price)   # needed by trailing-stop fallback below
        else:
            stop_price = entry * (1 - stop_pct) if direction == "long" else entry * (1 + stop_pct)
            risk = abs(entry - stop_price)
            tp_price = entry + (risk * tp_r) if direction == "long" else entry - (risk * tp_r)

        exit_reason = None
        if direction == "long":
            if price <= stop_price:
                exit_reason = "stop_loss"
            elif price >= tp_price:
                exit_reason = "take_profit"
        else:
            if price >= stop_price:
                exit_reason = "stop_loss"
            elif price <= tp_price:
                exit_reason = "take_profit"

        # NEW: Max bars/hours check — force close if trade stalled too long
        force_close_stalled = False
        if max_bars_hours is not None and bars_held >= max_bars_hours * 60:  # convert hours to 1-min bars
            # Check if price moved meaningfully toward TP
            if direction == "long":
                progress_pct = (price - entry) / abs(tp_price - entry) * 100 if tp_price != entry else 0
            else:
                progress_pct = (entry - price) / abs(entry - tp_price) * 100 if entry != tp_price else 0
            
            # Force close if less than 25% progress toward TP after max_bars_hours
            if progress_pct < 25:
                exit_reason = "max_duration_stalled"
                force_close_stalled = True
                logger.warning(
                    f"{asset} {direction}: Force-closed after {bars_held} bars ({bars_held/60:.1f}h) "
                    f"— only {progress_pct:.1f}% progress toward TP"
                )

        # Legacy max_bars timeout (keep for backward compatibility)
        if not exit_reason and bars_held >= max_bars:
            exit_reason = "max_bars"

        if trailing_enabled and exit_reason is None:
            trail_mult = exit_cfg.get("trailing_stop_atr_mult", 2.0)
            atr = pos.get("entry_atr") or risk   # entry_atr may be None (Supabase null) — fall back to risk
            trail_stop = (pos.get("peak_price", entry) - trail_mult * atr
                          if direction == "long"
                          else pos.get("trough_price", entry) + trail_mult * atr)
            if direction == "long":
                pos["peak_price"] = max(pos.get("peak_price", entry), price)
                if price <= trail_stop:
                    exit_reason = "trailing"
            else:
                pos["trough_price"] = min(pos.get("trough_price", entry), price)
                if price >= trail_stop:
                    exit_reason = "trailing"

        if exit_reason:
            pnl_pct = ((price - entry) / entry * 100) if direction == "long" else ((entry - price) / entry * 100)
            pos.update({"exit_price": price, "exit_reason": exit_reason,
                        "pnl_pct": round(pnl_pct, 4),
                        "closed_at": datetime.now(timezone.utc).isoformat()})
            closed.append(pos)
        else:
            still_open.append(pos)

    return closed, still_open


async def run_loop(goal: dict, exchange: str, asset_override: Optional[str], mode: str):
    from hermes_trading.regime import classify
    from hermes_trading.adapters.macro import fetch as fetch_macro

    sb = get_supabase()
    strategy = load_strategy()
    failure_counts = {}

    # Recover open positions from Supabase on startup (survives restarts/redeploys)
    open_positions = []
    pending_limits: list = []   # limit orders queued but not yet filled
    _asset_ohlcv_cache: dict = {}  # per-asset OHLCV snapshot for limit fill checks
    _stop_loss_cooldown: dict = {}  # asset -> timestamp of last stop_loss exit (prevents re-entry loops)
    try:
        if sb:
            res = sb.table("trades").select("*").is_("closed_at", "null").execute()
            raw_open = res.data or []
            if raw_open:
                logger.info(f"Recovered {len(raw_open)} open position(s) from Supabase on startup")
            # ── Staleness guard ──────────────────────────────────────────────
            # Any position older than max_bars × LOOP_INTERVAL is a ghost from
            # a previous container.  Auto-close it as purged_stale_duplicate so
            # it doesn't skew live exit checks or reflection.
            _strat_tmp = load_strategy()
            _max_bars = _strat_tmp.get("exit", {}).get("max_bars", 480)
            _max_age_s = _max_bars * LOOP_INTERVAL
            _now_iso = datetime.now(timezone.utc)
            for pos in raw_open:
                created_raw = pos.get("created_at") or pos.get("opened_at")
                if created_raw:
                    try:
                        created_dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                        age_s = (_now_iso - created_dt).total_seconds()
                        if age_s > _max_age_s:
                            logger.warning(
                                f"Purging stale ghost position {pos.get('id')} "
                                f"({pos.get('asset')} {pos.get('direction')}, "
                                f"age={age_s/3600:.1f}h > max {_max_age_s/3600:.1f}h)"
                            )
                            close_patch = {
                                "closed_at": _now_iso.isoformat(),
                                "exit_price": pos.get("entry_price"),
                                "pnl_pct": 0.0,
                                "exit_reason": "purged_stale_duplicate",
                            }
                            append_local(TRADES_FILE, {**pos, **close_patch})
                            if sb:
                                update_supabase(sb, "trades", pos["id"], close_patch)
                            continue
                    except Exception as e_age:
                        logger.debug(f"Could not parse created_at for staleness check: {e_age}")
                open_positions.append(pos)
            if open_positions:
                logger.info(f"Kept {len(open_positions)} fresh open position(s) after staleness purge")
        if not open_positions and TRADES_FILE.exists():
            # Fallback: recover from local JSONL
            seen_ids = set()
            candidates = []
            with open(TRADES_FILE) as f:
                for line in f:
                    try:
                        r = json.loads(line)
                        candidates.append(r)
                    except Exception:
                        pass
            # Build open set: entries without a matching closed record
            closed_ids = {r["id"] for r in candidates if r.get("closed_at")}
            open_positions = [r for r in candidates
                              if r.get("entry_price") and r["id"] not in closed_ids
                              and r["id"] not in seen_ids
                              and not seen_ids.add(r["id"])]
            if open_positions:
                logger.info(f"Recovered {len(open_positions)} open position(s) from local JSONL on startup")
    except Exception as e:
        logger.warning(f"Could not recover open positions on startup: {e} — starting fresh")
    last_reflection_time = time.time()
    trades_since_reflection = 0
    reflection_every = goal.get("reflection_every", 6)
    reflection_timeout = goal.get("reflection_timeout_days", 7) * 86400

    # Build asset list
    if asset_override:
        assets_binance = [asset_override] if exchange in ("binance", "both") else []
        assets_ibkr = [asset_override] if exchange in ("ibkr", "both") else []
    else:
        goal_assets = goal.get("asset", {})
        assets_binance = goal_assets.get("binance", []) if exchange in ("binance", "both") else []
        assets_ibkr = goal_assets.get("ibkr", []) if exchange in ("ibkr", "both") else []

    all_assets = [(a, "binance") for a in assets_binance] + [(a, "ibkr") for a in assets_ibkr]

    logger.info(f"Trading assets: {all_assets}")
    logger.info(f"Reflection every {reflection_every} trades or {goal.get('reflection_timeout_days', 7)} days")

    last_regimes: dict[str, str] = {}
    iteration = 0
    _daily_pnl_pct: float = 0.0        # accumulated intraday PnL %
    _daily_reset_date: str = ""        # ISO date string of last reset
    _daily_halt: bool = False          # True = daily loss limit hit, skip entries
    while True:
        iteration += 1
        loop_start = time.time()
        logger.info(f"--- Loop iteration {iteration} ---")

        # ── Daily loss circuit breaker ────────────────────────────────────────
        # Reset at UTC midnight; halt new entries if intraday PnL ≤ -3%.
        _today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if _today != _daily_reset_date:
            _daily_pnl_pct = 0.0
            _daily_reset_date = _today
            _daily_halt = False
            logger.info(f"Daily PnL counter reset for {_today}")
        _daily_halt_threshold = float(os.getenv("HERMES_DAILY_LOSS_HALT", str(DAILY_LOSS_HALT_PCT)))
        if _daily_pnl_pct <= _daily_halt_threshold and not _daily_halt:
            _daily_halt = True
            msg = (
                f"🛑 DAILY LOSS CIRCUIT BREAKER\n"
                f"Intraday PnL = {_daily_pnl_pct:.2f}% ≤ {_daily_halt_threshold:.1f}%\n"
                f"New entries HALTED for {_today}. Existing positions still managed."
            )
            logger.warning(msg.replace("\n", " | "))
            _send_telegram_alert(msg)
        if _daily_halt:
            logger.info(f"Daily halt active ({_daily_pnl_pct:.2f}%) — skipping entries this tick")

        try:
            strategy = load_strategy()  # Reload on each iteration to pick up Hermes changes
        except Exception as e:
            logger.error(f"Failed to reload strategy: {e}")

        current_prices = {}

        # Fetch macro data
        macro = await safe_fetch(lambda: fetch_macro(), "macro", failure_counts)
        vix = macro.get("vix") if macro else None
        vix_max = strategy.get("macro_filter", {}).get("vix_max", 35.0)
        macro_ok = (vix is None or vix < vix_max)
        if not macro_ok:
            logger.info(f"Macro filter: VIX={vix} > {vix_max} — skipping entries this cycle")

        for asset_idx, (asset, exch) in enumerate(all_assets):
            if asset_idx > 0:
                await asyncio.sleep(1.0)  # 1 s between assets — spread requests

            try:
                # Fetch OHLCV via candle-interval cache (zero API calls when warm)
                ohlcv = await _fetch_ohlcv_multi_cached(asset, exch, failure_counts)
                _asset_ohlcv_cache[asset] = ohlcv

                # Skip if we have no data at all for any timeframe
                if not any(ohlcv.get(tf) is not None for tf in ("1h", "4h", "daily")):
                    logger.debug("%s: no OHLCV data available — skipping", asset)
                    continue

                # Current price: fetch live ticker for accurate exit checks.
                # The 1h OHLCV close can be up to 60 min stale, which means
                # stop-loss / take-profit levels are never hit in backtesting.
                # We fetch one lightweight ticker call per asset per loop tick;
                # OHLCV stays cached as before (signal evaluation only).
                try:
                    from hermes_trading.adapters.router import get_exchange_adapter as _get_adapter
                    _ticker_adapter = _get_adapter(asset, exchange_override=exch)
                    _ticker = await safe_fetch(
                        lambda a=asset, ex=_ticker_adapter: ex.fetch_ticker(a),
                        f"ticker_{asset}",
                        failure_counts,
                    )
                    if hasattr(_ticker_adapter, "close"):
                        try:
                            await _ticker_adapter.close()
                        except Exception:
                            pass
                    if _ticker and _ticker.get("last"):
                        current_prices[asset] = float(_ticker["last"])
                        logger.debug(f"{asset}: live ticker price={current_prices[asset]}")
                    else:
                        raise ValueError("No last price from ticker")
                except Exception as _te:
                    logger.debug(f"{asset}: ticker fetch failed ({_te}) — falling back to 1h close")
                    for _tf in ("1h", "4h", "daily"):
                        _df = ohlcv.get(_tf)
                        if _df is not None and len(_df) > 0:
                            current_prices[asset] = float(_df["close"].iloc[-1])
                            break

                daily_df = ohlcv.get("daily")

                # Classify regime using daily OHLCV
                regime = "unknown"
                if daily_df is not None and len(daily_df) >= 30:
                    _df = daily_df  # capture for lambda closure
                    regime = await safe_fetch(lambda: classify(_df), f"regime_{asset}", failure_counts) or "unknown"
                last_regimes[asset] = regime

                # ── Unified regime gate (Fix #1) ─────────────────────────────
                # _is_regime_allowed covers: global blocked_regimes, per-asset
                # blocked_regimes, per-asset direction=none, and unknown regime.
                # This single call gates BOTH market entries AND limit entries.
                if not _is_regime_allowed(asset, regime, strategy):
                    logger.info(
                        f"{asset}: regime={regime} blocked by regime gate — skipping all entries"
                    )
                    continue

                # Evaluate entry — skip if already holding a position on this asset
                already_open = any(p["asset"] == asset for p in open_positions)
                if already_open:
                    logger.debug(f"{asset}: position already open — skipping entry")
                    continue

                # Skip if asset is in stop_loss cooldown (30 min after a stop_loss exit)
                COOLDOWN_SECS = 1800  # 30 minutes
                if asset in _stop_loss_cooldown:
                    elapsed = time.time() - _stop_loss_cooldown[asset]
                    if elapsed < COOLDOWN_SECS:
                        remaining = int(COOLDOWN_SECS - elapsed)
                        logger.debug(f"{asset}: stop_loss cooldown active — {remaining}s remaining")
                        continue
                    else:
                        del _stop_loss_cooldown[asset]  # cooldown expired

                if macro_ok and not _daily_halt:
                    entry_signal = evaluate_entry(ohlcv, strategy, asset=asset)
                    if entry_signal["signal"]:
                        price = current_prices.get(asset, 0)
                        if price == 0:
                            continue

                        # Per-asset exit overrides — calibrated from live data
                        asset_overrides = strategy.get("per_asset_overrides", {}).get(asset, {})
                        asset_exit = asset_overrides.get("exit", {})
                        exit_cfg_base = strategy.get("exit", {})
                        eff_stop_pct = asset_exit.get(
                            "stop_loss_pct", exit_cfg_base.get("stop_loss_pct", 1.5)
                        ) / 100
                        eff_tp_r = asset_exit.get(
                            "take_profit_r", exit_cfg_base.get("take_profit_r", 1.2)
                        )
                        use_dynamic_sl = exit_cfg_base.get("use_dynamic_sl", False)
                        dynamic_sl_atr_mult = exit_cfg_base.get("dynamic_sl_atr_mult", 1.5)

                        # Calculate ATR for both stop-loss and position sizing
                        # Position sizing
                        sizing = strategy.get("position_sizing", {})
                        method = sizing.get("method", "atr_based")
                        base_risk = sizing.get("base_risk_pct", 1.0) / 100
                        max_pos = sizing.get("max_position_pct", 10.0) / 100
                        
                        # Calculate ATR upfront (needed for both dynamic SL and position sizing)
                        atr = None
                        if daily_df is not None and len(daily_df) > 14:
                            _h = daily_df["high"].values
                            _l = daily_df["low"].values
                            _c = daily_df["close"].values
                            tr = np.maximum(_h[1:] - _l[1:],
                                  np.maximum(np.abs(_h[1:] - _c[:-1]),
                                             np.abs(_l[1:] - _c[:-1])))
                            atr = float(np.mean(tr[-14:]))
                        
                        # Use dynamic or fixed stop-loss
                        if use_dynamic_sl and atr is not None:
                            # Dynamic SL: Entry ± (ATR × multiplier)
                            dynamic_sl_pips = atr * dynamic_sl_atr_mult
                            effective_stop_pct = dynamic_sl_pips / price
                        else:
                            # Fallback to fixed %
                            effective_stop_pct = eff_stop_pct
                            if atr is None:
                                atr = price * eff_stop_pct  # fallback for position sizing
                        
                        if method == "fixed":
                            position_size_pct = min(base_risk, max_pos)
                        else:
                            # atr_based (kelly requires trade history — falls back to atr_based)
                            atr_mult = sizing.get("atr_multiplier", 1.5)
                            position_size_pct = min(
                                base_risk / (atr_mult * atr / price) if atr > 0 else max_pos,
                                max_pos
                            )
                        # ── Fix #2: Stabilized position sizing ───────────────────────────
                        # Fixed-fractional baseline: risk base_risk_pct of capital per trade.
                        # The stop-loss percentage defines how much of the position is at risk,
                        # so: position_size = base_risk / stop_pct.
                        # ATR modulates within ±30% of that baseline to adapt to volatility
                        # without the denominator instability of the pure ATR formula.
                        # Hard floor: min_position_pct (default 0.5%), hard cap: max_position_pct (default 3%).
                        _min_pos = sizing.get("min_position_pct", 0.5) / 100
                        _hard_cap = min(max_pos, 0.03)  # absolute cap at 3% regardless of config
                        # Fixed-fractional base
                        _ff_size = base_risk / eff_stop_pct if eff_stop_pct > 0 else _hard_cap
                        if method != "fixed":
                            # ATR adjustment: scale within ±30% of fixed-fractional base
                            _atr_ratio = (atr_mult * atr / price) / eff_stop_pct if eff_stop_pct > 0 else 1.0
                            _atr_scale = max(0.7, min(1.3, 1.0 / _atr_ratio if _atr_ratio > 0 else 1.0))
                            position_size_pct = _ff_size * _atr_scale
                        else:
                            position_size_pct = _ff_size
                        position_size_pct = max(_min_pos, min(position_size_pct, _hard_cap))

                        trade = {
                            # Use a real UUID so the row is accepted whether the
                            # Supabase `id` column is uuid or text. The original
                            # human-readable identifier moves to `trade_ref`.
                            "id": str(uuid.uuid4()),
                            "trade_ref": f"{asset}_{exch}_{int(time.time())}",
                            "asset": asset,
                            "exchange": exch,
                            "direction": entry_signal["direction"],
                            "entry_price": price,
                            "stop_loss": price * (1 - effective_stop_pct) if entry_signal["direction"] == "long" else price * (1 + effective_stop_pct),
                            "take_profit": price * (1 + effective_stop_pct * eff_tp_r) if entry_signal["direction"] == "long" else price * (1 - effective_stop_pct * eff_tp_r),
                            "regime": regime,
                            "strategy_version": strategy.get("version", "01"),
                            # ── Signal tracking ──────────────────────────────
                            # Full list of indicator signals that fired
                            # e.g. ["rsi_oversold_1h", "bbands_lower_4h", "vol_spike_1h"]
                            "signals_fired": entry_signal["signals_fired"],
                            # Indicator families that triggered — easy to group/filter
                            # e.g. "bbands+rsi+volume"
                            "signal_summary": "+".join(sorted(set(
                                s.split("_")[0] for s in entry_signal["signals_fired"]
                            ))),
                            "signal_confluence": entry_signal["confluence_count"],
                            "position_size_pct": round(position_size_pct * 100, 2),
                            "entry_atr": atr,
                            "bars_held": 0,
                            "mode": mode,
                            "created_at": datetime.now(timezone.utc).isoformat(),
                        }

                        # ── Live execution: place the real Futures entry (long=buy /
                        # short=sell) + protective stop BEFORE recording the position.
                        # If the order fails we skip persistence so memory never tracks
                        # a position that doesn't exist on the exchange.
                        _venue = strategy.get("execution", {}).get("venue", "paper")
                        if _venue == "margin" and mode == "live":
                            try:
                                _fill = await _open_position_live(
                                    asset, exch, entry_signal["direction"], price,
                                    trade["position_size_pct"] / 100,
                                    float(trade["stop_loss"]), strategy,
                                )
                                trade["live_qty"] = _fill["qty"]
                                trade["leverage"] = _fill["leverage"]
                                trade["exchange_order_id"] = _fill["order_id"]
                                trade["exchange_stop_order_id"] = _fill["stop_order_id"]
                            except Exception as _ee:
                                logger.error(f"LIVE ENTRY FAILED for {asset}: {_ee} — skipping position")
                                _send_telegram_alert(
                                    f"⚠️ ENTRY FAILED\n{asset} {entry_signal['direction']} @ {price}\n"
                                    f"Error: {_ee}\nNo position opened."
                                )
                                continue

                        logger.info(
                            f"TRADE ENTRY: {asset} {entry_signal['direction']} @ {price} "
                            f"regime={regime} signals=[{trade['signal_summary']}] "
                            f"confluence={trade['signal_confluence']} size={trade['position_size_pct']}%"
                        )
                        _send_telegram_alert(
                            f"📈 <b>ENTRY</b> {asset} {entry_signal['direction'].upper()}\n"
                            f"Price: {price}  |  TP: {trade['take_profit']:.4g}  |  SL: {trade['stop_loss']:.4g}\n"
                            f"Signals: {trade['signal_summary']}  |  v{strategy.get('version','?')}"
                        )
                        append_local(TRADES_FILE, trade)
                        if sb:
                            # Write all tracking fields to Supabase
                            # signals_fired is a list — serialize as JSON string for text columns
                            # bars_held and entry_atr are runtime-only, not persisted
                            sb_payload = {k: v for k, v in trade.items()
                                          if k not in ("bars_held", "entry_atr", "mode")}
                            sb_payload["signals_fired"] = json.dumps(entry_signal["signals_fired"])
                            write_supabase(sb, "trades", sb_payload)
                        open_positions.append(trade)
                        # Note: the exchange-side entry + protective stop are placed
                        # above (live futures only), before persistence.

                    # ── Limit-order entry (maker fees, better R:R) ──────────
                    # Evaluate pending limit signals when no market entry fired
                    # and no limit already queued for this asset.
                    already_pending = any(p["asset"] == asset for p in pending_limits)
                    if macro_ok and not already_open and not already_pending and not entry_signal["signal"]:
                        limit_signal = evaluate_pending_limit(ohlcv, strategy, asset=asset)
                        # ── Fix #1 regime gate on limit path ─────────────────
                        # evaluate_pending_limit() has its own code path and
                        # previously bypassed the regime block. Re-check here so
                        # limit orders are blocked in the same regimes as market orders.
                        if limit_signal["signal"] and not _is_regime_allowed(asset, regime, strategy):
                            logger.info(
                                f"{asset}: limit signal suppressed — regime={regime} is blocked"
                            )
                            limit_signal = {"signal": False}
                        if limit_signal["signal"]:
                            pending_order = {
                                "id": str(uuid.uuid4()),
                                "trade_ref": f"{asset}_{exch}_limit_{int(time.time())}",
                                "asset": asset,
                                "exchange": exch,
                                "direction": limit_signal["direction"],
                                "limit_price": limit_signal["limit_price"],
                                "stop_loss": limit_signal["sl_price"],
                                "take_profit": limit_signal["tp_price"],
                                "regime": regime,
                                "strategy_version": strategy.get("version", "01"),
                                "signals_fired": limit_signal["signals_fired"],
                                "signal_summary": limit_signal["signal_type"],
                                "signal_confluence": 1,
                                "entry_atr": locals().get("atr"),
                                "mode": mode,
                                "created_at": datetime.now(timezone.utc).isoformat(),
                                "bars_pending": 0,
                                "signal_type": limit_signal["signal_type"],
                            }
                            pending_limits.append(pending_order)
                            logger.info(
                                f"LIMIT QUEUED: {asset} {limit_signal['direction']} "
                                f"@ {limit_signal['limit_price']} type={limit_signal['signal_type']} "
                                f"TP={limit_signal['tp_price']} SL={limit_signal['sl_price']}"
                            )

            except ValueError as e:
                err = {"adapter": f"price_{asset}", "error_type": "SchemaError",
                       "message": str(e), "resolved": False,
                       "created_at": datetime.now(timezone.utc).isoformat()}
                logger.error(str(e))
                if sb:
                    write_supabase(sb, "errors", err)

            except Exception as e:
                logger.error(f"Unexpected error for {asset}: {e}")

        # Check exits
        if open_positions and current_prices:
            closed_trades, open_positions = check_exits(open_positions, current_prices, strategy)
            for ct in closed_trades:
                logger.info(f"TRADE EXIT: {ct['asset']} {ct['direction']} pnl={ct['pnl_pct']}% reason={ct['exit_reason']}")
                # Flatten the real futures position (reduceOnly). The exchange stop may
                # have already fired on a stop_loss exit — reduceOnly makes a redundant
                # close a no-op rather than an error.
                if ct.get("live_qty"):
                    try:
                        await _close_position_live(ct)
                    except Exception as _ce:
                        logger.error(f"LIVE EXIT FAILED for {ct['asset']}: {_ce} — flatten manually!")
                        _send_telegram_alert(
                            f"⚠️ EXIT FAILED\n{ct['asset']} {ct['direction']}\n"
                            f"Error: {_ce}\nClose the position manually!"
                        )
                append_local(TRADES_FILE, ct)
                # Accumulate daily PnL for circuit breaker
                _daily_pnl_pct += float(ct.get("pnl_pct") or 0.0)
                # Telegram exit alert
                _pnl = float(ct.get("pnl_pct") or 0.0)
                _emoji = "✅" if _pnl > 0 else "❌"
                _send_telegram_alert(
                    f"{_emoji} <b>EXIT</b> {ct['asset']} {ct['direction'].upper()}\n"
                    f"PnL: {_pnl:+.2f}%  |  Reason: {ct['exit_reason']}\n"
                    f"Day PnL so far: {_daily_pnl_pct:+.2f}%"
                )
                # Prevent re-entry on any losing trade (stop_loss, max_bars, trailing) — re-entry loop fix
                if ct.get("pnl_pct", 0) < 0 and ct["exit_reason"] in ("stop_loss", "max_bars", "trailing"):
                    _stop_loss_cooldown[ct["asset"]] = time.time()
                    logger.info(f"COOLDOWN SET: {ct['asset']} — 30-min re-entry block after {ct['exit_reason']} loss")
                if sb:
                    update_supabase(sb, "trades", ct["id"], {
                        "closed_at": ct["closed_at"],
                        "exit_price": ct["exit_price"],
                        "pnl_pct": ct["pnl_pct"],
                        "exit_reason": ct["exit_reason"],
                    })
                trades_since_reflection += 1


        # Check pending limit order fills
        if pending_limits:
            filled_positions, pending_limits = check_pending_limit_fills(
                pending_limits, _asset_ohlcv_cache, current_prices
            )
            for fp in filled_positions:
                # Compute position size
                _sl = float(fp["stop_loss"])
                _ep = float(fp["entry_price"])
                _risk_per_unit = abs(_ep - _sl) / _ep
                _sizing = strategy.get("position_sizing", {})
                _base_risk = _sizing.get("base_risk_pct", 0.5) / 100
                _max_pos = _sizing.get("max_position_pct", 10.0) / 100
                _pos_size = min(_base_risk / _risk_per_unit if _risk_per_unit > 0 else _max_pos, _max_pos)
                fp["position_size_pct"] = round(_pos_size * 100, 2)
                # ── Fix #2: same stabilized sizing logic as market entries ───
                _min_pos_lim = _sizing.get("min_position_pct", 0.5) / 100
                _hard_cap_lim = min(_max_pos, 0.03)
                _ff_lim = _base_risk / _risk_per_unit if _risk_per_unit > 0 else _hard_cap_lim
                _pos_size = max(_min_pos_lim, min(_ff_lim, _hard_cap_lim))
                fp["position_size_pct"] = round(_pos_size * 100, 2)
                fp["bars_held"] = 0
                # Live execution for limit fills — same path as market entries.
                _venue = strategy.get("execution", {}).get("venue", "paper")
                if _venue == "margin" and mode == "live":
                    try:
                        _fill = await _open_position_live(
                            fp["asset"], fp["exchange"], fp["direction"],
                            float(fp["entry_price"]), fp["position_size_pct"] / 100,
                            float(fp["stop_loss"]), strategy,
                        )
                        fp["live_qty"] = _fill["qty"]
                        fp["leverage"] = _fill["leverage"]
                        fp["exchange_order_id"] = _fill["order_id"]
                        fp["exchange_stop_order_id"] = _fill["stop_order_id"]
                    except Exception as _ee:
                        logger.error(f"LIVE LIMIT ENTRY FAILED for {fp['asset']}: {_ee} — skipping")
                        continue
                logger.info(
                    f"LIMIT FILLED: {fp['asset']} {fp['direction']} @ {fp['entry_price']} "
                    f"type={fp.get('signal_summary')} TP={fp['take_profit']} SL={fp['stop_loss']}"
                )
                append_local(TRADES_FILE, fp)
                if sb:
                    sb_payload = {k: v for k, v in fp.items()
                                  if k not in ("bars_held", "entry_atr", "mode", "bars_pending", "signal_type")}
                    if isinstance(sb_payload.get("signals_fired"), list):
                        sb_payload["signals_fired"] = json.dumps(sb_payload["signals_fired"])
                    write_supabase(sb, "trades", sb_payload)
                open_positions.append(fp)
                trades_since_reflection += 0  # limit fills don't count toward reflection cadence (they need exit)

        # Write heartbeat
        heartbeat = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "iteration": iteration,
            "last_regime": dict(last_regimes),
            "open_positions": len(open_positions),
            "trades_since_reflection": trades_since_reflection,
            "strategy_version": strategy.get("version", "01"),
            "mode": mode,
            "pending_limits": len(pending_limits),
        }
        HEARTBEAT_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(HEARTBEAT_FILE, "w") as f:
            json.dump(heartbeat, f, indent=2)

        # Reflection trigger
        now = time.time()
        time_trigger = (now - last_reflection_time) >= reflection_timeout
        trade_trigger = trades_since_reflection >= reflection_every

        if trade_trigger or time_trigger:
            reason = "trade_count" if trade_trigger else "timeout"
            logger.info(f"Reflection triggered — reason={reason} trades={trades_since_reflection}")
            try:
                loop = asyncio.get_event_loop()

                def _run_reflect_hermes():
                    return subprocess.run(
                        [sys.executable, "-m", "hermes_trading.reflect", "--hermes"],
                        capture_output=True, text=True, timeout=120,
                        cwd=str(BASE_DIR)
                    )

                def _run_reflect_fallback():
                    return subprocess.run(
                        [sys.executable, "-m", "hermes_trading.reflect", "--fallback"],
                        capture_output=True, text=True, timeout=60,
                        cwd=str(BASE_DIR)
                    )

                # Run in thread executor so uvicorn / event loop stays responsive
                result = await loop.run_in_executor(None, _run_reflect_hermes)
                if result.returncode == 0:
                    logger.info("Reflection complete (hermes mode)")
                    trades_since_reflection = 0
                    last_reflection_time = now
                else:
                    logger.warning(f"Hermes reflection failed: {result.stderr} — running fallback")
                    result2 = await loop.run_in_executor(None, _run_reflect_fallback)
                    if result2.returncode == 0:
                        trades_since_reflection = 0
                        last_reflection_time = now
            except Exception as e:
                logger.error(f"Reflection subprocess error: {e}")

        # Sleep remainder of interval
        elapsed = time.time() - loop_start
        sleep_time = max(0, LOOP_INTERVAL - elapsed)
        logger.info(f"Loop complete in {elapsed:.1f}s — sleeping {sleep_time:.1f}s")
        await asyncio.sleep(sleep_time)
