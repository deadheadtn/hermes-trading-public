FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml ./
COPY hermes_trading ./hermes_trading
COPY state ./state
# Install all deps using pip — avoids uv venv resolution quirks in Docker
RUN pip install --no-cache-dir \
    "ccxt>=4.3" \
    "yfinance>=0.2" \
    "pyyaml>=6.0" \
    "httpx>=0.27" \
    "aiofiles>=23.0" \
    "numpy>=1.26" \
    "pandas>=2.1" \
    "rich>=13.0" \
    "supabase>=2.4" \
    "python-dotenv>=1.0" \
    "fastapi>=0.110" \
    "uvicorn[standard]>=0.29"
# Install the project itself (no deps since already installed)
RUN pip install --no-cache-dir --no-deps -e .
# Verify critical imports at build time — fail fast if something's missing
RUN python -c "import uvicorn; import fastapi; print('uvicorn', uvicorn.__version__, 'fastapi', fastapi.__version__, '— OK')"
ENV HERMES_TRADING_MODE=paper
CMD ["python", "-m", "hermes_trading.run"]
