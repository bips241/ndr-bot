"""Two-transaction ActionExecutor, reconcile-first loop, and outbox crash sweeper."""

import asyncio
import logging
import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.db.models import IdempotencyLedger, OutboxJob, Shipment
from backend.exceptions import (
    ConcurrentActionConflictError,
    NotFoundError,
    OptedOutError,
    TenantIsolationError,
)
from backend.security.crypto import CryptoService
from backend.services.core import (
    ActionPersistenceService,
    TenantService,
    TimelineService,
)
from backend.tms.client import TMSClient, TMSClientRegistry
from backend.tms.errors import (
    TMSAuthError,
    TMSError,
    TMSNotFoundError,
    TMSOptedOutError,
    TMSRateLimitError,
    TMSServerError,
    TMSUncertainWriteError,
    TMSValidationError,
)

logger = logging.getLogger(__name__)


def sanitize_tms_response(body: dict[str, Any]) -> dict[str, Any]:
    """Keep strictly non-PII operational fields from TMS write/read responses."""
    return {
        "awb": body.get("awb"),
        "status": body.get("status"),
        "payment_mode": body.get("payment_mode"),
        "payment_link": body.get("payment_link"),
        "next_attempt": body.get("next_attempt"),
        "opted_out": body.get("opted_out"),
        "address_pincode": (body.get("address") or {}).get("pincode"),
    }


def matches_target_state(
    action: str,
    payload: dict[str, Any],
    shipment_body: dict[str, Any],
) -> bool:
    """Deterministic reconciliation predicates from docs/tms_integration_design.md §6."""
    if action == "reattempt":
        nxt = shipment_body.get("next_attempt") or {}
        return (
            shipment_body.get("status") == "REATTEMPT_SCHEDULED"
            and nxt.get("date") == payload.get("date")
            and nxt.get("slot") == payload.get("slot")
        )
    if action == "address_update":
        addr = shipment_body.get("address") or {}
        return (
            addr.get("line1") == payload.get("line1")
            and addr.get("landmark") == payload.get("landmark")
            and addr.get("pincode") == payload.get("pincode")
        )
    if action == "prepaid":
        return shipment_body.get("payment_mode") in ("PREPAID_PENDING", "PREPAID")
    if action == "rto":
        return shipment_body.get("status") == "RTO_CONFIRMED"
    if action == "opt_out":
        return shipment_body.get("opted_out") is True
    return False


async def _dispatch_mutation(
    client: TMSClient,
    *,
    action: str,
    awb: str,
    payload: dict[str, Any],
    idempotency_key: str,
) -> tuple[int, dict[str, Any]]:
    if action == "reattempt":
        return await client.schedule_reattempt(
            awb=awb,
            date_str=payload["date"],
            slot=payload["slot"],
            note=payload.get("note", "Customer confirmed via NDR chat"),
            idempotency_key=idempotency_key,
        )
    if action == "address_update":
        return await client.update_address(
            awb=awb,
            line1=payload["line1"],
            landmark=payload["landmark"],
            city=payload["city"],
            pincode=payload["pincode"],
            idempotency_key=idempotency_key,
        )
    if action == "prepaid":
        return await client.switch_to_prepaid(awb=awb, idempotency_key=idempotency_key)
    if action == "rto":
        return await client.confirm_rto(
            awb=awb,
            reason=payload.get("reason", "Customer confirmed RTO"),
            idempotency_key=idempotency_key,
        )
    if action == "opt_out":
        return await client.opt_out(awb=awb, idempotency_key=idempotency_key)
    raise ValueError(f"Unsupported TMS action: {action}")


def apply_tms_snapshot_to_shipment(
    shipment: Shipment,
    body: dict[str, Any],
    crypto: CryptoService,
) -> None:
    """Update local shipment snapshot from verified TMS response (encrypts PII)."""
    if body.get("status"):
        shipment.status = body["status"]
    if body.get("payment_mode"):
        shipment.payment_mode = body["payment_mode"]
    if "payment_link" in body:
        shipment.payment_link = body.get("payment_link")
    if isinstance(body.get("opted_out"), bool):
        shipment.opted_out = body["opted_out"]
    nxt = body.get("next_attempt")
    if isinstance(nxt, dict):
        raw_date = nxt.get("date")
        shipment.next_attempt_date = date.fromisoformat(raw_date) if raw_date else None
        shipment.next_attempt_slot = nxt.get("slot")
    elif "next_attempt" in body and nxt is None:
        shipment.next_attempt_date = None
        shipment.next_attempt_slot = None
    addr = body.get("address")
    if isinstance(addr, dict):
        if addr.get("line1"):
            shipment.address_line1_encrypted = crypto.encrypt_text(str(addr["line1"]))
        if addr.get("landmark"):
            shipment.address_landmark_encrypted = crypto.encrypt_text(str(addr["landmark"]))
        if addr.get("city"):
            shipment.city = str(addr["city"])
        if addr.get("pincode"):
            shipment.pincode = str(addr["pincode"])
    shipment.last_synced_at = datetime.now(UTC)
    shipment.version += 1


@dataclass(frozen=True)
class ExecutionResult:
    idempotency_key: str
    status: str  # SUCCEEDED | RECONCILED_SUCCEEDED | REJECTED | NEEDS_RECONCILIATION
    deduplicated: bool
    attempts: int
    http_status: int | None = None
    error_code: str | None = None
    sanitized_response: dict[str, Any] | None = None


class ActionExecutor:
    """Executes idempotent TMS mutations using TX1 -> unlocked HTTP/reconcile -> TX2."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        crypto: CryptoService,
        registry: TMSClientRegistry,
        max_attempts: int = 5,
        base_backoff: float = 0.5,
        sleep_fn: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self.session_factory = session_factory
        self.crypto = crypto
        self.registry = registry
        self.max_attempts = max(1, max_attempts)
        self.base_backoff = base_backoff
        self._sleep = sleep_fn

    def _backoff(self, attempt: int) -> float:
        return min(self.base_backoff * (2**attempt), 8.0) + random.uniform(0.05, 0.2)

    async def execute_action(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        action: str,
        payload: dict[str, Any],
        intent_version: int = 1,
        supplied_tms_api_key: str | None = None,
        actor: str = "ai_agent",
        lease_owner: str | None = None,
    ) -> ExecutionResult:
        """Claim action in TX1, run HTTP + reconcile unlocked, finalize in TX2."""
        owner = lease_owner or f"exec-{uuid.uuid4().hex[:8]}"

        # --- TX1: lock shipment, verify tenant credential binding, claim idempotency + outbox ---
        async with self.session_factory() as s1:
            tenant_svc = TenantService(s1, self.crypto)
            if supplied_tms_api_key is not None:
                expected_hash = self.crypto.hash_tenant_key(supplied_tms_api_key)
                tenant_row = await tenant_svc.repo.get_by_id(tenant_id)
                if tenant_row is None or tenant_row.tenant_key_hash != expected_hash:
                    raise TenantIsolationError("Supplied TMS credentials do not match tenant")

            stored_key = await tenant_svc.decrypt_tms_key(tenant_id)
            persistence = ActionPersistenceService(s1, self.crypto)
            claim = await persistence.claim_action_tx1(
                tenant_id=tenant_id,
                shipment_id=shipment_id,
                conversation_id=conversation_id,
                action=action,
                payload=payload,
                intent_version=intent_version,
                lease_owner=owner,
                actor=actor,
            )
            await s1.commit()

            idem_key = claim.ledger.idempotency_key
            awb = claim.ledger.awb
            existing_status = claim.ledger.status
            existing_attempts = claim.ledger.attempts
            existing_http = claim.ledger.last_http_status
            existing_err = claim.ledger.last_error_code
            existing_resp = claim.ledger.tms_response_sanitized

        # Duplicate replay of already-terminal action: return stored outcome, zero extra POSTs!
        if not claim.created:
            if existing_status in (
                "SUCCEEDED",
                "RECONCILED_SUCCEEDED",
                "REJECTED",
            ):
                return ExecutionResult(
                    idempotency_key=idem_key,
                    status=existing_status,
                    deduplicated=True,
                    attempts=existing_attempts,
                    http_status=existing_http,
                    error_code=existing_err,
                    sanitized_response=existing_resp,
                )
            raise ConcurrentActionConflictError(
                f"Action {idem_key} is already in progress ({existing_status})"
            )

        return await self._run_network_and_finalize(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            conversation_id=conversation_id,
            awb=awb,
            action=action,
            payload=payload,
            idempotency_key=idem_key,
            tms_api_key=stored_key,
            reconcile_first=False,
            deduplicated=False,
        )

    async def recover_stale_outbox_jobs(
        self,
        *,
        limit: int = 20,
        lease_owner: str | None = None,
    ) -> list[ExecutionResult]:
        """Reclaim crashed/expired ATTEMPTING or QUEUED write jobs; ALWAYS reconcile first."""
        now = datetime.now(UTC)
        owner = lease_owner or f"sweeper-{uuid.uuid4().hex[:8]}"
        claimed: list[dict[str, Any]] = []

        async with self.session_factory() as s:
            stmt = (
                select(OutboxJob)
                .where(
                    OutboxJob.job_type.in_(("TMS_WRITE", "TMS_RECONCILE")),
                    or_(
                        and_(OutboxJob.status == "QUEUED", OutboxJob.next_run_at <= now),
                        and_(
                            OutboxJob.status == "ATTEMPTING",
                            or_(OutboxJob.locked_until.is_(None), OutboxJob.locked_until < now),
                        ),
                    ),
                )
                .order_by(OutboxJob.created_at.asc())
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            jobs = list((await s.execute(stmt)).scalars().all())
            tenant_svc = TenantService(s, self.crypto)
            for job in jobs:
                if not job.idempotency_key:
                    continue
                ledger = await s.get(IdempotencyLedger, job.idempotency_key)
                if ledger is None:
                    job.status = "FAILED_NEEDS_OPS"
                    continue
                job.status = "ATTEMPTING"
                job.locked_by = owner
                job.locked_until = datetime.now(UTC) + timedelta(seconds=45)
                tms_key = await tenant_svc.decrypt_tms_key(job.tenant_id)
                claimed.append(
                    {
                        "tenant_id": job.tenant_id,
                        "shipment_id": job.shipment_id,
                        "conversation_id": ledger.conversation_id,
                        "awb": ledger.awb,
                        "action": ledger.action,
                        "payload": self.crypto.decrypt_json(ledger.payload_encrypted),
                        "idempotency_key": ledger.idempotency_key,
                        "tms_api_key": tms_key,
                    }
                )
            await s.commit()

        results: list[ExecutionResult] = []
        for item in claimed:
            res = await self._run_network_and_finalize(
                **item,
                reconcile_first=True,
                deduplicated=False,
            )
            results.append(res)
        return results

    async def _try_reconcile(
        self,
        client: TMSClient,
        *,
        awb: str,
        action: str,
        payload: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Check GET /v1/shipments/{awb}. Return body if target state is verified, else None."""
        try:
            body = await client.get_shipment(awb)
        except (TMSServerError, TMSRateLimitError, TMSNotFoundError, TMSError):
            return None
        if matches_target_state(action, payload, body):
            return body
        return None

    async def _record_retry_timeline(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        awb: str,
        idempotency_key: str,
        attempt: int,
        reason: str,
    ) -> None:
        async with self.session_factory() as s:
            tl = TimelineService(s)
            await tl.record(
                tenant_id=tenant_id,
                shipment_id=shipment_id,
                conversation_id=conversation_id,
                awb=awb,
                event_type="WRITEBACK_RETRY",
                source="system",
                actor="tms_sync",
                detail=f"Retry #{attempt} scheduled after uncertain outcome ({reason})",
                metadata={"idempotency_key": idempotency_key, "attempt": attempt, "reason": reason},
            )
            await s.commit()

    async def _sync_tms_timeline(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        awb: str,
        body: dict[str, Any],
    ) -> None:
        tl = TimelineService(session)
        for ev in body.get("timeline") or []:
            at_raw = ev.get("at")
            ev_type = ev.get("event")
            if not ev_type:
                continue
            occurred_at = (
                datetime.fromisoformat(at_raw.replace("Z", "+00:00"))
                if at_raw
                else datetime.now(UTC)
            )
            detail = str(ev.get("detail") or ev_type)
            dedupe = f"{tenant_id}:tms:{awb}:{ev_type}:{at_raw}"
            await tl.record(
                tenant_id=tenant_id,
                shipment_id=shipment_id,
                conversation_id=conversation_id,
                awb=awb,
                event_type=ev_type,
                source="tms",
                actor="tms_sync",
                detail=detail,
                dedupe_key=dedupe,
                occurred_at=occurred_at,
            )

    async def _finalize(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        awb: str,
        idempotency_key: str,
        ledger_status: str,
        outbox_status: str,
        attempts: int,
        http_status: int | None = None,
        error_code: str | None = None,
        raw_tms_body: dict[str, Any] | None = None,
        timeline_event_type: str,
        detail: str,
        set_opted_out: bool = False,
    ) -> ExecutionResult:
        sanitized = sanitize_tms_response(raw_tms_body) if raw_tms_body else None
        async with self.session_factory() as s2:
            persistence = ActionPersistenceService(s2, self.crypto)
            entry = await persistence.finalize_action_tx2(
                tenant_id=tenant_id,
                idempotency_key=idempotency_key,
                ledger_status=ledger_status,
                outbox_status=outbox_status,
                http_status=http_status,
                error_code=error_code,
                sanitized_response=sanitized,
                timeline_event_type=timeline_event_type,
                detail=detail,
            )
            # Track exact attempt count from network loop
            entry.attempts = attempts
            shipment = await s2.get(Shipment, shipment_id)
            if shipment is not None:
                if set_opted_out:
                    shipment.opted_out = True
                    if shipment.opt_out_requested_at is None:
                        shipment.opt_out_requested_at = datetime.now(UTC)
                if raw_tms_body is not None:
                    apply_tms_snapshot_to_shipment(shipment, raw_tms_body, self.crypto)
                    await self._sync_tms_timeline(
                        s2,
                        tenant_id=tenant_id,
                        shipment_id=shipment_id,
                        conversation_id=conversation_id,
                        awb=awb,
                        body=raw_tms_body,
                    )
            await s2.commit()

        return ExecutionResult(
            idempotency_key=idempotency_key,
            status=ledger_status,
            deduplicated=False,
            attempts=attempts,
            http_status=http_status,
            error_code=error_code,
            sanitized_response=sanitized,
        )

    async def _run_network_and_finalize(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        awb: str,
        action: str,
        payload: dict[str, Any],
        idempotency_key: str,
        tms_api_key: str,
        reconcile_first: bool,
        deduplicated: bool,
    ) -> ExecutionResult:
        client = await self.registry.get_client(tms_api_key)
        attempts = 0
        last_http: int | None = None
        last_err: str | None = None

        if reconcile_first:
            reconciled = await self._try_reconcile(client, awb=awb, action=action, payload=payload)
            if reconciled is not None:
                return await self._finalize(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    awb=awb,
                    idempotency_key=idempotency_key,
                    ledger_status="RECONCILED_SUCCEEDED",
                    outbox_status="DONE",
                    attempts=0,
                    http_status=200,
                    raw_tms_body=reconciled,
                    timeline_event_type="WRITEBACK_RECONCILED",
                    detail=f"Recovered {action} verified on TMS via reconciliation",
                )

        while attempts < self.max_attempts:
            attempts += 1
            try:
                status_code, body = await _dispatch_mutation(
                    client,
                    action=action,
                    awb=awb,
                    payload=payload,
                    idempotency_key=idempotency_key,
                )
                return await self._finalize(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    awb=awb,
                    idempotency_key=idempotency_key,
                    ledger_status="SUCCEEDED",
                    outbox_status="DONE",
                    attempts=attempts,
                    http_status=status_code,
                    raw_tms_body=body,
                    timeline_event_type="WRITEBACK_SUCCEEDED",
                    detail=f"TMS accepted {action} (HTTP {status_code})",
                )

            except TMSOptedOutError as exc:
                return await self._finalize(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    awb=awb,
                    idempotency_key=idempotency_key,
                    ledger_status="REJECTED",
                    outbox_status="REJECTED",
                    attempts=attempts,
                    http_status=exc.status_code,
                    error_code=exc.error_code or "OPTED_OUT",
                    timeline_event_type="WRITEBACK_REJECTED",
                    detail=f"TMS rejected {action}: customer opted out",
                    set_opted_out=True,
                )

            except (TMSValidationError, TMSNotFoundError, TMSAuthError) as exc:
                return await self._finalize(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    awb=awb,
                    idempotency_key=idempotency_key,
                    ledger_status="REJECTED",
                    outbox_status="REJECTED",
                    attempts=attempts,
                    http_status=exc.status_code,
                    error_code=exc.error_code or type(exc).__name__,
                    timeline_event_type="WRITEBACK_REJECTED",
                    detail=f"TMS rejected {action}: {exc.error_code or exc.status_code}",
                )

            except TMSRateLimitError as exc:
                last_http = 429
                last_err = "RATE_LIMITED"
                if attempts >= self.max_attempts:
                    break
                delay = min(max(exc.retry_after_seconds or self._backoff(attempts), 0.1), 60.0)
                await self._record_retry_timeline(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    awb=awb,
                    idempotency_key=idempotency_key,
                    attempt=attempts,
                    reason="429_RATE_LIMIT",
                )
                await self._sleep(delay)

            except TMSUncertainWriteError as exc:
                last_http = exc.status_code
                last_err = exc.error_code or "UNCERTAIN_WRITE"
                # CRITICAL: ALWAYS reconcile BEFORE retrying any uncertain mutation!
                reconciled = await self._try_reconcile(
                    client, awb=awb, action=action, payload=payload
                )
                if reconciled is not None:
                    return await self._finalize(
                        tenant_id=tenant_id,
                        shipment_id=shipment_id,
                        conversation_id=conversation_id,
                        awb=awb,
                        idempotency_key=idempotency_key,
                        ledger_status="RECONCILED_SUCCEEDED",
                        outbox_status="DONE",
                        attempts=attempts,
                        http_status=exc.status_code,
                        error_code=last_err,
                        raw_tms_body=reconciled,
                        timeline_event_type="WRITEBACK_RECONCILED",
                        detail=f"Lost/uncertain response reconciled OK for {action}",
                    )
                if attempts >= self.max_attempts:
                    break
                await self._record_retry_timeline(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    awb=awb,
                    idempotency_key=idempotency_key,
                    attempt=attempts,
                    reason=last_err,
                )
                await self._sleep(self._backoff(attempts - 1))

        # Exhausted attempts with uncertain state — NEVER claim success!
        return await self._finalize(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            conversation_id=conversation_id,
            awb=awb,
            idempotency_key=idempotency_key,
            ledger_status="NEEDS_RECONCILIATION",
            outbox_status="FAILED_NEEDS_OPS",
            attempts=attempts,
            http_status=last_http,
            error_code=last_err or "UNCERTAIN_EXHAUSTED",
            timeline_event_type="WRITEBACK_UNCERTAIN",
            detail=f"Write outcome unverified for {action} after {attempts} attempts; ops required",
        )


__all__ = [
    "ActionExecutor",
    "ExecutionResult",
    "NotFoundError",
    "OptedOutError",
    "apply_tms_snapshot_to_shipment",
    "matches_target_state",
    "sanitize_tms_response",
]
