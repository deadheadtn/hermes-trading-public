"""
regime.py — market regime classifier
Returns one of: trending_up | trending_down | ranging | high_vol

Method:
- MA200 slope (20-day rolling): +ve = up, -ve = down
- ATR percentile (30-day window): >75th = high_vol
- ADX (14): >25 = trending, <25 = ranging
- Composite: high_vol overrides trending; ADX gates trending vs ranging
"""
import numpy as np
import pandas as pd


async def classify(ohlcv_daily: pd.DataFrame) -> str:
    """
    Returns one of: trending_up | trending_down | ranging | high_vol
    """
    if ohlcv_daily is None or len(ohlcv_daily) < 30:
        return "ranging"  # safe default with insufficient data

    df = ohlcv_daily.copy()
    close = df["close"].values
    high = df["high"].values
    low = df["low"].values

    # ── ATR (14) ──────────────────────────────────────────────────────────────
    tr = np.maximum(high[1:] - low[1:],
         np.maximum(np.abs(high[1:] - close[:-1]),
                    np.abs(low[1:] - close[:-1])))
    atr14 = pd.Series(tr).rolling(14).mean().values

    # ATR percentile over last 30 bars
    recent_atr = atr14[-30:]
    valid_atr = recent_atr[~np.isnan(recent_atr)]
    if len(valid_atr) > 0:
        atr_pct = np.percentile(valid_atr, 75)
        current_atr = valid_atr[-1]
        high_vol = current_atr >= atr_pct
    else:
        high_vol = False

    if high_vol:
        return "high_vol"

    # ── MA200 slope ───────────────────────────────────────────────────────────
    ma200 = pd.Series(close).rolling(min(200, len(close))).mean().values
    if len(ma200) >= 20:
        slope = ma200[-1] - ma200[-20]
    else:
        slope = 0.0

    # ── ADX (14) ──────────────────────────────────────────────────────────────
    adx = _compute_adx(high, low, close, period=14)

    trending = adx >= 25

    if not trending:
        return "ranging"

    return "trending_up" if slope >= 0 else "trending_down"


def _compute_adx(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14) -> float:
    """Compute ADX. Returns the last value."""
    n = len(close)
    if n < period + 1:
        return 0.0

    # True Range
    tr = np.zeros(n)
    for i in range(1, n):
        tr[i] = max(high[i] - low[i],
                    abs(high[i] - close[i - 1]),
                    abs(low[i] - close[i - 1]))

    # +DM and -DM
    plus_dm = np.zeros(n)
    minus_dm = np.zeros(n)
    for i in range(1, n):
        up = high[i] - high[i - 1]
        down = low[i - 1] - low[i]
        if up > down and up > 0:
            plus_dm[i] = up
        if down > up and down > 0:
            minus_dm[i] = down

    # Wilder smoothing
    def wilder_smooth(arr, p):
        result = np.zeros(len(arr))
        result[p] = np.sum(arr[1:p + 1])
        for i in range(p + 1, len(arr)):
            result[i] = result[i - 1] - result[i - 1] / p + arr[i]
        return result

    atr_s = wilder_smooth(tr, period)
    pdm_s = wilder_smooth(plus_dm, period)
    mdm_s = wilder_smooth(minus_dm, period)

    with np.errstate(divide='ignore', invalid='ignore'):
        pdi = np.where(atr_s > 0, 100 * pdm_s / atr_s, 0)
        mdi = np.where(atr_s > 0, 100 * mdm_s / atr_s, 0)
        dx = np.where((pdi + mdi) > 0, 100 * np.abs(pdi - mdi) / (pdi + mdi), 0)

    adx = pd.Series(dx).rolling(period).mean().values
    last = adx[~np.isnan(adx)]
    return float(last[-1]) if len(last) > 0 else 0.0
