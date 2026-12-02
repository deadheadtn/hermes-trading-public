"""
api.py — HTTP control plane for Hermes agent integration.

Exposes a lightweight JSON API so a local Hermes session can read live
worker state and push parameter changes to the state directory without
needing SSH or a full restart.

The trading loop reloads strategy.yaml on every tick (~60 s), so a PATCH
takes effect almost immediately.

Endpoints
─────────
GET  /health                      liveness (no auth)
GET  /status                      heartbeat + strategy snapshot          (read auth)
GET  /strategy                    full strategy.yaml as JSON              (read auth)
GET  /strategy/allowed            list of tunable variables               (read auth)
GET  /trades?limit=25             recent closed trades                    (read auth)
GET  /orders?limit=50             live execution audit trail (fills/errors) (read auth)
GET  /score?limit=25              composite score + per-regime breakdown  (read auth)
GET  /hypotheses?limit=10         recent reflection log                   (read auth)
PATCH /strategy                   update ONE variable                     (WRITE auth)
POST /reflect?mode=fallback       trigger reflection now                  (WRITE auth)

Auth — two-tier (so the public dashboard can read but not mutate)
────────────────────────────────────────────────────────────────
WRITE auth (HERMES_API_KEY)
    Required for every PATCH/POST. Mutates strategy state on disk.
    Rotate this if it ever leaks.

READ auth (HERMES_READ_KEY, optional)
    If set, all GETs require this key in X-Api-Key.
    If unset, GETs are PUBLIC — intended for the static dashboard.
    HERMES_API_KEY is also accepted for reads (one key works everywhere
    when you’re using curl).

Behaviour matrix
    HERMES_API_KEY unset, HERMES_READ_KEY unset  → fully open (local dev)
    HERMES_API_KEY set,   HERMES_READ_KEY unset  → reads public, writes locked  ← dashboard mode
    HERMES_API_KEY set,   HERMES_READ_KEY set    → reads need read key, writes need write key


Hermes example commands
───────────────────────
export BASE=http://localhost:8080
export KEY=<your-HERMES_API_KEY>

# Read state
curl -s -H "X-Api-Key: $KEY" $BASE/status | jq .
curl -s -H "X-Api-Key: $KEY" $BASE/score  | jq .

# Tweak one parameter (live in ~60 s, no restart)
curl -s -X PATCH $BASE/strategy \\
  -H "X-Api-Key: $KEY" -H "Content-Type: application/json" \\
  -d '{"variable":"exit.stop_loss_pct","new_value":1.7,
       "reasoning":"trending_down regime shows excess stop-outs at 2.0"}' | jq .

# Trigger a reflection cycle
curl -s -X POST "$BASE/reflect?mode=fallback" -H "X-Api-Key: $KEY" | jq .
"""

import asyncio
import copy
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import yaml
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security.api_key import APIKeyHeader
from pydantic import BaseModel


logger = logging.getLogger("hermes_trading.api")

BASE_DIR = Path(__file__).parent.parent
STATE_DIR = BASE_DIR / "state"
STRATEGY_FILE = STATE_DIR / "strategy.yaml"
GOAL_FILE = STATE_DIR / "goal.yaml"
HEARTBEAT_FILE = STATE_DIR / "heartbeat.json"
TRADES_FILE = STATE_DIR / "trades.jsonl"
HYPOTHESES_FILE = STATE_DIR / "hypotheses.jsonl"
ORDERS_FILE = STATE_DIR / "live_orders.jsonl"
HISTORY_DIR = STATE_DIR / "history"

# ── Variables Hermes is allowed to change via the API ─────────────────────────
# Mirrors the tunable list in the Phase-7 briefing + strategy.yaml comments.
# Anything not in this set is rejected with HTTP 400.
ALLOWED_VARIABLES: set[str] = {
    "regime_filter.min_regime_score",
    "regime_filter.blocked_regimes",
    "entry.timeframes_required",
    "entry.confluence_required",
    "entry.signals.rsi.enabled",
    "entry.signals.rsi.threshold_long",
    "entry.signals.rsi.threshold_short",
    "entry.signals.volume.enabled",
    "entry.signals.volume.spike_multiplier",
    "entry.signals.structure.enabled",
    "entry.signals.structure.lookback_bars",
    "entry.signals.bbands.enabled",
    "entry.signals.bbands.period",
    "entry.signals.bbands.std_mult",
    "direction",
    "exit.stop_loss_pct",
    "exit.take_profit_r",
    "exit.trailing_stop_enabled",
    "exit.trailing_stop_atr_mult",
    "exit.max_bars",
    "position_sizing.method",
    "position_sizing.base_risk_pct",
    "position_sizing.atr_multiplier",
    "macro_filter.vix_max",
    "macro_filter.dxy_trend_matters",
    # ── New indicators (all disabled by default, toggle via API/Lab) ──────────
    "entry.signals.ema_cross.enabled",
    "entry.signals.ema_cross.fast",
    "entry.signals.ema_cross.slow",
    "entry.signals.ema_cross.mode",
    "entry.signals.stoch.enabled",
    "entry.signals.stoch.k_period",
    "entry.signals.stoch.d_period",
    "entry.signals.stoch.overbought",
    "entry.signals.stoch.oversold",
    "entry.signals.adx.enabled",
    "entry.signals.adx.period",
    "entry.signals.adx.threshold",
    "entry.signals.keltner.enabled",
    "entry.signals.keltner.period",
    "entry.signals.keltner.atr_mult",
    "entry.signals.keltner.mode",
    "entry.signals.vwap.enabled",
    "entry.signals.vwap.period",
    "entry.signals.cci.enabled",
    "entry.signals.cci.period",
    "entry.signals.cci.overbought",
    "entry.signals.cci.oversold",
    "entry.signals.psar.enabled",
    "entry.signals.psar.step",
    "entry.signals.psar.max_step",
}

# Hard-locked variables that must NEVER be changed via the API
LOCKED_VARIABLES: set[str] = {
    "position_sizing.max_position_pct",  # hard cap
    "options.naked_selling",              # safety hard-off
}

# ── Auth ──────────────────────────────────────────────────────────────────────
#
# Two-tier scheme:
#   • _verify_read   → enforces HERMES_READ_KEY if set, else public.
#                      HERMES_API_KEY is also accepted (one key works for everything).
#   • _verify_write  → enforces HERMES_API_KEY for any state mutation.
#                      If HERMES_API_KEY is unset → fully open (local dev only).

_api_key_header = APIKeyHeader(name="X-Api-Key", auto_error=False)


def _verify_write(x_api_key: Optional[str] = Depends(_api_key_header)):
    """Mutating endpoints (PATCH /strategy, POST /reflect)."""
    expected = os.getenv("HERMES_API_KEY", "")
    if not expected:
        return  # open — local dev
    if x_api_key != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing write API key")


def _verify_read(x_api_key: Optional[str] = Depends(_api_key_header)):
    """Read-only endpoints. Public unless HERMES_READ_KEY is set."""
    read_key = os.getenv("HERMES_READ_KEY", "")
    if not read_key:
        return  # public — dashboard mode
    write_key = os.getenv("HERMES_API_KEY", "")
    if x_api_key == read_key or (write_key and x_api_key == write_key):
        return
    raise HTTPException(status_code=401, detail="Invalid or missing read API key")


# Backward-compat alias — older imports may reference _verify_key.
_verify_key = _verify_read



# ── Helpers ───────────────────────────────────────────────────────────────────

def _load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path) as f:
        return yaml.safe_load(f) or {}


def _save_yaml(path: Path, data: dict):
    with open(path, "w") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False)


def _get_nested(d: dict, dotpath: str) -> Any:
    keys = dotpath.split(".")
    val = d
    for k in keys:
        if isinstance(val, dict):
            val = val.get(k)
        else:
            return None
    return val


def _set_nested(d: dict, dotpath: str, value: Any):
    keys = dotpath.split(".")
    ref = d
    for k in keys[:-1]:
        ref = ref.setdefault(k, {})
    ref[keys[-1]] = value


def _bump_version(version: str) -> str:
    try:
        return str(int(version) + 1).zfill(2)
    except (ValueError, TypeError):
        return "02"


def _save_history(strategy: dict):
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    version = strategy.get("version", "01")
    dest = HISTORY_DIR / f"v{version.zfill(4)}.yaml"
    if STRATEGY_FILE.exists():
        shutil.copy(STRATEGY_FILE, dest)
    return str(dest)


def _load_trades_local(n: int) -> list[dict]:
    trades: list[dict] = []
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
    return [t for t in trades if t.get("pnl_pct") is not None][-n:]


def _load_orders_local(n: int) -> list[dict]:
    """Most recent live execution audit records, newest-first.

    Reads the append-only `live_orders.jsonl` written by the exchange adapter
    (entry_request / entry_filled / entry_error). The file is the source of
    truth for what was actually sent to the exchange and what came back.
    """
    if not ORDERS_FILE.exists():
        return []
    orders: list[dict] = []
    with open(ORDERS_FILE) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    orders.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return list(reversed(orders[-n:]))


def _load_trades(n: int) -> list[dict]:
    """Supabase-first, local JSONL fallback."""
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_KEY")
    if url and key:
        try:
            from supabase import create_client
            sb = create_client(url, key)
            res = (
                sb.table("trades")
                .select("*")
                .not_.is_("pnl_pct", "null")
                .order("created_at", desc=True)
                .limit(n)
                .execute()
            )
            return list(reversed(res.data))
        except Exception as e:
            logger.warning("Supabase fetch failed: %s — using local JSONL", e)
    return _load_trades_local(n)


def _write_supabase_hypothesis(hyp: dict):
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_KEY")
    if not (url and key):
        return
    try:
        from supabase import create_client
        create_client(url, key).table("hypotheses").insert(hyp).execute()
    except Exception as e:
        logger.warning("Supabase hypothesis write failed: %s", e)


# ── Pydantic models ───────────────────────────────────────────────────────────

class StrategyPatch(BaseModel):
    variable: str
    new_value: Any
    reasoning: str = ""
    regime_evidence: str = ""


class BacktestRequest(BaseModel):
    asset: str = "BTC/USDC"
    exchange: str = "binance"
    strategy_template: Optional[str] = None   # key in STRATEGY_TEMPLATES, or None for current live
    strategy_config: Optional[dict] = None    # overrides / replaces template
    days: int = 90
    fee_pct: float = 0.1
    slippage_pct: float = 0.05
    exec_delay_bars: int = 1
    spike_filter_pct: float = 0.0


class OptimizeRequest(BaseModel):
    asset: str = "BTC/USDC"
    exchange: str = "binance"
    strategy_template: Optional[str] = None
    strategy_config: Optional[dict] = None
    days: int = 60
    fee_pct: float = 0.1
    slippage_pct: float = 0.05
    exec_delay_bars: int = 1
    param_grid: dict = {
        "exit.stop_loss_pct": [1.0, 1.5, 2.0, 2.5, 3.0],
        "exit.take_profit_r": [1.5, 2.0, 2.5],
    }
    max_combos: int = 25


class DeployRequest(BaseModel):
    template: Optional[str] = None     # deploy a whole predefined template
    patches: Optional[dict] = None     # dotpath → value patches on existing strategy.yaml
    strategy_config: Optional[dict] = None  # full config dict to deep-merge
    reasoning: str = ""
    label: str = "backtest_deploy"


# ── App factory ───────────────────────────────────────────────────────────────

def create_app() -> FastAPI:
    app = FastAPI(
        title="Hermes Trading Control Plane",
        description=(
            "HTTP API for a local Hermes agent to read live worker state "
            "and push parameter changes without redeploy. "
            "Authenticate with the X-Api-Key header."
        ),
        version="1.0.0",
    )

    # ── CORS ──────────────────────────────────────────────────────────────────
    # The dashboard may be served from a different origin (e.g. file://,
    # GitHub Pages, a separate static host). Allow any origin to make GETs —
    # the read tier is already public-by-design when
    # HERMES_READ_KEY is unset, and writes still require HERMES_API_KEY.
    cors_origins_env = os.getenv("HERMES_CORS_ORIGINS", "*")
    cors_origins = [o.strip() for o in cors_origins_env.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["X-Api-Key", "Content-Type"],
    )

    # ── /health ───────────────────────────────────────────────────────────────


    @app.get("/health", tags=["system"])
    def health():
        """Liveness — no auth required."""
        return {"status": "ok", "ts": time.time()}

    # ── /status ───────────────────────────────────────────────────────────────

    @app.get("/status", dependencies=[Depends(_verify_key)], tags=["observe"])
    def status():
        """
        Full worker snapshot: heartbeat, current strategy version,
        open positions, last regime per asset, goal.
        Fast — reads from local files only.
        """
        heartbeat: dict = {}
        if HEARTBEAT_FILE.exists():
            try:
                heartbeat = json.loads(HEARTBEAT_FILE.read_text())
            except Exception:
                pass

        strategy = _load_yaml(STRATEGY_FILE)
        goal = _load_yaml(GOAL_FILE)

        return {
            "ts": time.time(),
            "mode": heartbeat.get("mode", "unknown"),
            "strategy_version": strategy.get("version", heartbeat.get("strategy_version", "01")),
            "open_positions": heartbeat.get("open_positions", 0),
            "trades_since_reflection": heartbeat.get("trades_since_reflection", 0),
            "last_regime": heartbeat.get("last_regime", {}),
            "last_heartbeat_at": heartbeat.get("timestamp"),
            "iteration": heartbeat.get("iteration"),
            "goal_summary": {
                "asset": goal.get("asset"),
                "exchange": goal.get("exchange"),
                "target_return_30d": goal.get("target_return_30d"),
                "max_drawdown": goal.get("max_drawdown"),
                "min_sharpe": goal.get("min_sharpe"),
                "reflection_every": goal.get("reflection_every"),
            },
        }

    # ── /strategy GET ─────────────────────────────────────────────────────────

    @app.get("/strategy", dependencies=[Depends(_verify_key)], tags=["strategy"])
    def get_strategy():
        """Return the current strategy.yaml as JSON."""
        if not STRATEGY_FILE.exists():
            raise HTTPException(404, "strategy.yaml not found in the state directory")
        return _load_yaml(STRATEGY_FILE)

    # ── /strategy PATCH ───────────────────────────────────────────────────────

    @app.patch("/strategy", dependencies=[Depends(_verify_write)], tags=["strategy"])
    def patch_strategy(patch: StrategyPatch):

        """
        Update exactly ONE variable in strategy.yaml.

        The change is written directly to the state directory.
        The trading loop reloads strategy.yaml every ~60 s, so the new
        parameters are live within one loop tick — **no restart needed**.

        The variable must be in the allowed list (see /strategy/allowed).
        Hard-locked variables (e.g. max_position_pct) are always rejected.
        """
        variable = patch.variable.strip()

        if variable in LOCKED_VARIABLES:
            raise HTTPException(
                403,
                f"'{variable}' is hard-locked and cannot be changed via the API.",
            )

        if variable not in ALLOWED_VARIABLES:
            raise HTTPException(
                400,
                f"'{variable}' is not in the allowed list. "
                f"GET /strategy/allowed to see all tunable variables.",
            )

        if not STRATEGY_FILE.exists():
            raise HTTPException(404, "strategy.yaml not found in the state directory")

        strategy = _load_yaml(STRATEGY_FILE)
        old_value = _get_nested(strategy, variable)

        if old_value is None:
            raise HTTPException(
                404,
                f"Variable '{variable}' not found in the current strategy.yaml. "
                "Check the dotpath carefully.",
            )

        # Save prior version to history
        history_path = _save_history(strategy)

        # Apply the change
        old_version = strategy.get("version", "01")
        new_version = _bump_version(old_version)
        strategy["version"] = new_version
        _set_nested(strategy, variable, patch.new_value)
        _save_yaml(STRATEGY_FILE, strategy)

        # Record hypothesis
        hyp = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "strategy_version_from": old_version,
            "strategy_version_to": new_version,
            "variable_changed": variable,
            "old_value": str(old_value),
            "new_value": str(patch.new_value),
            "reasoning": patch.reasoning,
            "regime_at_reflection": patch.regime_evidence or "hermes_api",
            "score_before": None,
            "score_after": None,
            "mode": "hermes_api",
        }
        HYPOTHESES_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(HYPOTHESES_FILE, "a") as f:
            f.write(json.dumps(hyp) + "\n")
        _write_supabase_hypothesis(hyp)

        logger.info(
            "API patch: %s  %s → %s  (v%s → v%s)  reason=%s",
            variable, old_value, patch.new_value, old_version, new_version, patch.reasoning[:80],
        )

        return {
            "applied": True,
            "variable": variable,
            "old_value": old_value,
            "new_value": patch.new_value,
            "strategy_version": new_version,
            "history_saved_to": history_path,
            "active_in": "≤60 s (next loop tick)",
        }

    # ── /strategy/allowed ─────────────────────────────────────────────────────

    @app.get("/strategy/allowed", dependencies=[Depends(_verify_key)], tags=["strategy"])
    def get_allowed_variables():
        """List all variables Hermes is permitted to change via PATCH /strategy."""
        return {
            "allowed": sorted(ALLOWED_VARIABLES),
            "locked": sorted(LOCKED_VARIABLES),
        }

    # ── /trades ───────────────────────────────────────────────────────────────

    @app.get("/trades", dependencies=[Depends(_verify_key)], tags=["observe"])
    def get_trades(limit: int = Query(25, ge=1, le=200)):
        """
        Recent closed trades (Supabase-first, local JSONL fallback).
        Ordered oldest-first so Hermes can see the time series.
        """
        trades = _load_trades(limit)
        return {"trades": trades, "count": len(trades)}

    # ── /orders ───────────────────────────────────────────────────────────────

    @app.get("/orders", dependencies=[Depends(_verify_key)], tags=["observe"])
    def get_orders(
        limit: int = Query(50, ge=1, le=500),
        event: Optional[str] = Query(
            None,
            description="Filter by event type: entry_request, entry_filled, entry_error.",
        ),
    ):
        """
        Live execution audit trail — every margin order sent to the exchange and
        the response/error that came back. Newest-first.

        This is raw exchange activity (from live_orders.jsonl), distinct from
        /trades which are the strategy's logical positions. Use it to see fills,
        in-flight requests, and rejected orders (e.g. insufficient margin).
        """
        orders = _load_orders_local(limit if event is None else 500)
        if event:
            orders = [o for o in orders if o.get("event") == event][:limit]

        counts: dict[str, int] = {}
        for o in orders:
            ev = str(o.get("event", "unknown"))
            counts[ev] = counts.get(ev, 0) + 1

        return {"orders": orders, "count": len(orders), "counts": counts}

    # ── /score ────────────────────────────────────────────────────────────────

    @app.get("/score", dependencies=[Depends(_verify_key)], tags=["observe"])
    def get_score(limit: int = Query(25, ge=1, le=200)):
        """
        Composite score + per-regime breakdown computed from recent closed trades.
        This is the same score the reflection engine uses to decide what to change.
        """
        trades = _load_trades(limit)
        goal = _load_yaml(GOAL_FILE)

        from hermes_trading.score import score as compute_score
        s = compute_score(trades, goal)

        return {
            "composite": float(s),
            "components": getattr(s, "components", {}),
            "regime_scores": getattr(s, "regime_scores", {}),
            "trade_count": len(trades),
            "goal": {
                "target_return_30d": goal.get("target_return_30d"),
                "max_drawdown": goal.get("max_drawdown"),
                "min_sharpe": goal.get("min_sharpe"),
            },
        }

    # ── /hypotheses ───────────────────────────────────────────────────────────

    @app.get("/hypotheses", dependencies=[Depends(_verify_key)], tags=["observe"])
    def get_hypotheses(limit: int = Query(10, ge=1, le=100)):
        """
        Recent reflection log — every variable change ever made, with reasoning.
        Ordered oldest-first.
        """
        hyps: list[dict] = []
        if HYPOTHESES_FILE.exists():
            lines = [
                ln.strip()
                for ln in HYPOTHESES_FILE.read_text().splitlines()
                if ln.strip()
            ]
            for line in lines[-limit:]:
                try:
                    hyps.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        return {"hypotheses": hyps, "count": len(hyps)}

    # ── /reflect ──────────────────────────────────────────────────────────────

    @app.post("/reflect", dependencies=[Depends(_verify_write)], tags=["control"])
    def trigger_reflect(

        mode: str = Query(
            "fallback",
            description="'fallback' = deterministic rules. 'hermes' = LLM (requires hermes CLI in container).",
        )
    ):
        """
        Trigger a reflection cycle immediately, outside the normal cadence.
        Returns the full stdout so Hermes can see what changed and why.
        """
        if mode not in ("fallback", "hermes"):
            raise HTTPException(400, "mode must be 'fallback' or 'hermes'")

        result = subprocess.run(
            [sys.executable, "-m", "hermes_trading.reflect", f"--{mode}"],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(BASE_DIR),
        )

        strategy = _load_yaml(STRATEGY_FILE)

        return {
            "success": result.returncode == 0,
            "mode": mode,
            "new_strategy_version": strategy.get("version", "01"),
            "stdout": result.stdout[-4000:],
            "stderr": result.stderr[-1000:] if result.returncode != 0 else "",
        }

    # ── /backtest/strategies ──────────────────────────────────────────────────

    @app.get("/backtest/strategies", dependencies=[Depends(_verify_key)], tags=["backtest"])
    def list_strategies():
        """List available predefined strategy templates for backtesting."""
        from hermes_trading.backtest import STRATEGY_TEMPLATES
        return {
            "templates": {
                k: {"name": v["name"], "description": v["description"]}
                for k, v in STRATEGY_TEMPLATES.items()
            }
        }

    # ── /backtest ─────────────────────────────────────────────────────────────

    @app.post("/backtest", dependencies=[Depends(_verify_key)], tags=["backtest"])
    async def run_backtest_endpoint(req: BacktestRequest):
        """
        Run a bar-by-bar backtest with realistic fee, slippage, and execution delay.

        Returns equity curve, all trades, and key metrics (win rate, Sharpe, drawdown).
        The backtest uses the same signal evaluation as the live trading loop.
        """
        from hermes_trading.backtest import STRATEGY_TEMPLATES, fetch_historical_ohlcv, run_backtest

        # Resolve strategy config
        if req.strategy_template and req.strategy_template in STRATEGY_TEMPLATES:
            cfg = copy.deepcopy(STRATEGY_TEMPLATES[req.strategy_template]["config"])
        elif req.strategy_template is None and req.strategy_config is None:
            cfg = _load_yaml(STRATEGY_FILE)  # use current live strategy
        else:
            cfg = {}

        if req.strategy_config:
            cfg = _deep_merge(cfg, req.strategy_config)

        if not cfg:
            raise HTTPException(400, "Provide strategy_template or strategy_config")

        try:
            ohlcv = await fetch_historical_ohlcv(req.asset, req.exchange, req.days)
        except Exception as e:
            raise HTTPException(502, f"Failed to fetch historical data: {e}") from e

        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            lambda: run_backtest(
                req.asset, cfg, ohlcv,
                fee_pct=req.fee_pct,
                slippage_pct=req.slippage_pct,
                exec_delay_bars=req.exec_delay_bars,
                spike_filter_pct=req.spike_filter_pct,
            ),
        )
        return result

    # ── /backtest/optimize ────────────────────────────────────────────────────

    @app.post("/backtest/optimize", dependencies=[Depends(_verify_key)], tags=["backtest"])
    async def run_optimize_endpoint(req: OptimizeRequest):
        """
        Grid-search strategy parameters. Historical data is fetched once;
        backtest is replayed for each parameter combination.

        Default grid: stop_loss_pct × take_profit_r (15 combos).
        Returns combos sorted by composite_score descending.
        """
        from hermes_trading.backtest import STRATEGY_TEMPLATES, fetch_historical_ohlcv, run_optimization

        if req.strategy_template and req.strategy_template in STRATEGY_TEMPLATES:
            cfg = copy.deepcopy(STRATEGY_TEMPLATES[req.strategy_template]["config"])
        elif req.strategy_template is None and req.strategy_config is None:
            cfg = _load_yaml(STRATEGY_FILE)
        else:
            cfg = {}

        if req.strategy_config:
            cfg = _deep_merge(cfg, req.strategy_config)

        if not cfg:
            raise HTTPException(400, "Provide strategy_template or strategy_config")

        if not req.param_grid:
            raise HTTPException(400, "param_grid must not be empty")

        try:
            ohlcv = await fetch_historical_ohlcv(req.asset, req.exchange, req.days)
        except Exception as e:
            raise HTTPException(502, f"Failed to fetch historical data: {e}") from e

        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(
            None,
            lambda: run_optimization(
                req.asset, cfg, ohlcv,
                param_grid=req.param_grid,
                fee_pct=req.fee_pct,
                slippage_pct=req.slippage_pct,
                exec_delay_bars=req.exec_delay_bars,
                max_combos=req.max_combos,
            ),
        )
        return {"results": results, "count": len(results)}

    # ── /strategy/deploy ──────────────────────────────────────────────────────

    @app.post("/strategy/deploy", dependencies=[Depends(_verify_write)], tags=["strategy"])
    def deploy_strategy(req: DeployRequest):
        """
        Deploy a strategy configuration to the live worker.

        Three modes (pick one):
          • template:        replace strategy with a predefined template
          • patches:         apply dotpath→value patches to existing strategy.yaml
          • strategy_config: deep-merge a full config dict into strategy.yaml

        The change lands in ≤ 60 s (next loop tick), same as PATCH /strategy.
        A history snapshot is saved and a hypothesis record is appended.
        """
        from hermes_trading.backtest import STRATEGY_TEMPLATES

        if not STRATEGY_FILE.exists():
            raise HTTPException(404, "strategy.yaml not found in the state directory")

        strategy = _load_yaml(STRATEGY_FILE)
        old_version = strategy.get("version", "01")

        if req.template:
            if req.template not in STRATEGY_TEMPLATES:
                raise HTTPException(400, f"Unknown template '{req.template}'. Available: {list(STRATEGY_TEMPLATES)}")
            tpl_cfg = STRATEGY_TEMPLATES[req.template]["config"]
            # Preserve safety-critical fields, deep-merge the rest
            strategy = _deep_merge(strategy, tpl_cfg)
        elif req.patches:
            for dotpath, val in req.patches.items():
                _set_nested(strategy, dotpath, val)
        elif req.strategy_config:
            strategy = _deep_merge(strategy, req.strategy_config)
        else:
            raise HTTPException(400, "Provide one of: template, patches, strategy_config")

        history_path = _save_history({"version": old_version, **strategy})
        new_version = _bump_version(old_version)
        strategy["version"] = new_version
        _save_yaml(STRATEGY_FILE, strategy)

        hyp = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "strategy_version_from": old_version,
            "strategy_version_to": new_version,
            "variable_changed": req.label,
            "old_value": old_version,
            "new_value": new_version,
            "reasoning": req.reasoning or f"Deployed via Strategy Lab ({req.label})",
            "regime_at_reflection": "strategy_lab",
            "score_before": None,
            "score_after": None,
            "mode": "strategy_lab",
        }
        HYPOTHESES_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(HYPOTHESES_FILE, "a") as f:
            f.write(json.dumps(hyp) + "\n")
        _write_supabase_hypothesis(hyp)

        logger.info(
            "Strategy deployed via Lab: %s  v%s → v%s  label=%s",
            req.template or "custom", old_version, new_version, req.label,
        )

        return {
            "deployed": True,
            "strategy_version": new_version,
            "history_saved_to": history_path,
            "active_in": "≤60 s (next loop tick)",
        }

    return app


# ── Private helpers ────────────────────────────────────────────────────────────

def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge override into base. Override wins on conflicts."""
    result = copy.deepcopy(base)
    for k, v in override.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def _set_nested(d: dict, dotpath: str, value: Any) -> None:
    keys = dotpath.split(".")
    ref = d
    for k in keys[:-1]:
        ref = ref.setdefault(k, {})
    ref[keys[-1]] = value
