"""
adapters/exchange/binance.py — Binance market data via ccxt (async)
Paper trades: logged only
Live trades: ccxt.binance.create_order() — only reachable when both .env flags set

Geo-block fallback: if binance.com returns 451 (US IP restriction), automatically
retries with binanceus (Binance.US) which is accessible from all regions.
"""
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import ccxt.async_support as ccxt
import pandas as pd

# Raw audit trail of every live margin order request + response/error.
# Append-only, survives restarts — the source of truth for "what did we send
# to the exchange and what came back". Lives next to the other state files.
_ORDERS_LOG = Path(__file__).resolve().parents[3] / "state" / "live_orders.jsonl"


def _audit_order(event: str, payload: dict):
    try:
        _ORDERS_LOG.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": datetime.now(timezone.utc).isoformat(), "event": event, **payload}
        with open(_ORDERS_LOG, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    except Exception as e:  # auditing must never break trading
        logger.warning("order audit write failed: %s", e)

SCHEMA_VERSION = "2"
logger = logging.getLogger(__name__)

# Process-wide flag: once we learn this host is geo-blocked from binance.com,
# every new BinanceAdapter starts on binanceus directly. Without this each
# iteration of the trading loop creates a fresh adapter and re-emits the
# "geo-blocked" warning, which spams the logs.
_GEO_BLOCKED = False


def _make_exchange(use_us: bool = False, default_type: str = "spot"):
    cls = ccxt.binanceus if use_us else ccxt.binance
    return cls({
        "apiKey": os.getenv("BINANCE_API_KEY", ""),
        "secret": os.getenv("BINANCE_API_SECRET", ""),
        "enableRateLimit": True,
        "options": {"defaultType": default_type},
    })


class BinanceAdapter:
    def __init__(self):
        # Honour an explicit override or a previously-detected geo-block.
        force_us = os.getenv("BINANCE_USE_US", "").lower() in ("1", "true", "yes")
        start_on_us = force_us or _GEO_BLOCKED
        self.exchange = _make_exchange(use_us=start_on_us)
        self._use_us = start_on_us

    async def _switch_to_us(self):
        global _GEO_BLOCKED
        if not _GEO_BLOCKED:
            logger.warning("Binance.com geo-blocked — switching to Binance.US endpoint")
        try:
            await self.exchange.close()
        except Exception:
            pass
        self._use_us = True
        _GEO_BLOCKED = True
        self.exchange = _make_exchange(use_us=True)

    async def _with_fallback(self, coro_fn):
        """Try primary exchange; fall back to Binance.US on 451 geo-block."""
        try:
            return await coro_fn(self.exchange)
        except ccxt.PermissionDenied as e:
            if "451" in str(e) or "restricted location" in str(e).lower():
                if not self._use_us:
                    await self._switch_to_us()
                return await coro_fn(self.exchange)
            raise
        except Exception as e:
            # Also catch generic exchange errors that contain the restriction message
            if "restricted location" in str(e).lower() and not self._use_us:
                await self._switch_to_us()
                return await coro_fn(self.exchange)
            raise


    async def fetch_ohlcv(self, symbol: str, timeframe: str, limit: int = 200) -> pd.DataFrame:
        """Returns DataFrame: timestamp, open, high, low, close, volume, schema_version"""
        tf_map = {"1h": "1h", "4h": "4h", "daily": "1d", "1d": "1d"}
        ccxt_tf = tf_map.get(timeframe, timeframe)

        async def _do(ex):
            return await ex.fetch_ohlcv(symbol, ccxt_tf, limit=limit)

        raw = await self._with_fallback(_do)

        df = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
        df["schema_version"] = SCHEMA_VERSION
        return df

    async def fetch_ticker(self, symbol: str) -> dict:
        """Returns current bid/ask/last with schema_version"""
        async def _do(ex):
            return await ex.fetch_ticker(symbol)

        ticker = await self._with_fallback(_do)
        return {
            "symbol": symbol,
            "bid": ticker.get("bid"),
            "ask": ticker.get("ask"),
            "last": ticker.get("last"),
            "volume": ticker.get("baseVolume"),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "schema_version": SCHEMA_VERSION,
        }

    async def create_stop_market(self, symbol: str, side: str, amount: float, stop_price: float):
        """
        Place a STOP_MARKET order on Binance Futures to act as an exchange-side stop-loss.
        Must only be called in live mode.  For spot trading the order type falls back to
        STOP_LOSS_LIMIT — callers should pass use_futures=True for perpetuals.

        side:       'sell' for long positions, 'buy' for short positions
        stop_price: the trigger price
        amount:     base asset quantity (e.g. 0.001 BTC)
        """
        mode = os.getenv("HERMES_TRADING_MODE", "paper")
        live_accept = os.getenv("HERMES_TRADING_I_ACCEPT_RISK") == "true"

        if mode != "live" or not live_accept:
            raise RuntimeError(
                "Stop-market orders blocked in paper mode. "
                "Set HERMES_TRADING_MODE=live and HERMES_TRADING_I_ACCEPT_RISK=true."
            )

        async def _do(ex):
            return await ex.create_order(
                symbol,
                "STOP_MARKET",
                side,
                amount,
                params={
                    "stopPrice": stop_price,
                    "closePosition": True,   # closes the full position when triggered
                    "reduceOnly": True,
                },
            )

        return await self._with_fallback(_do)

    async def create_order(self, symbol: str, side: str, amount: float, price: float = None):
        """Live order — only callable when both .env flags are set."""
        mode = os.getenv("HERMES_TRADING_MODE", "paper")
        live_accept = os.getenv("HERMES_TRADING_I_ACCEPT_RISK") == "true"

        if mode != "live" or not live_accept:
            raise RuntimeError(
                "Live orders blocked. Set HERMES_TRADING_MODE=live and "
                "HERMES_TRADING_I_ACCEPT_RISK=true in .env to enable."
            )

        order_type = "limit" if price else "market"
        return await self.exchange.create_order(symbol, order_type, side, amount, price)

    async def close(self):
        await self.exchange.close()


def _live_enabled() -> bool:
    """Both flags must be set for any real order to reach the exchange."""
    return (
        os.getenv("HERMES_TRADING_MODE", "paper") == "live"
        and os.getenv("HERMES_TRADING_I_ACCEPT_RISK") == "true"
    )


class BinanceCrossMarginAdapter:
    """
    Cross Margin adapter — long AND short via Binance margin borrowing.

    Futures is geo-blocked for this account, so shorting goes through cross margin
    instead. Binance automates the borrow/repay so the bot doesn't manage loans:

      Long  → buy base, borrowing quote (USDC) if needed   (sideEffectType=MARGIN_BUY)
      Short → sell base, borrowing the base asset           (sideEffectType=MARGIN_BUY)
      Close → opposite side, repaying the loan              (sideEffectType=AUTO_REPAY)

    Symbols are plain spot symbols ('BTC/USDC') — no perp suffix.

    IMPORTANT: cross margin has NO reduceOnly / closePosition stop orders (those are
    Futures-only). There is therefore no exchange-side protective stop here — the
    trading loop's software stop (checked each ~60 s tick) sends the flatten order.
    Keep size small; a gap move between ticks is unprotected.

    All mutating calls are hard-gated behind _live_enabled().
    """

    # Cross-margin order side-effects (Binance): borrow on entry, repay on exit.
    _ENTRY_EFFECT = "MARGIN_BUY"
    _EXIT_EFFECT = "AUTO_REPAY"

    def __init__(self):
        self.exchange = _make_exchange(default_type="margin")

    async def fetch_equity(self) -> float:
        """Net collateral in the cross-margin wallet, in quote units (USDC/USDT)."""
        bal = await self.exchange.fetch_balance({"type": "margin"})
        total = bal.get("total", {})
        return float(total.get("USDC") or total.get("USDT") or 0.0)

    async def fetch_margin_state(self) -> dict:
        """
        Live cross-margin capacity for dynamic position sizing, all in USD:
          equity_usd     — net assets (collateral minus debt)
          liability_usd  — currently borrowed (committed exposure)
          margin_level   — Binance margin ratio (>>1 healthy; ~1.1-1.3 liquidation)

        Account totals are BTC-denominated, so we convert with the live BTC price.
        """
        acc = await self.exchange.sapi_get_margin_account()
        try:
            btc_price = float((await self.exchange.fetch_ticker("BTC/USDC")).get("last") or 0.0)
        except Exception:
            btc_price = float((await self.exchange.fetch_ticker("BTC/USDT")).get("last") or 0.0)
        ml = acc.get("marginLevel")
        return {
            "equity_usd": float(acc.get("totalNetAssetOfBtc", 0) or 0) * btc_price,
            "liability_usd": float(acc.get("totalLiabilityOfBtc", 0) or 0) * btc_price,
            "margin_level": float(ml) if ml not in (None, "", "999") else 999.0,
        }

    async def open_position(self, symbol: str, direction: str, amount: float, leverage: int = 1):
        """
        Open a market position. direction 'long' → buy, 'short' → sell.
        amount is base-asset quantity. Borrows automatically via MARGIN_BUY.
        leverage is accepted for signature-compatibility; cross-margin leverage is
        governed account-wide by collateral, not per-order.
        """
        if not _live_enabled():
            raise RuntimeError(
                "Live margin orders blocked. Set HERMES_TRADING_MODE=live and "
                "HERMES_TRADING_I_ACCEPT_RISK=true to enable."
            )
        side = "buy" if direction == "long" else "sell"
        params = {"marginMode": "cross", "sideEffectType": self._ENTRY_EFFECT}
        _audit_order("entry_request", {"symbol": symbol, "direction": direction,
                                       "side": side, "amount": amount, "params": params})
        try:
            order = await self.exchange.create_order(symbol, "market", side, amount, params=params)
        except Exception as e:
            _audit_order("entry_error", {"symbol": symbol, "direction": direction,
                                         "amount": amount, "error": str(e)})
            raise
        _audit_order("entry_filled", {"symbol": symbol, "direction": direction,
                                      "order_id": order.get("id"), "filled": order.get("filled"),
                                      "average": order.get("average"), "status": order.get("status")})
        return order

    async def close_position(self, symbol: str, direction: str, amount: float):
        """
        Flatten with a market order on the opposite side, auto-repaying the loan.
        direction is the position's direction: long → sell to close, short → buy.
        """
        if not _live_enabled():
            raise RuntimeError("Live margin orders blocked (paper mode).")
        side = "sell" if direction == "long" else "buy"
        params = {"marginMode": "cross", "sideEffectType": self._EXIT_EFFECT}
        _audit_order("exit_request", {"symbol": symbol, "direction": direction,
                                      "side": side, "amount": amount, "params": params})
        try:
            order = await self.exchange.create_order(symbol, "market", side, amount, params=params)
        except Exception as e:
            _audit_order("exit_error", {"symbol": symbol, "direction": direction,
                                        "amount": amount, "error": str(e)})
            raise
        _audit_order("exit_filled", {"symbol": symbol, "direction": direction,
                                     "order_id": order.get("id"), "filled": order.get("filled"),
                                     "average": order.get("average"), "status": order.get("status")})
        return order

    async def fetch_ticker(self, symbol: str) -> dict:
        t = await self.exchange.fetch_ticker(symbol)
        return {"symbol": symbol, "bid": t.get("bid"), "ask": t.get("ask"), "last": t.get("last")}

    async def close(self):
        await self.exchange.close()
