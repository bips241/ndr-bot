"""Tenant, Timeline, Conversation, and Action/Idempotency persistence services."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import (
    Conversation,
    IdempotencyLedger,
    Message,
    NDREvent,
    OutboxJob,
    Shipment,
    Tenant,
    TimelineEvent,
)
from backend.exceptions import (
    ConcurrentActionConflictError,
    IdempotencyConflictError,
    NotFoundError,
    OptedOutError,
)
from backend.logging_config import redact_text, redact_value
from backend.repositories.core import (
    ActionLedgerRepository,
    ConversationRepository,
    MessageRepository,
    NDREventRepository,
    ShipmentRepository,
    TenantRepository,
    TimelineRepository,
)
from backend.security.crypto import CryptoService, build_idempotency_key

ACTION_ENDPOINTS: dict[str, str] = {
    "reattempt": "POST /v1/shipments/{awb}/reattempt",
    "address_update": "POST /v1/shipments/{awb}/address",
    "prepaid": "POST /v1/shipments/{awb}/payment-mode",
    "rto": "POST /v1/shipments/{awb}/rto",
    "opt_out": "POST /v1/shipments/{awb}/opt-out",
}


class TenantService:
    def __init__(self, session: AsyncSession, crypto: CryptoService) -> None:
        self.repo = TenantRepository(session)
        self.crypto = crypto

    async def get_or_create_by_tms_key(
        self,
        *,
        tms_api_key: str,
        name: str | None = None,
        source: str = "eval",
    ) -> Tenant:
        key_hash = self.crypto.hash_tenant_key(tms_api_key)
        existing = await self.repo.get_by_key_hash(key_hash)
        if existing is not None:
            return existing
        tenant_name = name or f"{source}-{self.crypto.tenant_short_id(key_hash)}"
        encrypted = self.crypto.encrypt_text(tms_api_key.strip())
        return await self.repo.create(
            name=tenant_name,
            tenant_key_hash=key_hash,
            tms_api_key_encrypted=encrypted,
            source=source,
        )

    async def decrypt_tms_key(self, tenant_id: uuid.UUID) -> str:
        tenant = await self.repo.get_by_id(tenant_id)
        if tenant is None:
            raise NotFoundError(f"Tenant {tenant_id} not found")
        return self.crypto.decrypt_text(tenant.tms_api_key_encrypted)


class TimelineService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = TimelineRepository(session)

    async def record(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        awb: str,
        event_type: str,
        source: str,
        actor: str,
        detail: str,
        metadata: dict[str, Any] | None = None,
        conversation_id: uuid.UUID | None = None,
        dedupe_key: str | None = None,
        occurred_at: datetime | None = None,
    ) -> TimelineEvent | None:
        safe_detail = redact_text(detail)
        safe_meta = redact_value(None, metadata or {})
        return await self.repo.append_event(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            conversation_id=conversation_id,
            awb=awb,
            event_type=event_type,
            source=source,
            actor=actor,
            detail_masked=safe_detail,
            metadata_json=safe_meta,
            dedupe_key=dedupe_key,
            occurred_at=occurred_at,
        )

    async def get_timeline(self, tenant_id: uuid.UUID, awb: str) -> list[TimelineEvent]:
        return await self.repo.list_by_awb(tenant_id, awb)


class ConversationStateService:
    """Tenant-isolated persistence for shipments, NDR events, conversations, and messages."""

    def __init__(self, session: AsyncSession, crypto: CryptoService) -> None:
        self.session = session
        self.crypto = crypto
        self.shipments = ShipmentRepository(session)
        self.ndrs = NDREventRepository(session)
        self.conversations = ConversationRepository(session)
        self.messages = MessageRepository(session)
        self.timeline = TimelineService(session)

    async def ingest_ndr_snapshot(
        self,
        *,
        tenant_id: uuid.UUID,
        ndr_id: str,
        awb: str,
        brand_name: str,
        reason_code: str,
        attempt_no: int,
        attempted_at: datetime,
        ingest_source: str,
        cod_amount: int | None = None,
        city: str | None = None,
        pincode: str | None = None,
        courier_remark: str | None = None,
        preferred_language: str | None = None,
        customer_name: str | None = None,
        customer_phone: str | None = None,
        address_line1: str | None = None,
        items_json: list[dict[str, Any]] | None = None,
        raw_payload: dict[str, Any] | None = None,
    ) -> tuple[Shipment, NDREvent, bool]:
        defaults: dict[str, Any] = {
            "attempt_no": attempt_no,
            "preferred_language": preferred_language,
            "cod_amount": cod_amount,
            "city": city,
            "pincode": pincode,
            "last_synced_at": datetime.now(UTC),
        }
        if customer_name:
            defaults["customer_name_encrypted"] = self.crypto.encrypt_text(customer_name)
        if customer_phone:
            defaults["customer_phone_encrypted"] = self.crypto.encrypt_text(customer_phone)
            defaults["customer_phone_last4"] = customer_phone[-4:]
        if address_line1:
            defaults["address_line1_encrypted"] = self.crypto.encrypt_text(address_line1)

        shipment = await self.shipments.upsert(
            tenant_id=tenant_id,
            awb=awb,
            brand_name=brand_name,
            defaults=defaults,
        )
        raw_enc = self.crypto.encrypt_json(raw_payload) if raw_payload else None
        ndr, created = await self.ndrs.insert_if_absent(
            tenant_id=tenant_id,
            shipment_id=shipment.id,
            ndr_id=ndr_id,
            awb=awb,
            reason_code=reason_code,
            courier_remark=courier_remark,
            attempt_no=attempt_no,
            attempted_at=attempted_at,
            ingest_source=ingest_source,
            items_json=items_json,
            raw_payload_encrypted=raw_enc,
        )
        if created:
            await self.timeline.record(
                tenant_id=tenant_id,
                shipment_id=shipment.id,
                awb=awb,
                event_type="NDR_INGESTED",
                source="system",
                actor="system",
                detail=f"NDR ingested ({reason_code}, attempt {attempt_no})",
                metadata={"ndr_id": ndr_id, "reason_code": reason_code, "source": ingest_source},
                dedupe_key=f"{tenant_id}:ndr_ingested:{ndr_id}",
                occurred_at=attempted_at,
            )
        return shipment, ndr, created

    async def start_conversation(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment: Shipment,
        ndr: NDREvent,
        source: str,
        language: str,
    ) -> Conversation:
        conv = await self.conversations.create(
            tenant_id=tenant_id,
            shipment_id=shipment.id,
            ndr_event_id=ndr.id,
            awb=shipment.awb,
            brand_name=shipment.brand_name,
            reason_code=ndr.reason_code,
            source=source,
            language=language,
            state="NEW",
        )
        await self.timeline.record(
            tenant_id=tenant_id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            awb=shipment.awb,
            event_type="CONVERSATION_STARTED",
            source="agent",
            actor="ai_agent",
            detail=f"Conversation started ({source}, lang={language})",
            metadata={"source": source, "language": language},
        )
        return conv

    async def get_conversation(
        self, tenant_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Conversation:
        conv = await self.conversations.get_by_id(tenant_id, conversation_id)
        if conv is None:
            raise NotFoundError("Conversation not found in tenant scope")
        return conv

    async def append_message(
        self,
        *,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID,
        role: str,
        raw_text: str,
        masked_text: str,
        channel: str = "chat",
        language: str | None = None,
        client_turn_id: str | None = None,
    ) -> tuple[Message, bool]:
        """Persist message with turn numbering and optional client_turn_id dedupe."""
        await self.get_conversation(tenant_id, conversation_id)
        if client_turn_id is not None:
            existing = await self.messages.get_by_client_turn_id(conversation_id, client_turn_id)
            if existing is not None:
                return existing, False
        turn_no = await self.messages.next_turn_no(conversation_id)
        msg = await self.messages.add(
            conversation_id=conversation_id,
            turn_no=turn_no,
            role=role,
            raw_text_encrypted=self.crypto.encrypt_text(raw_text),
            masked_text=redact_text(masked_text),
            channel=channel,
            language=language,
            client_turn_id=client_turn_id,
        )
        return msg, True

    async def set_human_takeover(
        self,
        *,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID,
        active: bool,
        operator: str,
    ) -> Conversation:
        conv = await self.get_conversation(tenant_id, conversation_id)
        shipment = await self.shipments.get_for_update(tenant_id, conv.shipment_id)
        assert shipment is not None
        if active and not conv.human_takeover:
            conv.previous_state = conv.state
            conv.human_takeover = True
            conv.assigned_operator = operator
            conv.state = "HUMAN_TAKEOVER"
            event_type = "HUMAN_TAKEOVER_STARTED"
        elif not active and conv.human_takeover:
            conv.human_takeover = False
            conv.assigned_operator = None
            conv.state = conv.previous_state or "COLLECTING"
            conv.previous_state = None
            event_type = "HUMAN_TAKEOVER_ENDED"
        else:
            return conv

        await self.session.flush()
        await self.timeline.record(
            tenant_id=tenant_id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            awb=conv.awb,
            event_type=event_type,
            source="ops",
            actor=f"operator:{operator}",
            detail=f"Human takeover {'started' if active else 'released'}",
        )
        return conv


@dataclass(frozen=True)
class ClaimResult:
    ledger: IdempotencyLedger
    outbox_job: OutboxJob | None
    created: bool


class ActionPersistenceService:
    """TX1/TX2 idempotent action ledger and shipment-level concurrency guard."""

    def __init__(self, session: AsyncSession, crypto: CryptoService) -> None:
        self.session = session
        self.crypto = crypto
        self.tenants = TenantRepository(session)
        self.shipments = ShipmentRepository(session)
        self.ledger = ActionLedgerRepository(session)
        self.timeline = TimelineService(session)

    async def claim_action_tx1(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        action: str,
        payload: dict[str, Any],
        intent_version: int = 1,
        lease_owner: str = "inline",
        lease_seconds: int = 45,
        actor: str = "ai_agent",
    ) -> ClaimResult:
        """Atomically lock shipment, persist idempotency key + outbox job, release on commit."""
        if action not in ACTION_ENDPOINTS:
            raise ValueError(f"Unsupported action: {action}")

        tenant = await self.tenants.get_by_id(tenant_id)
        if tenant is None:
            raise NotFoundError("Tenant not found")

        shipment = await self.shipments.get_for_update(tenant_id, shipment_id)
        if shipment is None:
            raise NotFoundError("Shipment not found in tenant scope")

        # Hard opt-out lock (mirrors live TMS 409 OPTED_OUT behavior locally)
        if action == "rto" and (shipment.opted_out or shipment.opt_out_requested_at is not None):
            raise OptedOutError("Customer opted out; RTO mutation blocked")

        if action == "opt_out" and shipment.opt_out_requested_at is None:
            shipment.opt_out_requested_at = datetime.now(UTC)

        tenant_short = self.crypto.tenant_short_id(tenant.tenant_key_hash)
        idem_key, payload_hash = build_idempotency_key(
            tenant_short=tenant_short,
            awb=shipment.awb,
            action=action,
            intent_version=intent_version,
            payload=payload,
        )

        # Safe replay check: identical key + identical hash returns existing ledger entry
        existing = await self.ledger.get_ledger(tenant_id, idem_key)
        if existing is not None:
            if existing.payload_hash != payload_hash:
                raise IdempotencyConflictError("Idempotency key reused with different payload")
            return ClaimResult(ledger=existing, outbox_job=None, created=False)

        # Prevent concurrent conflicting writes on the same shipment
        active_job = await self.ledger.get_active_write_job(tenant_id, shipment_id)
        if active_job is not None:
            raise ConcurrentActionConflictError(
                f"Shipment {shipment.awb} already has an active TMS write job"
            )

        endpoint = ACTION_ENDPOINTS[action].format(awb=shipment.awb)
        try:
            async with self.session.begin_nested():
                entry = await self.ledger.create_ledger(
                    idempotency_key=idem_key,
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    awb=shipment.awb,
                    action=action,
                    endpoint=endpoint,
                    payload_hash=payload_hash,
                    payload_encrypted=self.crypto.encrypt_json(payload),
                )
                job = await self.ledger.create_outbox_job(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    idempotency_key=idem_key,
                    job_type="TMS_WRITE",
                    status="ATTEMPTING",
                    locked_by=lease_owner,
                    locked_until=datetime.now(UTC) + timedelta(seconds=lease_seconds),
                )
        except IntegrityError as exc:
            raise ConcurrentActionConflictError(
                f"Concurrent mutation conflict on shipment {shipment.awb}"
            ) from exc

        await self.timeline.record(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            conversation_id=conversation_id,
            awb=shipment.awb,
            event_type="WRITEBACK_ATTEMPTED",
            source="system",
            actor=actor,
            detail=f"Claimed action={action} v{intent_version}",
            metadata={"action": action, "idempotency_key": idem_key, "endpoint": endpoint},
        )
        return ClaimResult(ledger=entry, outbox_job=job, created=True)

    async def finalize_action_tx2(
        self,
        *,
        tenant_id: uuid.UUID,
        idempotency_key: str,
        ledger_status: str,
        outbox_status: str,
        http_status: int | None = None,
        error_code: str | None = None,
        sanitized_response: dict[str, Any] | None = None,
        timeline_event_type: str = "WRITEBACK_SUCCEEDED",
        detail: str = "Action finalized",
    ) -> IdempotencyLedger:
        entry = await self.ledger.get_ledger(tenant_id, idempotency_key)
        if entry is None:
            raise NotFoundError("Idempotency entry not found in tenant scope")

        shipment = await self.shipments.get_for_update(tenant_id, entry.shipment_id)
        assert shipment is not None

        entry.status = ledger_status
        entry.attempts += 1
        entry.last_http_status = http_status
        entry.last_error_code = error_code
        if sanitized_response is not None:
            entry.tms_response_sanitized = sanitized_response
        if ledger_status == "RECONCILED_SUCCEEDED":
            entry.reconciled_at = datetime.now(UTC)

        active_job = await self.ledger.get_active_write_job(tenant_id, entry.shipment_id)
        if active_job is not None and active_job.idempotency_key == idempotency_key:
            active_job.status = outbox_status
            active_job.attempts += 1
            active_job.locked_by = None
            active_job.locked_until = None
            active_job.last_error = error_code

        await self.session.flush()
        await self.timeline.record(
            tenant_id=tenant_id,
            shipment_id=entry.shipment_id,
            conversation_id=entry.conversation_id,
            awb=entry.awb,
            event_type=timeline_event_type,
            source="tms" if ledger_status in ("SUCCEEDED", "RECONCILED_SUCCEEDED") else "system",
            actor="tms_sync",
            detail=detail,
            metadata={
                "action": entry.action,
                "idempotency_key": idempotency_key,
                "status": ledger_status,
                "http_status": http_status,
                "error_code": error_code,
            },
        )
        return entry
