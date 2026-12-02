"""
adapters/exchange/ibkr_options.py — IBKR options adapter (defined-risk only)
Supports: long calls/puts, vertical spreads (bull call, bear put, bull put, bear call)
No naked selling — hard enforced here.
"""
import os
from datetime import datetime, timezone
from typing import Literal, Optional

IB_HOST = os.getenv("IB_GATEWAY_HOST", "ib-gateway")
IB_PORT = int(os.getenv("IB_GATEWAY_PORT", "4002"))
IB_CLIENT_ID = int(os.getenv("IB_CLIENT_ID", "1"))

SCHEMA_VERSION = "2"

OptionType = Literal["C", "P"]
SpreadType = Literal["bull_call", "bear_put", "bull_put", "bear_call"]


def _check_live_gates():
    mode = os.getenv("HERMES_TRADING_MODE", "paper")
    live_accept = os.getenv("HERMES_TRADING_I_ACCEPT_RISK") == "true"
    if mode != "live" or not live_accept:
        raise RuntimeError(
            "Live orders blocked. Set HERMES_TRADING_MODE=live and "
            "HERMES_TRADING_I_ACCEPT_RISK=true in .env to enable."
        )


class IBKROptionsAdapter:

    async def fetch_option_chain(self, symbol: str, expiry: str) -> dict:
        """
        Fetch options chain for a symbol and expiry (YYYYMMDD).
        Returns dict of {strike: {call: {bid,ask,delta,iv}, put: {bid,ask,delta,iv}}}
        """
        from ib_insync import IB, Stock, Option, util

        ib = IB()
        try:
            await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID + 10)
            underlying = Stock(symbol, "SMART", "USD")
            chains = await ib.reqSecDefOptParamsAsync(
                symbol, "", underlying.secType, underlying.conId if hasattr(underlying, 'conId') else 0
            )
            result = {
                "symbol": symbol,
                "expiry": expiry,
                "strikes": {},
                "schema_version": SCHEMA_VERSION,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

            for chain in chains:
                if expiry in chain.expirations:
                    for strike in sorted(chain.strikes):
                        result["strikes"][str(strike)] = {"call": {}, "put": {}}
            return result
        finally:
            ib.disconnect()

    async def buy_option(
        self,
        symbol: str,
        expiry: str,
        strike: float,
        opt_type: OptionType,
        quantity: int = 1,
    ) -> dict:
        """Buy a long call or put (defined risk — max loss = premium paid)."""
        _check_live_gates()

        from ib_insync import IB, Option, MarketOrder

        ib = IB()
        try:
            await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID + 11)
            contract = Option(symbol, expiry, strike, opt_type, "SMART")
            await ib.qualifyContractsAsync(contract)
            order = MarketOrder("BUY", quantity)
            trade = ib.placeOrder(contract, order)
            await ib.sleep(2)
            return {
                "order_id": trade.order.orderId,
                "symbol": symbol,
                "expiry": expiry,
                "strike": strike,
                "type": opt_type,
                "quantity": quantity,
                "status": trade.orderStatus.status,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        finally:
            ib.disconnect()

    async def enter_vertical_spread(
        self,
        symbol: str,
        expiry: str,
        long_strike: float,
        short_strike: float,
        spread_type: SpreadType,
        quantity: int = 1,
    ) -> dict:
        """
        Enter a defined-risk vertical spread.
        spread_type:
          bull_call  — buy lower call, sell higher call  (debit, bullish)
          bear_put   — buy higher put, sell lower put    (debit, bearish)
          bull_put   — sell higher put, buy lower put    (credit, bullish)
          bear_call  — sell lower call, buy higher call  (credit, bearish)
        """
        _check_live_gates()

        from ib_insync import IB, Option, LimitOrder, ComboLeg, Contract

        if spread_type in ("bull_call", "bear_call"):
            opt_type = "C"
        else:
            opt_type = "P"

        ib = IB()
        try:
            await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID + 12)

            long_contract = Option(symbol, expiry, long_strike, opt_type, "SMART")
            short_contract = Option(symbol, expiry, short_strike, opt_type, "SMART")
            await ib.qualifyContractsAsync(long_contract, short_contract)

            combo = Contract()
            combo.symbol = symbol
            combo.secType = "BAG"
            combo.currency = "USD"
            combo.exchange = "SMART"

            leg1 = ComboLeg()
            leg1.conId = long_contract.conId
            leg1.ratio = 1
            leg1.action = "BUY"
            leg1.exchange = "SMART"

            leg2 = ComboLeg()
            leg2.conId = short_contract.conId
            leg2.ratio = 1
            leg2.action = "SELL"
            leg2.exchange = "SMART"

            combo.comboLegs = [leg1, leg2]

            order = LimitOrder("BUY", quantity, 0.01)  # Use limit for spreads
            trade = ib.placeOrder(combo, order)
            await ib.sleep(2)

            return {
                "order_id": trade.order.orderId,
                "symbol": symbol,
                "spread_type": spread_type,
                "expiry": expiry,
                "long_strike": long_strike,
                "short_strike": short_strike,
                "quantity": quantity,
                "status": trade.orderStatus.status,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        finally:
            ib.disconnect()
