"""Role-authenticated Operations Console API (/api/ops/*) matching docs/api_contracts.md §3."""

import statistics
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import Settings
from backend.db.models import (
    BrandConfig,
    Conversation,
    IdempotencyLedger,
    LLMTrace,
    Message,
    OpsAuditLog,
    Shipment,
)
from backend.exceptions import (
    ConcurrentActionConflictError,
    NotFoundError,
    OptedOutError,
)
from backend.repositories.core import BrandConfigRepository, MessageRepository, TimelineRepository
from backend.security.crypto import CryptoService
from backend.services.core import ConversationStateService, TimelineService
from backend.tms.executor import ActionExecutor
from backend.tms.ingestion import NDRIngestionService

router = APIRouter(prefix="/api/ops", tags=["ops"])


@dataclass(frozen=True)
class OpsPrincipal:
    role: Literal["operator", "admin"]


def _get_principal(request: Request) -> OpsPrincipal:
    cfg: Settings = request.app.state.settings
    crypto: CryptoService = request.app.state.crypto
    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing_bearer_token")
    token = auth[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="empty_bearer_token")
    if crypto.constant_time_equals(token, cfg.ops_admin_key.get_secret_value()):
        return OpsPrincipal(role="admin")
    if crypto.constant_time_equals(token, cfg.ops_api_key.get_secret_value()):
        return OpsPrincipal(role="operator")
    raise HTTPException(status_code=401, detail="invalid_ops_token")


def _require_admin(principal: OpsPrincipal = Depends(_get_principal)) -> OpsPrincipal:
    if principal.role != "admin":
        raise HTTPException(status_code=403, detail="admin_role_required")
    return principal


def _parse_conv_uuid(raw: str) -> uuid.UUID:
    cleaned = raw.removeprefix("conv_")
    try:
        return uuid.UUID(cleaned)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="conversation_not_found") from exc


def _mask_phone_last4(last4: str | None) -> str | None:
    return f"******{last4}" if last4 else None


class TakeoverRequest(BaseModel):
    active: bool
    operator: str = Field(min_length=1, max_length=100)


class OperatorMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    operator: str = Field(min_length=1, max_length=100)


class RevealPIIRequest(BaseModel):
    operator: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=3, max_length=500)


class ManualActionRequest(BaseModel):
    action: Literal["reattempt", "address_update", "prepaid", "rto", "opt_out"]
    payload: dict[str, Any] = Field(default_factory=dict)
    operator: str = Field(min_length=1, max_length=100)


class VoiceCallStartRequest(BaseModel):
    operator: str = Field(default="operator", min_length=1, max_length=100)


class VoiceCallTurnRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    operator: str = Field(default="operator", min_length=1, max_length=100)


class VoiceCallEndRequest(BaseModel):
    operator: str = Field(default="operator", min_length=1, max_length=100)
    reason: str = Field(default="completed", min_length=1, max_length=100)
    reason: str = Field(min_length=2, max_length=500)


class BrandUpdateRequest(BaseModel):
    tone: Literal["friendly_casual", "warm_trustworthy", "crisp_modern"]
    allowed_actions: list[Literal["reattempt", "address_update", "prepaid", "rto"]]
    languages: list[Literal["en", "hinglish", "hi", "ta"]]
    default_language: Literal["en", "hinglish", "hi", "ta"]
    max_reminders: int = Field(ge=0, le=1)
    ops_contact_label: str = Field(min_length=2, max_length=200)
    operator: str = Field(min_length=1, max_length=100)


@router.get("/metrics")
async def get_metrics(
    request: Request,
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    factory = request.app.state.session_factory
    async with factory() as s:
        convs = list((await s.execute(select(Conversation))).scalars().all())
        ledgers = list((await s.execute(select(IdempotencyLedger))).scalars().all())
        cust_msg_conv_ids = set(
            (
                await s.execute(
                    select(Message.conversation_id).where(Message.role == "customer").distinct()
                )
            )
            .scalars()
            .all()
        )

    contacted = len(convs)
    responded = sum(1 for c in convs if c.id in cust_msg_conv_ids)
    resolved = [c for c in convs if c.state == "RESOLVED"]
    escalated = sum(1 for c in convs if c.state == "ESCALATED_NO_REPLY")
    opted_out = sum(1 for c in convs if c.state == "OPTED_OUT")
    needs_recon = sum(1 for c in convs if c.state == "NEEDS_OPS_RECONCILIATION")

    # Verified TMS writes ONLY — never claim rescued before TMS confirms!
    verified_actions_by_conv: dict[uuid.UUID, set[str]] = {}
    writeback_failures = 0
    reconciled_writes = 0
    reattempt_success_by_ship: dict[uuid.UUID, int] = {}
    for led in ledgers:
        if led.status in ("SUCCEEDED", "RECONCILED_SUCCEEDED"):
            if led.conversation_id is not None:
                verified_actions_by_conv.setdefault(led.conversation_id, set()).add(led.action)
            if led.action == "reattempt":
                reattempt_success_by_ship[led.shipment_id] = (
                    reattempt_success_by_ship.get(led.shipment_id, 0) + 1
                )
        if led.status == "RECONCILED_SUCCEEDED":
            reconciled_writes += 1
        if led.status in ("REJECTED", "NEEDS_RECONCILIATION"):
            writeback_failures += 1

    rescued_outcomes = {"reattempt", "address_update", "prepaid"}
    rescued_count = sum(
        1
        for c in resolved
        if c.outcome in rescued_outcomes and c.outcome in verified_actions_by_conv.get(c.id, set())
    )
    rto_count = sum(
        1
        for c in resolved
        if c.outcome == "rto" and "rto" in verified_actions_by_conv.get(c.id, set())
    )

    ttrs = [
        max(0.0, (c.resolved_at - c.started_at).total_seconds())
        for c in resolved
        if c.resolved_at is not None and c.started_at is not None
    ]
    median_ttr_sec = round(float(statistics.median(ttrs)), 2) if ttrs else None

    total_cost_inr = sum(float(c.cost_inr or 0) for c in convs)
    cost_per_rescued = round(total_cost_inr / rescued_count, 4) if rescued_count > 0 else 0.0
    double_bookings = sum(1 for cnt in reattempt_success_by_ship.values() if cnt > 1)

    return {
        "contacted": contacted,
        "responded_count": responded,
        "response_rate_pct": round(responded / contacted * 100, 1) if contacted else 0.0,
        "resolved_count": len(resolved),
        "rescued_count": rescued_count,
        "rescue_rate_pct": round(rescued_count / len(resolved) * 100, 1) if resolved else 0.0,
        "rescue_rate_of_contacted_pct": (
            round(rescued_count / contacted * 100, 1) if contacted else 0.0
        ),
        "rto_count": rto_count,
        "median_ttr_sec": median_ttr_sec,
        "escalation_count": escalated,
        "escalation_rate_pct": round(escalated / contacted * 100, 1) if contacted else 0.0,
        "opt_out_count": opted_out,
        "opt_out_rate_pct": round(opted_out / contacted * 100, 1) if contacted else 0.0,
        "writeback_failures_count": writeback_failures,
        "needs_reconciliation_count": needs_recon,
        "reconciled_writes_count": reconciled_writes,
        "double_bookings_count": double_bookings,
        "total_cost_inr": round(total_cost_inr, 4),
        "cost_per_rescued_inr": cost_per_rescued,
        "freight_saved_inr": rescued_count * 175,
    }


@router.get("/conversations")
async def list_conversations(
    request: Request,
    shipment_status: str | None = Query(default=None, alias="status"),
    state: str | None = Query(default=None),
    reason_code: str | None = Query(default=None),
    brand: str | None = Query(default=None),
    language: str | None = Query(default=None),
    attempt_no: int | None = Query(default=None, ge=1),
    human_takeover: bool | None = Query(default=None),
    q: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=50, ge=1, le=100),
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    factory = request.app.state.session_factory
    async with factory() as s:
        stmt = select(Conversation, Shipment).join(
            Shipment, Conversation.shipment_id == Shipment.id
        )
        if shipment_status:
            stmt = stmt.where(Shipment.status == shipment_status)
        if state:
            stmt = stmt.where(Conversation.state == state)
        if reason_code:
            stmt = stmt.where(Conversation.reason_code == reason_code)
        if brand:
            stmt = stmt.where(Conversation.brand_name == brand)
        if language:
            stmt = stmt.where(Conversation.language == language)
        if attempt_no is not None:
            stmt = stmt.where(Shipment.attempt_no == attempt_no)
        if human_takeover is not None:
            stmt = stmt.where(Conversation.human_takeover == human_takeover)
        if q:
            stmt = stmt.where(Conversation.awb.ilike(f"%{q.strip()}%"))

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = int((await s.execute(count_stmt)).scalar_one())

        rows = (
            await s.execute(
                stmt.order_by(Conversation.updated_at.desc())
                .limit(per_page)
                .offset((page - 1) * per_page)
            )
        ).all()

        conv_ids = [c.id for c, _ in rows]
        latest_write: dict[uuid.UUID, IdempotencyLedger] = {}
        verified_actions: dict[uuid.UUID, set[str]] = {}
        if conv_ids:
            led_rows = (
                (
                    await s.execute(
                        select(IdempotencyLedger)
                        .where(IdempotencyLedger.conversation_id.in_(conv_ids))
                        .order_by(IdempotencyLedger.created_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            for led in led_rows:
                if led.conversation_id is not None:
                    if led.conversation_id not in latest_write:
                        latest_write[led.conversation_id] = led
                    if led.status in ("SUCCEEDED", "RECONCILED_SUCCEEDED"):
                        verified_actions.setdefault(led.conversation_id, set()).add(led.action)

    items = []
    for conv, ship in rows:
        lw = latest_write.get(conv.id)
        verified_rescued = (
            conv.state == "RESOLVED"
            and conv.outcome in ("reattempt", "address_update", "prepaid")
            and conv.outcome in verified_actions.get(conv.id, set())
        )
        items.append(
            {
                "conversation_id": f"conv_{conv.id}",
                "awb": conv.awb,
                "brand_name": conv.brand_name,
                "reason_code": conv.reason_code,
                "state": conv.state,
                "outcome": conv.outcome,
                "verified_rescued": verified_rescued,
                "language": conv.language,
                "human_takeover": conv.human_takeover,
                "assigned_operator": conv.assigned_operator,
                "reminder_count": conv.reminder_count,
                "pending_action": conv.pending_action,
                "pending_summary_masked": conv.pending_summary_masked,
                "cost_inr": float(conv.cost_inr or 0),
                "source": conv.source,
                "started_at": conv.started_at.isoformat(),
                "resolved_at": conv.resolved_at.isoformat() if conv.resolved_at else None,
                "updated_at": conv.updated_at.isoformat(),
                "shipment": {
                    "status": ship.status,
                    "payment_mode": ship.payment_mode,
                    "cod_amount": ship.cod_amount,
                    "city": ship.city,
                    "pincode": ship.pincode,
                    "attempt_no": ship.attempt_no,
                    "opted_out": ship.opted_out or ship.opt_out_requested_at is not None,
                    "customer_phone_masked": _mask_phone_last4(ship.customer_phone_last4),
                    "next_attempt_date": (
                        ship.next_attempt_date.isoformat() if ship.next_attempt_date else None
                    ),
                    "next_attempt_slot": ship.next_attempt_slot,
                },
                "latest_write": (
                    {
                        "action": lw.action,
                        "status": lw.status,
                        "attempts": lw.attempts,
                        "http_status": lw.last_http_status,
                        "error_code": lw.last_error_code,
                    }
                    if lw
                    else None
                ),
            }
        )

    return {"data": items, "page": page, "per_page": per_page, "total": total}


@router.get("/conversations/{conversation_id}")
async def get_conversation_detail(
    conversation_id: str,
    request: Request,
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    conv_uuid = _parse_conv_uuid(conversation_id)
    factory = request.app.state.session_factory
    async with factory() as s:
        conv = await s.get(Conversation, conv_uuid)
        if conv is None:
            raise HTTPException(status_code=404, detail="conversation_not_found")
        ship = await s.get(Shipment, conv.shipment_id)
        if ship is None:
            raise HTTPException(status_code=404, detail="shipment_not_found")

        messages = await MessageRepository(s).list_for_conversation(conv.id)
        timeline = await TimelineRepository(s).list_by_awb(conv.tenant_id, conv.awb)
        ledgers = list(
            (
                await s.execute(
                    select(IdempotencyLedger)
                    .where(
                        IdempotencyLedger.tenant_id == conv.tenant_id,
                        IdempotencyLedger.shipment_id == ship.id,
                    )
                    .order_by(IdempotencyLedger.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        traces = list(
            (
                await s.execute(
                    select(LLMTrace)
                    .where(LLMTrace.conversation_id == conv.id)
                    .order_by(LLMTrace.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        brand_cfg = await BrandConfigRepository(s).get_by_name(conv.brand_name)

    verified_rescued = (
        conv.state == "RESOLVED"
        and conv.outcome in ("reattempt", "address_update", "prepaid")
        and any(
            led.action == conv.outcome and led.status in ("SUCCEEDED", "RECONCILED_SUCCEEDED")
            for led in ledgers
        )
    )

    return {
        "conversation_id": f"conv_{conv.id}",
        "awb": conv.awb,
        "brand_name": conv.brand_name,
        "reason_code": conv.reason_code,
        "source": conv.source,
        "state": conv.state,
        "previous_state": conv.previous_state,
        "outcome": conv.outcome,
        "verified_rescued": verified_rescued,
        "language": conv.language,
        "pending_action": conv.pending_action,
        "pending_summary_masked": conv.pending_summary_masked,
        "intent_version": conv.intent_version,
        "reminder_count": conv.reminder_count,
        "human_takeover": conv.human_takeover,
        "assigned_operator": conv.assigned_operator,
        "cost_usd": float(conv.cost_usd or 0),
        "cost_inr": float(conv.cost_inr or 0),
        "started_at": conv.started_at.isoformat(),
        "resolved_at": conv.resolved_at.isoformat() if conv.resolved_at else None,
        "shipment": {
            "status": ship.status,
            "payment_mode": ship.payment_mode,
            "payment_link": ship.payment_link,
            "cod_amount": ship.cod_amount,
            "city": ship.city,
            "pincode": ship.pincode,
            "attempt_no": ship.attempt_no,
            "preferred_language": ship.preferred_language,
            "customer_name_masked": "[MASKED — Admin reveal required]",
            "customer_phone_masked": _mask_phone_last4(ship.customer_phone_last4),
            "address_masked": (f"[MASKED], {ship.city or ''}, {ship.pincode or ''}".strip(", ")),
            "next_attempt_date": (
                ship.next_attempt_date.isoformat() if ship.next_attempt_date else None
            ),
            "next_attempt_slot": ship.next_attempt_slot,
            "opted_out": ship.opted_out or ship.opt_out_requested_at is not None,
            "last_synced_at": ship.last_synced_at.isoformat() if ship.last_synced_at else None,
        },
        "brand_config": (
            {
                "tone": brand_cfg.tone,
                "allowed_actions": brand_cfg.allowed_actions,
                "languages": brand_cfg.languages,
                "default_language": brand_cfg.default_language,
                "max_reminders": brand_cfg.max_reminders,
                "ops_contact_label": brand_cfg.ops_contact_label,
            }
            if brand_cfg
            else None
        ),
        "messages": [
            {
                "id": str(m.id),
                "turn_no": m.turn_no,
                "role": m.role,
                "channel": m.channel,
                "text": m.masked_text,
                "language": m.language,
                "created_at": m.created_at.isoformat(),
            }
            for m in messages
        ],
        "timeline": [
            {
                "id": str(e.id),
                "event_type": e.event_type,
                "source": e.source,
                "actor": e.actor,
                "detail": e.detail_masked,
                "metadata": e.metadata_json,
                "occurred_at": e.occurred_at.isoformat(),
            }
            for e in timeline
        ],
        "idempotency_ledger": [
            {
                "idempotency_key": led.idempotency_key,
                "action": led.action,
                "endpoint": led.endpoint,
                "status": led.status,
                "attempts": led.attempts,
                "last_http_status": led.last_http_status,
                "last_error_code": led.last_error_code,
                "tms_response_sanitized": led.tms_response_sanitized,
                "reconciled_at": led.reconciled_at.isoformat() if led.reconciled_at else None,
                "created_at": led.created_at.isoformat(),
            }
            for led in ledgers
        ],
        "llm_traces": [
            {
                "id": str(tr.id),
                "stage": tr.stage,
                "provider": tr.provider,
                "model": tr.model,
                "prompt_masked": tr.prompt_masked,
                "response_json": tr.response_json,
                "input_tokens": tr.input_tokens,
                "output_tokens": tr.output_tokens,
                "latency_ms": tr.latency_ms,
                "cost_inr": float(tr.cost_inr or 0),
                "guardrail_triggered": tr.guardrail_triggered,
                "created_at": tr.created_at.isoformat(),
            }
            for tr in traces
        ],
    }


@router.post("/conversations/{conversation_id}/reveal-pii")
async def reveal_pii(
    conversation_id: str,
    body: RevealPIIRequest,
    request: Request,
    principal: OpsPrincipal = Depends(_require_admin),
) -> dict[str, Any]:
    conv_uuid = _parse_conv_uuid(conversation_id)
    crypto: CryptoService = request.app.state.crypto
    factory = request.app.state.session_factory
    async with factory() as s:
        conv = await s.get(Conversation, conv_uuid)
        if conv is None:
            raise HTTPException(status_code=404, detail="conversation_not_found")
        ship = await s.get(Shipment, conv.shipment_id)
        if ship is None:
            raise HTTPException(status_code=404, detail="shipment_not_found")

        # Write mandatory append-only audit log BEFORE returning decrypted PII
        s.add(
            OpsAuditLog(
                operator=body.operator,
                role=principal.role,
                action="PII_REVEAL",
                target_awb=ship.awb,
                reason=body.reason,
            )
        )
        await TimelineService(s).record(
            tenant_id=conv.tenant_id,
            shipment_id=ship.id,
            conversation_id=conv.id,
            awb=ship.awb,
            event_type="PII_REVEALED",
            source="ops",
            actor=f"operator:{body.operator}",
            detail=f"Admin revealed PII (reason: {body.reason[:60]})",
        )
        await s.commit()

    return {
        "awb": ship.awb,
        "customer_name": (
            crypto.decrypt_text(ship.customer_name_encrypted)
            if ship.customer_name_encrypted
            else None
        ),
        "customer_phone": (
            crypto.decrypt_text(ship.customer_phone_encrypted)
            if ship.customer_phone_encrypted
            else None
        ),
        "address_line1": (
            crypto.decrypt_text(ship.address_line1_encrypted)
            if ship.address_line1_encrypted
            else None
        ),
        "address_landmark": (
            crypto.decrypt_text(ship.address_landmark_encrypted)
            if ship.address_landmark_encrypted
            else None
        ),
        "city": ship.city,
        "pincode": ship.pincode,
    }


@router.post("/conversations/{conversation_id}/takeover")
async def toggle_takeover(
    conversation_id: str,
    body: TakeoverRequest,
    request: Request,
    principal: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    conv_uuid = _parse_conv_uuid(conversation_id)
    crypto: CryptoService = request.app.state.crypto
    factory = request.app.state.session_factory
    async with factory() as s:
        conv = await s.get(Conversation, conv_uuid)
        if conv is None:
            raise HTTPException(status_code=404, detail="conversation_not_found")
        updated = await ConversationStateService(s, crypto).set_human_takeover(
            tenant_id=conv.tenant_id,
            conversation_id=conv.id,
            active=body.active,
            operator=body.operator,
        )
        s.add(
            OpsAuditLog(
                operator=body.operator,
                role=principal.role,
                action="TAKEOVER",
                target_awb=updated.awb,
                reason="pause_ai" if body.active else "resume_ai",
            )
        )
        await s.commit()
    return {
        "conversation_id": f"conv_{updated.id}",
        "state": updated.state,
        "human_takeover": updated.human_takeover,
        "assigned_operator": updated.assigned_operator,
    }


@router.post("/conversations/{conversation_id}/messages")
async def send_operator_message(
    conversation_id: str,
    body: OperatorMessageRequest,
    request: Request,
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    conv_uuid = _parse_conv_uuid(conversation_id)
    crypto: CryptoService = request.app.state.crypto
    factory = request.app.state.session_factory
    async with factory() as s:
        conv = await s.get(Conversation, conv_uuid)
        if conv is None:
            raise HTTPException(status_code=404, detail="conversation_not_found")
        ship = await s.get(Shipment, conv.shipment_id)
        if ship is None:
            raise HTTPException(status_code=404, detail="shipment_not_found")
        if ship.opted_out or ship.opt_out_requested_at is not None or conv.state == "OPTED_OUT":
            raise HTTPException(status_code=409, detail="customer_opted_out")
        if not conv.human_takeover:
            raise HTTPException(status_code=409, detail="human_takeover_required")

        conv_svc = ConversationStateService(s, crypto)
        msg, _ = await conv_svc.append_message(
            tenant_id=conv.tenant_id,
            conversation_id=conv.id,
            role="human",
            raw_text=body.text,
            masked_text=body.text,
            channel="chat",
            language=conv.language,
        )
        await conv_svc.timeline.record(
            tenant_id=conv.tenant_id,
            shipment_id=ship.id,
            conversation_id=conv.id,
            awb=ship.awb,
            event_type="HUMAN_MESSAGE_SENT",
            source="ops",
            actor=f"operator:{body.operator}",
            detail=f"Operator reply sent (turn {msg.turn_no})",
        )
        await s.commit()

    return {
        "id": str(msg.id),
        "turn_no": msg.turn_no,
        "role": msg.role,
        "text": msg.masked_text,
        "created_at": msg.created_at.isoformat(),
    }


@router.post("/conversations/{conversation_id}/actions")
async def manual_tms_action(
    conversation_id: str,
    body: ManualActionRequest,
    request: Request,
    principal: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    conv_uuid = _parse_conv_uuid(conversation_id)
    executor: ActionExecutor = request.app.state.executor
    factory = request.app.state.session_factory
    async with factory() as s:
        conv = await s.get(Conversation, conv_uuid)
        if conv is None:
            raise HTTPException(status_code=404, detail="conversation_not_found")
        tenant_id = conv.tenant_id
        shipment_id = conv.shipment_id
        awb = conv.awb
        conv.intent_version += 1
        version = conv.intent_version
        s.add(
            OpsAuditLog(
                operator=body.operator,
                role=principal.role,
                action="MANUAL_WRITE",
                target_awb=awb,
                reason=f"{body.action}: {body.reason}",
            )
        )
        await s.commit()

    try:
        res = await executor.execute_action(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            conversation_id=conv_uuid,
            action=body.action,
            payload=body.payload,
            intent_version=version,
            actor=f"operator:{body.operator}",
        )
    except OptedOutError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ConcurrentActionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    async with factory() as s:
        conv = await s.get(Conversation, conv_uuid)
        if conv is not None:
            if body.action == "opt_out" and res.status in ("SUCCEEDED", "RECONCILED_SUCCEEDED"):
                conv.state = "OPTED_OUT"
                conv.outcome = "opt_out"
                conv.resolved_at = datetime.now(UTC)
            elif res.status in ("SUCCEEDED", "RECONCILED_SUCCEEDED"):
                conv.state = "RESOLVED"
                conv.outcome = body.action
                conv.resolved_at = datetime.now(UTC)
            elif res.status == "NEEDS_RECONCILIATION":
                conv.state = "NEEDS_OPS_RECONCILIATION"
            await s.commit()

    return {
        "idempotency_key": res.idempotency_key,
        "status": res.status,
        "deduplicated": res.deduplicated,
        "attempts": res.attempts,
        "http_status": res.http_status,
        "error_code": res.error_code,
        "sanitized_response": res.sanitized_response,
    }


@router.get("/brands")
async def list_brands(
    request: Request,
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    async with request.app.state.session_factory() as s:
        brands = await BrandConfigRepository(s).list_all()
    return {
        "data": [
            {
                "brand_name": b.brand_name,
                "tone": b.tone,
                "allowed_actions": b.allowed_actions,
                "languages": b.languages,
                "default_language": b.default_language,
                "max_reminders": b.max_reminders,
                "ops_contact_label": b.ops_contact_label,
                "updated_at": b.updated_at.isoformat(),
            }
            for b in brands
        ]
    }


@router.put("/brands/{brand_name}")
async def update_brand(
    brand_name: str,
    body: BrandUpdateRequest,
    request: Request,
    principal: OpsPrincipal = Depends(_require_admin),
) -> dict[str, Any]:
    async with request.app.state.session_factory() as s:
        brand = (
            await s.execute(select(BrandConfig).where(BrandConfig.brand_name == brand_name))
        ).scalar_one_or_none()
        if brand is None:
            raise HTTPException(status_code=404, detail="brand_not_found")
        brand.tone = body.tone
        brand.allowed_actions = list(body.allowed_actions)
        brand.languages = list(body.languages)
        brand.default_language = body.default_language
        brand.max_reminders = body.max_reminders
        brand.ops_contact_label = body.ops_contact_label
        s.add(
            OpsAuditLog(
                operator=body.operator,
                role=principal.role,
                action="BRAND_EDIT",
                target_awb=brand_name,
                reason="brand_config_updated",
            )
        )
        await s.commit()
    return {"updated": True, "brand_name": brand_name}


@router.post("/sync")
async def trigger_ndr_sync(
    request: Request,
    max_pages: int = Query(default=1, ge=1, le=5),
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    cfg: Settings = request.app.state.settings
    if not cfg.default_tms_api_key or not cfg.default_tms_api_key.get_secret_value().strip():
        raise HTTPException(status_code=400, detail="default_tms_api_key_not_configured")
    raw_key = cfg.default_tms_api_key.get_secret_value().strip()
    client = await request.app.state.tms_registry.get_client(raw_key)
    crypto: CryptoService = request.app.state.crypto
    async with request.app.state.session_factory() as s:
        from backend.services.core import TenantService

        tenant = await TenantService(s, crypto).get_or_create_by_tms_key(
            tms_api_key=raw_key, source="pilot"
        )
        stats = await NDRIngestionService(s, crypto).poll_open_ndrs(
            tenant_id=tenant.id,
            client=client,
            start_page=tenant.last_poll_page,
            per_page=50,
            max_pages=max_pages,
        )
        tenant.last_polled_at = datetime.now(UTC)
        tenant.last_poll_page = stats["last_page"]
        await s.commit()
    return stats


@router.get("/eval-summary")
async def get_eval_summary(_: OpsPrincipal = Depends(_get_principal)) -> dict[str, Any]:
    """Return latest reproducible G1 eval harness summary JSON if generated."""
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent.parent / "docs" / "eval_summary.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="eval_summary_not_generated")
    return json.loads(path.read_text(encoding="utf-8"))


@router.get("/whoami")
async def whoami(principal: OpsPrincipal = Depends(_get_principal)) -> dict[str, str]:
    return {"role": principal.role}


@router.get("/uncontacted-ndrs")
async def list_uncontacted_ndrs(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    """Return synced real TMS shipments that do not yet have a conversation."""
    async with request.app.state.session_factory() as s:
        has_conv = select(Conversation.shipment_id).distinct()
        rows = (
            (
                await s.execute(
                    select(Shipment)
                    .where(Shipment.id.not_in(has_conv))
                    .order_by(Shipment.created_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
    return {
        "data": [
            {
                "awb": sh.awb,
                "brand_name": sh.brand_name,
                "status": sh.status,
                "city": sh.city,
                "pincode": sh.pincode,
                "attempt_no": sh.attempt_no,
                "cod_amount": sh.cod_amount,
                "preferred_language": sh.preferred_language,
            }
            for sh in rows
        ]
    }


@router.post("/conversations/start/{awb}")
async def start_conversation_for_awb(
    awb: str,
    request: Request,
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    """Start outreach on a real synced NDR using DEFAULT_TMS_API_KEY."""
    cfg: Settings = request.app.state.settings
    if not cfg.default_tms_api_key or not cfg.default_tms_api_key.get_secret_value().strip():
        raise HTTPException(status_code=400, detail="default_tms_api_key_not_configured")
    raw_key = cfg.default_tms_api_key.get_secret_value().strip()
    try:
        res = await request.app.state.orchestrator.start_from_awb(
            awb=awb.strip(), tms_api_key=raw_key, source="web"
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "conversation_id": f"conv_{res.conversation_id}",
        "state": res.state,
        "messages": [{"text": m} for m in res.messages],
    }


@router.post("/conversations/{conversation_id}/voice-call/start")
async def start_voice_call(
    conversation_id: str,
    body: VoiceCallStartRequest,
    request: Request,
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    """Start a browser STT/TTS outbound voice simulator session for a non-responder."""
    conv_uuid = _parse_conv_uuid(conversation_id)
    orch = request.app.state.orchestrator
    try:
        tid = await orch.lookup_conversation_tenant(conv_uuid)
        res, sess = await orch.start_outbound_voice_call(
            tenant_id=tid, conversation_id=conv_uuid, operator=body.operator
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OptedOutError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ConcurrentActionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    async with request.app.state.session_factory() as s:
        conv = await s.get(Conversation, conv_uuid)
        lang = conv.language if conv else "en"
    return {
        "conversation_id": f"conv_{res.conversation_id}",
        "call_id": sess.call_id,
        "provider": sess.provider,
        "language": lang,
        "bcp47_lang": sess.bcp47_lang,
        "state": res.state,
        "messages": [{"text": m} for m in res.messages],
    }


@router.post("/conversations/{conversation_id}/voice-call/turn")
async def voice_call_turn(
    conversation_id: str,
    body: VoiceCallTurnRequest,
    request: Request,
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    """Route one transcribed voice utterance through the production orchestrator."""
    conv_uuid = _parse_conv_uuid(conversation_id)
    orch = request.app.state.orchestrator
    try:
        tid = await orch.lookup_conversation_tenant(conv_uuid)
        res = await orch.handle_customer_message(
            tenant_id=tid,
            conversation_id=conv_uuid,
            text=body.text,
            channel="voice_sim",
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "conversation_id": f"conv_{res.conversation_id}",
        "state": res.state,
        "outcome": res.outcome,
        "messages": [{"text": m} for m in res.messages],
    }


@router.post("/conversations/{conversation_id}/voice-call/end")
async def end_voice_call(
    conversation_id: str,
    body: VoiceCallEndRequest,
    request: Request,
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    """Log completion of an outbound voice simulator call on the timeline."""
    conv_uuid = _parse_conv_uuid(conversation_id)
    orch = request.app.state.orchestrator
    try:
        tid = await orch.lookup_conversation_tenant(conv_uuid)
        res = await orch.end_outbound_voice_call(
            tenant_id=tid,
            conversation_id=conv_uuid,
            operator=body.operator,
            reason=body.reason,
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "conversation_id": f"conv_{res.conversation_id}",
        "state": res.state,
        "outcome": res.outcome,
    }


@router.post("/conversations/{conversation_id}/simulate-timeout")
async def ops_simulate_timeout(
    conversation_id: str,
    request: Request,
    _: OpsPrincipal = Depends(_get_principal),
) -> dict[str, Any]:
    cfg: Settings = request.app.state.settings
    if not cfg.enable_demo_helpers:
        raise HTTPException(status_code=404, detail="demo_helpers_disabled")
    conv_uuid = _parse_conv_uuid(conversation_id)
    orch = request.app.state.orchestrator
    try:
        tid = await orch.lookup_conversation_tenant(conv_uuid)
        res = await orch.trigger_silence_timeout(tenant_id=tid, conversation_id=conv_uuid)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "conversation_id": f"conv_{res.conversation_id}",
        "state": res.state,
        "outcome": res.outcome,
        "messages": [{"text": m} for m in res.messages],
    }


__all__ = ["router", "AsyncSession"]
