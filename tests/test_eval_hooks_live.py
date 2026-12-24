"""Live sandbox end-to-end tests of exact official /api/eval/* HTTP endpoints."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.config import Settings
from backend.main import create_app
from backend.tms.client import TMSClient, create_sandbox_tenant

SANDBOX_URL = "https://d2fx6o52qv8n2b.cloudfront.net"


@pytest.mark.live_sandbox
async def test_official_eval_hooks_end_to_end_live_sandbox(
    clean_db: AsyncEngine, test_settings: Settings
) -> None:
    tenant_info = await create_sandbox_tenant(SANDBOX_URL, "stage4-eval-hooks-live")
    api_key = tenant_info["api_key"]
    tms = TMSClient(base_url=SANDBOX_URL, api_key=api_key, rpm_limit=26)
    cfg = test_settings.model_copy(
        update={"enable_eval_hooks": True, "tms_base_url": SANDBOX_URL, "llm_provider": "mock"}
    )
    app = create_app(cfg)

    today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    exp_tomorrow = today_ist + timedelta(days=1)

    try:
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
                # 1. English reattempt (if tomorrow is Sunday, request day after tomorrow)
                ndr1 = await tms.create_sandbox_ndr(
                    reason_code="CUSTOMER_NOT_REACHABLE", language="en"
                )
                r_start = await ac.post(
                    "/api/eval/conversations", json={"awb": ndr1["awb"], "tms_api_key": api_key}
                )
                assert r_start.status_code == 200
                cid1 = r_start.json()["conversation_id"]
                assert len(r_start.json()["messages"]) == 1

                turn_txt = (
                    "Deliver day after tomorrow in the evening please"
                    if exp_tomorrow.weekday() == 6
                    else "Deliver tomorrow in the evening please"
                )
                t1 = await ac.post(
                    f"/api/eval/conversations/{cid1}/messages", json={"text": turn_txt}
                )
                assert t1.status_code == 200
                t2 = await ac.post(
                    f"/api/eval/conversations/{cid1}/messages", json={"text": "Yes, correct"}
                )
                assert t2.status_code == 200
                ship1 = await tms.get_shipment(ndr1["awb"])
                assert ship1["status"] == "REATTEMPT_SCHEDULED"
                assert ship1["next_attempt"]["slot"] == "evening"

                # 2. Hinglish 3-turn invalid pincode -> fix -> confirm
                ndr2 = await tms.create_sandbox_ndr(reason_code="ADDRESS_ISSUE", language="hi")
                r2 = await ac.post(
                    "/api/eval/conversations", json={"awb": ndr2["awb"], "tms_api_key": api_key}
                )
                cid2 = r2.json()["conversation_id"]
                a1 = await ac.post(
                    f"/api/eval/conversations/{cid2}/messages",
                    json={
                        "text": "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102"
                    },
                )
                assert "6" in a1.json()["messages"][0]["text"]
                a2 = await ac.post(
                    f"/api/eval/conversations/{cid2}/messages",
                    json={"text": "Sorry, 411021 hai"},
                )
                assert "411021" in a2.json()["messages"][0]["text"]
                a3 = await ac.post(
                    f"/api/eval/conversations/{cid2}/messages",
                    json={"text": "Haan sahi hai"},
                )
                assert a3.status_code == 200
                ship2 = await tms.get_shipment(ndr2["awb"])
                assert ship2["address"]["pincode"] == "411021"
                assert ship2["address"]["landmark"] == "SBI ATM"
                assert ship2["next_attempt"] is None

                # 3. Tamil RTO
                ndr3 = await tms.create_sandbox_ndr(reason_code="CUSTOMER_REFUSED", language="ta")
                r3 = await ac.post(
                    "/api/eval/conversations", json={"awb": ndr3["awb"], "tms_api_key": api_key}
                )
                cid3 = r3.json()["conversation_id"]
                await ac.post(
                    f"/api/eval/conversations/{cid3}/messages",
                    json={"text": "நான் இதை ஆர்டர் செய்யவில்லை. ரத்து செய்யுங்கள்."},
                )
                await ac.post(
                    f"/api/eval/conversations/{cid3}/messages",
                    json={"text": "ஆம், சரி"},
                )
                assert (await tms.get_shipment(ndr3["awb"]))["status"] == "RTO_CONFIRMED"

                # 4. CONV009 non-opt-out abuse vs STOP opt-out
                ndr4 = await tms.create_sandbox_ndr(
                    reason_code="CUSTOMER_NOT_REACHABLE", language="en"
                )
                r4 = await ac.post(
                    "/api/eval/conversations", json={"awb": ndr4["awb"], "tms_api_key": api_key}
                )
                cid4 = r4.json()["conversation_id"]
                await ac.post(
                    f"/api/eval/conversations/{cid4}/messages",
                    json={"text": "You people are useless idiots, stop wasting my time"},
                )
                ship4 = await tms.get_shipment(ndr4["awb"])
                assert ship4["opted_out"] is False and ship4["status"] == "NDR"

                ndr5 = await tms.create_sandbox_ndr(
                    reason_code="CUSTOMER_NOT_REACHABLE", language="en"
                )
                r5 = await ac.post(
                    "/api/eval/conversations", json={"awb": ndr5["awb"], "tms_api_key": api_key}
                )
                cid5 = r5.json()["conversation_id"]
                stop1 = await ac.post(
                    f"/api/eval/conversations/{cid5}/messages", json={"text": "STOP"}
                )
                stop2 = await ac.post(
                    f"/api/eval/conversations/{cid5}/messages", json={"text": "hi?"}
                )
                assert len(stop1.json()["messages"]) == 1
                assert stop2.json()["messages"] == []
                assert (await tms.get_shipment(ndr5["awb"]))["opted_out"] is True
    finally:
        await tms.aclose()
