#!/usr/bin/env python3
"""
go_live_check.py — Pre-flight checklist before switching HERMES_TRADING_MODE=live

Validates every gate defined in state/goal.yaml against live Supabase trade data
and prints a clear GO / NO-GO verdict with per-gate pass/fail details.

Usage:
    python scripts/go_live_check.py
    python scripts/go_live_check.py --verbose
"""
import os
import sys
import json
import argparse
import math
from pathlib import Path
from datetime import datetime, timezone

# ── Setup path so we can import hermes_trading ─────────────────────────────
BASE_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BASE_DIR))

try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except ImportError:
    pass

import yaml


def load_goal() -> dict:
    with open(BASE_DIR / "state" / "goal.yaml") as f:
        return yaml.safe_load(f)


def load_strategy() -> dict:
    with open(BASE_DIR / "state" / "strategy.yaml") as f:
        return yaml.safe_load(f)


def get_trades_from_supabase() -> list[dict]:
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_KEY")
    if not url or not key:
        print("⚠️  SUPABASE_URL/SUPABASE_KEY not set — falling back to local JSONL")
        return get_trades_from_local()
    try:
        from supabase import create_client
        sb = create_client(url, key)
        res = sb.table("trades").select("*").not_.is_("closed_at", "null").execute()
        trades = [t for t in (res.data or [])
                  if t.get("pnl_pct") is not None
                  and t.get("exit_reason") != "purged_stale_duplicate"]
        print(f"✓ Loaded {len(trades)} closed trades from Supabase")
        return trades
    except Exception as e:
        print(f"⚠️  Supabase fetch failed ({e}) — falling back to local JSONL")
        return get_trades_from_local()


def get_trades_from_local() -> list[dict]:
    trades_file = BASE_DIR / "state" / "trades.jsonl"
    if not trades_file.exists():
        return []
    trades = []
    with open(trades_file) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                t = json.loads(line)
                if t.get("pnl_pct") is not None and t.get("closed_at") and \
                        t.get("exit_reason") != "purged_stale_duplicate":
                    trades.append(t)
            except Exception:
                pass
    print(f"✓ Loaded {len(trades)} closed trades from local JSONL")
    return trades


def compute_sharpe(trades: list) -> float:
    import statistics
    pnls = [float(t["pnl_pct"]) for t in trades if t.get("pnl_pct") is not None]
    if len(pnls) < 2:
        return 0.0
    mean_ret = statistics.mean(pnls)
    std_ret = statistics.stdev(pnls)
    if std_ret == 0:
        return 0.0
    try:
        ts_first = trades[0].get("created_at") or trades[0].get("opened_at")
        ts_last = trades[-1].get("created_at") or trades[-1].get("opened_at")
        t0 = datetime.fromisoformat(str(ts_first).replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(str(ts_last).replace("Z", "+00:00"))
        obs_days = max((t1 - t0).total_seconds() / 86400.0, 1.0)
    except Exception:
        obs_days = 30.0
    n_per_year = len(pnls) * 365.0 / obs_days
    return mean_ret / std_ret * math.sqrt(n_per_year)


def compute_fee_stats(trades: list, fee_rt_pct: float = 0.2) -> dict:
    """Round-trip fee cost = entry fee + exit fee = 2 × taker_fee_pct."""
    pnls = [float(t["pnl_pct"]) for t in trades if t.get("pnl_pct") is not None]
    if not pnls:
        return {"net_ev_per_trade_pct": 0, "win_rate": 0, "is_fee_viable_live": False}
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    wr = len(wins) / len(pnls)
    avg_win = sum(wins) / len(wins) if wins else 0
    avg_loss = sum(losses) / len(losses) if losses else 0
    # Break-even WR: need EV > fee_rt_pct
    # EV = wr * avg_win + (1-wr) * avg_loss - fee_rt_pct > 0
    ev = wr * avg_win + (1 - wr) * avg_loss - fee_rt_pct
    be_wr = (abs(avg_loss) + fee_rt_pct) / (avg_win + abs(avg_loss)) if (avg_win + abs(avg_loss)) > 0 else 1.0
    return {
        "net_ev_per_trade_pct": round(ev, 4),
        "win_rate": wr,
        "break_even_wr_with_fees": round(be_wr, 4),
        "avg_win_pct": round(avg_win, 3),
        "avg_loss_pct": round(avg_loss, 3),
        "is_fee_viable_live": ev > 0 and wr > be_wr,
    }


def compute_max_drawdown(trades: list) -> float:
    pnls = [float(t["pnl_pct"]) for t in trades if t.get("pnl_pct") is not None]
    if not pnls:
        return 0.0
    equity = 100.0
    peak = equity
    max_dd = 0.0
    for p in pnls:
        equity *= (1 + p / 100)
        if equity > peak:
            peak = equity
        dd = (peak - equity) / peak
        if dd > max_dd:
            max_dd = dd
    return max_dd * 100  # return as %


def main():
    parser = argparse.ArgumentParser(description="Pre-flight go-live checklist")
    parser.add_argument("--verbose", "-v", action="store_true", help="Show per-trade stats")
    parser.add_argument("--min-trades", type=int, default=None, help="Override min trades gate")
    args = parser.parse_args()

    goal = load_goal()
    strategy = load_strategy()

    print("\n" + "=" * 60)
    print("  HERMES TRADING — GO-LIVE PRE-FLIGHT CHECK")
    print("=" * 60)
    print(f"  Strategy: v{strategy.get('version', '?')}  |  Exchange: {goal.get('exchange', 'binance')}")
    print(f"  Target 30d: +{goal.get('target_return_30d', 0.1)*100:.0f}%  "
          f"|  Max DD: {goal.get('max_drawdown', 0.08)*100:.0f}%  "
          f"|  Min Sharpe: {goal.get('min_sharpe', 2.0):.1f}")
    print("=" * 60 + "\n")

    trades = get_trades_from_supabase()
    results = []

    # ── Gate 1: Minimum trade count ──────────────────────────────────────────
    min_trades = args.min_trades or 50
    g1_pass = len(trades) >= min_trades
    results.append(("Min trades ≥ 50", g1_pass, f"{len(trades)} closed trades"))

    if len(trades) < 20:
        print(f"⛔ INSUFFICIENT DATA: only {len(trades)} trades — need ≥20 for meaningful stats.\n")
        for name, passed, detail in results:
            _print_gate(name, passed, detail)
        _print_verdict(results)
        sys.exit(1)

    recent = trades[-100:]  # use last 100 trades for stats

    # ── Gate 2: Win rate ≥ 45% ────────────────────────────────────────────────
    pnls = [float(t["pnl_pct"]) for t in recent if t.get("pnl_pct") is not None]
    wins = [p for p in pnls if p > 0]
    wr = len(wins) / len(pnls) if pnls else 0
    min_wr = 0.45
    g2_pass = wr >= min_wr
    results.append(("Win rate ≥ 45%", g2_pass, f"{wr:.1%}  (n={len(pnls)})"))

    # ── Gate 3: Sharpe ≥ min_sharpe ──────────────────────────────────────────
    sharpe = compute_sharpe(recent)
    min_sharpe = goal.get("min_sharpe", 2.0)
    g3_pass = sharpe >= min_sharpe
    results.append((f"Sharpe ≥ {min_sharpe:.1f}", g3_pass, f"{sharpe:.2f}"))

    # ── Gate 4: Fee viability ─────────────────────────────────────────────────
    fee_stats = compute_fee_stats(recent)
    g4_pass = fee_stats["is_fee_viable_live"]
    results.append((
        "Fee viability (net_ev > 0)",
        g4_pass,
        f"net_ev={fee_stats['net_ev_per_trade_pct']:+.4f}%  "
        f"be_wr={fee_stats['break_even_wr_with_fees']:.1%}  actual_wr={fee_stats['win_rate']:.1%}"
    ))

    # ── Gate 5: Max drawdown ≤ threshold ─────────────────────────────────────
    max_dd = compute_max_drawdown(recent)
    max_dd_limit = goal.get("max_drawdown", 0.08) * 100
    g5_pass = max_dd <= max_dd_limit
    results.append((f"Max drawdown ≤ {max_dd_limit:.0f}%", g5_pass, f"{max_dd:.2f}%"))

    # ── Gate 6: No ETH trades in trending regimes (inverted block check) ─────
    eth_trades = [t for t in recent if t.get("asset") == "ETH/USDT"]
    eth_trending = [t for t in eth_trades
                    if t.get("regime", "") in ("trending_up", "trending_down")]
    g6_pass = len(eth_trending) == 0
    results.append((
        "ETH blocked in trending regimes",
        g6_pass,
        f"{len(eth_trending)} ETH trades in trending regime (should be 0)"
    ))

    # ── Gate 7: Environment vars for live ────────────────────────────────────
    required_live_vars = ["BINANCE_API_KEY", "BINANCE_API_SECRET", "HERMES_API_KEY"]
    missing_vars = [v for v in required_live_vars if not os.getenv(v)]
    g7_pass = len(missing_vars) == 0
    results.append((
        "Required env vars set",
        g7_pass,
        "All set ✓" if g7_pass else f"Missing: {', '.join(missing_vars)}"
    ))

    # ── Gate 8: HERMES_LIVE_NOTIONAL set (position sizing for live) ──────────
    notional = os.getenv("HERMES_LIVE_NOTIONAL", "")
    g8_pass = bool(notional) and float(notional) > 0
    results.append((
        "HERMES_LIVE_NOTIONAL set",
        g8_pass,
        f"${notional}" if g8_pass else "Not set — will default to $100 per position"
    ))

    # ── Verbose stats ─────────────────────────────────────────────────────────
    if args.verbose:
        print("── Per-asset breakdown (last 100 trades) ──")
        assets = sorted(set(str(t.get("asset", "")) for t in recent if t.get("asset")))
        for asset in sorted(assets):
            atrades = [t for t in recent if t.get("asset") == asset]
            apnls = [float(t["pnl_pct"]) for t in atrades if t.get("pnl_pct") is not None]
            if apnls:
                awr = len([p for p in apnls if p > 0]) / len(apnls)
                print(f"  {asset:<12} n={len(apnls):3d}  WR={awr:.1%}  "
                      f"avg={sum(apnls)/len(apnls):+.2f}%  "
                      f"total={sum(apnls):+.2f}%")
        print()

    # ── Print results ─────────────────────────────────────────────────────────
    for name, passed, detail in results:
        _print_gate(name, passed, detail)

    print()
    _print_verdict(results)


def _print_gate(name: str, passed: bool, detail: str):
    icon = "✅" if passed else "❌"
    status = "PASS" if passed else "FAIL"
    print(f"  {icon} [{status}] {name:<42}  {detail}")


def _print_verdict(results: list):
    critical = results[:6]  # first 6 are hard blockers
    critical_pass = all(p for _, p, _ in critical)
    all_pass = all(p for _, p, _ in results)

    print("=" * 60)
    if all_pass:
        print("  🚀  ALL GATES PASSED — READY FOR LIVE TRADING")
        print()
        print("  Next steps:")
        print("  1. Set HERMES_TRADING_MODE=live in your environment")
        print("  2. Confirm HERMES_TRADING_I_ACCEPT_RISK=true")
        print("  3. Set HERMES_LIVE_NOTIONAL=<your_usdt_budget>")
        print("  4. Set TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID for alerts")
        print("  5. Deploy: git push origin main")
    elif critical_pass:
        failed = [n for n, p, _ in results if not p]
        print("  ⚠️   CONDITIONAL GO — critical gates pass, warnings remain")
        print(f"  Warnings: {', '.join(failed)}")
        print("  You may launch Phase 1 (BTC-only, reduced size) but fix warnings soon.")
    else:
        failed_critical = [n for n, p, _ in critical if not p]
        print("  ⛔  NO-GO — critical gates failed:")
        for f in failed_critical:
            print(f"     • {f}")
        print()
        print("  Remain in paper mode and address the above before going live.")
    print("=" * 60 + "\n")

    if not critical_pass:
        sys.exit(2)


if __name__ == "__main__":
    main()
