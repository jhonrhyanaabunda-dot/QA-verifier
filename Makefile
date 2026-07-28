.PHONY: help install validate demo test lint fmt up down reindex migrate

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS=":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

install:  ## Install backend in editable mode with dev extras
	cd backend && pip install -e ".[dev]"

validate:  ## Validate every YAML file in knowledge/ against its schema
	cd backend && python3 -m scripts.validate_knowledge

demo:  ## Run the offline (no-network) verification pipeline on a sample article
	cd backend && python3 -m scripts.demo_offline

test:  ## Run the test suite
	cd backend && python3 -m pytest -q

lint:  ## Static checks
	cd backend && ruff check app scripts tests && mypy app

fmt:  ## Format
	cd backend && ruff format app scripts tests

up:  ## Start the full stack
	docker compose up --build

down:  ## Stop the stack
	docker compose down

reindex:  ## Reload the knowledge base into Postgres + pgvector
	docker compose exec api python -m scripts.reindex_knowledge

migrate:  ## Apply database migrations
	docker compose exec api alembic upgrade head
