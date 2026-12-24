"""SQLAlchemy 2.x declarative models matching docs/database_schema.md."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CHAR,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base metadata class for all ORM tables."""


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    tenant_key_hash: Mapped[str] = mapped_column(CHAR(64), unique=True, nullable=False)
    tms_api_key_encrypted: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    last_poll_page: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("source IN ('pilot', 'eval', 'ops')", name="ck_tenants_source"),
        CheckConstraint("last_poll_page >= 1", name="ck_tenants_last_poll_page"),
    )

    shipments: Mapped[list["Shipment"]] = relationship(back_populates="tenant")


class BrandConfig(Base):
    __tablename__ = "brand_configs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    brand_name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    tone: Mapped[str] = mapped_column(Text, nullable=False)
    allowed_actions: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    languages: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    default_language: Mapped[str] = mapped_column(Text, nullable=False)
    max_reminders: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="1")
    ops_contact_label: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "tone IN ('friendly_casual', 'warm_trustworthy', 'crisp_modern')",
            name="ck_brand_configs_tone",
        ),
        CheckConstraint(
            "default_language IN ('en', 'hinglish', 'hi', 'ta')",
            name="ck_brand_configs_default_language",
        ),
        CheckConstraint("max_reminders BETWEEN 0 AND 1", name="ck_brand_configs_max_reminders"),
    )


class Shipment(Base):
    __tablename__ = "shipments"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    awb: Mapped[str] = mapped_column(Text, nullable=False)
    brand_name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="NDR")
    payment_mode: Mapped[str] = mapped_column(Text, nullable=False, server_default="COD")
    payment_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    cod_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    customer_name_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    customer_phone_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    customer_phone_last4: Mapped[str | None] = mapped_column(CHAR(4), nullable=True)
    address_line1_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    address_landmark_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    city: Mapped[str | None] = mapped_column(Text, nullable=True)
    pincode: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_attempt_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_attempt_slot: Mapped[str | None] = mapped_column(Text, nullable=True)
    opted_out: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    opt_out_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempt_no: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    preferred_language: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "awb", name="uq_shipments_tenant_awb"),
        CheckConstraint(
            "status IN ('NDR', 'REATTEMPT_SCHEDULED', 'RTO_CONFIRMED', 'UNKNOWN')",
            name="ck_shipments_status",
        ),
        CheckConstraint(
            "payment_mode IN ('COD', 'PREPAID_PENDING', 'PREPAID')",
            name="ck_shipments_payment_mode",
        ),
        CheckConstraint(
            "next_attempt_slot IS NULL OR next_attempt_slot IN ('morning', 'afternoon', 'evening')",
            name="ck_shipments_next_attempt_slot",
        ),
        CheckConstraint(
            "preferred_language IS NULL OR preferred_language IN ('en', 'hinglish', 'hi', 'ta')",
            name="ck_shipments_preferred_language",
        ),
        CheckConstraint("cod_amount IS NULL OR cod_amount >= 0", name="ck_shipments_cod_amount"),
        Index("ix_shipments_tenant_status", "tenant_id", "status"),
        Index("ix_shipments_tenant_opted_out", "tenant_id", "opted_out"),
    )

    tenant: Mapped[Tenant] = relationship(back_populates="shipments")
    ndr_events: Mapped[list["NDREvent"]] = relationship(back_populates="shipment")
    conversations: Mapped[list["Conversation"]] = relationship(back_populates="shipment")


class NDREvent(Base):
    __tablename__ = "ndr_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipments.id", ondelete="CASCADE"), nullable=False
    )
    ndr_id: Mapped[str] = mapped_column(Text, nullable=False)
    awb: Mapped[str] = mapped_column(Text, nullable=False)
    reason_code: Mapped[str] = mapped_column(Text, nullable=False)
    courier_remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt_no: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    tms_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="open")
    ingest_source: Mapped[str] = mapped_column(Text, nullable=False)
    items_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    raw_payload_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "ndr_id", name="uq_ndr_events_tenant_ndr_id"),
        CheckConstraint(
            "reason_code IN ('CUSTOMER_NOT_REACHABLE', 'ADDRESS_ISSUE', "
            "'FUTURE_DELIVERY_REQUESTED', 'CUSTOMER_REFUSED', 'COD_NOT_READY')",
            name="ck_ndr_events_reason_code",
        ),
        CheckConstraint("tms_status IN ('open', 'closed')", name="ck_ndr_events_tms_status"),
        CheckConstraint(
            "ingest_source IN ('poll', 'webhook', 'eval')", name="ck_ndr_events_ingest_source"
        ),
        CheckConstraint("attempt_no >= 1", name="ck_ndr_events_attempt_no"),
        Index(
            "ix_ndr_events_tenant_awb_attempted",
            "tenant_id",
            "awb",
            text("attempted_at DESC"),
        ),
    )

    shipment: Mapped[Shipment] = relationship(back_populates="ndr_events")


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipments.id", ondelete="CASCADE"), nullable=False
    )
    ndr_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ndr_events.id", ondelete="CASCADE"), nullable=False
    )
    awb: Mapped[str] = mapped_column(Text, nullable=False)
    brand_name: Mapped[str] = mapped_column(Text, nullable=False)
    reason_code: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default="NEW")
    previous_state: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str] = mapped_column(Text, nullable=False, server_default="en")
    pending_action: Mapped[str | None] = mapped_column(Text, nullable=True)
    pending_payload_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    pending_summary_masked: Mapped[str | None] = mapped_column(Text, nullable=True)
    intent_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    reminder_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    next_reminder_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    human_takeover: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    assigned_operator: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False, server_default="0")
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False, server_default="0")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "source IN ('eval', 'web', 'poll', 'webhook', 'voice_sim')",
            name="ck_conversations_source",
        ),
        CheckConstraint(
            "state IN ('NEW', 'GREETING_SENT', 'COLLECTING', 'AWAITING_PINCODE_FIX', "
            "'AWAITING_CONFIRMATION', 'WRITING_BACK', 'RESOLVED', 'REMINDER_SENT', "
            "'ESCALATED_NO_REPLY', 'NEEDS_OPS_RECONCILIATION', 'OPTED_OUT', "
            "'CLOSED_ABUSE', 'HUMAN_TAKEOVER')",
            name="ck_conversations_state",
        ),
        CheckConstraint(
            "language IN ('en', 'hinglish', 'hi', 'ta')",
            name="ck_conversations_language",
        ),
        CheckConstraint(
            "pending_action IS NULL OR pending_action IN "
            "('reattempt', 'address_update', 'prepaid', 'rto', 'opt_out')",
            name="ck_conversations_pending_action",
        ),
        CheckConstraint(
            "outcome IS NULL OR outcome IN "
            "('reattempt', 'address_update', 'prepaid', 'rto', 'opt_out', "
            "'close_politely', 'escalated_no_reply')",
            name="ck_conversations_outcome",
        ),
        CheckConstraint("reminder_count BETWEEN 0 AND 1", name="ck_conversations_reminder_count"),
        CheckConstraint("intent_version >= 1", name="ck_conversations_intent_version"),
        Index(
            "ix_conversations_tenant_state_updated",
            "tenant_id",
            "state",
            text("updated_at DESC"),
        ),
        Index("ix_conversations_tenant_awb", "tenant_id", "awb"),
        Index(
            "ix_conversations_next_reminder",
            "next_reminder_at",
            postgresql_where=text("next_reminder_at IS NOT NULL"),
        ),
        Index(
            "ix_conversations_filters",
            "tenant_id",
            "reason_code",
            "brand_name",
            "language",
        ),
    )

    shipment: Mapped[Shipment] = relationship(back_populates="conversations")
    messages: Mapped[list["Message"]] = relationship(back_populates="conversation")


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    turn_no: Mapped[int] = mapped_column(Integer, nullable=False)
    client_turn_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    channel: Mapped[str] = mapped_column(Text, nullable=False, server_default="chat")
    raw_text_encrypted: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    masked_text: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_pii_redacted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("conversation_id", "turn_no", name="uq_messages_conv_turn_no"),
        CheckConstraint(
            "role IN ('customer', 'agent', 'human', 'system')", name="ck_messages_role"
        ),
        CheckConstraint(
            "channel IN ('chat', 'eval', 'voice_sim')", name="ck_messages_channel"
        ),
        Index(
            "uq_messages_conv_client_turn",
            "conversation_id",
            "client_turn_id",
            unique=True,
            postgresql_where=text("client_turn_id IS NOT NULL"),
        ),
        Index("ix_messages_conv_created", "conversation_id", "created_at"),
    )

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class IdempotencyLedger(Base):
    __tablename__ = "idempotency_ledger"

    idempotency_key: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipments.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    awb: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    payload_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    payload_encrypted: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    tms_response_sanitized: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "action IN ('reattempt', 'address_update', 'prepaid', 'rto', 'opt_out')",
            name="ck_idempotency_action",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'ATTEMPTING', 'SUCCEEDED', 'RECONCILED_SUCCEEDED', "
            "'REJECTED', 'NEEDS_RECONCILIATION')",
            name="ck_idempotency_status",
        ),
        CheckConstraint("attempts >= 0", name="ck_idempotency_attempts"),
        Index(
            "ix_idempotency_tenant_awb_created",
            "tenant_id",
            "awb",
            text("created_at DESC"),
        ),
        Index(
            "ix_idempotency_active_status",
            "status",
            postgresql_where=text("status IN ('PENDING', 'ATTEMPTING', 'NEEDS_RECONCILIATION')"),
        ),
    )


class OutboxJob(Base):
    __tablename__ = "outbox_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipments.id", ondelete="CASCADE"), nullable=False
    )
    idempotency_key: Mapped[str | None] = mapped_column(
        Text, ForeignKey("idempotency_ledger.idempotency_key", ondelete="SET NULL"), nullable=True
    )
    job_type: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="QUEUED")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="5")
    locked_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "job_type IN ('TMS_WRITE', 'TMS_RECONCILE', 'SEND_REMINDER')",
            name="ck_outbox_job_type",
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'ATTEMPTING', 'DONE', 'REJECTED', 'FAILED_NEEDS_OPS')",
            name="ck_outbox_status",
        ),
        CheckConstraint("attempts >= 0 AND max_attempts >= 1", name="ck_outbox_attempts"),
        Index(
            "uq_active_tms_write_per_shipment",
            "tenant_id",
            "shipment_id",
            unique=True,
            postgresql_where=text(
                "job_type IN ('TMS_WRITE', 'TMS_RECONCILE') AND status IN ('QUEUED', 'ATTEMPTING')"
            ),
        ),
        Index(
            "ix_outbox_queued_next_run",
            "status",
            "next_run_at",
            postgresql_where=text("status = 'QUEUED'"),
        ),
    )


class TimelineEvent(Base):
    __tablename__ = "timeline_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipments.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    awb: Mapped[str] = mapped_column(Text, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    detail_masked: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    dedupe_key: Mapped[str | None] = mapped_column(Text, unique=True, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "source IN ('tms', 'agent', 'safety', 'ops', 'system')",
            name="ck_timeline_source",
        ),
        Index(
            "ix_timeline_tenant_awb_occurred",
            "tenant_id",
            "awb",
            text("occurred_at ASC"),
        ),
    )


class PincodeCache(Base):
    __tablename__ = "pincode_cache"

    pincode: Mapped[str] = mapped_column(Text, primary_key=True)
    valid: Mapped[bool] = mapped_column(Boolean, nullable=False)
    serviceable: Mapped[bool] = mapped_column(Boolean, nullable=False)
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LLMTrace(Base):
    __tablename__ = "llm_traces"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    stage: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_masked: Mapped[str] = mapped_column(Text, nullable=False)
    response_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False, server_default="0")
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False, server_default="0")
    guardrail_triggered: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("stage IN ('extract', 'compose')", name="ck_llm_traces_stage"),
        Index("ix_llm_traces_conv_created", "conversation_id", "created_at"),
    )


class WebhookReceipt(Base):
    __tablename__ = "webhook_receipts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dedupe_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    event_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    awb: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OpsAuditLog(Base):
    __tablename__ = "ops_audit_log"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    operator: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    target_awb: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("role IN ('operator', 'admin')", name="ck_ops_audit_role"),
        CheckConstraint(
            "action IN ('PII_REVEAL', 'TAKEOVER', 'MANUAL_WRITE', 'BRAND_EDIT')",
            name="ck_ops_audit_action",
        ),
    )
