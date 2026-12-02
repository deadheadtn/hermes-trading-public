"""
adapters/news.py — news sentiment via NewsAPI free tier
Falls back to neutral sentiment (0.0) when key absent.
"""
import os
import httpx

SCHEMA_VERSION = "2"
BASE_URL = "https://newsapi.org/v2/everything"

POSITIVE_WORDS = {"surge", "rally", "bullish", "breakout", "gain", "growth", "strong", "record", "high", "up"}
NEGATIVE_WORDS = {"crash", "drop", "bearish", "sell", "loss", "weak", "fear", "low", "down", "plunge", "collapse"}


def _simple_sentiment(headlines: list[str]) -> float:
    """Very lightweight sentiment: count positive vs negative keywords."""
    if not headlines:
        return 0.0
    pos = sum(1 for h in headlines for w in POSITIVE_WORDS if w in h.lower())
    neg = sum(1 for h in headlines for w in NEGATIVE_WORDS if w in h.lower())
    total = pos + neg
    if total == 0:
        return 0.0
    return (pos - neg) / total


async def fetch(query: str = "crypto bitcoin stocks market") -> dict:
    """
    Returns: {
      "sentiment_score": float,   # -1 to +1 composite
      "headline_count": int,
      "top_headline": str,
      "schema_version": "2"
    }
    """
    api_key = os.getenv("NEWS_API_KEY")

    if not api_key:
        return {
            "sentiment_score": 0.0,
            "headline_count": 0,
            "top_headline": "",
            "schema_version": SCHEMA_VERSION,
        }

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(BASE_URL, params={
                "q": query,
                "apiKey": api_key,
                "language": "en",
                "sortBy": "publishedAt",
                "pageSize": 20,
            })
            if resp.status_code != 200:
                raise ValueError(f"NewsAPI returned {resp.status_code}")

            articles = resp.json().get("articles", [])
            headlines = [a.get("title", "") for a in articles if a.get("title")]

            return {
                "sentiment_score": _simple_sentiment(headlines),
                "headline_count": len(headlines),
                "top_headline": headlines[0] if headlines else "",
                "schema_version": SCHEMA_VERSION,
            }
    except Exception:
        return {
            "sentiment_score": 0.0,
            "headline_count": 0,
            "top_headline": "",
            "schema_version": SCHEMA_VERSION,
        }
