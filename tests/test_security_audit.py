"""Stage 6 security, PII-leak, rogue-LLM guardrail, and emergency kill-switch tests."""

import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.agent.orchestrator import ConversationOrchestrator
from backend.config import Settings
from backend.db.models import LLMTrace, Message, TimelineEvent
from backend.db.seed import seed_brand_configs
from backend.logging_config import PIIRedactionFilter
from backend.main import create_app
from backend.security.crypto import CryptoService
from backend.tms.client import TMSClientRegistry
from backend.tms.executor import ActionExecutor
from tests.conftest import make_fake_tms_key
from tests.test_tms_reliability import FakeTMSServer


async def _noop_sleep(_: float) -> None:
    return None


async def test_zero_pii_leaks_across_traces_timeline_and_masked_messages(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.seed_shipment("DLVPII01", city="Bengaluru", pincode="560038")
    fake.ndr_pages[1] = {
        "data": [
            {
                "ndr_id": "NDRPII01",
                "awb": "DLVPII01",
                "brand": "Wakefit",
                "reason_code": "ADDRESS_ISSUE",
                "attempt_no": 1,
                "attempted_at": "2026-12-24T09:00:00Z",
                "payment_mode": "COD",
                "cod_amount": 599,
                "customer": {
                    "name": "Anjali Deshmukh",
                    "phone": "9812345678",
                    "preferred_language": "en",
                },
                "address": {"line1": "77 Residency Road", "city": "Bengaluru", "pincode": "560038"},
                "items": [],
                "status": "open",
            }
        ],
        "next_page": None,
    }
    orig = fake.transport()

    async def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.method == "GET"
            and request.url.path == "/v1/ndr"
            and "awb" in request.url.params
        ):
            return httpx.Response(200, json=fake.ndr_pages[1])
        return await orig.handle_async_request(request)

    factory = async_sessionmaker(clean_db, expire_on_commit=False, class_=AsyncSession)
    async with factory() as s:
        await seed_brand_configs(s)
    registry = TMSClientRegistry(
        base_url="https://mock.tms",
        crypto=crypto,
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    executor = ActionExecutor(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        base_backoff=0.001,
        sleep_fn=_noop_sleep,
    )
    orch = ConversationOrchestrator(
        session_factory=factory, crypto=crypto, registry=registry, executor=executor
    )
    secret_key = make_fake_tms_key()

    try:
        start = await orch.start_from_awb(awb="DLVPII01", tms_api_key=secret_key, source="eval")
        tid = await orch.lookup_conversation_tenant(start.conversation_id)
        await orch.handle_customer_message(
            tenant_id=tid,
            conversation_id=start.conversation_id,
            text=(
                f"My name is Anjali Deshmukh, call 9812345678, pay anjali@upi, "
                f"addr Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038 "
                f"key {secret_key}"
            ),
            channel="eval",
        )
        await orch.handle_customer_message(
            tenant_id=tid,
            conversation_id=start.conversation_id,
            text="Yes, correct",
            channel="eval",
        )

        async with factory() as s:
            traces = (await s.execute(select(LLMTrace))).scalars().all()
            events = (await s.execute(select(TimelineEvent))).scalars().all()
            msgs = (await s.execute(select(Message.masked_text))).scalars().all()

        for blob in (
            [t.prompt_masked for t in traces]
            + [json.dumps(t.response_json) for t in traces]
            + [e.detail_masked for e in events]
            + [json.dumps(e.metadata_json) for e in events]
            + list(msgs)
        ):
            assert "9812345678" not in blob
            assert "Anjali Deshmukh" not in blob
            assert "anjali@upi" not in blob
            assert "77 Residency Road" not in blob
            assert secret_key not in blob
    finally:
        await registry.close_all()


async def test_rogue_outgoing_promise_is_blocked_and_kill_switch_stops_writes(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.seed_shipment("DLVKS01", city="Bengaluru", pincode="560038")
    fake.ndr_pages[1] = {
        "data": [
            {
                "ndr_id": "NDRKS01",
                "awb": "DLVKS01",
                "brand": "Wakefit",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempt_no": 1,
                "attempted_at": "2026-12-24T09:00:00Z",
                "payment_mode": "COD",
                "cod_amount": 399,
                "customer": {
                    "name": "Test User",
                    "phone": "9800001111",
                    "preferred_language": "en",
                },
                "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "items": [],
                "status": "open",
            }
        ],
        "next_page": None,
    }
    orig = fake.transport()

    async def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.method == "GET"
            and request.url.path == "/v1/ndr"
            and "awb" in request.url.params
        ):
            return httpx.Response(200, json=fake.ndr_pages[1])
        return await orig.handle_async_request(request)

    factory = async_sessionmaker(clean_db, expire_on_commit=False, class_=AsyncSession)
    async with factory() as s:
        await seed_brand_configs(s)
    registry = TMSClientRegistry(
        base_url="https://mock.tms",
        crypto=crypto,
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    executor = ActionExecutor(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        base_backoff=0.001,
        sleep_fn=_noop_sleep,
    )
    # Emergency kill-switch ENABLED!
    orch = ConversationOrchestrator(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        executor=executor,
        disable_auto_writeback=True,
    )
    try:
        # 1. Outgoing promise guard catches rogue LLM reply
        safe_txt, blocked = orch._guard_reply(
            "Sure! We will give you a 25% discount and free delivery.",
            "en",
            "warm_trustworthy",
            "Support",
        )
        assert blocked is True
        assert "25%" not in safe_txt
        assert "can't promise" in safe_txt.lower()

        # 2. Kill-switch prevents automated TMS write-back even after explicit confirmation
        ref_thu = datetime(2026, 12, 24, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
        start = await orch.start_from_awb(
            awb="DLVKS01", tms_api_key=make_fake_tms_key(), source="eval"
        )
        tid = await orch.lookup_conversation_tenant(start.conversation_id)
        await orch.handle_customer_message(
            tenant_id=tid,
            conversation_id=start.conversation_id,
            text="Tomorrow morning",
            reference_dt=ref_thu,
        )
        res = await orch.handle_customer_message(
            tenant_id=tid,
            conversation_id=start.conversation_id,
            text="Yes, correct",
            reference_dt=ref_thu,
        )
        assert res.state == "NEEDS_OPS_RECONCILIATION"
        assert sum(1 for m, _, _ in fake.calls if m == "POST") == 0
    finally:
        await registry.close_all()


async def test_eval_endpoint_edge_inputs_and_log_filter(test_settings: Settings) -> None:
    app = create_app(
        test_settings.model_copy(
            update={
                "enable_eval_hooks": True,
                "cors_allowed_origins": "https://ndr-ops.vercel.app",
            }
        )
    )
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            assert (
                await ac.post("/api/eval/conversations/not-a-uuid/messages", json={"text": "hi"})
            ).status_code == 404
            assert (
                await ac.post("/api/eval/conversations", json={"awb": "", "tms_api_key": ""})
            ).status_code == 422
            preflight = await ac.options(
                "/api/ops/metrics",
                headers={
                    "Origin": "https://ndr-ops.vercel.app",
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert (
                preflight.headers.get("access-control-allow-origin") == "https://ndr-ops.vercel.app"
            )

    # Ensure exception formatting also scrubs secrets
    rec = logging.LogRecord(
        "sec", logging.ERROR, __file__, 1, "Failed Bearer abc123 key tms_1234567890abcdef", (), None
    )
    assert PIIRedactionFilter().filter(rec) is True
    assert "abc123" not in rec.getMessage()
    assert "tms_1234567890abcdef" not in rec.getMessage()
