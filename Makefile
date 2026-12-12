.PHONY: seed test lint eval up down demo

PYTHON := .venv/bin/python
PYTEST := .venv/bin/pytest
RUFF := .venv/bin/ruff

seed:
	$(PYTHON) scripts/generate_synthetic_docs.py --output-dir data/synthetic --seed 42

test:
	$(PYTEST) -v

lint:
	$(RUFF) check backend scripts tests

eval: seed
	PYTHONPATH=. $(PYTHON) scripts/evaluate_underwriting.py --seed 42

up:
	docker compose up -d --build

down:
	docker compose down

demo: seed
	$(PYTHON) -m uvicorn backend.api.app:app --host 0.0.0.0 --port 8000
