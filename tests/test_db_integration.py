"""PostgreSQL 16 integration tests for Stage 2 foundation."""

import asyncio
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.config import Settings
from backend.db.models import BrandConfig, Conversation, IdempotencyLedger, OutboxJob
from backend.db.seed import seed_brand_configs
from backend.db.session import create_engine_and_sessionmaker, get_db_revision
from backend.exceptions import (
    ConcurrentActionConflictError,
    NotFoundError,
    OptedOutError,
)
from backend.main import EXPECTED_MIGRATION_HEAD, create_app
from backend.repositories.core import (
    ActionLedgerRepository,
    BrandConfigRepository,
    ConversationRepository,
)
from backend.security.crypto import CryptoService
from backend.services.core import (
    ActionPersistenceService,
    ConversationStateService,
    TenantService,
    TimelineService,
)
from tests.conftest import make_fake_tms_key


async def _seed_tenant_shipment_ndr(
    session: AsyncSession,
    crypto: CryptoService,
    *,
    awb: str = "DLV100001",
    ndr_id: str = "NDR100001",
    tms_key: str | None = None,
):
    tenant_svc = TenantService(session, crypto)
    conv_svc = ConversationStateService(session, crypto)
    key = tms_key or make_fake_tms_key()
    tenant = await tenant_svc.get_or_create_by_tms_key(tms_api_key=key, source="eval")
    shipment, ndr, created = await conv_svc.ingest_ndr_snapshot(
        tenant_id=tenant.id,
        ndr_id=ndr_id,
        awb=awb,
        brand_name="Wakefit",
        reason_code="CUSTOMER_NOT_REACHABLE",
        attempt_no=2,
        attempted_at=datetime.now(UTC),
        ingest_source="eval",
        cod_amount=749,
        city="Bengaluru",
        pincode="560038",
        customer_name="Kavya Sharma",
        customer_phone="9876543210",
        address_line1="108, Civil Lines",
    )
    conv = await conv_svc.start_conversation(
        tenant_id=tenant.id,
        shipment=shipment,
        ndr=ndr,
        source="eval",
        language="en",
    )
    await session.commit()
    return tenant, shipment, ndr, conv, created, key


async def test_migration_head_and_all_tables_exist(db_engine: AsyncEngine) -> None:
    rev = await get_db_revision(db_engine)
    assert rev == EXPECTED_MIGRATION_HEAD
    expected = {
        "tenants",
        "brand_configs",
        "shipments",
        "ndr_events",
        "conversations",
        "messages",
        "idempotency_ledger",
        "outbox_jobs",
        "timeline_events",
        "pincode_cache",
        "llm_traces",
        "webhook_receipts",
        "ops_audit_log",
    }
    async with db_engine.connect() as conn:
        res = await conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
        present = {row[0] for row in res.fetchall()}
    assert expected.issubset(present)


async def test_brand_seed_is_idempotent_and_preserves_edits(db_session: AsyncSession) -> None:
    first = await seed_brand_configs(db_session)
    assert first == 10

    repo = BrandConfigRepository(db_session)
    boat = await repo.get_by_name("boAt")
    assert boat is not None
    boat.allowed_actions = ["reattempt", "address_update", "rto"]
    await db_session.commit()

    second = await seed_brand_configs(db_session)
    assert second == 0
    await db_session.refresh(boat)
    assert boat.allowed_actions == ["reattempt", "address_update", "rto"]
    all_brands = await repo.list_all()
    assert len(all_brands) == 10


async def test_check_and_unique_constraints(
    db_session: AsyncSession, crypto: CryptoService
) -> None:
    tenant, shipment, _, conv, _, _ = await _seed_tenant_shipment_ndr(db_session, crypto)
    conv_id = conv.id
    tenant_id = tenant.id
    shipment_id = shipment.id

    # reminder_count CHECK (0..1)
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            c = await db_session.get(Conversation, conv_id)
            assert c is not None
            c.reminder_count = 2
            await db_session.flush()

    # invalid state CHECK
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            c = await db_session.get(Conversation, conv_id)
            assert c is not None
            c.state = "NOT_A_REAL_STATE"
            await db_session.flush()

    # invalid brand max_reminders CHECK
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                BrandConfig(
                    brand_name="BadBrand",
                    tone="friendly_casual",
                    allowed_actions=["reattempt"],
                    languages=["en"],
                    default_language="en",
                    max_reminders=3,
                    ops_contact_label="Support",
                )
            )
            await db_session.flush()

    # Partial unique index uq_active_tms_write_per_shipment blocks 2 active write jobs
    db_session.add(
        OutboxJob(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            job_type="TMS_WRITE",
            status="ATTEMPTING",
        )
    )
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                OutboxJob(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    job_type="TMS_RECONCILE",
                    status="QUEUED",
                )
            )
            await db_session.flush()


async def test_tenant_isolation_blocks_cross_tenant_reads(
    db_session: AsyncSession, crypto: CryptoService
) -> None:
    tenant_a, shipment_a, _, conv_a, _, _ = await _seed_tenant_shipment_ndr(
        db_session, crypto, awb="DLVSAME001", ndr_id="NDRSAME001"
    )
    tenant_b, shipment_b, _, _, _, _ = await _seed_tenant_shipment_ndr(
        db_session, crypto, awb="DLVSAME001", ndr_id="NDRSAME001"
    )
    assert tenant_a.id != tenant_b.id
    assert shipment_a.id != shipment_b.id

    conv_svc = ConversationStateService(db_session, crypto)
    timeline_svc = TimelineService(db_session)
    action_svc = ActionPersistenceService(db_session, crypto)

    # Tenant B cannot read Tenant A's conversation by ID
    with pytest.raises(NotFoundError):
        await conv_svc.get_conversation(tenant_b.id, conv_a.id)

    # Tenant B cannot claim an action on Tenant A's shipment
    with pytest.raises(NotFoundError):
        await action_svc.claim_action_tx1(
            tenant_id=tenant_b.id,
            shipment_id=shipment_a.id,
            conversation_id=None,
            action="reattempt",
            payload={"date": "2026-12-25", "slot": "morning", "note": "confirmed"},
        )

    # Ledger entries and timelines remain strictly separated
    claim_a = await action_svc.claim_action_tx1(
        tenant_id=tenant_a.id,
        shipment_id=shipment_a.id,
        conversation_id=conv_a.id,
        action="reattempt",
        payload={"date": "2026-12-25", "slot": "morning", "note": "confirmed"},
    )
    await db_session.commit()

    ledger_repo = ActionLedgerRepository(db_session)
    assert await ledger_repo.get_ledger(tenant_b.id, claim_a.ledger.idempotency_key) is None
    assert await ledger_repo.get_ledger(tenant_a.id, claim_a.ledger.idempotency_key) is not None

    conv_repo = ConversationRepository(db_session)
    assert len(await conv_repo.list_by_tenant(tenant_a.id)) == 1
    assert len(await conv_repo.list_by_tenant(tenant_b.id)) == 1
    assert len(await timeline_svc.get_timeline(tenant_a.id, "DLVSAME001")) >= 2


async def test_state_survives_engine_restart_and_masks_timeline(
    clean_db: AsyncEngine, test_settings: Settings, crypto: CryptoService
) -> None:
    # First process lifecycle
    async with AsyncSession(clean_db, expire_on_commit=False) as s1:
        tenant, shipment, _, conv, _, raw_key = await _seed_tenant_shipment_ndr(s1, crypto)
        conv_svc = ConversationStateService(s1, crypto)
        tl = TimelineService(s1)
        m1, c1 = await conv_svc.append_message(
            tenant_id=tenant.id,
            conversation_id=conv.id,
            role="customer",
            raw_text="Call me at 9876543210",
            masked_text="Call me at 9876543210",
            channel="eval",
            client_turn_id="turn-1",
        )
        m1_dup, c1_dup = await conv_svc.append_message(
            tenant_id=tenant.id,
            conversation_id=conv.id,
            role="customer",
            raw_text="Call me at 9876543210",
            masked_text="Call me at 9876543210",
            channel="eval",
            client_turn_id="turn-1",
        )
        assert c1 is True and c1_dup is False and m1.id == m1_dup.id
        assert "9876543210" not in m1.masked_text

        await tl.record(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            awb=shipment.awb,
            event_type="CUSTOMER_REPLIED",
            source="agent",
            actor="ai_agent",
            detail=f"Phone 9876543210 key {raw_key}",
            metadata={"phone": "9876543210", "awb": shipment.awb},
            dedupe_key=f"dedupe:{conv.id}:1",
        )
        dup_ev = await tl.record(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            awb=shipment.awb,
            event_type="CUSTOMER_REPLIED",
            source="agent",
            actor="ai_agent",
            detail="duplicate event",
            dedupe_key=f"dedupe:{conv.id}:1",
        )
        assert dup_ev is None
        await conv_svc.set_human_takeover(
            tenant_id=tenant.id, conversation_id=conv.id, active=True, operator="fatima"
        )
        await s1.commit()

    # Simulate full app restart with brand-new engine + sessionmaker
    engine2, factory2 = create_engine_and_sessionmaker(test_settings)
    try:
        async with factory2() as s2:
            t_svc = TenantService(s2, crypto)
            c_svc = ConversationStateService(s2, crypto)
            tl2 = TimelineService(s2)

            assert await t_svc.decrypt_tms_key(tenant.id) == raw_key
            reloaded = await c_svc.get_conversation(tenant.id, conv.id)
            assert reloaded.state == "HUMAN_TAKEOVER"
            assert reloaded.human_takeover is True
            assert reloaded.assigned_operator == "fatima"

            events = await tl2.get_timeline(tenant.id, shipment.awb)
            reply_events = [e for e in events if e.event_type == "CUSTOMER_REPLIED"]
            assert len(reply_events) == 1
            assert "9876543210" not in reply_events[0].detail_masked
            assert raw_key not in reply_events[0].detail_masked
            assert reply_events[0].metadata_json["phone"] == "[REDACTED]"
    finally:
        await engine2.dispose()


async def test_idempotent_dedupe_opt_out_and_concurrent_conflict(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    async with AsyncSession(clean_db, expire_on_commit=False) as s0:
        tenant, shipment, _, conv, _, _ = await _seed_tenant_shipment_ndr(s0, crypto)

    payload = {"date": "2026-12-25", "slot": "morning", "note": "confirmed"}

    # Two concurrent conflicting actions with different payloads race on the same shipment
    async def attempt(slot: str):
        async with AsyncSession(clean_db, expire_on_commit=False) as s:
            svc = ActionPersistenceService(s, crypto)
            res = await svc.claim_action_tx1(
                tenant_id=tenant.id,
                shipment_id=shipment.id,
                conversation_id=conv.id,
                action="reattempt",
                payload={"date": "2026-12-25", "slot": slot, "note": "confirmed"},
            )
            await s.commit()
            return res

    results = await asyncio.gather(
        attempt("morning"), attempt("evening"), return_exceptions=True
    )
    successes = [r for r in results if not isinstance(r, BaseException)]
    conflicts = [r for r in results if isinstance(r, ConcurrentActionConflictError)]
    assert len(successes) == 1
    assert len(conflicts) == 1

    winning_claim = successes[0]
    async with AsyncSession(clean_db, expire_on_commit=False) as s1:
        svc = ActionPersistenceService(s1, crypto)
        # Same payload replay safely deduplicates (created=False)
        winning_payload = (
            payload
            if winning_claim.ledger.idempotency_key.endswith(
                winning_claim.ledger.payload_hash[:20]
            )
            and "morning" in str(crypto.decrypt_json(winning_claim.ledger.payload_encrypted))
            else {"date": "2026-12-25", "slot": "evening", "note": "confirmed"}
        )
        replay = await svc.claim_action_tx1(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            action="reattempt",
            payload=winning_payload,
        )
        assert replay.created is False
        assert replay.ledger.idempotency_key == winning_claim.ledger.idempotency_key

        await svc.finalize_action_tx2(
            tenant_id=tenant.id,
            idempotency_key=winning_claim.ledger.idempotency_key,
            ledger_status="SUCCEEDED",
            outbox_status="DONE",
            http_status=200,
            sanitized_response={"status": "REATTEMPT_SCHEDULED"},
        )
        # Opt-out claim sets local opt_out_requested_at and blocks subsequent RTO
        opt_claim = await svc.claim_action_tx1(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            action="opt_out",
            payload={},
        )
        assert opt_claim.created is True
        await svc.finalize_action_tx2(
            tenant_id=tenant.id,
            idempotency_key=opt_claim.ledger.idempotency_key,
            ledger_status="SUCCEEDED",
            outbox_status="DONE",
            http_status=200,
            sanitized_response={"opted_out": True},
        )
        with pytest.raises(OptedOutError):
            await svc.claim_action_tx1(
                tenant_id=tenant.id,
                shipment_id=shipment.id,
                conversation_id=conv.id,
                action="rto",
                payload={"reason": "Customer refused"},
            )
        await s1.commit()

        ledger_count = (
            await s1.execute(select(func.count()).select_from(IdempotencyLedger))
        ).scalar_one()
        outbox_count = (
            await s1.execute(select(func.count()).select_from(OutboxJob))
        ).scalar_one()
        assert ledger_count == 2
        assert outbox_count == 2


async def test_health_and_ready_endpoints(
    clean_db: AsyncEngine, test_settings: Settings
) -> None:
    app = create_app(test_settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            h = await client.get("/health")
            assert h.status_code == 200
            assert h.json() == {"status": "ok", "db": "up"}
            assert "X-Request-ID" in h.headers

            r = await client.get("/ready")
            assert r.status_code == 200
            assert r.json()["status"] == "ready"
            assert r.json()["migrations"] == EXPECTED_MIGRATION_HEAD
