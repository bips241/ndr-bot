"""Initial PostgreSQL 16 schema matching docs/database_schema.md.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("tenant_key_hash", sa.CHAR(length=64), nullable=False, unique=True),
        sa.Column("tms_api_key_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("last_poll_page", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("source IN ('pilot', 'eval', 'ops')", name="ck_tenants_source"),
        sa.CheckConstraint("last_poll_page >= 1", name="ck_tenants_last_poll_page"),
    )

    op.create_table(
        "brand_configs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("brand_name", sa.Text(), nullable=False, unique=True),
        sa.Column("tone", sa.Text(), nullable=False),
        sa.Column("allowed_actions", postgresql.JSONB(), nullable=False),
        sa.Column("languages", postgresql.JSONB(), nullable=False),
        sa.Column("default_language", sa.Text(), nullable=False),
        sa.Column("max_reminders", sa.SmallInteger(), nullable=False, server_default="1"),
        sa.Column("ops_contact_label", sa.Text(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "tone IN ('friendly_casual', 'warm_trustworthy', 'crisp_modern')",
            name="ck_brand_configs_tone",
        ),
        sa.CheckConstraint(
            "default_language IN ('en', 'hinglish', 'hi', 'ta')",
            name="ck_brand_configs_default_language",
        ),
        sa.CheckConstraint("max_reminders BETWEEN 0 AND 1", name="ck_brand_configs_max_reminders"),
    )

    op.create_table(
        "shipments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("awb", sa.Text(), nullable=False),
        sa.Column("brand_name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="NDR"),
        sa.Column("payment_mode", sa.Text(), nullable=False, server_default="COD"),
        sa.Column("payment_link", sa.Text(), nullable=True),
        sa.Column("cod_amount", sa.Integer(), nullable=True),
        sa.Column("customer_name_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column("customer_phone_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column("customer_phone_last4", sa.CHAR(length=4), nullable=True),
        sa.Column("address_line1_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column("address_landmark_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column("city", sa.Text(), nullable=True),
        sa.Column("pincode", sa.Text(), nullable=True),
        sa.Column("next_attempt_date", sa.Date(), nullable=True),
        sa.Column("next_attempt_slot", sa.Text(), nullable=True),
        sa.Column("opted_out", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("opt_out_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_no", sa.SmallInteger(), nullable=True),
        sa.Column("preferred_language", sa.Text(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("tenant_id", "awb", name="uq_shipments_tenant_awb"),
        sa.CheckConstraint(
            "status IN ('NDR', 'REATTEMPT_SCHEDULED', 'RTO_CONFIRMED', 'UNKNOWN')",
            name="ck_shipments_status",
        ),
        sa.CheckConstraint(
            "payment_mode IN ('COD', 'PREPAID_PENDING', 'PREPAID')",
            name="ck_shipments_payment_mode",
        ),
        sa.CheckConstraint(
            "next_attempt_slot IS NULL OR next_attempt_slot IN ('morning', 'afternoon', 'evening')",
            name="ck_shipments_next_attempt_slot",
        ),
        sa.CheckConstraint(
            "preferred_language IS NULL OR preferred_language IN ('en', 'hinglish', 'hi', 'ta')",
            name="ck_shipments_preferred_language",
        ),
        sa.CheckConstraint("cod_amount IS NULL OR cod_amount >= 0", name="ck_shipments_cod_amount"),
    )
    op.create_index("ix_shipments_tenant_status", "shipments", ["tenant_id", "status"])
    op.create_index("ix_shipments_tenant_opted_out", "shipments", ["tenant_id", "opted_out"])

    op.create_table(
        "ndr_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "shipment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("shipments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("ndr_id", sa.Text(), nullable=False),
        sa.Column("awb", sa.Text(), nullable=False),
        sa.Column("reason_code", sa.Text(), nullable=False),
        sa.Column("courier_remark", sa.Text(), nullable=True),
        sa.Column("attempt_no", sa.SmallInteger(), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tms_status", sa.Text(), nullable=False, server_default="open"),
        sa.Column("ingest_source", sa.Text(), nullable=False),
        sa.Column(
            "items_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("raw_payload_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("tenant_id", "ndr_id", name="uq_ndr_events_tenant_ndr_id"),
        sa.CheckConstraint(
            "reason_code IN ('CUSTOMER_NOT_REACHABLE', 'ADDRESS_ISSUE', "
            "'FUTURE_DELIVERY_REQUESTED', 'CUSTOMER_REFUSED', 'COD_NOT_READY')",
            name="ck_ndr_events_reason_code",
        ),
        sa.CheckConstraint("tms_status IN ('open', 'closed')", name="ck_ndr_events_tms_status"),
        sa.CheckConstraint(
            "ingest_source IN ('poll', 'webhook', 'eval')", name="ck_ndr_events_ingest_source"
        ),
        sa.CheckConstraint("attempt_no >= 1", name="ck_ndr_events_attempt_no"),
    )
    op.create_index(
        "ix_ndr_events_tenant_awb_attempted",
        "ndr_events",
        ["tenant_id", "awb", sa.text("attempted_at DESC")],
    )

    op.create_table(
        "conversations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "shipment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("shipments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ndr_event_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ndr_events.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("awb", sa.Text(), nullable=False),
        sa.Column("brand_name", sa.Text(), nullable=False),
        sa.Column("reason_code", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="NEW"),
        sa.Column("previous_state", sa.Text(), nullable=True),
        sa.Column("language", sa.Text(), nullable=False, server_default="en"),
        sa.Column("pending_action", sa.Text(), nullable=True),
        sa.Column("pending_payload_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column("pending_summary_masked", sa.Text(), nullable=True),
        sa.Column("intent_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("reminder_count", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("next_reminder_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("human_takeover", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("assigned_operator", sa.Text(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(10, 4), nullable=False, server_default="0"),
        sa.Column("cost_inr", sa.Numeric(10, 4), nullable=False, server_default="0"),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "source IN ('eval', 'web', 'poll', 'webhook', 'voice_sim')",
            name="ck_conversations_source",
        ),
        sa.CheckConstraint(
            "state IN ('NEW', 'GREETING_SENT', 'COLLECTING', 'AWAITING_PINCODE_FIX', "
            "'AWAITING_CONFIRMATION', 'WRITING_BACK', 'RESOLVED', 'REMINDER_SENT', "
            "'ESCALATED_NO_REPLY', 'NEEDS_OPS_RECONCILIATION', 'OPTED_OUT', "
            "'CLOSED_ABUSE', 'HUMAN_TAKEOVER')",
            name="ck_conversations_state",
        ),
        sa.CheckConstraint(
            "language IN ('en', 'hinglish', 'hi', 'ta')", name="ck_conversations_language"
        ),
        sa.CheckConstraint(
            "pending_action IS NULL OR pending_action IN "
            "('reattempt', 'address_update', 'prepaid', 'rto', 'opt_out')",
            name="ck_conversations_pending_action",
        ),
        sa.CheckConstraint(
            "outcome IS NULL OR outcome IN "
            "('reattempt', 'address_update', 'prepaid', 'rto', 'opt_out', "
            "'close_politely', 'escalated_no_reply')",
            name="ck_conversations_outcome",
        ),
        sa.CheckConstraint(
            "reminder_count BETWEEN 0 AND 1", name="ck_conversations_reminder_count"
        ),
        sa.CheckConstraint("intent_version >= 1", name="ck_conversations_intent_version"),
    )
    op.create_index(
        "ix_conversations_tenant_state_updated",
        "conversations",
        ["tenant_id", "state", sa.text("updated_at DESC")],
    )
    op.create_index("ix_conversations_tenant_awb", "conversations", ["tenant_id", "awb"])
    op.create_index(
        "ix_conversations_next_reminder",
        "conversations",
        ["next_reminder_at"],
        postgresql_where=sa.text("next_reminder_at IS NOT NULL"),
    )
    op.create_index(
        "ix_conversations_filters",
        "conversations",
        ["tenant_id", "reason_code", "brand_name", "language"],
    )

    op.create_table(
        "messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("turn_no", sa.Integer(), nullable=False),
        sa.Column("client_turn_id", sa.Text(), nullable=True),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("channel", sa.Text(), nullable=False, server_default="chat"),
        sa.Column("raw_text_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("masked_text", sa.Text(), nullable=False),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("is_pii_redacted", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("conversation_id", "turn_no", name="uq_messages_conv_turn_no"),
        sa.CheckConstraint(
            "role IN ('customer', 'agent', 'human', 'system')", name="ck_messages_role"
        ),
        sa.CheckConstraint(
            "channel IN ('chat', 'eval', 'voice_sim')", name="ck_messages_channel"
        ),
    )
    op.create_index(
        "uq_messages_conv_client_turn",
        "messages",
        ["conversation_id", "client_turn_id"],
        unique=True,
        postgresql_where=sa.text("client_turn_id IS NOT NULL"),
    )
    op.create_index("ix_messages_conv_created", "messages", ["conversation_id", "created_at"])

    op.create_table(
        "idempotency_ledger",
        sa.Column("idempotency_key", sa.Text(), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "shipment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("shipments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("conversations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("awb", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("payload_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("payload_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="PENDING"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_http_status", sa.Integer(), nullable=True),
        sa.Column("last_error_code", sa.Text(), nullable=True),
        sa.Column("tms_response_sanitized", postgresql.JSONB(), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "action IN ('reattempt', 'address_update', 'prepaid', 'rto', 'opt_out')",
            name="ck_idempotency_action",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'ATTEMPTING', 'SUCCEEDED', 'RECONCILED_SUCCEEDED', "
            "'REJECTED', 'NEEDS_RECONCILIATION')",
            name="ck_idempotency_status",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_idempotency_attempts"),
    )
    op.create_index(
        "ix_idempotency_tenant_awb_created",
        "idempotency_ledger",
        ["tenant_id", "awb", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_idempotency_active_status",
        "idempotency_ledger",
        ["status"],
        postgresql_where=sa.text("status IN ('PENDING', 'ATTEMPTING', 'NEEDS_RECONCILIATION')"),
    )

    op.create_table(
        "outbox_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "shipment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("shipments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "idempotency_key",
            sa.Text(),
            sa.ForeignKey("idempotency_ledger.idempotency_key", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("job_type", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="QUEUED"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("locked_by", sa.Text(), nullable=True),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "next_run_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "job_type IN ('TMS_WRITE', 'TMS_RECONCILE', 'SEND_REMINDER')",
            name="ck_outbox_job_type",
        ),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'ATTEMPTING', 'DONE', 'REJECTED', 'FAILED_NEEDS_OPS')",
            name="ck_outbox_status",
        ),
        sa.CheckConstraint("attempts >= 0 AND max_attempts >= 1", name="ck_outbox_attempts"),
    )
    op.create_index(
        "uq_active_tms_write_per_shipment",
        "outbox_jobs",
        ["tenant_id", "shipment_id"],
        unique=True,
        postgresql_where=sa.text(
            "job_type IN ('TMS_WRITE', 'TMS_RECONCILE') AND status IN ('QUEUED', 'ATTEMPTING')"
        ),
    )
    op.create_index(
        "ix_outbox_queued_next_run",
        "outbox_jobs",
        ["status", "next_run_at"],
        postgresql_where=sa.text("status = 'QUEUED'"),
    )

    op.create_table(
        "timeline_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "shipment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("shipments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("conversations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("awb", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("detail_masked", sa.Text(), nullable=False),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("dedupe_key", sa.Text(), nullable=True, unique=True),
        sa.Column(
            "occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "source IN ('tms', 'agent', 'safety', 'ops', 'system')",
            name="ck_timeline_source",
        ),
    )
    op.create_index(
        "ix_timeline_tenant_awb_occurred",
        "timeline_events",
        ["tenant_id", "awb", sa.text("occurred_at ASC")],
    )

    op.create_table(
        "pincode_cache",
        sa.Column("pincode", sa.Text(), primary_key=True),
        sa.Column("valid", sa.Boolean(), nullable=False),
        sa.Column("serviceable", sa.Boolean(), nullable=False),
        sa.Column(
            "checked_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "llm_traces",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_masked", sa.Text(), nullable=False),
        sa.Column("response_json", postgresql.JSONB(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Numeric(10, 4), nullable=False, server_default="0"),
        sa.Column("cost_inr", sa.Numeric(10, 4), nullable=False, server_default="0"),
        sa.Column("guardrail_triggered", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("stage IN ('extract', 'compose')", name="ck_llm_traces_stage"),
    )
    op.create_index("ix_llm_traces_conv_created", "llm_traces", ["conversation_id", "created_at"])

    op.create_table(
        "webhook_receipts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("dedupe_key", sa.Text(), nullable=False, unique=True),
        sa.Column("event_type", sa.Text(), nullable=True),
        sa.Column("awb", sa.Text(), nullable=True),
        sa.Column(
            "received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "ops_audit_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("operator", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("target_awb", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("role IN ('operator', 'admin')", name="ck_ops_audit_role"),
        sa.CheckConstraint(
            "action IN ('PII_REVEAL', 'TAKEOVER', 'MANUAL_WRITE', 'BRAND_EDIT')",
            name="ck_ops_audit_action",
        ),
    )


def downgrade() -> None:
    for table in (
        "ops_audit_log",
        "webhook_receipts",
        "llm_traces",
        "pincode_cache",
        "timeline_events",
        "outbox_jobs",
        "idempotency_ledger",
        "messages",
        "conversations",
        "ndr_events",
        "shipments",
        "brand_configs",
        "tenants",
    ):
        op.drop_table(table)
