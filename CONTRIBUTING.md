# Contributing to Hermes Trading Agent

Thanks for contributing!

## Development Setup

```bash
git clone https://github.com/deadheadtn/hermes-trading-public.git
cd hermes-trading-public
pip install -e .
pip install pytest httpx
pytest -v
```

For the Next.js dashboard:

```bash
cd dashboard
npm install
npm run typecheck
```

## Guidelines

- Keep `HERMES_TRADING_MODE=paper` as the default for tests and examples.
- Never commit `.env`, exchange keys, or runtime `*.jsonl` trade logs.
- Run `pytest -v` and `npm run typecheck` before opening a pull request.
