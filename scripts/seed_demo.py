"""Seeds realistic pilot NDR conversations into PostgreSQL for live Ops Console verification."""

import asyncio
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text

from backend.agent.orchestrator import ConversationOrchestrator
from backend.config import get_settings
from backend.db.seed import seed_brand_configs
from backend.db.session import create_engine_and_sessionmaker
from backend.security.crypto import CryptoService
from backend.services.core import ConversationStateService
from backend.tms.client import TMSClientRegistry
from backend.tms.executor import ActionExecutor
from tests.test_tms_reliability import FakeTMSServer


async def _noop_sleep(_: float) -> None:
    return None


async def main() -> None:
    cfg = get_settings()
    engine, factory = create_engine_and_sessionmaker(cfg)
    crypto = CryptoService(
        encryption_key=cfg.encryption_key.get_secret_value(),
        tenant_key_pepper=cfg.tenant_key_pepper.get_secret_value(),
    )

    # Clear demo rows cleanly if RESET_DEMO=1
    if os.environ.get("RESET_DEMO") == "1":
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE ops_audit_log, webhook_receipts, llm_traces, pincode_cache, "
                    "timeline_events, outbox_jobs, idempotency_ledger, messages, conversations, "
                    "ndr_events, shipments, tenants CASCADE"
                )
            )

    async with factory() as s:
        await seed_brand_configs(s)

    fake = FakeTMSServer()
    for pin in ("560038", "411021", "600020", "110016", "400021"):
        fake.pincodes[pin] = {"pincode": pin, "valid": True, "serviceable": True}
    ndr_map: dict[str, dict] = {}
    orig = fake.transport()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/ndr" and "awb" in request.url.params:
            row = ndr_map.get(request.url.params["awb"])
            return httpx.Response(200, json={"data": [row] if row else [], "next_page": None})
        return await orig.handle_async_request(request)

    def add(awb: str, reason: str, brand: str, city: str, pin: str, lang: str | None, amt: int, name: str, phone: str) -> None:
        fake.seed_shipment(awb, city=city, pincode=pin)
        fake.shipments[awb]["brand"] = brand
        fake.shipments[awb]["cod_amount"] = amt
        ndr_map[awb] = {
            "ndr_id": f"NDR_{awb}",
            "awb": awb,
            "brand": brand,
            "reason_code": reason,
            "courier_remark": "Demo NDR event",
            "attempt_no": 2,
            "attempted_at": "2026-12-24T08:30:00Z",
            "payment_mode": "COD",
            "cod_amount": amt,
            "customer": {"name": name, "phone": phone, "preferred_language": lang},
            "address": {"line1": "108 Civil Lines", "city": city, "pincode": pin},
            "items": [{"sku": "SKU101", "name": "Order Item", "qty": 1}],
            "status": "open",
        }

    registry = TMSClientRegistry(
        base_url="https://mock.tms",
        crypto=crypto,
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    executor = ActionExecutor(
        session_factory=factory, crypto=crypto, registry=registry, max_attempts=2, base_backoff=0.001, sleep_fn=_noop_sleep
    )
    orch = ConversationOrchestrator(
        session_factory=factory, crypto=crypto, registry=registry, executor=executor
    )
    key = "tms_demo0000000000000000000000000001"
    ref = datetime(2026, 12, 24, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

    try:
        # 1. Rescued Reattempt (English)
        add("DLVDEMO1001", "CUSTOMER_NOT_REACHABLE", "Wakefit", "Bengaluru", "560038", "en", 799, "Aarav Rao", "9811112222")
        c = await orch.start_from_awb(awb="DLVDEMO1001", tms_api_key=key, source="web")
        tid = await orch.lookup_conversation_tenant(c.conversation_id)
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="Deliver tomorrow evening please", reference_dt=ref)
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="Yes, correct", reference_dt=ref)

        # 2. Reconciled Address Update after lost response (Hinglish, 3-turn pincode fix!)
        add("DLVDEMO1002", "ADDRESS_ISSUE", "Bewakoof", "Pune", "411021", None, 499, "Priya Verma", "9822223333")
        c = await orch.start_from_awb(awb="DLVDEMO1002", tms_api_key=key, source="web")
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102", reference_dt=ref)
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="Sorry, 411021 hai", reference_dt=ref)
        fake.post_faults = ["drop_after_commit"]
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="Haan sahi hai", reference_dt=ref)

        # 3. Prepaid switch (Hindi Devanagari)
        add("DLVDEMO1003", "COD_NOT_READY", "Mamaearth", "Delhi", "110016", "hi", 649, "Ramesh Yadav", "9833334444")
        c = await orch.start_from_awb(awb="DLVDEMO1003", tms_api_key=key, source="web")
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?", reference_dt=ref)
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="हाँ, सही है", reference_dt=ref)

        # 4. Confirmed RTO (Tamil)
        add("DLVDEMO1004", "CUSTOMER_REFUSED", "boAt", "Chennai", "600020", "ta", 1299, "Karthik Nair", "9844445555")
        c = await orch.start_from_awb(awb="DLVDEMO1004", tms_api_key=key, source="web")
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="நான் இதை ஆர்டர் செய்யவில்லை. ரத்து செய்யுங்கள்.", reference_dt=ref)
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="ஆம், சரி", reference_dt=ref)

        # 5. Needs Reconciliation / Uncertain write (never fake success!)
        add("DLVDEMO1005", "FUTURE_DELIVERY_REQUESTED", "Snitch", "Mumbai", "400021", "en", 899, "Rohan Mehta", "9855556666")
        c = await orch.start_from_awb(awb="DLVDEMO1005", tms_api_key=key, source="web")
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="Day after tomorrow afternoon", reference_dt=ref)
        fake.post_faults = ["500_before", "500_before"]
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="Yes, correct", reference_dt=ref)

        # 6. Human Takeover active
        add("DLVDEMO1006", "COD_NOT_READY", "Plum", "Bengaluru", "560038", "en", 399, "Sneha Iyer", "9866667777")
        c = await orch.start_from_awb(awb="DLVDEMO1006", tms_api_key=key, source="web")
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="Discount do toh le lunga", reference_dt=ref)
        async with factory() as s:
            await ConversationStateService(s, crypto).set_human_takeover(tenant_id=tid, conversation_id=c.conversation_id, active=True, operator="fatima")
            await s.commit()

        # 7. Opted out
        add("DLVDEMO1007", "CUSTOMER_NOT_REACHABLE", "Sugar Cosmetics", "Delhi", "110016", "hinglish", 549, "Ananya Jain", "9877778888")
        c = await orch.start_from_awb(awb="DLVDEMO1007", tms_api_key=key, source="web")
        await orch.handle_customer_message(tenant_id=tid, conversation_id=c.conversation_id, text="STOP", reference_dt=ref)

        # 8. Escalated No-Reply
        add("DLVDEMO1008", "CUSTOMER_NOT_REACHABLE", "Lenskart Lite", "Chennai", "600020", "ta", 999, "Divya S", "9888889999")
        c = await orch.start_from_awb(awb="DLVDEMO1008", tms_api_key=key, source="web")
        await orch.trigger_silence_timeout(tenant_id=tid, conversation_id=c.conversation_id)
        await orch.trigger_silence_timeout(tenant_id=tid, conversation_id=c.conversation_id)

        print("Seeded 8 demo conversations successfully!")
    finally:
        await registry.close_all()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
