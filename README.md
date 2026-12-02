<p align="center">
  <img src="docs/banner.jpg" alt="Hermes Trading Agent" width="100%" />
</p>

# Hermes Trading Agent

[![CI](https://github.com/deadheadtn/hermes-trading-public/actions/workflows/ci.yml/badge.svg)](https://github.com/deadheadtn/hermes-trading-public/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![Next.js 14](https://img.shields.io/badge/dashboard-Next.js%2014-black.svg)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688.svg)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

Self-improving multi-asset trading worker and Next.js monitoring dashboard combining technical confluence signals, macro/regime filtering, backtesting, and automated strategy reflection.

> **Disclaimer:** For educational and research purposes only. Defaults to **paper trading mode** (`HERMES_TRADING_MODE=paper`). Live order execution carries real financial risk.

---

## Architecture

```mermaid
flowchart LR
    Feeds["Adapters (Binance · IBKR · Macro · News · On-chain)"] --> Regime["Regime & Confluence Scoring"]
    State["state/ (goal.yaml · strategy.yaml · trading-mode.yaml)"] --> Regime
    Regime --> Loop["Paper / Live Execution Loop (loop.py)"]
    Loop --> Store["Local JSONL / Supabase Postgres"]
    Store --> Reflect["Reflection & Hypothesis Engine (reflect.py)"]
    Reflect -->|rate-limited mutation| State
    Loop --> API["FastAPI Control Plane (api.py :8080)"]
    API --> UI["Next.js Telemetry Dashboard (:3000)"]
    Backtest["Backtester & Grid Optimizer (backtest.py)"] --> API
```

---

## Repository Structure

```text
hermes-trading-public/
├── hermes_trading/
│   ├── run.py                  # Main worker + FastAPI launcher
│   ├── api.py                  # FastAPI control-plane routes & auth middleware
│   ├── loop.py                 # Execution cycle, sizing & risk checks
│   ├── regime.py               # Market regime classification
│   ├── score.py                # Multi-factor signal confluence scoring
│   ├── backtest.py             # Historical backtester & parameter optimization
│   ├── reflect.py              # Automated trade review & hypothesis generation
│   └── adapters/               # binance.py, ibkr.py, ibkr_options.py, price.py, macro.py, news.py, onchain.py
├── dashboard/                  # Next.js 14 + Tailwind CSS + Chart.js live UI
├── state/                      # goal.yaml, strategy.yaml, trading-mode.yaml
├── supabase/migrations/        # Optional Postgres schema for remote persistence
├── scripts/go_live_check.py    # Pre-flight validation gate against state/goal.yaml
├── .github/workflows/ci.yml    # Automated Python compile & safety check workflow
├── Dockerfile                  # Worker container definition
├── Makefile                    # Convenience developer targets
├── pyproject.toml              # Python 3.11+ package & dependencies
├── .env.example                # Environment template
└── LICENSE
```

---

## Quick Start

### 1. Worker & FastAPI Control Plane

```bash
cp .env.example .env
pip install -e .
python -m hermes_trading.run
```

Or using Docker:

```bash
docker build -t hermes-trading .
docker run --env-file .env -p 8080:8080 hermes-trading
```

### 2. Next.js Telemetry Dashboard

```bash
cd dashboard
cp .env.example .env.local
npm install
npm run dev
```

Open `http://localhost:3000` (API health check at `http://localhost:8080/health`).

### 3. Pre-Flight Check & Convenience Targets

```bash
make check       # Syntax-check all Python modules
make go-live     # Validate readiness criteria against state/goal.yaml
make worker      # Run local paper-trading worker + API
make dashboard   # Run Next.js dashboard dev server
```

---

## Control-Plane API Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/health` | Worker liveness & mode status |
| `GET` | `/status` | Current positions, heartbeat, and active strategy |
| `GET` | `/strategy`, `/strategy/allowed` | Read current strategy config & allowed mutation bounds |
| `POST` | `/strategy/deploy` | Deploy validated strategy updates (`HERMES_API_KEY` required) |
| `GET` | `/trades`, `/orders`, `/score`, `/hypotheses` | Telemetry history, signal scores & hypotheses |
| `POST` | `/reflect` | Trigger manual reflection cycle |
| `GET` | `/backtest/strategies` | List available backtest strategies |
| `POST` | `/backtest`, `/backtest/optimize` | Run backtests or parameter grid search |

---

## Configuration

| Variable | Default | Description |
|---|---|---|
| `HERMES_TRADING_MODE` | `paper` | Execution mode (`paper` or `live`) |
| `HERMES_TRADING_I_ACCEPT_RISK` | `false` | Explicit confirmation required alongside `live` mode |
| `PORT` | `8080` | FastAPI HTTP port |
| `HERMES_API_KEY` / `HERMES_READ_KEY` | *(empty)* | Bearer keys for mutating and read-only API endpoints |
| `HERMES_CORS_ORIGINS` | `http://localhost:3000` | Allowed CORS origins for the dashboard |
| `BINANCE_API_KEY` / `BINANCE_API_SECRET` | *(optional)* | Binance spot/market credentials |
| `IB_GATEWAY_HOST` / `IB_GATEWAY_PORT` | `127.0.0.1:7497` | Interactive Brokers Gateway connection |
| `SUPABASE_URL` / `SUPABASE_KEY` | *(optional)* | Remote Postgres persistence (falls back to local JSONL) |

---

## Safety Guardrails

- Defaults to `HERMES_TRADING_MODE=paper` and `venue: paper`.
- Live order execution requires explicitly setting **both** `HERMES_TRADING_MODE=live` and `HERMES_TRADING_I_ACCEPT_RISK=true`, passing `scripts/go_live_check.py`, and configuring exchange credentials in `.env`.
- Reflection mutations are rate-limited (`reflection_every: 100` closed trades, `reflection_cooldown_days: 7`, `one_variable_only: true`).

---

## License

[MIT](LICENSE)
