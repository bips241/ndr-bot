#!/usr/bin/env sh
set -eu

# Run idempotent Alembic migrations before accepting traffic
alembic upgrade head

exec uvicorn backend.main:app --host 0.0.0.0 --port "${PORT:-8000}"
