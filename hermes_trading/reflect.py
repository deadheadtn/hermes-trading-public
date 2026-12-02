"""
reflect.py — reflection engine

--fallback mode (deterministic):
  Read last N trades from local state/trades.jsonl
  Compute score via score.py
  Change exactly ONE variable based on priority rules

--hermes mode (production):
  Read last 25 trades from Supabase
  Format into prompt, call hermes subprocess
  Parse returned hypothesis, validate one-variable rule
  Apply, bump version, save history, log to Supabase
"""
import argparse
import json
import logging
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import yaml
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("hermes_trading.reflect")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

BASE_DIR = Path(__file__).parent.parent
STATE_DIR = BASE_DIR / "state"
STRATEGY_FILE = STATE_DIR / "strategy.yaml"
GOAL_FILE = STATE_DIR / "goal.yaml"
TRADES_FILE = STATE_DIR / "trades.jsonl"
HYPOTHESES_FILE = STATE_DIR / "hypotheses.jsonl"
HISTORY_DIR = STATE_DIR / "history"


def load_yaml(path: Path) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def save_yaml(path: Path, data: dict):
    with open(path, "w") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False)


def save_yaml_atomic(path: Path, data: dict):
    """Atomic write via tmp file + rename — prevents corrupt strategy.yaml on crash.

    Fix #3: If the process is killed mid-write the old file is left intact.
    The rename is atomic on POSIX systems (Linux/macOS).
    """
    tmp = path.with_suffix(".yaml.tmp")
    with open(tmp, "w") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False)
    tmp.rename(path)  # atomic on POSIX


def bump_version(version: str) -> str:
    try:
        n = int(version)
        return str(n + 1).zfill(2)
    except (ValueError, TypeError):
        return "02"


def save_history(strategy: dict):
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    version = strategy.get("version", "01")
    dest = HISTORY_DIR / f"v{version.zfill(4)}.yaml"
    shutil.copy(STRATEGY_FILE, dest)
    logger.info(f"History saved: {dest}")


COOLDOWN_FILE = STATE_DIR / "last_reflection.json"


def _check_reflection_cooldown(goal: dict) -> bool:
    """Fix #5: Returns True if we are ALLOWED to reflect now (cooldown expired).

    Cooldown rules (both must be satisfied):
    1. At least `reflection_every` closed trades since last reflection (checked by caller).
    2. At least `reflection_cooldown_days` calendar days since last reflection.

    Cooldown default: 7 days (prevents >1 mutation per week regardless of trade volume).
    Rate cap: never reflect more than once per day regardless of settings.
    """
    cooldown_days = goal.get("reflection_cooldown_days", 7.0)
    min_interval_secs = max(cooldown_days * 86400, 86400)  # floor at 1 day

    if not COOLDOWN_FILE.exists():
        return True  # first reflection ever — always allowed

    try:
        with open(COOLDOWN_FILE) as f:
            data = json.load(f)
        last_ts = data.get("last_reflection_ts", 0)
        elapsed = datetime.now(timezone.utc).timestamp() - last_ts
        if elapsed < min_interval_secs:
            remaining_h = (min_interval_secs - elapsed) / 3600
            logger.info(
                f"Reflection cooldown active — {remaining_h:.1f}h remaining "
                f"(cooldown={cooldown_days}d). Skipping."
            )
            return False
    except Exception as e:
        logger.warning(f"Could not read cooldown file: {e} — allowing reflection")
    return True


def _save_reflection_timestamp():
    """Record the timestamp of the current reflection for cooldown tracking."""
    COOLDOWN_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(COOLDOWN_FILE, "w") as f:
        json.dump({"last_reflection_ts": datetime.now(timezone.utc).timestamp()}, f)


def _check_version_revert_guard() -> bool:
    """Fix #3: Raise alert if current strategy version is far behind history max.

    Returns True if a suspicious revert is detected (current version is more than
    3 versions behind the latest history snapshot).  Caller should halt and alert.
    """
    if not HISTORY_DIR.exists():
        return False

    all_files = sorted(HISTORY_DIR.glob("v*.yaml"))
    if not all_files:
        return False

    try:
        max_hist_version = int(all_files[-1].stem.lstrip("v"))
    except ValueError:
        return False

    try:
        current = load_yaml(STRATEGY_FILE)
        current_version = int(current.get("version", "0"))
    except Exception:
        return False

    gap = max_hist_version - current_version
    if gap > 3:
        logger.error(
            f"VERSION REVERT DETECTED: current v{current_version} is {gap} versions "
            f"behind history max v{max_hist_version}. Possible crash-rollback. "
            f"Halting reflection — investigate state/history/ before proceeding."
        )
        return True
    return False


def _extract_json_object(text: str) -> dict | None:
    """Scan text for the first JSON object that contains a 'variable' key.

    Using JSONDecoder.raw_decode handles nested braces that break simple regexes.
    """
    decoder = json.JSONDecoder()
    pos = 0
    while pos < len(text):
        try:
            obj, end = decoder.raw_decode(text, pos)
            if isinstance(obj, dict) and "variable" in obj:
                return obj
            pos = end
        except json.JSONDecodeError:
            pos += 1
    return None


def get_supabase():
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_KEY")
    if url and key:
        try:
            from supabase import create_client
            return create_client(url, key)
        except Exception as e:
            logger.warning(f"Supabase unavailable: {e}")
    return None


def load_recent_trades_local(n: int = 25) -> list[dict]:
    trades = []
    if not TRADES_FILE.exists():
        return trades
    with open(TRADES_FILE) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    trades.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    closed = [t for t in trades if t.get("pnl_pct") is not None]
    return closed[-n:]


def load_recent_trades_supabase(sb, n: int = 25) -> list[dict]:
    try:
        # Only fetch real closed trades — exclude purged duplicates and open positions
        result = (
            sb.table("trades")
            .select("*")
            .not_.is_("pnl_pct", "null")
            .neq("exit_reason", "purged_stale_duplicate")
            .order("created_at", desc=True)
            .limit(n)
            .execute()
        )
        return list(reversed(result.data))
    except Exception as e:
        logger.warning(f"Supabase trade fetch failed: {e} — using local")
        return load_recent_trades_local(n)


def append_hypothesis(hyp: dict):
    HYPOTHESES_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(HYPOTHESES_FILE, "a") as f:
        f.write(json.dumps(hyp) + "\n")


def write_supabase_hypothesis(sb, hyp: dict):
    try:
        sb.table("hypotheses").insert(hyp).execute()
    except Exception as e:
        logger.warning(f"Supabase hypothesis write failed: {e}")


# ── FALLBACK RULES ────────────────────────────────────────────────────────────
# Priority: drawdown > sharpe > return
FALLBACK_RULES = [
    {
        "name": "drawdown_too_high",
        "check": lambda s, g: s.components.get("max_drawdown", 0) > g.get("max_drawdown", 0.08),
        "variable": "exit.stop_loss_pct",
        "change": lambda v: round(v - 0.3, 2),
        "description": "Tighten stop-loss to reduce drawdown",
    },
    {
        "name": "sharpe_too_low",
        "check": lambda s, g: s.components.get("realised_sharpe", 0) < g.get("min_sharpe", 2.0),
        "variable": "exit.take_profit_r",
        "change": lambda v: round(v + 0.5, 2),
        "description": "Increase take-profit R:R to improve Sharpe",
    },
    {
        "name": "tp_too_small_for_fees",
        "check": lambda s, g: (
            s.components.get("trade_count", 0) >= 10 and
            s.components.get("realised_return", 0) / max(s.components.get("trade_count", 1), 1) < 0.002  # avg PnL < 0.2% (less than fees)
        ),
        "variable": "exit.take_profit_r",
        "change": lambda v: round(min(v + 0.5, 4.0), 2),
        "description": "Avg PnL per trade < fees (0.2%) — increase take_profit_r to widen TP targets",
    },
    {
        "name": "return_too_low",
        "check": lambda s, g: (
            s.components.get("realised_return", 0) < g.get("target_return_30d", 0.10)
            and s.components.get("trade_count", 0) >= 5
            and s.components.get("trade_count", 0) < 30  # not a churn problem
        ),
        "variable": "position_sizing.base_risk_pct",
        "change": lambda v: round(min(v + 0.2, 1.5), 2),
        "description": "Increase position size to grow returns (capped at 1.5%)",
    },
    {
        "name": "churn_guard",
        "check": lambda s, g: (
            s.regime_scores.get("ranging", {}).get("exit_reasons", {}).get("max_bars", 0)
            / max(s.regime_scores.get("ranging", {}).get("count", 1), 1) > 0.6
            and s.regime_scores.get("ranging", {}).get("avg_pnl_pct", 0) < 0.2
        ),
        "variable": "exit.max_bars",
        "change": lambda v: max(int(round(v * 0.6)), 12),
        "description": "Reduce max_bars — >60% ranging trades exit flat via max_bars, churn detected",
    },
    {
        "name": "ranging_regime_negative",
        "check": lambda s, g: (s.regime_scores.get("ranging", {}).get("avg_pnl_pct", 0) < 0 and
                               "ranging" in s.regime_scores),
        "variable": "entry.signals.rsi",
        "change": lambda v: {**v, "enabled": False} if v.get("enabled") else v,
        "description": "Disable RSI in ranging regime — switch to bbands logic",
    },
    {
        "name": "high_vol_negative",
        "check": lambda s, g: (s.regime_scores.get("high_vol", {}).get("avg_pnl_pct", 0) < 0 and
                               "high_vol" in s.regime_scores),
        "variable": "position_sizing.atr_multiplier",
        "change": lambda v: round(v + 0.5, 2),
        "description": "Size down in high-vol regime",
    },
    {
        # Bear-mode guard: if trending_down trades are net negative and longs outnumber shorts,
        # tighten the global short_confluence_required to allow more shorts to fire.
        # The per-asset direction: short setting in strategy.yaml is the primary bear lever;
        # this fallback rule ensures the threshold doesn't stay prohibitively high.
        "name": "bear_mode_short_gate",
        "check": lambda s, g: (
            s.regime_scores.get("trending_down", {}).get("avg_pnl_pct", 0) < -0.5
            and s.regime_scores.get("trending_down", {}).get("count", 0) >= 3
        ),
        "variable": "entry.short_confluence_required",
        "change": lambda v: max(int(v) - 1, 2),
        "description": "trending_down trades net negative — lower short confluence gate to capture downtrend",
    },
]


def _check_revert_needed(trades: list, strategy: dict) -> bool:
    """Return True if last 6 real trades are all losses — death spiral guard.

    If True, caller should revert to the best historical version instead of
    making yet another mutation on a losing streak.
    """
    real = [t for t in trades if t.get("pnl_pct") is not None and
            t.get("exit_reason") != "purged_stale_duplicate"]
    if len(real) < 6:
        return False
    last6 = real[-6:]
    return all(t.get("pnl_pct", 0) <= 0 for t in last6)


def _bb_lower_limit_alpha_protected(trades: list) -> bool:
    """Return True if bb_lower_limit signal has WR > 70% — lock it in, don't touch it.

    When this returns True, reflection must NOT change confluence_required for BTC
    or the signal filter settings for bbands — we have proven alpha there.
    """
    bb_trades = [t for t in trades if
                 "bb_lower_limit" in (t.get("signal_summary") or "") and
                 t.get("asset") == "BTC/USDT"]
    if len(bb_trades) < 3:
        return False
    wins = sum(1 for t in bb_trades if t.get("pnl_pct", 0) > 0)
    wr = wins / len(bb_trades)
    return wr > 0.70


def _revert_to_best_version() -> bool:
    """Revert strategy.yaml to the best version from the last 10 history snapshots.

    Constrains the search to the 10 most-recent saved versions so we never
    roll back to a pre-direction-override era (v70 and earlier predate the
    per_asset_overrides block and would break current live config).

    Returns True if a revert was performed.
    """
    if not HISTORY_DIR.exists():
        return False

    all_files = sorted(HISTORY_DIR.glob("v*.yaml"))
    # Restrict to last 10 versions — never regress to pre-direction-override era
    candidate_files = all_files[-10:] if len(all_files) > 10 else all_files

    best_file = None
    best_score = -1.0

    for path in candidate_files:
        try:
            s = yaml.safe_load(path.read_text())
            v = int(s.get("version", "0"))
            # Prefer versions with known-good per_asset_overrides and higher version numbers.
            # No era-proximity bonus — we want recency + quality, not a fixed era.
            has_per_asset = bool(s.get("per_asset_overrides"))
            quality = v / 200.0 + (0.3 if has_per_asset else 0.0)
            if quality > best_score:
                best_score = quality
                best_file = path
        except Exception:
            continue

    if best_file is None:
        return False

    # Reload best, bump version so we don't re-run same version number
    best_strat = yaml.safe_load(best_file.read_text())
    current = yaml.safe_load(STRATEGY_FILE.read_text())
    current_version = current.get("version", "01")
    new_version = bump_version(current_version)

    best_strat["version"] = new_version
    save_yaml_atomic(STRATEGY_FILE, best_strat)
    logger.info(f"REVERT: rolled back to {best_file.name} parameters (last-10 window), bumped to v{new_version}")
    return True


def get_nested(d: dict, dotpath: str):
    keys = dotpath.split(".")
    val = d
    for k in keys:
        if isinstance(val, dict):
            val = val.get(k)
        else:
            return None
    return val


def set_nested(d: dict, dotpath: str, value):
    keys = dotpath.split(".")
    ref = d
    for k in keys[:-1]:
        ref = ref.setdefault(k, {})
    ref[keys[-1]] = value


def compute_fee_stats(trades: list, fee_rt_pct: float = 0.2) -> dict:
    """
    Compute fee-adjusted statistics for the reflection prompt.
    fee_rt_pct: round-trip fee as a percentage (default 0.2% for taker, use 0.04% for limit orders)
    """
    if not trades:
        return {}
    pnls = [t.get("pnl_pct", 0) for t in trades if t.get("pnl_pct") is not None]
    if not pnls:
        return {}
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]

    # Separate limit-order trades (maker fee 0.04%) from market-order trades (taker fee 0.2%)
    limit_types = {"bb_lower_limit", "bb_upper_limit", "ma_bounce_long", "ma_bounce_short",
                   "pin_bar_long", "pin_bar_short"}
    limit_trades = [t for t in trades if t.get("signal_summary", "") in limit_types
                    or t.get("entry_type") == "limit"]
    market_trades = [t for t in trades if t not in limit_trades]

    n_limit = len(limit_trades)
    n_market = len(market_trades)
    fee_total = n_limit * 0.04 + n_market * fee_rt_pct

    avg_pnl = sum(pnls) / len(pnls) if pnls else 0
    avg_win = sum(wins) / len(wins) if wins else 0
    avg_loss = sum(losses) / len(losses) if losses else 0
    wr = len(wins) / len(pnls) if pnls else 0

    net_ev = (wr * (avg_win - fee_rt_pct)) + ((1 - wr) * (avg_loss - fee_rt_pct)) if pnls else 0

    # Break-even WR needed with fees
    if avg_win > 0 and avg_loss < 0:
        net_win = avg_win - fee_rt_pct
        net_loss = abs(avg_loss) + fee_rt_pct
        be_wr = net_loss / (net_win + net_loss) if (net_win + net_loss) > 0 else 0.5
    else:
        be_wr = 0.5

    # Exit reason analysis
    exit_reasons = {}
    for t in trades:
        r = t.get("exit_reason", "unknown")
        exit_reasons[r] = exit_reasons.get(r, 0) + 1
    max_bars_pct = exit_reasons.get("max_bars", 0) / len(trades) * 100 if trades else 0

    return {
        "gross_total_pnl_pct": round(sum(pnls), 4),
        "net_total_after_fees_pct": round(sum(pnls) - fee_total, 4),
        "avg_gross_pnl_pct": round(avg_pnl, 4),
        "net_ev_per_trade_pct": round(net_ev, 4),
        "win_rate": round(wr, 3),
        "avg_win_pct": round(avg_win, 4),
        "avg_loss_pct": round(avg_loss, 4),
        "rr_ratio": round(abs(avg_win / avg_loss), 2) if avg_loss != 0 else 0,
        "break_even_wr_with_fees": round(be_wr, 3),
        "max_bars_exit_pct": round(max_bars_pct, 1),
        "total_fees_paid_pct": round(fee_total, 4),
        "n_limit_orders": n_limit,
        "n_market_orders": n_market,
        "is_fee_viable_live": net_ev > 0,
    }


def run_fallback():
    logger.info("Running fallback reflection (deterministic)")
    from hermes_trading.score import score as compute_score

    strategy = load_yaml(STRATEGY_FILE)
    goal = load_yaml(GOAL_FILE)
    trades = load_recent_trades_local(25)

    if not trades:
        logger.info("No closed trades yet — skipping reflection")
        return

    # ── Fix #3: Version revert guard ────────────────────────────────────────
    if _check_version_revert_guard():
        logger.error("Reflection aborted — version revert detected. Fix state manually.")
        return

    # ── Fix #5: Reflection cooldown gate ────────────────────────────────────
    if not _check_reflection_cooldown(goal):
        return

    # ── Death spiral guard: if last 6 trades are ALL losses, revert ────────────
    if _check_revert_needed(trades, strategy):
        logger.warning("DEATH SPIRAL DETECTED: last 6 trades all losses — reverting to best historical version")
        if _revert_to_best_version():
            return
        logger.warning("No history to revert to — proceeding with fallback rules")

    s = compute_score(trades, goal)
    logger.info(f"Current score: {float(s):.3f} | components: {getattr(s, 'components', {})}")

    fee_stats = compute_fee_stats(trades)
    logger.info(f"Fee analysis: net_ev={fee_stats.get('net_ev_per_trade_pct', 0):.4f}% | "
                f"WR={fee_stats.get('win_rate', 0):.1%} | "
                f"be_wr={fee_stats.get('break_even_wr_with_fees', 0):.1%} | "
                f"fee_viable={fee_stats.get('is_fee_viable_live')} | "
                f"max_bars_exit={fee_stats.get('max_bars_exit_pct', 0):.0f}%")

    # ── bb_lower_limit alpha protection: don't touch bbands/confluence if WR>70% ─
    alpha_locked = _bb_lower_limit_alpha_protected(trades)
    if alpha_locked:
        logger.info("bb_lower_limit alpha LOCKED (BTC WR > 70%) — skipping confluence/bbands mutation")

    # Find highest-priority triggered rule
    fired_rule = None
    for rule in FALLBACK_RULES:
        try:
            # Skip rules that would destroy proven bb_lower_limit alpha
            if alpha_locked and rule.get("variable") in (
                "entry.confluence_required",
                "entry.signals.bbands",
                "entry.signals.rsi",
            ):
                logger.debug(f"Rule '{rule['name']}' skipped — alpha-locked")
                continue
            if rule["check"](s, goal):
                fired_rule = rule
                break
        except Exception:
            continue

    if fired_rule is None:
        logger.info("No rules triggered — strategy is performing well")
        return

    variable = fired_rule["variable"]
    old_value = get_nested(strategy, variable)
    new_value = fired_rule["change"](old_value)

    logger.info(f"Rule fired: {fired_rule['name']} — {variable}: {old_value} → {new_value}")

    # Save history and apply change
    save_history(strategy)
    old_version = strategy.get("version", "01")
    new_version = bump_version(old_version)
    strategy["version"] = new_version
    set_nested(strategy, variable, new_value)
    save_yaml_atomic(STRATEGY_FILE, strategy)
    _save_reflection_timestamp()

    # Log hypothesis
    hyp = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "strategy_version_from": old_version,
        "strategy_version_to": new_version,
        "variable_changed": variable,
        "old_value": str(old_value),
        "new_value": str(new_value),
        "reasoning": fired_rule["description"],
        "score_before": float(s),
        "score_after": None,
        "regime_at_reflection": str(list(s.regime_scores.keys())) if hasattr(s, "regime_scores") else "unknown",
        "mode": "fallback",
    }
    append_hypothesis(hyp)

    sb = get_supabase()
    if sb:
        write_supabase_hypothesis(sb, hyp)

    logger.info(f"Strategy bumped to v{new_version} — {variable} changed: {old_value} → {new_value}")


def run_hermes():
    logger.info("Running Hermes reflection (LLM mode)")
    from hermes_trading.score import score as compute_score

    sb = get_supabase()
    strategy = load_yaml(STRATEGY_FILE)
    goal = load_yaml(GOAL_FILE)

    if sb:
        trades = load_recent_trades_supabase(sb, 25)
    else:
        trades = load_recent_trades_local(25)

    if not trades:
        logger.info("No closed trades yet — skipping reflection")
        return

    # ── Fix #3: Version revert guard ────────────────────────────────────────
    if _check_version_revert_guard():
        logger.error("Reflection aborted — version revert detected. Fix state manually.")
        return

    # ── Fix #5: Reflection cooldown gate ────────────────────────────────────
    if not _check_reflection_cooldown(goal):
        return

    # ── Death spiral guard ─────────────────────────────────────────────────────
    if _check_revert_needed(trades, strategy):
        logger.warning("DEATH SPIRAL DETECTED: last 6 trades all losses — reverting to best historical version")
        if _revert_to_best_version():
            return
        logger.warning("No history to revert to — proceeding with Hermes reflection")

    # ── bb_lower_limit alpha protection ───────────────────────────────────────
    alpha_locked = _bb_lower_limit_alpha_protected(trades)

    s = compute_score(trades, goal)

    fee_stats = compute_fee_stats(trades)

    prompt = f"""You are the reflection engine of a self-improving trading agent.

## Current Score: {float(s):.3f}
## Score Components:
{json.dumps(getattr(s, 'components', {}), indent=2)}

## Per-Regime Breakdown:
{json.dumps(getattr(s, 'regime_scores', {}), indent=2)}

## Current Strategy (v{strategy.get('version', '01')}):
{yaml.dump(strategy, default_flow_style=False)}

## Goal:
{yaml.dump(goal, default_flow_style=False)}

## Recent Trades (last {len(trades)}):
{json.dumps(trades[-10:], indent=2)}

## Fee Economics (0.2% taker / 0.04% maker round-trip):
{json.dumps(fee_stats, indent=2)}

## Fee Guidance for reflection:
- net_ev_per_trade_pct > 0 means PROFITABLE LIVE with fees
- If max_bars_exit_pct > 60%, max_bars is too short — positions time out before hitting TP
- If break_even_wr_with_fees > win_rate, strategy LOSES MONEY LIVE even if paper profitable
- Limit orders (bb_lower_limit, ma_bounce, pin_bar) pay 0.04% fee vs 0.2% for market orders
- Priority fix when net_ev < 0: INCREASE take_profit_r or max_bars before adjusting risk

## Bear-Mode Awareness:
- Each asset in per_asset_overrides can have a `direction` field: "long", "short", or "both"
- In bearish/trending_down regimes, set direction: short to only take short entries (DO NOT fight the trend with longs)
- In ranging regimes, keep direction: both (mean-reversion works in both directions)
- You MAY propose changes to per_asset_overrides.<ASSET>.direction as one of your allowed variables
- Example: if BTC is in trending_down and losing on longs, propose per_asset_overrides.BTC/USDT.direction = "short"

## Your task:\nAnalyse the trade outcomes by regime. Propose exactly ONE change to strategy.yaml.\n
Respond in this exact JSON format:
{{
  "variable": "exact.dotpath.in.strategy",
  "old_value": "current value as string",
  "new_value": "proposed value as string",
  "reasoning": "one paragraph citing regime data",
  "confidence": 0.0-1.0,
  "regime_evidence": "which regime segment most supports this change"
}}

Rules:\n- Change exactly ONE variable\n- Variable must be in the allowed list from strategy.yaml\n- Cite regime data in reasoning\n- If score is already good, propose the change most likely to sustain it\n{"- DO NOT change entry.confluence_required, entry.signals.bbands, or entry.signals.rsi — bb_lower_limit BTC alpha is LOCKED (WR > 70%)" if alpha_locked else ""}\n"""

    try:
        result = subprocess.run(
            ["hermes", "--no-tui", "--prompt", prompt],
            capture_output=True, text=True, timeout=120
        )
        output = result.stdout.strip()

        # Parse JSON from hermes output
        hyp_data = _extract_json_object(output)
        if not hyp_data:
            logger.warning("Could not parse JSON from hermes output — falling back to deterministic")
            run_fallback()
            return
        variable = hyp_data.get("variable", "")

        # Validate it changes exactly one variable and it's a valid path
        old_value = get_nested(strategy, variable)
        if old_value is None:
            logger.warning(f"Hermes proposed unknown variable: {variable} — falling back")
            run_fallback()
            return

        # Parse new value (attempt type coercion)
        new_value_raw = hyp_data.get("new_value")
        try:
            new_value = json.loads(new_value_raw)
        except (json.JSONDecodeError, TypeError):
            new_value = new_value_raw
            try:
                new_value = float(new_value)
                if new_value == int(new_value):
                    new_value = int(new_value)
            except (ValueError, TypeError):
                pass

        logger.info(f"Hermes hypothesis: {variable}: {old_value} → {new_value}")
        logger.info(f"Reasoning: {hyp_data.get('reasoning', '')}")

        save_history(strategy)
        old_version = strategy.get("version", "01")
        new_version = bump_version(old_version)
        strategy["version"] = new_version
        set_nested(strategy, variable, new_value)
        save_yaml_atomic(STRATEGY_FILE, strategy)
        _save_reflection_timestamp()

        hyp = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "strategy_version_from": old_version,
            "strategy_version_to": new_version,
            "variable_changed": variable,
            "old_value": str(old_value),
            "new_value": str(new_value),
            "reasoning": hyp_data.get("reasoning", ""),
            "score_before": float(s),
            "score_after": None,
            "regime_at_reflection": hyp_data.get("regime_evidence", "unknown"),
            "confidence": hyp_data.get("confidence"),
            "mode": "hermes",
        }
        append_hypothesis(hyp)
        if sb:
            write_supabase_hypothesis(sb, hyp)

        logger.info(f"Strategy bumped to v{new_version}")

    except subprocess.TimeoutExpired:
        logger.warning("Hermes timed out — running fallback")
        run_fallback()
    except Exception as e:
        logger.error(f"Hermes reflection error: {e} — running fallback")
        run_fallback()


def main():
    parser = argparse.ArgumentParser(description="Hermes Trading Reflection Engine")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--fallback", action="store_true", help="Run deterministic fallback reflection")
    group.add_argument("--hermes", action="store_true", help="Run Hermes LLM reflection")
    args = parser.parse_args()

    if args.fallback:
        run_fallback()
    else:
        run_hermes()


if __name__ == "__main__":
    main()
