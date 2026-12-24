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
from backend.security.crypto import CryptoService
from backend.tms.ingestion import NDRIngestionService

logger = logging.getLogger(__name__)
EXPECTED_MIGRATION_HEAD = "0001_initial_schema"
MAX_WEBHOOK_BYTES = 256 * 1024


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine, session_factory = create_engine_and_sessionmaker(cfg)
        app.state.settings = cfg
        app.state.engine = engine
        app.state.session_factory = session_factory
        app.state.crypto = CryptoService(
            encryption_key=cfg.encryption_key.get_secret_value(),
            tenant_key_pepper=cfg.tenant_key_pepper.get_secret_value(),
        )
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

    @app.post("/v1/webhooks/ndr")
    async def receive_ndr_webhook(request: Request) -> JSONResponse:
        if cfg.webhook_secret is not None:
            expected = cfg.webhook_secret.get_secret_value()
            provided = request.headers.get("X-Webhook-Token", "")
            if expected and not app.state.crypto.constant_time_equals(provided, expected):
                return JSONResponse(status_code=401, content={"error": "invalid_webhook_token"})

        raw_body = await request.body()
        if len(raw_body) > MAX_WEBHOOK_BYTES:
            return JSONResponse(status_code=413, content={"error": "payload_too_large"})

        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(status_code=400, content={"error": "invalid_json"})
        if not isinstance(payload, dict):
            return JSONResponse(status_code=400, content={"error": "expected_json_object"})

        async with app.state.session_factory() as session:
            svc = NDRIngestionService(session, app.state.crypto)
            is_new, awb = await svc.record_webhook_receipt(payload)
            await session.commit()

        return JSONResponse(
            status_code=202,
            content={"accepted": True, "deduplicated": not is_new, "awb": awb},
        )

    return app


app = create_app()
