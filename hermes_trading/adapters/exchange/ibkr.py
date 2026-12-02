"""
adapters/exchange/ibkr.py — IBKR stocks via ib_insync
Connects to a local IB Gateway.
"""
import os
from datetime import datetime, timezone

import pandas as pd

IB_HOST = os.getenv("IB_GATEWAY_HOST", "ib-gateway")
IB_PORT = int(os.getenv("IB_GATEWAY_PORT", "4002"))   # 4002=paper, 4001=live
IB_CLIENT_ID = int(os.getenv("IB_CLIENT_ID", "1"))

SCHEMA_VERSION = "2"

TF_MAP = {
    "1h": ("1 hour", "1800 S"),
    "4h": ("4 hours", "7200 S"),
    "daily": ("1 day", "365 D"),
    "1d": ("1 day", "365 D"),
}


class IBKRAdapter:
    async def fetch_ohlcv(self, symbol: str, timeframe: str, limit: int = 200) -> pd.DataFrame:
        """
        Connects to IB Gateway, requests historical bars.
        Returns DataFrame with same schema as Binance adapter.
        Disconnects cleanly after fetch.
        """
        from ib_insync import IB, Stock, util

        bar_size, duration = TF_MAP.get(timeframe, ("1 day", "365 D"))

        ib = IB()
        try:
            await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID)
            contract = Stock(symbol, "SMART", "USD")
            bars = await ib.reqHistoricalDataAsync(
                contract,
                endDateTime="",
                durationStr=duration,
                barSizeSetting=bar_size,
                whatToShow="TRADES",
                useRTH=True,
                formatDate=1,
            )
            df = util.df(bars)
            if df is None or df.empty:
                return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", "schema_version"])

            df = df.rename(columns={"date": "timestamp", "barCount": "bar_count"})
            df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
            df["schema_version"] = SCHEMA_VERSION
            return df[["timestamp", "open", "high", "low", "close", "volume", "schema_version"]].tail(limit)
        finally:
            ib.disconnect()

    async def fetch_ticker(self, symbol: str) -> dict:
        """Returns current bid/ask/last from IB market data."""
        from ib_insync import IB, Stock

        ib = IB()
        try:
            await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID + 1)
            contract = Stock(symbol, "SMART", "USD")
            ib.reqMktData(contract, "", False, False)
            await ib.sleep(2)
            ticker = ib.ticker(contract)
            return {
                "symbol": symbol,
                "bid": ticker.bid,
                "ask": ticker.ask,
                "last": ticker.last,
                "volume": ticker.volume,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "schema_version": SCHEMA_VERSION,
            }
        finally:
            ib.disconnect()

    async def create_order(self, symbol: str, side: str, quantity: int, price: float = None):
        """Live order — only callable when both .env flags are set."""
        mode = os.getenv("HERMES_TRADING_MODE", "paper")
        live_accept = os.getenv("HERMES_TRADING_I_ACCEPT_RISK") == "true"

        if mode != "live" or not live_accept:
            raise RuntimeError(
                "Live orders blocked. Set HERMES_TRADING_MODE=live and "
                "HERMES_TRADING_I_ACCEPT_RISK=true in .env to enable."
            )

        from ib_insync import IB, Stock, LimitOrder, MarketOrder

        ib = IB()
        try:
            await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID + 2)
            contract = Stock(symbol, "SMART", "USD")
            action = "BUY" if side == "buy" else "SELL"
            order = LimitOrder(action, quantity, price) if price else MarketOrder(action, quantity)
            trade = ib.placeOrder(contract, order)
            await ib.sleep(1)
            return {"order_id": trade.order.orderId, "status": trade.orderStatus.status}
        finally:
            ib.disconnect()
