"""Unit tests for Hermes Trading scoring, regime classification, pre-flight metrics, and API."""

import asyncio
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hermes_trading.api import create_app
from hermes_trading.regime import _compute_adx, classify
from hermes_trading.score import score
from scripts.go_live_check import compute_fee_stats, compute_max_drawdown, compute_sharpe


def test_score_empty_positive_and_failure():
    goal = {"target_return_30d": 0.10, "max_drawdown": 0.08, "min_sharpe": 2.0, "failure_below": -0.04}

    empty = score([], goal)
    assert float(empty) == 0.0
    assert empty.regime_scores == {}

    winners = [
        {"pnl_pct": 2.0, "regime": "trending_up", "created_at": "2026-01-01T00:00:00Z"},
        {"pnl_pct": 1.5, "regime": "trending_up", "created_at": "2026-01-05T00:00:00Z"},
        {"pnl_pct": 2.5, "regime": "ranging", "created_at": "2026-01-10T00:00:00Z"},
    ]
    res = score(winners, goal)
    assert float(res) > 0.0
    assert "trending_up" in res.regime_scores
    assert "ranging" in res.regime_scores

    losers = [
        {"pnl_pct": -12.0, "regime": "high_vol", "created_at": "2026-01-01T00:00:00Z"},
        {"pnl_pct": -10.0, "regime": "high_vol", "created_at": "2026-01-02T00:00:00Z"},
    ]
    bad = score(losers, goal)
    assert float(bad) == -1.0


def test_regime_classify_and_adx():
    short_df = pd.DataFrame({"high": [1.0] * 10, "low": [0.5] * 10, "close": [0.8] * 10})
    assert asyncio.run(classify(short_df)) == "ranging"

    n = 80
    base = np.linspace(100.0, 140.0, n)
    df = pd.DataFrame({
        "high": base + 1.0,
        "low": base - 1.0,
        "close": base,
    })
    label = asyncio.run(classify(df))
    assert label in {"trending_up", "trending_down", "ranging", "high_vol"}

    adx = _compute_adx(df["high"].values, df["low"].values, df["close"].values)
    assert 0.0 <= adx <= 100.0


def test_go_live_check_metrics():
    trades = [
        {"pnl_pct": 2.0, "created_at": "2026-01-01T00:00:00Z"},
        {"pnl_pct": -1.0, "created_at": "2026-01-05T00:00:00Z"},
        {"pnl_pct": 3.0, "created_at": "2026-01-10T00:00:00Z"},
        {"pnl_pct": 1.5, "created_at": "2026-01-15T00:00:00Z"},
    ]
    assert compute_sharpe(trades) > 0.0
    assert round(compute_max_drawdown(trades), 2) == 1.0
    fee_stats = compute_fee_stats(trades, fee_rt_pct=0.2)
    assert fee_stats["win_rate"] == 0.75
    assert fee_stats["is_fee_viable_live"] is True


def test_api_health_and_read_auth(monkeypatch):
    monkeypatch.setenv("HERMES_READ_KEY", "read-secret")
    monkeypatch.setenv("HERMES_API_KEY", "write-secret")

    client = TestClient(create_app())

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    unauth = client.get("/strategy/allowed")
    assert unauth.status_code == 401

    auth = client.get("/strategy/allowed", headers={"X-Api-Key": "read-secret"})
    assert auth.status_code == 200
    data = auth.json()
    assert "allowed" in data
    assert "locked" in data
    assert "position_sizing.max_position_pct" in data["locked"]
