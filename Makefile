.PHONY: install worker dashboard check go-live

install:
	pip install -e .

worker:
	python3 -m hermes_trading.run

dashboard:
	cd dashboard && npm run dev

check:
	python3 -m compileall -q hermes_trading scripts

go-live:
	python3 scripts/go_live_check.py
