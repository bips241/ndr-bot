# Production backend Dockerfile for Render (PostgreSQL 16 managed separately).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Install uv
COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /usr/local/bin/uv

# Install locked Python dependencies first for better layer caching
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy application code and Alembic migrations
COPY alembic.ini ./
COPY alembic ./alembic
COPY backend ./backend
COPY docs/eval_summary.json ./docs/eval_summary.json
COPY start.sh ./start.sh
RUN chmod +x /app/start.sh && useradd --create-home appuser && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000
CMD ["/app/start.sh"]
