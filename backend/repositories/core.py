"""Tenant-isolated repository methods for all core database tables."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import (
    BrandConfig,
    Conversation,
    IdempotencyLedger,
    Message,
    NDREvent,
    OutboxJob,
    Shipment,
    Tenant,
    TimelineEvent,
)


class TenantRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, tenant_id: uuid.UUID) -> Tenant | None:
        return await self.session.get(Tenant, tenant_id)

    async def get_by_key_hash(self, tenant_key_hash: str) -> Tenant | None:
        stmt = select(Tenant).where(Tenant.tenant_key_hash == tenant_key_hash)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def create(
        self,
        *,
        name: str,
        tenant_key_hash: str,
        tms_api_key_encrypted: bytes,
        source: str,
    ) -> Tenant:
        tenant = Tenant(
            name=name,
            tenant_key_hash=tenant_key_hash,
            tms_api_key_encrypted=tms_api_key_encrypted,
            source=source,
        )
        self.session.add(tenant)
        await self.session.flush()
        return tenant


class BrandConfigRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_all(self) -> list[BrandConfig]:
        stmt = select(BrandConfig).order_by(BrandConfig.brand_name.asc())
        return list((await self.session.execute(stmt)).scalars().all())

    async def get_by_name(self, brand_name: str) -> BrandConfig | None:
        stmt = select(BrandConfig).where(BrandConfig.brand_name == brand_name)
        return (await self.session.execute(stmt)).scalar_one_or_none()


class ShipmentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_awb(self, tenant_id: uuid.UUID, awb: str) -> Shipment | None:
        stmt = select(Shipment).where(Shipment.tenant_id == tenant_id, Shipment.awb == awb)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_by_id(self, tenant_id: uuid.UUID, shipment_id: uuid.UUID) -> Shipment | None:
        stmt = select(Shipment).where(
            Shipment.tenant_id == tenant_id, Shipment.id == shipment_id
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_for_update(
        self, tenant_id: uuid.UUID, shipment_id: uuid.UUID
    ) -> Shipment | None:
        """Acquire a PostgreSQL row-level FOR UPDATE lock scoped strictly to tenant_id."""
        stmt = (
            select(Shipment)
            .where(Shipment.tenant_id == tenant_id, Shipment.id == shipment_id)
            .with_for_update()
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def upsert(
        self,
        *,
        tenant_id: uuid.UUID,
        awb: str,
        brand_name: str,
        defaults: dict[str, Any] | None = None,
    ) -> Shipment:
        existing = await self.get_by_awb(tenant_id, awb)
        if existing is not None:
            for key, val in (defaults or {}).items():
                setattr(existing, key, val)
            existing.version += 1
            await self.session.flush()
            return existing

        shipment = Shipment(
            tenant_id=tenant_id,
            awb=awb,
            brand_name=brand_name,
            **(defaults or {}),
        )
        self.session.add(shipment)
        await self.session.flush()
        return shipment


class NDREventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_ndr_id(self, tenant_id: uuid.UUID, ndr_id: str) -> NDREvent | None:
        stmt = select(NDREvent).where(
            NDREvent.tenant_id == tenant_id, NDREvent.ndr_id == ndr_id
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def insert_if_absent(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        ndr_id: str,
        awb: str,
        reason_code: str,
        attempt_no: int,
        attempted_at: datetime,
        ingest_source: str,
        courier_remark: str | None = None,
        tms_status: str = "open",
        items_json: list[dict[str, Any]] | None = None,
        raw_payload_encrypted: bytes | None = None,
    ) -> tuple[NDREvent, bool]:
        """Insert NDR event idempotently per (tenant_id, ndr_id). Returns (row, created)."""
        stmt = (
            pg_insert(NDREvent)
            .values(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                shipment_id=shipment_id,
                ndr_id=ndr_id,
                awb=awb,
                reason_code=reason_code,
                courier_remark=courier_remark,
                attempt_no=attempt_no,
                attempted_at=attempted_at,
                tms_status=tms_status,
                ingest_source=ingest_source,
                items_json=items_json or [],
                raw_payload_encrypted=raw_payload_encrypted,
            )
            .on_conflict_do_nothing(constraint="uq_ndr_events_tenant_ndr_id")
            .returning(NDREvent.id)
        )
        inserted_id = (await self.session.execute(stmt)).scalar_one_or_none()
        row = await self.get_by_ndr_id(tenant_id, ndr_id)
        assert row is not None
        return row, inserted_id is not None


class ConversationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        ndr_event_id: uuid.UUID,
        awb: str,
        brand_name: str,
        reason_code: str,
        source: str,
        language: str = "en",
        state: str = "NEW",
    ) -> Conversation:
        conv = Conversation(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            ndr_event_id=ndr_event_id,
            awb=awb,
            brand_name=brand_name,
            reason_code=reason_code,
            source=source,
            language=language,
            state=state,
        )
        self.session.add(conv)
        await self.session.flush()
        return conv

    async def get_by_id(
        self, tenant_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Conversation | None:
        """Strictly tenant-scoped lookup prevents cross-tenant conversation ID swaps."""
        stmt = select(Conversation).where(
            Conversation.tenant_id == tenant_id,
            Conversation.id == conversation_id,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_by_tenant(
        self,
        tenant_id: uuid.UUID,
        *,
        state: str | None = None,
        reason_code: str | None = None,
        brand_name: str | None = None,
        awb_query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Conversation]:
        stmt = select(Conversation).where(Conversation.tenant_id == tenant_id)
        if state:
            stmt = stmt.where(Conversation.state == state)
        if reason_code:
            stmt = stmt.where(Conversation.reason_code == reason_code)
        if brand_name:
            stmt = stmt.where(Conversation.brand_name == brand_name)
        if awb_query:
            stmt = stmt.where(Conversation.awb.ilike(f"%{awb_query}%"))
        stmt = stmt.order_by(Conversation.updated_at.desc()).limit(limit).offset(offset)
        return list((await self.session.execute(stmt)).scalars().all())


class MessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def next_turn_no(self, conversation_id: uuid.UUID) -> int:
        stmt = select(func.coalesce(func.max(Message.turn_no), 0)).where(
            Message.conversation_id == conversation_id
        )
        current = (await self.session.execute(stmt)).scalar_one()
        return int(current) + 1

    async def get_by_client_turn_id(
        self, conversation_id: uuid.UUID, client_turn_id: str
    ) -> Message | None:
        stmt = select(Message).where(
            Message.conversation_id == conversation_id,
            Message.client_turn_id == client_turn_id,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def add(
        self,
        *,
        conversation_id: uuid.UUID,
        turn_no: int,
        role: str,
        raw_text_encrypted: bytes,
        masked_text: str,
        channel: str = "chat",
        language: str | None = None,
        client_turn_id: str | None = None,
    ) -> Message:
        msg = Message(
            conversation_id=conversation_id,
            turn_no=turn_no,
            client_turn_id=client_turn_id,
            role=role,
            channel=channel,
            raw_text_encrypted=raw_text_encrypted,
            masked_text=masked_text,
            language=language,
            is_pii_redacted=True,
        )
        self.session.add(msg)
        await self.session.flush()
        return msg

    async def list_for_conversation(self, conversation_id: uuid.UUID) -> list[Message]:
        stmt = (
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.turn_no.asc())
        )
        return list((await self.session.execute(stmt)).scalars().all())


class TimelineRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def append_event(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        awb: str,
        event_type: str,
        source: str,
        actor: str,
        detail_masked: str,
        metadata_json: dict[str, Any] | None = None,
        conversation_id: uuid.UUID | None = None,
        dedupe_key: str | None = None,
        occurred_at: datetime | None = None,
    ) -> TimelineEvent | None:
        """Append timeline event idempotently when dedupe_key is provided."""
        ts = occurred_at or datetime.now(UTC)
        if dedupe_key is not None:
            stmt = (
                pg_insert(TimelineEvent)
                .values(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    awb=awb,
                    event_type=event_type,
                    source=source,
                    actor=actor,
                    detail_masked=detail_masked,
                    metadata_json=metadata_json or {},
                    dedupe_key=dedupe_key,
                    occurred_at=ts,
                )
                .on_conflict_do_nothing(index_elements=["dedupe_key"])
                .returning(TimelineEvent.id)
            )
            inserted_id = (await self.session.execute(stmt)).scalar_one_or_none()
            if inserted_id is None:
                return None
            return await self.session.get(TimelineEvent, inserted_id)

        event = TimelineEvent(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            conversation_id=conversation_id,
            awb=awb,
            event_type=event_type,
            source=source,
            actor=actor,
            detail_masked=detail_masked,
            metadata_json=metadata_json or {},
            occurred_at=ts,
        )
        self.session.add(event)
        await self.session.flush()
        return event

    async def list_by_awb(self, tenant_id: uuid.UUID, awb: str) -> list[TimelineEvent]:
        stmt = (
            select(TimelineEvent)
            .where(TimelineEvent.tenant_id == tenant_id, TimelineEvent.awb == awb)
            .order_by(TimelineEvent.occurred_at.asc())
        )
        return list((await self.session.execute(stmt)).scalars().all())


class ActionLedgerRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_ledger(
        self, tenant_id: uuid.UUID, idempotency_key: str
    ) -> IdempotencyLedger | None:
        stmt = select(IdempotencyLedger).where(
            IdempotencyLedger.tenant_id == tenant_id,
            IdempotencyLedger.idempotency_key == idempotency_key,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_ledger_any_tenant(self, idempotency_key: str) -> IdempotencyLedger | None:
        return await self.session.get(IdempotencyLedger, idempotency_key)

    async def create_ledger(
        self,
        *,
        idempotency_key: str,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        awb: str,
        action: str,
        endpoint: str,
        payload_hash: str,
        payload_encrypted: bytes,
    ) -> IdempotencyLedger:
        entry = IdempotencyLedger(
            idempotency_key=idempotency_key,
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            conversation_id=conversation_id,
            awb=awb,
            action=action,
            endpoint=endpoint,
            payload_hash=payload_hash,
            payload_encrypted=payload_encrypted,
            status="PENDING",
            attempts=0,
        )
        self.session.add(entry)
        await self.session.flush()
        return entry

    async def create_outbox_job(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        idempotency_key: str | None,
        job_type: str,
        status: str = "QUEUED",
        locked_by: str | None = None,
        locked_until: datetime | None = None,
        max_attempts: int = 5,
    ) -> OutboxJob:
        job = OutboxJob(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            idempotency_key=idempotency_key,
            job_type=job_type,
            status=status,
            locked_by=locked_by,
            locked_until=locked_until,
            max_attempts=max_attempts,
        )
        self.session.add(job)
        await self.session.flush()
        return job

    async def get_active_write_job(
        self, tenant_id: uuid.UUID, shipment_id: uuid.UUID
    ) -> OutboxJob | None:
        stmt = select(OutboxJob).where(
            OutboxJob.tenant_id == tenant_id,
            OutboxJob.shipment_id == shipment_id,
            OutboxJob.job_type.in_(("TMS_WRITE", "TMS_RECONCILE")),
            OutboxJob.status.in_(("QUEUED", "ATTEMPTING")),
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()
