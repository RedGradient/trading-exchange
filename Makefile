.PHONY: help up down logs ps build engine test load-smoke load-steady load-ramp load-settlement load-ws benchmark-python benchmark-rust lint fmt clean

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-8s\033[0m %s\n", $$1, $$2}'

up: ## Start the full stack (postgres + localstack + api) in the background
	@test -f .env || cp .env.example .env
	docker compose up -d --build

down: ## Stop the stack
	docker compose down

logs: ## Tail logs from all services
	docker compose logs -f --tail=100

ps: ## Show running containers
	docker compose ps

build: ## Rebuild images
	docker compose build

engine: ## Build and install the Rust engine in the local Python environment
	uv pip install ./rust/matching-engine

test: ## Run the backend test suite (locally)
	cd backend && python -m pytest

load-smoke: ## Run the k6 smoke test against the running local API
	docker compose run --rm --no-deps k6

LOAD_RATE ?= 10
LOAD_DURATION ?= 60
LOAD_BOOK_PERCENT ?= 70
LOAD_MAX_VUS ?= 50

load-steady: ## Run HTTP load at a constant iteration rate
	docker compose run --rm --no-deps k6 run -e LOAD_RATE="$(LOAD_RATE)" -e LOAD_DURATION="$(LOAD_DURATION)" -e LOAD_BOOK_PERCENT="$(LOAD_BOOK_PERCENT)" -e LOAD_MAX_VUS="$(LOAD_MAX_VUS)" /scripts/http.js

load-ramp: ## Run HTTP load in three steps of increasing iteration rate
	docker compose run --rm --no-deps k6 run -e LOAD_PROFILE=ramp -e LOAD_RATE="$(LOAD_RATE)" -e LOAD_DURATION="$(LOAD_DURATION)" -e LOAD_BOOK_PERCENT="$(LOAD_BOOK_PERCENT)" -e LOAD_MAX_VUS="$(LOAD_MAX_VUS)" /scripts/http.js

LOAD_SETTLEMENT_ITERATIONS ?= 1
LOAD_WS_ORIGIN ?= http://localhost:8000

load-settlement: ## Match test orders and measure settlement event latency
	docker compose run --rm --no-deps k6 run -e LOAD_SETTLEMENT_ITERATIONS="$(LOAD_SETTLEMENT_ITERATIONS)" -e LOAD_WS_ORIGIN="$(LOAD_WS_ORIGIN)" /scripts/settlement.js

LOAD_WS_CONNECTIONS ?= 5

load-ws: ## Hold WebSocket connections open during steady HTTP load
	docker compose run --rm --no-deps k6 run -e LOAD_RATE="$(LOAD_RATE)" -e LOAD_DURATION="$(LOAD_DURATION)" -e LOAD_BOOK_PERCENT="$(LOAD_BOOK_PERCENT)" -e LOAD_MAX_VUS="$(LOAD_MAX_VUS)" -e LOAD_WS_CONNECTIONS="$(LOAD_WS_CONNECTIONS)" -e LOAD_WS_ORIGIN="$(LOAD_WS_ORIGIN)" /scripts/websocket.js

benchmark-python: ## Run matching engine benchmarks with Python
	cd backend && python -m pytest benchmarks/ --benchmark-only --engine=python

benchmark-rust: ## Run matching engine benchmarks with Rust
	cd backend && python -m pytest benchmarks/ --benchmark-only --engine=rust

lint: ## Run ruff checks
	cd backend && ruff check .

fmt: ## Auto-format with ruff
	cd backend && ruff format .

clean: ## Stop the stack and remove volumes + localstack state
	docker compose down -v
	rm -rf volume
