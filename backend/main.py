"""Stage 2 FastAPI application entrypoint (/health and /ready only)."""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from backend.config import Settings, get_settings
from backend.db.seed import seed_brand_configs
from backend.db.session import (
    check_db_connection,
    create_engine_and_sessionmaker,
    get_db_revision,
)
from backend.logging_config import configure_logging, request_id_ctx

logger = logging.getLogger(__name__)
EXPECTED_MIGRATION_HEAD = "0001_initial_schema"


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine, session_factory = create_engine_and_sessionmaker(cfg)
        app.state.settings = cfg
        app.state.engine = engine
        app.state.session_factory = session_factory
        try:
            rev = await get_db_revision(engine)
            if rev == EXPECTED_MIGRATION_HEAD:
                async with session_factory() as session:
                    seeded = await seed_brand_configs(session)
                    logger.info(
                        "Brand config seed checked",
                        extra={"structured": {"inserted": seeded}},
                    )
            else:
                logger.warning(
                    "Database migration head not applied yet",
                    extra={"structured": {"current_rev": rev, "expected": EXPECTED_MIGRATION_HEAD}},
                )
        except Exception as exc:
            logger.warning(
                "Startup DB check skipped/unavailable",
                extra={"structured": {"error_type": type(exc).__name__}},
            )
        yield
        await engine.dispose()

    app = FastAPI(
        title="Dellivery NDR Rescue API",
        version="0.2.0",
        docs_url="/docs" if cfg.app_env != "prod" else None,
        redoc_url=None,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_ctx.set(req_id)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            request_id_ctx.reset(token)

    @app.get("/health")
    async def health() -> JSONResponse:
        try:
            db_ok = await check_db_connection(app.state.engine)
        except Exception:
            return JSONResponse(status_code=503, content={"status": "error", "db": "down"})
        return JSONResponse(
            status_code=200 if db_ok else 503,
            content={"status": "ok" if db_ok else "error", "db": "up" if db_ok else "down"},
        )

    @app.get("/ready")
    async def ready() -> JSONResponse:
        try:
            db_ok = await check_db_connection(app.state.engine)
            rev = await get_db_revision(app.state.engine)
        except Exception:
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "db": "down", "migrations": None},
            )
        migrations_ok = rev == EXPECTED_MIGRATION_HEAD
        status_code = 200 if (db_ok and migrations_ok) else 503
        return JSONResponse(
            status_code=status_code,
            content={
                "status": "ready" if status_code == 200 else "not_ready",
                "migrations": rev,
                "poller": "enabled" if cfg.enable_poller else "disabled",
            },
        )

    return app


app = create_app()
