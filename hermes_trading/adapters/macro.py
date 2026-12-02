"""
adapters/macro.py — macro data via yfinance (no API key required)
FRED is skipped — the public demo key is unreliable. yfinance covers all needed series.
"""
import asyncio
import logging

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "2"

# yfinance tickers for each macro series
YF_TICKERS = {
    "dxy": "DX-Y.NYB",
    "vix": "^VIX",
    "us10y_yield": "^TNX",   # 10Y Treasury yield (%)
    "fed_funds_rate": "^IRX", # 13-week T-bill as fed funds proxy
}


async def _fetch_yf(key: str, ticker: str) -> tuple[str, float | None]:
    """Fetch latest close for a yfinance ticker in a thread pool (yfinance is sync)."""
    def _sync():
        try:
            import yfinance as yf
            hist = yf.Ticker(ticker).history(period="5d")
            if not hist.empty:
                return float(hist["Close"].dropna().iloc[-1])
        except Exception as e:
            logger.debug("yfinance %s failed: %s", ticker, e)
        return None

    loop = asyncio.get_event_loop()
    value = await loop.run_in_executor(None, _sync)
    return key, value


async def fetch() -> dict:
    """
    Returns: {
      "dxy": float | None,
      "vix": float | None,
      "fed_funds_rate": float | None,
      "us10y_yield": float | None,
      "schema_version": "2"
    }
    All values gracefully None on failure — never raises.
    """
    tasks = [_fetch_yf(k, v) for k, v in YF_TICKERS.items()]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    data: dict = {"schema_version": SCHEMA_VERSION}
    for r in results:
        if isinstance(r, Exception):
            logger.warning("macro fetch error: %s", r)
        else:
            key, val = r
            data[key] = val

    # Ensure all keys present even if some failed
    for k in YF_TICKERS:
        data.setdefault(k, None)

    return data
