"""Stage 2 FastAPI application entrypoint (/health and /ready only)."""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.agent.orchestrator import ConversationOrchestrator
from backend.api.ops import router as ops_router
from backend.config import Settings, get_settings
from backend.db.seed import seed_brand_configs
from backend.db.session import (
    check_db_connection,
    create_engine_and_sessionmaker,
    get_db_revision,
)
from backend.exceptions import NotFoundError
from backend.llm.adapter import LLMProvider, MockRuleProvider
from backend.llm.gemini_provider import GeminiFlashProvider
from backend.logging_config import configure_logging, request_id_ctx
from backend.security.crypto import CryptoService
from backend.tms.client import TMSClientRegistry
from backend.tms.errors import TMSError
from backend.tms.executor import ActionExecutor
from backend.tms.ingestion import NDRIngestionService

logger = logging.getLogger(__name__)
EXPECTED_MIGRATION_HEAD = "0001_initial_schema"
MAX_WEBHOOK_BYTES = 256 * 1024


class EvalStartRequest(BaseModel):
    awb: str
    tms_api_key: str


class EvalMessageRequest(BaseModel):
    text: str


def _parse_conv_id(raw: str) -> uuid.UUID | None:
    cleaned = raw.removeprefix("conv_")
    try:
        return uuid.UUID(cleaned)
    except ValueError:
        return None


def _build_llm_provider(cfg: Settings) -> LLMProvider:
    if cfg.llm_provider == "gemini" and cfg.gemini_api_key is not None:
        return GeminiFlashProvider(
            api_key=cfg.gemini_api_key.get_secret_value(),
            model=cfg.gemini_model,
            input_usd_per_m=cfg.gemini_input_usd_per_m,
            output_usd_per_m=cfg.gemini_output_usd_per_m,
            usd_to_inr=cfg.usd_to_inr,
        )
    return MockRuleProvider()


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine, session_factory = create_engine_and_sessionmaker(cfg)
        app.state.settings = cfg
        app.state.engine = engine
        app.state.session_factory = session_factory
        crypto = CryptoService(
            encryption_key=cfg.encryption_key.get_secret_value(),
            tenant_key_pepper=cfg.tenant_key_pepper.get_secret_value(),
        )
        registry = TMSClientRegistry(
            base_url=cfg.tms_base_url,
            crypto=crypto,
            rpm_limit=cfg.tms_rpm_limit,
        )
        executor = ActionExecutor(
            session_factory=session_factory,
            crypto=crypto,
            registry=registry,
        )
        llm_provider = _build_llm_provider(cfg)
        orchestrator = ConversationOrchestrator(
            session_factory=session_factory,
            crypto=crypto,
            registry=registry,
            executor=executor,
            llm_provider=llm_provider,
            reminder_after_minutes=cfg.reminder_after_minutes,
            escalate_after_minutes=cfg.escalate_after_minutes,
            disable_auto_writeback=cfg.disable_auto_writeback,
        )
        app.state.crypto = crypto
        app.state.tms_registry = registry
        app.state.executor = executor
        app.state.llm_provider = llm_provider
        app.state.orchestrator = orchestrator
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
        await registry.close_all()
        if hasattr(llm_provider, "aclose"):
            await llm_provider.aclose()
        await engine.dispose()

    app = FastAPI(
        title="Dellivery NDR Rescue API",
        version="1.0.0",
        docs_url="/docs" if cfg.app_env != "prod" else None,
        redoc_url=None,
        lifespan=lifespan,
    )

    allowed_origins = [
        o.strip().rstrip("/") for o in cfg.cors_allowed_origins.split(",") if o.strip()
    ]
    if allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=allowed_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID", "X-Webhook-Token"],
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

    # --- Official Evaluation Endpoints (exact brief contract; env-gated) ---
    @app.post("/api/eval/conversations")
    async def eval_start_conversation(body: EvalStartRequest) -> JSONResponse:
        if not cfg.enable_eval_hooks:
            return JSONResponse(status_code=404, content={"error": "eval_hooks_disabled"})
        if not body.awb.strip() or not body.tms_api_key.strip():
            return JSONResponse(status_code=422, content={"error": "awb_and_key_required"})
        try:
            res = await app.state.orchestrator.start_from_awb(
                awb=body.awb.strip(),
                tms_api_key=body.tms_api_key.strip(),
                source="eval",
            )
        except NotFoundError as exc:
            return JSONResponse(status_code=404, content={"error": str(exc)})
        except TMSError as exc:
            return JSONResponse(
                status_code=502,
                content={"error": exc.error_code or "tms_error"},
            )
        return JSONResponse(
            status_code=200,
            content={
                "conversation_id": f"conv_{res.conversation_id}",
                "messages": [{"text": m} for m in res.messages],
            },
        )

    @app.post("/api/eval/conversations/{conversation_id}/messages")
    async def eval_send_message(conversation_id: str, body: EvalMessageRequest) -> JSONResponse:
        if not cfg.enable_eval_hooks:
            return JSONResponse(status_code=404, content={"error": "eval_hooks_disabled"})
        conv_uuid = _parse_conv_id(conversation_id)
        if conv_uuid is None:
            return JSONResponse(status_code=404, content={"error": "conversation_not_found"})
        try:
            tenant_id = await app.state.orchestrator.lookup_conversation_tenant(conv_uuid)
            res = await app.state.orchestrator.handle_customer_message(
                tenant_id=tenant_id,
                conversation_id=conv_uuid,
                text=body.text,
                channel="eval",
            )
        except NotFoundError:
            return JSONResponse(status_code=404, content={"error": "conversation_not_found"})
        except TMSError as exc:
            return JSONResponse(
                status_code=502,
                content={"error": exc.error_code or "tms_error"},
            )
        return JSONResponse(
            status_code=200,
            content={"messages": [{"text": m} for m in res.messages]},
        )

    app.include_router(ops_router)

    # Serve built React/Vite Ops Console from same origin when frontend/dist exists
    dist_dir = Path(__file__).resolve().parent.parent / "frontend" / "dist"
    if dist_dir.is_dir():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str):
            if full_path.startswith(("api/", "v1/", "health", "ready")):
                return JSONResponse(status_code=404, content={"error": "not_found"})
            candidate = (dist_dir / full_path).resolve()
            if (
                full_path
                and candidate.is_file()
                and str(candidate).startswith(str(dist_dir.resolve()))
            ):
                return FileResponse(str(candidate))
            return FileResponse(str(dist_dir / "index.html"))

    return app


app = create_app()
