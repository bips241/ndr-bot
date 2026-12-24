"""Stage 5 Operations Console API tests (real PostgreSQL 16)."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import httpx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.agent.orchestrator import ConversationOrchestrator
from backend.config import Settings
from backend.db.models import OpsAuditLog
from backend.db.seed import seed_brand_configs
from backend.main import create_app
from backend.security.crypto import CryptoService
from backend.tms.client import TMSClientRegistry
from backend.tms.executor import ActionExecutor
from tests.conftest import make_fake_tms_key
from tests.test_tms_reliability import FakeTMSServer


async def _noop_sleep(_: float) -> None:
    return None


async def test_ops_api_auth_metrics_filters_pii_and_takeover(
    clean_db: AsyncEngine, test_settings: Settings, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.pincodes["560038"] = {"pincode": "560038", "valid": True, "serviceable": True}
    ndr_map: dict[str, dict] = {}
    orig = fake.transport()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/ndr" and "awb" in request.url.params:
            row = ndr_map.get(request.url.params["awb"])
            return httpx.Response(200, json={"data": [row] if row else [], "next_page": None})
        return await orig.handle_async_request(request)

    def add_ndr(awb: str, reason: str, brand: str, lang: str) -> None:
        fake.seed_shipment(awb, city="Bengaluru", pincode="560038")
        fake.shipments[awb]["brand"] = brand
        ndr_map[awb] = {
            "ndr_id": f"NDR_{awb}",
            "awb": awb,
            "brand": brand,
            "reason_code": reason,
            "courier_remark": "test",
            "attempt_no": 1,
            "attempted_at": "2026-12-24T09:00:00Z",
            "payment_mode": "COD",
            "cod_amount": 599,
            "customer": {"name": "Kavya Sharma", "phone": "9876543210", "preferred_language": lang},
            "address": {"line1": "108 Civil Lines", "city": "Bengaluru", "pincode": "560038"},
            "items": [],
            "status": "open",
        }

    factory = async_sessionmaker(clean_db, expire_on_commit=False, class_=AsyncSession)
    async with factory() as s:
        await seed_brand_configs(s)

    registry = TMSClientRegistry(
        base_url="https://mock.tms", crypto=crypto, transport=httpx.MockTransport(handler), sleep_fn=_noop_sleep
    )
    executor = ActionExecutor(
        session_factory=factory, crypto=crypto, registry=registry, max_attempts=2, base_backoff=0.001, sleep_fn=_noop_sleep
    )
    orch = ConversationOrchestrator(
        session_factory=factory, crypto=crypto, registry=registry, executor=executor
    )
    key = make_fake_tms_key()
    ref_thu = datetime(2026, 12, 24, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

    try:
        # 1. Verified rescued (reattempt)
        add_ndr("DLVOPS1", "CUSTOMER_NOT_REACHABLE", "Wakefit", "en")
        c1 = await orch.start_from_awb(awb="DLVOPS1", tms_api_key=key)
        t1 = await orch.lookup_conversation_tenant(c1.conversation_id)
        await orch.handle_customer_message(tenant_id=t1, conversation_id=c1.conversation_id, text="Tomorrow morning", reference_dt=ref_thu)
        await orch.handle_customer_message(tenant_id=t1, conversation_id=c1.conversation_id, text="Yes, correct", reference_dt=ref_thu)

        # 2. Uncertain write (500 x2) -> NEEDS_OPS_RECONCILIATION (MUST NOT count as rescued!)
        add_ndr("DLVOPS2", "COD_NOT_READY", "boAt", "hinglish")
        fake.post_faults = ["500_before", "500_before"]
        c2 = await orch.start_from_awb(awb="DLVOPS2", tms_api_key=key)
        await orch.handle_customer_message(tenant_id=t1, conversation_id=c2.conversation_id, text="UPI link bhej do", reference_dt=ref_thu)
        await orch.handle_customer_message(tenant_id=t1, conversation_id=c2.conversation_id, text="Haan sahi hai", reference_dt=ref_thu)

        # 3. Opted out
        add_ndr("DLVOPS3", "CUSTOMER_NOT_REACHABLE", "Plum", "hi")
        c3 = await orch.start_from_awb(awb="DLVOPS3", tms_api_key=key)
        await orch.handle_customer_message(tenant_id=t1, conversation_id=c3.conversation_id, text="STOP", reference_dt=ref_thu)

        # 4. Escalated no-reply
        add_ndr("DLVOPS4", "ADDRESS_ISSUE", "Snitch", "ta")
        c4 = await orch.start_from_awb(awb="DLVOPS4", tms_api_key=key)
        await orch.trigger_silence_timeout(tenant_id=t1, conversation_id=c4.conversation_id)
        await orch.trigger_silence_timeout(tenant_id=t1, conversation_id=c4.conversation_id)

        # 5. Open awaiting confirm (for human takeover test)
        add_ndr("DLVOPS5", "CUSTOMER_NOT_REACHABLE", "Bewakoof", "en")
        c5 = await orch.start_from_awb(awb="DLVOPS5", tms_api_key=key)
        await orch.handle_customer_message(tenant_id=t1, conversation_id=c5.conversation_id, text="Tomorrow evening", reference_dt=ref_thu)

        cfg = test_settings.model_copy(update={"enable_demo_helpers": True})
        app = create_app(cfg)
        op_h = {"Authorization": f"Bearer {cfg.ops_api_key.get_secret_value()}"}
        ad_h = {"Authorization": f"Bearer {cfg.ops_admin_key.get_secret_value()}"}

        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
                # Auth checks
                assert (await ac.get("/api/ops/metrics")).status_code == 401
                assert (await ac.get("/api/ops/metrics", headers={"Authorization": "Bearer wrong"})).status_code == 401

                # Metrics verify exact counts (only 1 verified rescued — DLVOPS2 NOT counted!)
                m = (await ac.get("/api/ops/metrics", headers=op_h)).json()
                assert m["contacted"] == 5
                assert m["responded_count"] == 4
                assert m["response_rate_pct"] == 80.0
                assert m["resolved_count"] == 1
                assert m["rescued_count"] == 1
                assert m["freight_saved_inr"] == 175
                assert m["escalation_count"] == 1
                assert m["opt_out_count"] == 1
                assert m["writeback_failures_count"] == 1
                assert m["needs_reconciliation_count"] == 1
                assert m["double_bookings_count"] == 0

                # Filters
                f_hi = (await ac.get("/api/ops/conversations?language=hi", headers=op_h)).json()
                assert f_hi["total"] == 1 and f_hi["data"][0]["awb"] == "DLVOPS3"
                f_q = (await ac.get("/api/ops/conversations?q=OPS2", headers=op_h)).json()
                assert f_q["total"] == 1 and f_q["data"][0]["state"] == "NEEDS_OPS_RECONCILIATION"

                # Detail masks PII
                d1 = (await ac.get(f"/api/ops/conversations/conv_{c1.conversation_id}", headers=op_h)).json()
                assert d1["verified_rescued"] is True
                assert d1["shipment"]["customer_phone_masked"] == "******3210"
                assert "9876543210" not in str(d1)
                assert "Kavya Sharma" not in str(d1)

                # Operator cannot reveal PII (403); admin succeeds and writes ops_audit_log
                r_forb = await ac.post(
                    f"/api/ops/conversations/conv_{c1.conversation_id}/reveal-pii",
                    headers=op_h,
                    json={"operator": "fatima", "reason": "callback verification"},
                )
                assert r_forb.status_code == 403
                r_adm = await ac.post(
                    f"/api/ops/conversations/conv_{c1.conversation_id}/reveal-pii",
                    headers=ad_h,
                    json={"operator": "ritu", "reason": "escalated callback check"},
                )
                assert r_adm.status_code == 200
                assert r_adm.json()["customer_phone"] == "9876543210"
                async with factory() as s:
                    audits = (
                        await s.execute(select(OpsAuditLog).where(OpsAuditLog.action == "PII_REVEAL"))
                    ).scalars().all()
                    assert len(audits) == 1

                # Human takeover blocks message before takeover, allows after, blocks opted-out
                r_pre = await ac.post(
                    f"/api/ops/conversations/conv_{c5.conversation_id}/messages",
                    headers=op_h,
                    json={"text": "Hi", "operator": "fatima"},
                )
                assert r_pre.status_code == 409

                r_to = await ac.post(
                    f"/api/ops/conversations/conv_{c5.conversation_id}/takeover",
                    headers=op_h,
                    json={"active": True, "operator": "fatima"},
                )
                assert r_to.status_code == 200 and r_to.json()["state"] == "HUMAN_TAKEOVER"

                r_msg = await ac.post(
                    f"/api/ops/conversations/conv_{c5.conversation_id}/messages",
                    headers=op_h,
                    json={"text": "I'll confirm your slot directly.", "operator": "fatima"},
                )
                assert r_msg.status_code == 200

                # Resume automation explicitly
                r_res = await ac.post(
                    f"/api/ops/conversations/conv_{c5.conversation_id}/takeover",
                    headers=op_h,
                    json={"active": False, "operator": "fatima"},
                )
                assert r_res.status_code == 200 and r_res.json()["human_takeover"] is False
                assert r_res.json()["state"] == "AWAITING_CONFIRMATION"

                # Opted-out blocks operator message
                await ac.post(
                    f"/api/ops/conversations/conv_{c3.conversation_id}/takeover",
                    headers=op_h,
                    json={"active": True, "operator": "fatima"},
                )
                r_opt_msg = await ac.post(
                    f"/api/ops/conversations/conv_{c3.conversation_id}/messages",
                    headers=op_h,
                    json={"text": "Please reconsider", "operator": "fatima"},
                )
                assert r_opt_msg.status_code == 409

                # Admin can edit brand config; operator cannot
                assert (
                    await ac.put(
                        "/api/ops/brands/boAt",
                        headers=op_h,
                        json={
                            "tone": "crisp_modern",
                            "allowed_actions": ["reattempt"],
                            "languages": ["en"],
                            "default_language": "en",
                            "max_reminders": 1,
                            "ops_contact_label": "boAt Desk",
                            "operator": "fatima",
                        },
                    )
                ).status_code == 403
                assert (
                    await ac.put(
                        "/api/ops/brands/boAt",
                        headers=ad_h,
                        json={
                            "tone": "crisp_modern",
                            "allowed_actions": ["reattempt", "rto"],
                            "languages": ["en", "hinglish"],
                            "default_language": "en",
                            "max_reminders": 1,
                            "ops_contact_label": "boAt Desk",
                            "operator": "ritu",
                        },
                    )
                ).status_code == 200
    finally:
        await registry.close_all()
        _ = UTC
