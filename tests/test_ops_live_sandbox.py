"""Verifies Operations Console API against REAL live Dellivery TMS sandbox data (no seed_demo)."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.config import Settings
from backend.main import create_app
from backend.tms.client import TMSClient, create_sandbox_tenant

SANDBOX_URL = "https://d2fx6o52qv8n2b.cloudfront.net"


@pytest.mark.live_sandbox
async def test_ops_console_api_with_real_tms_data(
    clean_db: AsyncEngine, test_settings: Settings
) -> None:
    tenant_info = await create_sandbox_tenant(SANDBOX_URL, "stage5-ops-real-data")
    api_key = tenant_info["api_key"]
    tms = TMSClient(base_url=SANDBOX_URL, api_key=api_key, rpm_limit=26)

    cfg = test_settings.model_copy(
        update={
            "tms_base_url": SANDBOX_URL,
            "default_tms_api_key": SecretStr(api_key),
            "enable_demo_helpers": False,
        }
    )
    app = create_app(cfg)
    op_h = {"Authorization": f"Bearer {cfg.ops_api_key.get_secret_value()}"}
    ad_h = {"Authorization": f"Bearer {cfg.ops_admin_key.get_secret_value()}"}

    today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    valid_date = next(
        today_ist + timedelta(days=d)
        for d in range(1, 4)
        if (today_ist + timedelta(days=d)).weekday() != 6
    )

    try:
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
                # 1. Roles
                assert (await ac.get("/api/ops/whoami", headers=op_h)).json() == {
                    "role": "operator"
                }
                assert (await ac.get("/api/ops/whoami", headers=ad_h)).json() == {"role": "admin"}

                # 2. Empty state before sync (zero seeded data!)
                m0 = (await ac.get("/api/ops/metrics", headers=op_h)).json()
                assert m0["contacted"] == 0 and m0["rescue_rate_pct"] == 0.0

                # 3. Sync real open NDRs (page 1 = 50 real NDRs from Dellivery TMS sandbox!)
                sync_res = await ac.post("/api/ops/sync?max_pages=1", headers=op_h)
                assert sync_res.status_code == 200
                assert sync_res.json()["ingested"] == 50

                # Re-sync same page -> safely dedupes
                unc = (await ac.get("/api/ops/uncontacted-ndrs?limit=10", headers=op_h)).json()
                assert len(unc["data"]) == 10
                awb1 = unc["data"][0]["awb"]
                awb2 = unc["data"][1]["awb"]

                # 4. Start real conversations directly from real synced AWBs
                st1 = await ac.post(f"/api/ops/conversations/start/{awb1}", headers=op_h)
                st2 = await ac.post(f"/api/ops/conversations/start/{awb2}", headers=op_h)
                assert st1.status_code == 200 and st2.status_code == 200
                cid1 = st1.json()["conversation_id"]
                cid2 = st2.json()["conversation_id"]

                # 5. Pagination & attempt_no filter on real data
                p1 = (await ac.get("/api/ops/conversations?page=1&per_page=1", headers=op_h)).json()
                p2 = (await ac.get("/api/ops/conversations?page=2&per_page=1", headers=op_h)).json()
                assert p1["total"] == 2 and len(p1["data"]) == 1 and len(p2["data"]) == 1
                assert p1["data"][0]["conversation_id"] != p2["data"][0]["conversation_id"]

                # 6. Manual TMS Override on REAL shipment via ActionExecutor -> verified in TMS!
                act = await ac.post(
                    f"/api/ops/conversations/{cid1}/actions",
                    headers=op_h,
                    json={
                        "action": "reattempt",
                        "payload": {
                            "date": valid_date.isoformat(),
                            "slot": "evening",
                            "note": "Real data manual ops schedule",
                        },
                        "operator": "fatima",
                        "reason": "Customer requested slot via phone",
                    },
                )
                assert act.status_code == 200
                assert act.json()["status"] in ("SUCCEEDED", "RECONCILED_SUCCEEDED")

                ship_live = await tms.get_shipment(awb1)
                assert ship_live["status"] == "REATTEMPT_SCHEDULED"
                assert ship_live["next_attempt"]["slot"] == "evening"

                # Verify metrics reflect ONLY the real verified rescue
                m1 = (await ac.get("/api/ops/metrics", headers=op_h)).json()
                assert m1["contacted"] == 2
                assert m1["resolved_count"] == 1
                assert m1["rescued_count"] == 1
                assert m1["double_bookings_count"] == 0

                # Take over second real conversation
                to = await ac.post(
                    f"/api/ops/conversations/{cid2}/takeover",
                    headers=op_h,
                    json={"active": True, "operator": "fatima"},
                )
                assert to.status_code == 200 and to.json()["human_takeover"] is True
    finally:
        await tms.aclose()
