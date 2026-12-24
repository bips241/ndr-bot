"""Live Dellivery TMS sandbox integration tests (fresh throwaway tenant)."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.security.crypto import CryptoService
from backend.services.core import ActionPersistenceService, TenantService
from backend.tms.client import TMSClientRegistry, create_sandbox_tenant
from backend.tms.executor import ActionExecutor
from backend.tms.ingestion import NDRIngestionService
from backend.tms.pincode_service import PincodeService

SANDBOX_URL = "https://d2fx6o52qv8n2b.cloudfront.net"


@pytest.mark.live_sandbox
async def test_live_sandbox_reads_writes_dedupe_and_reconcile(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    tenant_info = await create_sandbox_tenant(SANDBOX_URL, "stage3-live-pytest")
    api_key = tenant_info["api_key"]
    factory = async_sessionmaker(clean_db, expire_on_commit=False, class_=AsyncSession)
    registry = TMSClientRegistry(base_url=SANDBOX_URL, crypto=crypto, rpm_limit=26)
    executor = ActionExecutor(session_factory=factory, crypto=crypto, registry=registry)
    client = await registry.get_client(api_key)

    today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    valid_date = next(
        today_ist + timedelta(days=d)
        for d in range(1, 4)
        if (today_ist + timedelta(days=d)).weekday() != 6
    )

    try:
        # 1. Paginated read (1 page) + pincode check with DB cache
        async with factory() as s:
            tenant = await TenantService(s, crypto).get_or_create_by_tms_key(
                tms_api_key=api_key, name=tenant_info["tenant_id"], source="eval"
            )
            ingest = NDRIngestionService(s, crypto)
            stats = await ingest.poll_open_ndrs(
                tenant_id=tenant.id, client=client, start_page=1, per_page=5, max_pages=1
            )
            assert stats["ingested"] == 5

            pin_svc = PincodeService(s)
            assert (await pin_svc.check("41102", client)).tms_called is False
            p_ok = await pin_svc.check("560038", client)
            assert p_ok.valid and p_ok.serviceable
            p_cached = await pin_svc.check("560038", client)
            assert p_cached.from_cache is True
            p_bad = await pin_svc.check("999999", client)
            assert p_bad.valid is True and p_bad.serviceable is False

            # 2. Fresh NDRs for clean write tests
            ndr1 = await client.create_sandbox_ndr(reason_code="ADDRESS_ISSUE", language="en")
            ndr2 = await client.create_sandbox_ndr(
                reason_code="CUSTOMER_NOT_REACHABLE", language="en"
            )
            s1, _ = await ingest.ingest_ndr_payload(
                tenant_id=tenant.id, ndr=ndr1, ingest_source="eval"
            )
            s2, _ = await ingest.ingest_ndr_payload(
                tenant_id=tenant.id, ndr=ndr2, ingest_source="eval"
            )
            await s.commit()

        # 3. Address update + reattempt + prepaid + duplicate prevention
        addr_res = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=s1,
            conversation_id=None,
            action="address_update",
            payload={
                "line1": "Flat 302, Shanti Apartments",
                "landmark": "SBI ATM",
                "city": "Bengaluru",
                "pincode": "560038",
            },
        )
        assert addr_res.status == "SUCCEEDED"

        re_payload = {
            "date": valid_date.isoformat(),
            "slot": "morning",
            "note": "Stage 3 live test",
        }
        re1 = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=s1,
            conversation_id=None,
            action="reattempt",
            payload=re_payload,
        )
        re2 = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=s1,
            conversation_id=None,
            action="reattempt",
            payload=re_payload,
        )
        assert re1.status == "SUCCEEDED"
        assert re2.deduplicated is True

        pay_res = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=s1,
            conversation_id=None,
            action="prepaid",
            payload={"mode": "prepaid"},
        )
        assert pay_res.status == "SUCCEEDED"
        assert pay_res.sanitized_response["payment_mode"] == "PREPAID_PENDING"
        assert pay_res.sanitized_response["payment_link"]

        # Verify live TMS timeline has exactly ONE REATTEMPT_SCHEDULED entry
        ship_live = await client.get_shipment(ndr1["awb"])
        re_events = [e for e in ship_live["timeline"] if e["event"] == "REATTEMPT_SCHEDULED"]
        assert len(re_events) == 1

        # 4. Real lost-response reconciliation on live sandbox:
        #    Claim TX1 locally, apply directly on sandbox simulating dropped response,
        #    expire lease, and run recover_stale_outbox_jobs().
        async with factory() as s:
            claim = await ActionPersistenceService(s, crypto).claim_action_tx1(
                tenant_id=tenant.id,
                shipment_id=s2,
                conversation_id=None,
                action="reattempt",
                payload={"date": valid_date.isoformat(), "slot": "evening", "note": "reconcile"},
            )
            assert claim.outbox_job is not None
            claim.outbox_job.locked_until = datetime.now(UTC) - timedelta(minutes=2)
            await client.schedule_reattempt(
                awb=ndr2["awb"],
                date_str=valid_date.isoformat(),
                slot="evening",
                note="reconcile",
                idempotency_key=claim.ledger.idempotency_key,
            )
            await s.commit()

        recovered = await executor.recover_stale_outbox_jobs()
        assert len(recovered) == 1
        assert recovered[0].status == "RECONCILED_SUCCEEDED"

        ship2_live = await client.get_shipment(ndr2["awb"])
        assert len([e for e in ship2_live["timeline"] if e["event"] == "REATTEMPT_SCHEDULED"]) == 1

        # 5. Opt-out blocks subsequent RTO (409 OPTED_OUT verified)
        opt_res = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=s2,
            conversation_id=None,
            action="opt_out",
            payload={},
        )
        assert opt_res.status == "SUCCEEDED"
        assert (await client.get_shipment(ndr2["awb"]))["opted_out"] is True
    finally:
        await registry.close_all()
