"""Fault-injection & reliability integration tests for Stage 3 (PostgreSQL 16 + MockTransport)."""

import asyncio
import email.utils
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.config import Settings
from backend.db.models import IdempotencyLedger, OutboxJob, Shipment
from backend.exceptions import ConcurrentActionConflictError, TenantIsolationError
from backend.main import create_app
from backend.security.crypto import CryptoService
from backend.services.core import ConversationStateService, TenantService, TimelineService
from backend.tms.client import TMSClient, TMSClientRegistry, parse_retry_after
from backend.tms.executor import ActionExecutor
from backend.tms.ingestion import NDRIngestionService
from backend.tms.pincode_service import PincodeService
from tests.conftest import make_fake_tms_key


class FakeTMSServer:
    """In-memory fault-injecting mock matching verified Dellivery TMS contracts."""

    def __init__(self) -> None:
        self.shipments: dict[str, dict[str, Any]] = {}
        self.pincodes: dict[str, dict[str, Any]] = {
            "560038": {"pincode": "560038", "valid": True, "serviceable": True},
            "999999": {"pincode": "999999", "valid": True, "serviceable": False},
        }
        self.idem_cache: dict[str, tuple[int, dict[str, Any]]] = {}
        self.calls: list[tuple[str, str, str | None]] = []  # (method, path, idempotency_key)
        self.post_faults: list[
            str
        ] = []  # timeout_before | drop_after_commit | 500_before | 429_int | 429_date
        self.read_faults: list[int] = []
        self.ndr_pages: dict[int, dict[str, Any]] = {}

    def seed_shipment(self, awb: str, *, city: str = "Bengaluru", pincode: str = "560038") -> None:
        self.shipments[awb] = {
            "awb": awb,
            "brand": "Wakefit",
            "status": "NDR",
            "payment_mode": "COD",
            "cod_amount": 499,
            "address": {"line1": "108 Civil Lines", "city": city, "pincode": pincode},
            "next_attempt": None,
            "opted_out": False,
            "timeline": [
                {
                    "at": "2026-12-24T10:00:00Z",
                    "event": "DELIVERY_FAILED",
                    "detail": "CUSTOMER_NOT_REACHABLE",
                }
            ],
        }

    def _apply_mutation(
        self, awb: str, op: str, body: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        ship = self.shipments[awb]
        if op == "reattempt":
            if body["date"] == "2026-12-27":
                return 422, {"error": {"code": "SUNDAY", "message": "No deliveries on Sunday"}}
            ship["status"] = "REATTEMPT_SCHEDULED"
            ship["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
            ship["timeline"].append(
                {
                    "at": f"2026-12-24T11:00:0{len(ship['timeline'])}Z",
                    "event": "REATTEMPT_SCHEDULED",
                    "detail": f"{body['date']} {body['slot']}",
                }
            )
            return 200, dict(ship)
        if op == "address":
            if len(body["pincode"]) != 6 or not body["pincode"].isdigit():
                return 422, {
                    "error": {"code": "BAD_PINCODE", "message": "pincode must be 6 digits"}
                }
            if body["pincode"] == "999999":
                return 422, {
                    "error": {
                        "code": "NOT_SERVICEABLE",
                        "message": "We do not deliver to this pincode",
                    }
                }
            ship["address"] = {
                "line1": body["line1"],
                "landmark": body["landmark"],
                "city": body["city"],
                "pincode": body["pincode"],
            }
            ship["timeline"].append(
                {
                    "at": f"2026-12-24T11:00:0{len(ship['timeline'])}Z",
                    "event": "ADDRESS_UPDATED",
                    "detail": f"{body['line1']}, {body['pincode']}",
                }
            )
            return 200, dict(ship)
        if op == "payment-mode":
            ship["payment_mode"] = "PREPAID_PENDING"
            ship["payment_link"] = f"https://pay.dellivery.example/{awb}"
            return 200, dict(ship)
        if op == "rto":
            if ship["opted_out"]:
                return 409, {"error": {"code": "OPTED_OUT", "message": "Customer opted out"}}
            ship["status"] = "RTO_CONFIRMED"
            ship["next_attempt"] = None
            return 200, dict(ship)
        if op == "opt-out":
            ship["opted_out"] = True
            return 200, dict(ship)
        return 404, {"error": {"code": "NOT_FOUND", "message": "Unknown op"}}

    def transport(self) -> httpx.MockTransport:
        import json as _json

        async def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            idem = request.headers.get("Idempotency-Key")
            self.calls.append((request.method, path, idem))

            if request.method == "GET" and path == "/v1/ndr":
                if self.read_faults:
                    code = self.read_faults.pop(0)
                    return httpx.Response(
                        code, json={"error": {"code": "INTERNAL", "message": "boom"}}
                    )
                page = int(request.url.params.get("page", "1"))
                return httpx.Response(
                    200, json=self.ndr_pages.get(page, {"data": [], "next_page": None})
                )

            if request.method == "GET" and path.startswith("/v1/pincodes/"):
                pin = path.split("/")[-1]
                data = self.pincodes.get(
                    pin, {"pincode": pin, "valid": False, "serviceable": False}
                )
                return httpx.Response(200, json=data)

            if request.method == "GET" and path.startswith("/v1/shipments/"):
                awb = path.split("/")[-1]
                if awb not in self.shipments:
                    return httpx.Response(
                        404, json={"error": {"code": "NOT_FOUND", "message": "missing"}}
                    )
                return httpx.Response(200, json=self.shipments[awb])

            if request.method == "POST" and path.startswith("/v1/shipments/"):
                parts = path.split("/")
                awb, op = parts[3], parts[4]
                if self.post_faults:
                    fault = self.post_faults.pop(0)
                    if fault == "timeout_before":
                        raise httpx.ReadTimeout("timed out before processing")
                    if fault == "500_before":
                        return httpx.Response(
                            500, json={"error": {"code": "INTERNAL", "message": "timeout"}}
                        )
                    if fault == "429_int":
                        return httpx.Response(
                            429,
                            headers={"Retry-After": "1"},
                            json={"error": {"code": "RATE_LIMIT", "message": "slow"}},
                        )
                    if fault == "429_date":
                        dt = email.utils.format_datetime(
                            datetime.now(UTC) + timedelta(seconds=1), usegmt=True
                        )
                        return httpx.Response(
                            429,
                            headers={"Retry-After": dt},
                            json={"error": {"code": "RATE_LIMIT", "message": "slow"}},
                        )
                    if fault == "drop_after_commit":
                        body = _json.loads(request.content.decode()) if request.content else {}
                        status, res_body = self._apply_mutation(awb, op, body)
                        if idem:
                            self.idem_cache[idem] = (status, res_body)
                        raise httpx.ReadTimeout("response lost after commit")

                if idem and idem in self.idem_cache:
                    st, rb = self.idem_cache[idem]
                    return httpx.Response(st, json=rb)

                body = _json.loads(request.content.decode()) if request.content else {}
                st, rb = self._apply_mutation(awb, op, body)
                if idem and st < 300:
                    self.idem_cache[idem] = (st, rb)
                return httpx.Response(st, json=rb)

            return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": path}})

        return httpx.MockTransport(handler)


async def _setup_env(clean_db: AsyncEngine, crypto: CryptoService, awb: str = "DLV001"):
    factory = async_sessionmaker(clean_db, expire_on_commit=False, class_=AsyncSession)
    key = make_fake_tms_key()
    async with factory() as s:
        t_svc = TenantService(s, crypto)
        c_svc = ConversationStateService(s, crypto)
        tenant = await t_svc.get_or_create_by_tms_key(tms_api_key=key, source="eval")
        shipment, ndr, _ = await c_svc.ingest_ndr_snapshot(
            tenant_id=tenant.id,
            ndr_id=f"NDR_{awb}",
            awb=awb,
            brand_name="Wakefit",
            reason_code="CUSTOMER_NOT_REACHABLE",
            attempt_no=2,
            attempted_at=datetime.now(UTC),
            ingest_source="eval",
        )
        conv = await c_svc.start_conversation(
            tenant_id=tenant.id, shipment=shipment, ndr=ndr, source="eval", language="en"
        )
        await s.commit()
    return factory, tenant, shipment, conv, key


async def _noop_sleep(_: float) -> None:
    return None


def test_parse_retry_after_supports_int_and_http_date() -> None:
    assert parse_retry_after("7") == 7.0
    future = datetime.now(UTC) + timedelta(seconds=10)
    parsed = parse_retry_after(email.utils.format_datetime(future, usegmt=True))
    assert parsed is not None and 5.0 <= parsed <= 12.0
    assert parse_retry_after("garbage") is None


async def test_success_and_duplicate_submission_and_validation_failure(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.seed_shipment("DLV001")
    factory, tenant, shipment, conv, _ = await _setup_env(clean_db, crypto, "DLV001")
    registry = TMSClientRegistry(
        base_url="https://mock.tms", crypto=crypto, transport=fake.transport(), sleep_fn=_noop_sleep
    )
    executor = ActionExecutor(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        base_backoff=0.01,
        sleep_fn=_noop_sleep,
    )

    try:
        # 1. Success
        payload = {"date": "2026-12-25", "slot": "morning", "note": "confirmed"}
        res1 = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            action="reattempt",
            payload=payload,
        )
        assert res1.status == "SUCCEEDED"
        assert res1.deduplicated is False

        # 2. Same action submitted twice -> deduplicated, ZERO extra POST
        post_count_before = sum(1 for m, _, _ in fake.calls if m == "POST")
        res2 = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            action="reattempt",
            payload=payload,
        )
        assert res2.deduplicated is True
        assert res2.idempotency_key == res1.idempotency_key
        assert sum(1 for m, _, _ in fake.calls if m == "POST") == post_count_before

        # 3. Validation failure (422 SUNDAY) -> REJECTED immediately, ZERO retries!
        posts_before_bad = sum(1 for m, _, _ in fake.calls if m == "POST")
        res_bad = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            action="reattempt",
            payload={"date": "2026-12-27", "slot": "morning", "note": "sunday"},
            intent_version=2,
        )
        assert res_bad.status == "REJECTED"
        assert res_bad.http_status == 422
        assert res_bad.error_code == "SUNDAY"
        assert sum(1 for m, _, _ in fake.calls if m == "POST") == posts_before_bad + 1
    finally:
        await registry.close_all()


async def test_rate_limit_int_and_http_date_retries(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.seed_shipment("DLV429")
    fake.post_faults = ["429_int", "429_date"]
    factory, tenant, shipment, conv, _ = await _setup_env(clean_db, crypto, "DLV429")
    registry = TMSClientRegistry(
        base_url="https://mock.tms", crypto=crypto, transport=fake.transport(), sleep_fn=_noop_sleep
    )
    executor = ActionExecutor(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        base_backoff=0.01,
        sleep_fn=_noop_sleep,
    )
    try:
        res = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            action="prepaid",
            payload={"mode": "prepaid"},
        )
        assert res.status == "SUCCEEDED"
        assert res.attempts == 3
        assert res.sanitized_response["payment_mode"] == "PREPAID_PENDING"
    finally:
        await registry.close_all()


async def test_timeout_before_processing_reconciles_then_retries_same_key(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.seed_shipment("DLVTO1")
    fake.post_faults = ["timeout_before"]
    factory, tenant, shipment, conv, _ = await _setup_env(clean_db, crypto, "DLVTO1")
    registry = TMSClientRegistry(
        base_url="https://mock.tms", crypto=crypto, transport=fake.transport(), sleep_fn=_noop_sleep
    )
    executor = ActionExecutor(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        base_backoff=0.01,
        sleep_fn=_noop_sleep,
    )
    try:
        res = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            action="reattempt",
            payload={"date": "2026-12-25", "slot": "afternoon", "note": "ok"},
        )
        assert res.status == "SUCCEEDED"
        assert res.attempts == 2
        post_keys = [k for m, _, k in fake.calls if m == "POST"]
        assert len(post_keys) == 2 and post_keys[0] == post_keys[1]
        # Verify reconciliation GET ran BETWEEN the two POSTs
        seq = [f"{m}:{p.split('/')[-1]}" for m, p, _ in fake.calls]
        assert seq == ["POST:reattempt", "GET:DLVTO1", "POST:reattempt"]
    finally:
        await registry.close_all()


async def test_lost_response_after_commit_reconciles_zero_duplicate_writes(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.seed_shipment("DLVLOST")
    fake.post_faults = ["drop_after_commit"]
    factory, tenant, shipment, conv, _ = await _setup_env(clean_db, crypto, "DLVLOST")
    registry = TMSClientRegistry(
        base_url="https://mock.tms", crypto=crypto, transport=fake.transport(), sleep_fn=_noop_sleep
    )
    executor = ActionExecutor(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        base_backoff=0.01,
        sleep_fn=_noop_sleep,
    )
    try:
        res = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            action="reattempt",
            payload={"date": "2026-12-25", "slot": "evening", "note": "ok"},
        )
        assert res.status == "RECONCILED_SUCCEEDED"
        assert res.attempts == 1
        # MUST NOT send a second POST!
        assert sum(1 for m, _, _ in fake.calls if m == "POST") == 1
        reattempt_events = [
            e for e in fake.shipments["DLVLOST"]["timeline"] if e["event"] == "REATTEMPT_SCHEDULED"
        ]
        assert len(reattempt_events) == 1

        async with factory() as s:
            events = await TimelineService(s).get_timeline(tenant.id, "DLVLOST")
            assert any(e.event_type == "WRITEBACK_RECONCILED" for e in events)
    finally:
        await registry.close_all()


async def test_persistent_uncertainty_never_claims_success(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.seed_shipment("DLVFAIL")
    fake.post_faults = ["500_before", "500_before", "500_before"]
    factory, tenant, shipment, conv, _ = await _setup_env(clean_db, crypto, "DLVFAIL")
    registry = TMSClientRegistry(
        base_url="https://mock.tms", crypto=crypto, transport=fake.transport(), sleep_fn=_noop_sleep
    )
    executor = ActionExecutor(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        max_attempts=3,
        base_backoff=0.01,
        sleep_fn=_noop_sleep,
    )
    try:
        res = await executor.execute_action(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            action="rto",
            payload={"reason": "Customer refused"},
        )
        assert res.status == "NEEDS_RECONCILIATION"
        assert res.attempts == 3
        async with factory() as s:
            job = (await s.execute(select(OutboxJob))).scalar_one()
            assert job.status == "FAILED_NEEDS_OPS"
    finally:
        await registry.close_all()


async def test_concurrent_conflicting_actions_allow_only_one(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.seed_shipment("DLVRACE")
    factory, tenant, shipment, conv, _ = await _setup_env(clean_db, crypto, "DLVRACE")
    registry = TMSClientRegistry(
        base_url="https://mock.tms", crypto=crypto, transport=fake.transport(), sleep_fn=_noop_sleep
    )
    executor = ActionExecutor(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        base_backoff=0.01,
        sleep_fn=_noop_sleep,
    )
    try:
        results = await asyncio.gather(
            executor.execute_action(
                tenant_id=tenant.id,
                shipment_id=shipment.id,
                conversation_id=conv.id,
                action="reattempt",
                payload={"date": "2026-12-25", "slot": "morning", "note": "a"},
            ),
            executor.execute_action(
                tenant_id=tenant.id,
                shipment_id=shipment.id,
                conversation_id=conv.id,
                action="rto",
                payload={"reason": "conflict"},
            ),
            return_exceptions=True,
        )
        oks = [r for r in results if not isinstance(r, BaseException)]
        conflicts = [r for r in results if isinstance(r, ConcurrentActionConflictError)]
        assert len(oks) == 1 and len(conflicts) == 1
        assert sum(1 for m, _, _ in fake.calls if m == "POST") == 1
    finally:
        await registry.close_all()


async def test_app_restart_recovers_stale_outbox_via_reconciliation(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.seed_shipment("DLVCRASH")
    # Simulate TMS having already applied the write before our app crashed prior to TX2
    fake._apply_mutation("DLVCRASH", "reattempt", {"date": "2026-12-25", "slot": "morning"})

    factory, tenant, shipment, conv, _ = await _setup_env(clean_db, crypto, "DLVCRASH")
    async with factory() as s:
        from backend.services.core import ActionPersistenceService

        claim = await ActionPersistenceService(s, crypto).claim_action_tx1(
            tenant_id=tenant.id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            action="reattempt",
            payload={"date": "2026-12-25", "slot": "morning", "note": "ok"},
        )
        # Expire lease as if process crashed mid-write
        assert claim.outbox_job is not None
        claim.outbox_job.locked_until = datetime.now(UTC) - timedelta(minutes=2)
        await s.commit()

    registry = TMSClientRegistry(
        base_url="https://mock.tms", crypto=crypto, transport=fake.transport(), sleep_fn=_noop_sleep
    )
    executor = ActionExecutor(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        base_backoff=0.01,
        sleep_fn=_noop_sleep,
    )
    try:
        recovered = await executor.recover_stale_outbox_jobs()
        assert len(recovered) == 1
        assert recovered[0].status == "RECONCILED_SUCCEEDED"
        # ZERO POSTs fired on recovery because GET reconciled first!
        assert sum(1 for m, _, _ in fake.calls if m == "POST") == 0
        async with factory() as s:
            ship = await s.get(Shipment, shipment.id)
            assert ship is not None and ship.status == "REATTEMPT_SCHEDULED"
            assert (
                await s.execute(select(func.count()).select_from(IdempotencyLedger))
            ).scalar_one() == 1
    finally:
        await registry.close_all()


async def test_cross_tenant_credential_mismatch_blocked(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.seed_shipment("DLVSEC")
    factory, tenant_a, shipment_a, conv_a, _ = await _setup_env(clean_db, crypto, "DLVSEC")
    key_b = make_fake_tms_key()
    async with factory() as s:
        await TenantService(s, crypto).get_or_create_by_tms_key(tms_api_key=key_b, source="eval")
        await s.commit()

    registry = TMSClientRegistry(
        base_url="https://mock.tms", crypto=crypto, transport=fake.transport(), sleep_fn=_noop_sleep
    )
    executor = ActionExecutor(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        base_backoff=0.01,
        sleep_fn=_noop_sleep,
    )
    try:
        with pytest.raises(TenantIsolationError):
            await executor.execute_action(
                tenant_id=tenant_a.id,
                shipment_id=shipment_a.id,
                conversation_id=conv_a.id,
                action="reattempt",
                payload={"date": "2026-12-25", "slot": "morning", "note": "bad"},
                supplied_tms_api_key=key_b,
            )
        assert len(fake.calls) == 0
    finally:
        await registry.close_all()


async def test_pagination_pincode_cache_and_webhook_dedupe(
    clean_db: AsyncEngine, test_settings: Settings, crypto: CryptoService
) -> None:
    fake = FakeTMSServer()
    fake.read_faults = [500]
    fake.ndr_pages = {
        1: {
            "data": [
                {
                    "ndr_id": "N1",
                    "awb": "A1",
                    "brand": "boAt",
                    "reason_code": "ADDRESS_ISSUE",
                    "attempt_no": 1,
                    "attempted_at": "2026-12-24T09:00:00Z",
                },
                {
                    "ndr_id": "N2",
                    "awb": "A2",
                    "brand": "Plum",
                    "reason_code": "COD_NOT_READY",
                    "attempt_no": 2,
                    "attempted_at": "2026-12-24T09:05:00Z",
                },
            ],
            "next_page": 2,
        },
        2: {
            "data": [
                {
                    "ndr_id": "N2",
                    "awb": "A2",
                    "brand": "Plum",
                    "reason_code": "COD_NOT_READY",
                    "attempt_no": 2,
                    "attempted_at": "2026-12-24T09:05:00Z",
                },
                {
                    "ndr_id": "N3",
                    "awb": "A3",
                    "brand": "Snitch",
                    "reason_code": "CUSTOMER_REFUSED",
                    "attempt_no": 1,
                    "attempted_at": "2026-12-24T09:10:00Z",
                },
            ],
            "next_page": None,
        },
    }
    factory = async_sessionmaker(clean_db, expire_on_commit=False, class_=AsyncSession)
    key = make_fake_tms_key()
    client = TMSClient(
        base_url="https://mock.tms",
        api_key=key,
        transport=fake.transport(),
        base_backoff=0.01,
        sleep_fn=_noop_sleep,
    )
    try:
        async with factory() as s:
            tenant = await TenantService(s, crypto).get_or_create_by_tms_key(
                tms_api_key=key, source="pilot"
            )
            ingest = NDRIngestionService(s, crypto)
            stats = await ingest.poll_open_ndrs(tenant_id=tenant.id, client=client, per_page=2)
            assert stats["ingested"] == 3  # N2 deduped across page boundary!

            pin_svc = PincodeService(s)
            bad = await pin_svc.check("41102", client)
            assert bad.valid is False and bad.tms_called is False
            ok1 = await pin_svc.check("560038", client)
            ok2 = await pin_svc.check("560038", client)
            assert ok1.valid and ok1.serviceable and ok1.tms_called is True
            assert ok2.valid and ok2.from_cache is True and ok2.tms_called is False
            unserv = await pin_svc.check("999999", client)
            assert unserv.valid is True and unserv.serviceable is False
            await s.commit()
    finally:
        await client.aclose()

    from pydantic import SecretStr

    # Webhook receiver auth + dedupe
    secured = test_settings.model_copy(update={"webhook_secret": SecretStr("wh-secret-token")})
    app = create_app(secured)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            r_unauth = await ac.post(
                "/v1/webhooks/ndr", json={"event": "ndr.created", "data": {"awb": "A1"}}
            )
            assert r_unauth.status_code == 401
            r1 = await ac.post(
                "/v1/webhooks/ndr",
                headers={"X-Webhook-Token": "wh-secret-token"},
                json={"event": "ndr.created", "data": {"awb": "A1"}},
            )
            r2 = await ac.post(
                "/v1/webhooks/ndr",
                headers={"X-Webhook-Token": "wh-secret-token"},
                json={"event": "ndr.created", "data": {"awb": "A1"}},
            )
            assert r1.status_code == 202 and r1.json()["deduplicated"] is False
            assert r2.status_code == 202 and r2.json()["deduplicated"] is True
