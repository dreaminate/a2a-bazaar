# a2a-bazaar — make targets
# Phase 0 skeleton: dev shells for market + playground, tests, lint.
# Ports are overridable: make dev MARKET_PORT=8100 PLAY_PORT=5174

MARKET_PORT ?= 8000
PLAY_PORT ?= 5173

.PHONY: help dev dev-market dev-playground test test-market test-playground lint clean

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

dev: ## Run market + playground together (Ctrl+C stops both)
	@bash scripts/dev.sh

dev-market: ## Run market API only (default :8000)
	cd market && uv run uvicorn market.main:app --reload --host 127.0.0.1 --port $(MARKET_PORT)

dev-playground: ## Run playground dev server only (default :5173)
	cd playground && MARKET_URL=http://127.0.0.1:$(MARKET_PORT) npm run dev -- --port $(PLAY_PORT)

test: test-market test-agents test-playground ## Run all tests

test-market: ## Market pytest suite
	cd market && uv run pytest

test-agents: ## Agents pytest suite
	cd agents && uv run pytest

test-playground: ## Playground typecheck + production build
	cd playground && npm run build

lint: ## Ruff lint (market)
	cd market && uv run ruff check .

clean: ## Remove build artifacts and caches
	rm -rf playground/dist market/.pytest_cache market/.ruff_cache
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
