"""
adapters/price.py — unified multi-timeframe OHLCV interface
Routes to correct exchange adapter via router.py
"""
from hermes_trading.adapters.router import get_exchange_adapter

SCHEMA_VERSION = "2"


async def fetch_multi_timeframe(asset: str, exchange: str) -> dict:
    """
    Returns:
    {
      "1h":    DataFrame,
      "4h":    DataFrame,
      "daily": DataFrame,
      "schema_version": "2"
    }
    """
    adapter = get_exchange_adapter(asset, exchange_override=exchange)

    result = {"schema_version": SCHEMA_VERSION}

    try:
        for tf in ("1h", "4h", "daily"):
            df = await adapter.fetch_ohlcv(asset, tf, limit=200)
            # Validate schema
            sv = df["schema_version"].iloc[0] if "schema_version" in df.columns and len(df) > 0 else None
            if sv != SCHEMA_VERSION:
                raise ValueError(f"SchemaError: {asset}/{tf} returned schema_version={sv}, expected {SCHEMA_VERSION}")
            result[tf] = df
    finally:
        # Always release aiohttp resources, even on exception
        if hasattr(adapter, "close"):
            try:
                await adapter.close()
            except Exception:
                pass

    return result

