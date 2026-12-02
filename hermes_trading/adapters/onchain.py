"""
adapters/onchain.py — on-chain metrics via Glassnode free tier
Falls back to None values (not errors) when key absent.
"""
import os
import httpx

SCHEMA_VERSION = "2"
BASE_URL = "https://api.glassnode.com/v1/metrics"


async def fetch() -> dict:
    """
    Returns: {
      "sopr": float | None,
      "nupl": float | None,
      "exchange_flows": float | None,
      "schema_version": "2"
    }
    """
    api_key = os.getenv("GLASSNODE_API_KEY")

    result = {
        "sopr": None,
        "nupl": None,
        "exchange_flows": None,
        "schema_version": SCHEMA_VERSION,
    }

    if not api_key:
        return result  # Graceful fallback — no error

    metrics = {
        "sopr": "/indicators/sopr",
        "nupl": "/indicators/nupl",
        "exchange_flows": "/transactions/transfers_volume_exchanges_net",
    }

    async with httpx.AsyncClient(timeout=10) as client:
        for key, path in metrics.items():
            try:
                resp = await client.get(
                    f"{BASE_URL}{path}",
                    params={"api_key": api_key, "a": "BTC", "i": "24h", "f": "JSON", "timestamp_format": "humanized"},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if data:
                        result[key] = float(data[-1]["v"])
            except Exception:
                pass  # Individual metric failure doesn't break others

    return result
