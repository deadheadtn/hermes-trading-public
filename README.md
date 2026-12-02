# Hermes Trading Agent

Self-improving multi-asset trading worker and Next.js monitoring dashboard combining technical confluence signals, macro/regime filtering, backtesting, and automated strategy reflection.

> **Disclaimer:** For educational and research purposes only. Defaults to **paper trading mode** (`HERMES_TRADING_MODE=paper`). Live trading carries real financial risk.

## Architecture

- **[hermes_trading/](hermes_trading/)** — Python 3.11+ trading engine, FastAPI control plane (`api.py`), execution loop (`loop.py`), regime detection (`regime.py`), scoring (`score.py`), backtester (`backtest.py`), and reflection loop (`reflect.py`)
- **[hermes_trading/adapters/](hermes_trading/adapters/)** — Exchange adapters (`binance.py`, `ibkr.py`, `ibkr_options.py`) and market data feeds (`price.py`, `macro.py`, `news.py`, `onchain.py`)
- **[dashboard/](dashboard/)** — Next.js + Tailwind CSS live telemetry & strategy lab UI
- **[state/](state/)** — Goal constraints (`goal.yaml`), active strategy parameters (`strategy.yaml`), and mode settings (`trading-mode.yaml`)
- **[supabase/migrations/](supabase/migrations/)** — Optional Postgres schema for remote trade and hypothesis persistence
- **[scripts/go_live_check.py](scripts/go_live_check.py)** — Pre-flight gate validator against `state/goal.yaml`

## Quick Start

### 1. Worker & API

```bash
cp .env.example .env
pip install -e .
python -m hermes_trading.run
```

Or with Docker:

```bash
docker build -t hermes-trading .
docker run --env-file .env -p 8080:8080 hermes-trading
```

### 2. Dashboard

```bash
cd dashboard
cp .env.example .env.local
npm install
npm run dev
```

Open `http://localhost:3000`.

## Safety Guardrails

- Defaults to `HERMES_TRADING_MODE=paper` and `venue: paper`.
- Live order execution requires explicitly setting `HERMES_TRADING_MODE=live`, `HERMES_TRADING_I_ACCEPT_RISK=true`, and configuring your exchange credentials in `.env`.
- Reflection mutations are rate-limited (`reflection_every: 100` closed trades, `reflection_cooldown_days: 7`, `one_variable_only: true`).

## License

[MIT](LICENSE)
