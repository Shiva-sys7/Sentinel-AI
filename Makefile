.PHONY: install seed api worker web test check eval load types

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
	cd frontend && npm ci
	test -f backend/.env || cp backend/.env.example backend/.env

seed:
	cd backend && .venv/bin/alembic upgrade head && .venv/bin/python -m app.seed

api:
	cd backend && .venv/bin/uvicorn app.main:app --reload --port 8000
worker:
	cd backend && .venv/bin/python -m app.worker
web:
	cd frontend && npm run dev

test:
	cd backend && .venv/bin/python -m pytest
	cd frontend && npm test

check:
	cd backend && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
	cd frontend && npm run typecheck && npm run lint && npm run format

eval:
	cd backend && .venv/bin/python -m evals.run
load:
	cd loadtest && npm ci && ../backend/.venv/bin/python run.py

types:
	cd backend && .venv/bin/python -m app.openapi > ../frontend/openapi.json
	cd frontend && npm run api:types
