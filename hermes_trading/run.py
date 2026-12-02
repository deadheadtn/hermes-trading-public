"""
run.py — entrypoint for hermes_trading worker.

Launches two coroutines in the same event loop:
  1. Trading loop  (loop.py)    — every 60 s: fetch → evaluate → trade → reflect
  2. Control-plane API (api.py) — HTTP server so Hermes can read state and push
                                   parameter changes without a restart.

The HTTP server binds to the PORT env var (defaults to 8080).
"""
import os
import sys
import argparse
import asyncio
import logging
import logging.handlers
import yaml
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).parent.parent
STATE_DIR = BASE_DIR / "state"
GOAL_FILE = STATE_DIR / "goal.yaml"
LOG_FILE = STATE_DIR / "hermes.log"


def _setup_logging():
    """
    Persistent logging that survives restarts and terminal closure.

    Writes to state/hermes.log (rotating, 10 MB × 5 files) AND stdout, so the
    full trade history is on disk regardless of how the process was launched
    (nohup, launchd, terminal). Without this, logs only existed wherever stdout
    happened to point and were lost on every restart.
    """
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    if root.handlers:  # avoid duplicate handlers on re-import
        return
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")

    fileh = logging.handlers.RotatingFileHandler(
        LOG_FILE, maxBytes=10 * 1024 * 1024, backupCount=5
    )
    fileh.setFormatter(fmt)
    root.addHandler(fileh)

    streamh = logging.StreamHandler(sys.stdout)
    streamh.setFormatter(fmt)
    root.addHandler(streamh)


def load_goal() -> dict:
    with open(GOAL_FILE) as f:
        return yaml.safe_load(f)


def parse_args():
    parser = argparse.ArgumentParser(description="Hermes Trading Worker")
    parser.add_argument("--asset", type=str, help="Override asset from goal.yaml")
    parser.add_argument(
        "--exchange", type=str,
        help="Override exchange from goal.yaml (binance|ibkr|both)"
    )
    parser.add_argument(
        "--no-api", action="store_true",
        help="Disable the HTTP control-plane API (trading loop only)"
    )
    return parser.parse_args()


def _fee_viability_gate(goal: dict):
    """
    Hard gate: refuse to start in live mode unless the last ≥20 closed paper
    trades are fee-viable (net_ev_per_trade > 0).

    Loads trades from local JSONL (fast, no network needed at startup).
    Skips the check in paper mode — informational only.
    """
    import json
    from pathlib import Path as _Path
    from hermes_trading.reflect import compute_fee_stats

    mode = os.getenv("HERMES_TRADING_MODE", "paper")
    if mode != "live":
        return  # paper mode — informational only

    trades_file = BASE_DIR / "state" / "trades.jsonl"
    trades: list[dict] = []
    if trades_file.exists():
        with open(trades_file) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    t = json.loads(line)
                    if t.get("pnl_pct") is not None and t.get("exit_reason") != "purged_stale_duplicate":
                        trades.append(t)
                except Exception:
                    pass

    if len(trades) < 20:
        print(
            f"[hermes-trading] ⚠️  FEE VIABILITY: only {len(trades)} closed trades — "
            "need ≥20 to validate. Proceeding but monitor closely."
        )
        return

    stats = compute_fee_stats(trades[-50:])  # last 50 real closed trades
    print(
        f"[hermes-trading] FEE CHECK — "
        f"net_ev={stats.get('net_ev_per_trade_pct', 0):.4f}% | "
        f"WR={stats.get('win_rate', 0):.1%} | "
        f"break_even_wr={stats.get('break_even_wr_with_fees', 0):.1%} | "
        f"fee_viable={stats.get('is_fee_viable_live')}"
    )

    if not stats.get("is_fee_viable_live", False):
        wr = stats.get("win_rate", 0)
        be_wr = stats.get("break_even_wr_with_fees", 0)
        net_ev = stats.get("net_ev_per_trade_pct", 0)
        raise SystemExit(
            f"\n🚫 LIVE MODE BLOCKED — fee viability gate FAILED\n"
            f"   net_ev_per_trade = {net_ev:.4f}%  (must be > 0)\n"
            f"   actual WR        = {wr:.1%}\n"
            f"   break-even WR    = {be_wr:.1%}  (must be < actual WR)\n"
            f"\nFix the strategy in paper mode until net_ev > 0, then re-launch."
        )

    print("[hermes-trading] ✅ Fee viability gate PASSED — proceeding to live mode")


def validate_env():
    mode = os.getenv("HERMES_TRADING_MODE", "")
    assert mode in ("paper", "live"), (
        f"HERMES_TRADING_MODE must be 'paper' or 'live', got: '{mode}'\n"
        "Fix: set HERMES_TRADING_MODE=paper in your .env file"
    )
    if mode == "live":
        assert os.getenv("HERMES_TRADING_I_ACCEPT_RISK") == "true", (
            "Set HERMES_TRADING_I_ACCEPT_RISK=true in .env to enable live trading.\n"
            "Warning: Live trading uses real money. Ensure you understand the risks."
        )
    return mode


async def _run(goal: dict, exchange: str, asset_override, mode: str, enable_api: bool):
    from hermes_trading.loop import run_loop

    tasks = [run_loop(goal=goal, exchange=exchange, asset_override=asset_override, mode=mode)]

    if enable_api:
        port = int(os.getenv("PORT", "8080"))
        api_key = os.getenv("HERMES_API_KEY", "")

        if not api_key:
            print(
                "[hermes-trading] ⚠️  HERMES_API_KEY is not set — "
                "control-plane API is open to anyone with the URL. "
                "Set HERMES_API_KEY in the environment to secure it."
            )
        else:
            print(f"[hermes-trading] Control-plane API secured with HERMES_API_KEY ✅")

        try:
            import uvicorn
            from hermes_trading.api import create_app

            config = uvicorn.Config(
                create_app(),
                host="0.0.0.0",
                port=port,
                log_level="info",   # bumped to info so startup is visible in logs
                access_log=False,
            )
            server = uvicorn.Server(config)
            tasks.append(server.serve())
            print(f"[hermes-trading] Control-plane API listening on :{port} 🌐", flush=True)
        except ImportError as e:
            print(f"[hermes-trading] ⚠️  uvicorn/fastapi import failed: {e}", flush=True)

    await asyncio.gather(*tasks)


def main():
    _setup_logging()
    args = parse_args()
    mode = validate_env()
    goal = load_goal()

    # ── Fee viability hard gate (live mode only) ──────────────────────────────
    _fee_viability_gate(goal)

    exchange = args.exchange or goal.get("exchange", "both")
    asset = args.asset  # None = use goal.yaml assets

    print(f"[hermes-trading] Starting worker — mode={mode} exchange={exchange}")

    if asset:
        print(f"[hermes-trading] Asset override: {asset}")

    if mode == "live":
        live_accept = os.getenv("HERMES_TRADING_I_ACCEPT_RISK") == "true"
        if not live_accept:
            print("ERROR: Live mode requires HERMES_TRADING_I_ACCEPT_RISK=true in .env")
            sys.exit(1)
        print("[hermes-trading] ⚠️  LIVE MODE ACTIVE — real orders will be placed")

    asyncio.run(
        _run(
            goal=goal,
            exchange=exchange,
            asset_override=asset,
            mode=mode,
            enable_api=not args.no_api,
        )
    )


if __name__ == "__main__" or __name__ == "hermes_trading.run":
    main()
