"""
adapters/router.py — routes to exchange adapter by asset class
"""
import os


def get_exchange_adapter(asset: str, exchange_override: str = None):
    """
    crypto assets (contains '/') → BinanceAdapter
    equity/futures tickers       → IBKRAdapter
    exchange_override forces a specific adapter regardless of asset
    """
    target = exchange_override or ("binance" if "/" in asset else "ibkr")

    if target == "binance":
        from hermes_trading.adapters.exchange.binance import BinanceAdapter
        return BinanceAdapter()
    elif target == "binance_margin":
        from hermes_trading.adapters.exchange.binance import BinanceCrossMarginAdapter
        return BinanceCrossMarginAdapter()
    elif target == "ibkr":
        from hermes_trading.adapters.exchange.ibkr import IBKRAdapter
        return IBKRAdapter()
    else:
        raise ValueError(f"Unknown exchange: {target}")
