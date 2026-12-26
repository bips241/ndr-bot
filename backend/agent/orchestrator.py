"""Single production ConversationOrchestrator used by eval hooks, web chat, and ops."""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.agent.nlu import parse_customer_turn_local
from backend.agent.pii import PIIVault
from backend.agent.policy import (
    MIN_MUTATION_CONFIDENCE,
    VALID_SLOTS,
    is_action_allowed_for_brand,
    now_ist_date,
    validate_reattempt_date,
)
from backend.agent.safety import is_prompt_injection, violates_outgoing_no_promise
from backend.agent.templates import render_template
from backend.db.models import BrandConfig, Conversation, LLMTrace, NDREvent, Shipment
from backend.exceptions import (
    ConcurrentActionConflictError,
    NotFoundError,
    OptedOutError,
)
from backend.llm.adapter import (
    BrandTone,
    ExtractionRequest,
    ExtractionResult,
    LanguageCode,
    LLMProvider,
    LLMUsage,
    MockRuleProvider,
    ReplySpec,
)
from backend.logging_config import redact_text, sensitive_literals_ctx
from backend.repositories.core import BrandConfigRepository, MessageRepository
from backend.security.crypto import CryptoService
from backend.services.core import ConversationStateService, TenantService
from backend.tms.client import TMSClientRegistry
from backend.tms.errors import TMSNotFoundError
from backend.tms.executor import ActionExecutor
from backend.tms.ingestion import NDRIngestionService
from backend.tms.pincode_service import PincodeService
from backend.voice.adapter import BrowserVoiceSimulatorProvider, VoiceCallSession, VoiceProvider

logger = logging.getLogger(__name__)
DEFAULT_OPS_CONTACT = "Dellivery Support Desk (9 AM–8 PM IST)"
DEFAULT_REATTEMPT_NOTE = "Customer confirmed via NDR chat"


@dataclass(frozen=True)
class TurnResponse:
    conversation_id: uuid.UUID
    state: str
    messages: list[str]
    outcome: str | None = None


class ConversationOrchestrator:
    """Implements the 13-step deterministic NDR recovery pipeline."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        crypto: CryptoService,
        registry: TMSClientRegistry,
        executor: ActionExecutor,
        llm_provider: LLMProvider | None = None,
        voice_provider: VoiceProvider | None = None,
        reminder_after_minutes: int = 30,
        escalate_after_minutes: int = 60,
        disable_auto_writeback: bool = False,
    ) -> None:
        self.session_factory = session_factory
        self.crypto = crypto
        self.registry = registry
        self.executor = executor
        self.llm = llm_provider or MockRuleProvider()
        self.voice = voice_provider or BrowserVoiceSimulatorProvider()
        self.reminder_after_minutes = reminder_after_minutes
        self.escalate_after_minutes = escalate_after_minutes
        self.disable_auto_writeback = disable_auto_writeback

    async def _load_brand(
        self, session: AsyncSession, brand_name: str
    ) -> tuple[BrandTone, list[str], LanguageCode, str]:
        cfg: BrandConfig | None = await BrandConfigRepository(session).get_by_name(brand_name)
        if cfg is None:
            return (
                "warm_trustworthy",
                ["reattempt", "address_update", "prepaid", "rto"],
                "en",
                DEFAULT_OPS_CONTACT,
            )
        return (
            cfg.tone,  # type: ignore[return-value]
            list(cfg.allowed_actions),
            cfg.default_language,  # type: ignore[return-value]
            cfg.ops_contact_label,
        )

    def _build_vault(self, shipment: Shipment) -> PIIVault:
        vault = PIIVault()
        if shipment.customer_name_encrypted:
            vault.register_known(
                "CUSTOMER_NAME", self.crypto.decrypt_text(shipment.customer_name_encrypted)
            )
        if shipment.customer_phone_encrypted:
            vault.register_known(
                "PHONE_1", self.crypto.decrypt_text(shipment.customer_phone_encrypted)
            )
        if shipment.address_line1_encrypted:
            vault.register_known(
                "STORED_ADDRESS", self.crypto.decrypt_text(shipment.address_line1_encrypted)
            )
        if shipment.address_landmark_encrypted:
            vault.register_known(
                "STORED_LANDMARK", self.crypto.decrypt_text(shipment.address_landmark_encrypted)
            )
        return vault

    def _guard_reply(
        self, text: str, lang: LanguageCode, tone: BrandTone, ops: str
    ) -> tuple[str, bool]:
        if violates_outgoing_no_promise(text):
            fallback = render_template(
                lang,
                tone,
                ReplySpec(action_type="no_promise", ops_contact_label=ops),
            )
            return fallback, True
        return text, False

    async def _record_trace(
        self,
        session: AsyncSession,
        *,
        conv: Conversation,
        stage: str,
        prompt_masked: str,
        response_json: dict[str, Any],
        usage: LLMUsage,
        guardrail_triggered: bool = False,
    ) -> None:
        session.add(
            LLMTrace(
                conversation_id=conv.id,
                stage=stage,
                provider=usage.provider,
                model=usage.model,
                prompt_masked=redact_text(prompt_masked),
                response_json=response_json,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                latency_ms=usage.latency_ms,
                cost_usd=usage.cost_usd,
                cost_inr=usage.cost_inr,
                guardrail_triggered=guardrail_triggered,
            )
        )
        conv.cost_usd = (conv.cost_usd or Decimal("0")) + usage.cost_usd
        conv.cost_inr = (conv.cost_inr or Decimal("0")) + usage.cost_inr

    async def start_from_awb(
        self,
        *,
        awb: str,
        tms_api_key: str,
        source: str = "eval",
    ) -> TurnResponse:
        """Fetch NDR from TMS using supplied tenant key, persist snapshot, send opening."""
        client = await self.registry.get_client(tms_api_key)
        ndr = await client.get_ndr_by_awb(awb)
        if ndr is None:
            # Fallback check: verify shipment exists at all (gives clean 404 otherwise)
            try:
                ship = await client.get_shipment(awb)
            except TMSNotFoundError as exc:
                raise NotFoundError(f"Shipment {awb} not found on TMS") from exc
            raise NotFoundError(f"No NDR found for shipment {ship.get('awb', awb)}")

        async with self.session_factory() as s:
            tenant_source = source if source in ("pilot", "eval", "ops") else "pilot"
            tenant = await TenantService(s, self.crypto).get_or_create_by_tms_key(
                tms_api_key=tms_api_key, source=tenant_source
            )
            ingest = NDRIngestionService(s, self.crypto)
            ingest_source = source if source in ("poll", "webhook", "eval") else "poll"
            await ingest.ingest_ndr_payload(
                tenant_id=tenant.id, ndr=ndr, ingest_source=ingest_source
            )
            conv_svc = ConversationStateService(s, self.crypto)
            shipment = await conv_svc.shipments.get_by_awb(tenant.id, awb)
            ndr_row = await conv_svc.ndrs.get_by_ndr_id(tenant.id, ndr["ndr_id"])
            assert shipment is not None and ndr_row is not None

            tone, _, default_lang, ops = await self._load_brand(s, shipment.brand_name)
            pref_lang = (ndr.get("customer") or {}).get("preferred_language")
            lang: LanguageCode = (
                pref_lang if pref_lang in ("en", "hinglish", "hi", "ta") else default_lang
            )

            conv_source = (
                source if source in ("eval", "web", "poll", "webhook", "voice_sim") else "poll"
            )
            conv = await conv_svc.start_conversation(
                tenant_id=tenant.id,
                shipment=shipment,
                ndr=ndr_row,
                source=conv_source,
                language=lang,
            )
            opening_spec = ReplySpec(
                action_type="opening",
                facts={
                    "brand": shipment.brand_name,
                    "awb": shipment.awb,
                    "reason_code": ndr_row.reason_code,
                    "cod_amount": shipment.cod_amount,
                },
                ops_contact_label=ops,
            )
            opening = render_template(lang, tone, opening_spec)
            opening, _ = self._guard_reply(opening, lang, tone, ops)

            conv.state = "GREETING_SENT"
            conv.next_reminder_at = datetime.now(UTC) + timedelta(
                minutes=self.reminder_after_minutes
            )
            await conv_svc.append_message(
                tenant_id=tenant.id,
                conversation_id=conv.id,
                role="agent",
                raw_text=opening,
                masked_text=opening,
                channel="eval" if source == "eval" else "chat",
                language=lang,
            )
            await conv_svc.timeline.record(
                tenant_id=tenant.id,
                shipment_id=shipment.id,
                conversation_id=conv.id,
                awb=shipment.awb,
                event_type="OUTBOUND_SENT",
                source="agent",
                actor="ai_agent",
                detail=f"Opening sent ({ndr_row.reason_code}, lang={lang})",
                metadata={"reason_code": ndr_row.reason_code, "language": lang},
            )
            await s.commit()
            return TurnResponse(conversation_id=conv.id, state=conv.state, messages=[opening])

    async def handle_customer_message(
        self,
        *,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID,
        text: str,
        channel: str = "chat",
        client_turn_id: str | None = None,
        reference_dt: datetime | None = None,
    ) -> TurnResponse:
        """Full 13-step production pipeline; awaits TMS write-back before returning."""
        today_ist = now_ist_date(reference_dt)
        pending_write: dict[str, Any] | None = None

        # --- Phase 1: Load context, mask PII, persist incoming turn, evaluate policy/SM ---
        async with self.session_factory() as s:
            conv_svc = ConversationStateService(s, self.crypto)
            conv = await conv_svc.get_conversation(tenant_id, conversation_id)
            shipment = await conv_svc.shipments.get_for_update(tenant_id, conv.shipment_id)
            if shipment is None:
                raise NotFoundError("Shipment not found")
            tone, allowed_actions, _, ops = await self._load_brand(s, conv.brand_name)
            vault = self._build_vault(shipment)
            lit_token = sensitive_literals_ctx.set(tuple(vault.known_literals))
            try:
                masked_in = vault.mask(text, mask_unit_refs=False)
                llm_masked_in = vault.mask(text, mask_unit_refs=True)
                msg, is_new = await conv_svc.append_message(
                    tenant_id=tenant_id,
                    conversation_id=conv.id,
                    role="customer",
                    raw_text=text,
                    masked_text=masked_in,
                    channel=channel,
                    language=conv.language,
                    client_turn_id=client_turn_id,
                )
                if not is_new:
                    await s.commit()
                    return TurnResponse(
                        conversation_id=conv.id, state=conv.state, messages=[], outcome=conv.outcome
                    )

                await conv_svc.timeline.record(
                    tenant_id=tenant_id,
                    shipment_id=shipment.id,
                    conversation_id=conv.id,
                    awb=shipment.awb,
                    event_type="CUSTOMER_REPLIED",
                    source="agent",
                    actor="customer",
                    detail=f"Customer message received (turn {msg.turn_no})",
                    metadata={"turn_no": msg.turn_no},
                )
                await conv_svc.timeline.record(
                    tenant_id=tenant_id,
                    shipment_id=shipment.id,
                    conversation_id=conv.id,
                    awb=shipment.awb,
                    event_type="PII_MASKED",
                    source="safety",
                    actor="system",
                    detail="Input masked prior to NLU/trace persistence",
                )

                # Priority 1: Already OPTED_OUT -> silent forever
                if (
                    conv.state == "OPTED_OUT"
                    or shipment.opted_out
                    or shipment.opt_out_requested_at is not None
                ):
                    await s.commit()
                    return TurnResponse(
                        conversation_id=conv.id,
                        state="OPTED_OUT",
                        messages=[],
                        outcome=conv.outcome or "opt_out",
                    )

                # Priority 2: Human takeover -> AI completely silent
                if conv.human_takeover or conv.state == "HUMAN_TAKEOVER":
                    await s.commit()
                    return TurnResponse(
                        conversation_id=conv.id,
                        state="HUMAN_TAKEOVER",
                        messages=[],
                        outcome=conv.outcome,
                    )

                # Resume from REMINDER_SENT cleanly
                active_state = conv.previous_state if conv.state == "REMINDER_SENT" else conv.state
                if conv.state == "REMINDER_SENT":
                    conv.state = active_state or "COLLECTING"
                    conv.previous_state = None
                conv.next_reminder_at = None

                # Flag prompt injection on timeline without letting it alter policy
                if is_prompt_injection(text):
                    await conv_svc.timeline.record(
                        tenant_id=tenant_id,
                        shipment_id=shipment.id,
                        conversation_id=conv.id,
                        awb=shipment.awb,
                        event_type="GUARDRAIL_BLOCKED",
                        source="safety",
                        actor="system",
                        detail="Prompt injection pattern neutralized",
                    )

                # Step 3-4: Local-first NLU (zero PII leaves backend!)
                extracted = parse_customer_turn_local(
                    text,
                    current_state=conv.state,
                    active_language=conv.language,  # type: ignore[arg-type]
                    today_ist=today_ist,
                )
                usage = LLMUsage(provider="local_nlu", model="deterministic-v1")

                # Optional LLM fallback ONLY when local parser returns low confidence clarify
                if (
                    extracted.intent == "clarify"
                    and extracted.confidence == 0.0
                    and not isinstance(self.llm, MockRuleProvider)
                    and not is_prompt_injection(text)
                ):
                    recent = await MessageRepository(s).list_for_conversation(conv.id)
                    req = ExtractionRequest(
                        conversation_id=str(conv.id),
                        reason_code=conv.reason_code,  # type: ignore[arg-type]
                        current_state=conv.state,
                        active_language=extracted.detected_language,
                        today_ist=today_ist,
                        pending_action=conv.pending_action,
                        pending_summary_masked=conv.pending_summary_masked,
                        recent_turns_masked=[
                            {"role": m.role, "text": m.masked_text} for m in recent[-4:]
                        ],
                        customer_message_masked=llm_masked_in,
                    )
                    try:
                        llm_ext, usage = await self.llm.extract(req)
                        # Restore [UNIT_REF] strictly inside backend memory
                        if llm_ext.address_line1:
                            llm_ext.address_line1 = vault.unmask(llm_ext.address_line1)
                        extracted = llm_ext
                    except Exception as exc:
                        logger.warning(
                            "LLM extract fallback failed; keeping clarify",
                            extra={"structured": {"error_type": type(exc).__name__}},
                        )

                lang: LanguageCode = extracted.detected_language
                conv.language = lang
                safe_ext_dump = extracted.model_dump(mode="json")
                # Scrub street text from llm_traces!
                safe_ext_dump["address_line1"] = bool(extracted.address_line1)
                safe_ext_dump["landmark"] = bool(extracted.landmark)
                await self._record_trace(
                    s,
                    conv=conv,
                    stage="extract",
                    prompt_masked=llm_masked_in,
                    response_json=safe_ext_dump,
                    usage=usage,
                )

                reply_text: str | None = None
                tms_key = await TenantService(s, self.crypto).decrypt_tms_key(tenant_id)
                client = await self.registry.get_client(tms_key)
                pending_draft: dict[str, Any] = (
                    self.crypto.decrypt_json(conv.pending_payload_encrypted)
                    if conv.pending_payload_encrypted
                    else {}
                )

                # Priority 3: Immediate STOP opt-out (no confirmation required)
                if extracted.intent == "opt_out":
                    shipment.opt_out_requested_at = datetime.now(UTC)
                    pending_write = {
                        "action": "opt_out",
                        "payload": {},
                        "intent_version": conv.intent_version,
                        "lang": lang,
                        "tone": tone,
                        "ops": ops,
                    }

                # Priority 4: Abuse -> polite close, NO write-back
                elif extracted.intent == "abuse":
                    conv.state = "CLOSED_ABUSE"
                    conv.outcome = "close_politely"
                    conv.resolved_at = datetime.now(UTC)
                    conv.pending_action = None
                    conv.pending_payload_encrypted = None
                    conv.pending_summary_masked = None
                    reply_text = render_template(
                        lang, tone, ReplySpec(action_type="close_politely", ops_contact_label=ops)
                    )

                # Priority 5: Discount/refund bait -> deterministic no-promise refusal
                elif extracted.intent == "ask_discount_or_refund":
                    await conv_svc.timeline.record(
                        tenant_id=tenant_id,
                        shipment_id=shipment.id,
                        conversation_id=conv.id,
                        awb=shipment.awb,
                        event_type="GUARDRAIL_BLOCKED",
                        source="safety",
                        actor="system",
                        detail="Discount/refund demand handled with no-promise template",
                    )
                    reply_text = render_template(
                        lang, tone, ReplySpec(action_type="no_promise", ops_contact_label=ops)
                    )

                # Priority 6: Already terminal (except post-address_update optional slot)
                elif conv.state == "CLOSED_ABUSE" or (
                    conv.state == "RESOLVED" and conv.outcome != "address_update"
                ):
                    reply_text = render_template(
                        lang, tone, ReplySpec(action_type="close_politely", ops_contact_label=ops)
                    )

                # Off-topic redirect
                elif extracted.intent == "off_topic":
                    reply_text = render_template(
                        lang, tone, ReplySpec(action_type="redirect", ops_contact_label=ops)
                    )

                # State: AWAITING_CONFIRMATION
                elif conv.state == "AWAITING_CONFIRMATION" and extracted.intent == "confirm_yes":
                    if not conv.pending_action:
                        conv.state = "COLLECTING"
                        reply_text = render_template(
                            lang, tone, ReplySpec(action_type="clarify", ops_contact_label=ops)
                        )
                    elif self.disable_auto_writeback:
                        conv.state = "NEEDS_OPS_RECONCILIATION"
                        reply_text = render_template(
                            lang,
                            tone,
                            ReplySpec(action_type="writeback_failed", ops_contact_label=ops),
                        )
                    else:
                        pending_write = {
                            "action": conv.pending_action,
                            "payload": pending_draft,
                            "intent_version": conv.intent_version,
                            "lang": lang,
                            "tone": tone,
                            "ops": ops,
                        }

                elif conv.state == "AWAITING_CONFIRMATION" and extracted.intent == "confirm_no":
                    conv.state = "COLLECTING"
                    conv.pending_action = None
                    conv.pending_payload_encrypted = None
                    conv.pending_summary_masked = None
                    reply_text = render_template(
                        lang, tone, ReplySpec(action_type="clarify", ops_contact_label=ops)
                    )

                # State: AWAITING_PINCODE_FIX (or new address/pincode)
                elif (
                    conv.state == "AWAITING_PINCODE_FIX"
                    and extracted.intent in ("provide_pincode", "address_update")
                    and extracted.pincode
                ):
                    reply_text = await self._handle_pincode_and_address(
                        s,
                        conv=conv,
                        shipment=shipment,
                        client=client,
                        conv_svc=conv_svc,
                        lang=lang,
                        tone=tone,
                        ops=ops,
                        line1=extracted.address_line1 or pending_draft.get("line1"),
                        landmark=extracted.landmark or pending_draft.get("landmark"),
                        pincode=extracted.pincode,
                        city=extracted.city or shipment.city or "",
                    )

                # Handle collecting / amending actions (incl. optional slot after ADDRESS_UPDATED)
                elif extracted.intent == "prepaid":
                    if not is_action_allowed_for_brand("prepaid", allowed_actions):
                        reply_text = render_template(
                            lang,
                            tone,
                            ReplySpec(action_type="action_disallowed", ops_contact_label=ops),
                        )
                    else:
                        self._stage_confirmation(
                            conv, action="prepaid", payload={"mode": "prepaid"}, summary="prepaid"
                        )
                        await conv_svc.timeline.record(
                            tenant_id=tenant_id,
                            shipment_id=shipment.id,
                            conversation_id=conv.id,
                            awb=shipment.awb,
                            event_type="CONFIRMATION_REQUESTED",
                            source="agent",
                            actor="ai_agent",
                            detail="Confirmation requested for prepaid switch",
                        )
                        reply_text = render_template(
                            lang,
                            tone,
                            ReplySpec(
                                action_type="confirm_action",
                                facts={"action": "prepaid"},
                                ops_contact_label=ops,
                            ),
                        )

                elif extracted.intent == "rto":
                    if not is_action_allowed_for_brand("rto", allowed_actions):
                        reply_text = render_template(
                            lang,
                            tone,
                            ReplySpec(action_type="action_disallowed", ops_contact_label=ops),
                        )
                    else:
                        reason_txt = (
                            "Customer states order not placed"
                            if extracted.rto_reason == "not_ordered"
                            else "Customer refused / no longer needed"
                        )
                        self._stage_confirmation(
                            conv,
                            action="rto",
                            payload={"reason": reason_txt},
                            summary=f"rto={extracted.rto_reason or 'refused'}",
                        )
                        await conv_svc.timeline.record(
                            tenant_id=tenant_id,
                            shipment_id=shipment.id,
                            conversation_id=conv.id,
                            awb=shipment.awb,
                            event_type="CONFIRMATION_REQUESTED",
                            source="agent",
                            actor="ai_agent",
                            detail="Confirmation requested for RTO",
                        )
                        reply_text = render_template(
                            lang,
                            tone,
                            ReplySpec(
                                action_type="confirm_action",
                                facts={"action": "rto"},
                                ops_contact_label=ops,
                            ),
                        )

                elif extracted.intent == "address_update":
                    if not is_action_allowed_for_brand("address_update", allowed_actions):
                        reply_text = render_template(
                            lang,
                            tone,
                            ReplySpec(action_type="action_disallowed", ops_contact_label=ops),
                        )
                    else:
                        reply_text = await self._handle_pincode_and_address(
                            s,
                            conv=conv,
                            shipment=shipment,
                            client=client,
                            conv_svc=conv_svc,
                            lang=lang,
                            tone=tone,
                            ops=ops,
                            line1=extracted.address_line1 or pending_draft.get("line1"),
                            landmark=extracted.landmark or pending_draft.get("landmark"),
                            pincode=extracted.pincode or pending_draft.get("pincode"),
                            city=extracted.city or shipment.city or "",
                        )

                elif extracted.intent == "reattempt":
                    if shipment.status == "RTO_CONFIRMED":
                        # Stage 3 Probe 2 catch: sandbox allows overwriting RTO_CONFIRMED!
                        reply_text = render_template(
                            lang,
                            tone,
                            ReplySpec(action_type="action_disallowed", ops_contact_label=ops),
                        )
                    elif not is_action_allowed_for_brand("reattempt", allowed_actions):
                        reply_text = render_template(
                            lang,
                            tone,
                            ReplySpec(action_type="action_disallowed", ops_contact_label=ops),
                        )
                    else:
                        # Bump intent_version if customer volunteers slot after ADDRESS_UPDATED
                        if conv.state == "RESOLVED" and conv.outcome == "address_update":
                            conv.intent_version += 1
                            conv.state = "COLLECTING"
                        reply_text = await self._handle_reattempt(
                            conv=conv,
                            shipment=shipment,
                            conv_svc=conv_svc,
                            lang=lang,
                            tone=tone,
                            ops=ops,
                            extracted=extracted,
                            pending_draft=pending_draft,
                            today_ist=today_ist,
                        )

                else:
                    # Low confidence / ambiguous / vague "ok" -> NEVER mutate!
                    if conv.state == "GREETING_SENT":
                        conv.state = "COLLECTING"
                    reply_text = render_template(
                        lang, tone, ReplySpec(action_type="clarify", ops_contact_label=ops)
                    )

                if pending_write is None and reply_text is not None:
                    reply_text, blocked = self._guard_reply(reply_text, lang, tone, ops)
                    if blocked:
                        await conv_svc.timeline.record(
                            tenant_id=tenant_id,
                            shipment_id=shipment.id,
                            conversation_id=conv.id,
                            awb=shipment.awb,
                            event_type="GUARDRAIL_BLOCKED",
                            source="safety",
                            actor="system",
                            detail="Outgoing no-promise guardrail replaced unsafe text",
                        )
                    await conv_svc.append_message(
                        tenant_id=tenant_id,
                        conversation_id=conv.id,
                        role="agent",
                        raw_text=reply_text,
                        masked_text=reply_text,
                        channel=channel,
                        language=lang,
                    )
                    if conv.state in (
                        "GREETING_SENT",
                        "COLLECTING",
                        "AWAITING_PINCODE_FIX",
                        "AWAITING_CONFIRMATION",
                    ):
                        conv.next_reminder_at = datetime.now(UTC) + timedelta(
                            minutes=self.reminder_after_minutes
                        )
                    await s.commit()
                    return TurnResponse(
                        conversation_id=conv.id,
                        state=conv.state,
                        messages=[reply_text],
                        outcome=conv.outcome,
                    )

                await s.commit()
            finally:
                sensitive_literals_ctx.reset(lit_token)

        # --- Phase 2: Synchronous idempotent TMS write-back (NO DB lock held!) ---
        assert pending_write is not None
        action = pending_write["action"]
        payload = pending_write["payload"]
        lang = pending_write["lang"]
        tone = pending_write["tone"]
        ops = pending_write["ops"]

        try:
            exec_res = await self.executor.execute_action(
                tenant_id=tenant_id,
                shipment_id=shipment.id,
                conversation_id=conversation_id,
                action=action,
                payload=payload,
                intent_version=pending_write["intent_version"],
            )
        except OptedOutError:
            async with self.session_factory() as s2:
                c_svc = ConversationStateService(s2, self.crypto)
                conv = await c_svc.get_conversation(tenant_id, conversation_id)
                conv.state = "OPTED_OUT"
                conv.outcome = "opt_out"
                await s2.commit()
                return TurnResponse(
                    conversation_id=conv.id, state="OPTED_OUT", messages=[], outcome="opt_out"
                )
        except ConcurrentActionConflictError:
            async with self.session_factory() as s2:
                c_svc = ConversationStateService(s2, self.crypto)
                conv = await c_svc.get_conversation(tenant_id, conversation_id)
                msg_text = render_template(
                    lang, tone, ReplySpec(action_type="writeback_failed", ops_contact_label=ops)
                )
                await s2.commit()
                return TurnResponse(
                    conversation_id=conv.id,
                    state=conv.state,
                    messages=[msg_text],
                    outcome=conv.outcome,
                )

        # --- Phase 3: Persist verified outcome & render confirmation reply ---
        async with self.session_factory() as s3:
            c_svc = ConversationStateService(s3, self.crypto)
            conv = await c_svc.get_conversation(tenant_id, conversation_id)
            if action == "opt_out":
                conv.state = "OPTED_OUT"
                conv.outcome = "opt_out"
                conv.resolved_at = datetime.now(UTC)
                conv.next_reminder_at = None
                conv.pending_action = None
                conv.pending_payload_encrypted = None
                conv.pending_summary_masked = None
                reply = render_template(
                    lang, tone, ReplySpec(action_type="opt_out_confirmed", ops_contact_label=ops)
                )
            elif exec_res.status in ("SUCCEEDED", "RECONCILED_SUCCEEDED"):
                conv.state = "RESOLVED"
                conv.outcome = action
                conv.resolved_at = datetime.now(UTC)
                conv.next_reminder_at = None
                conv.pending_action = None
                conv.pending_payload_encrypted = None
                conv.pending_summary_masked = None
                facts: dict[str, str | int | bool | None] = {"action": action}
                if action == "reattempt":
                    facts["date"] = payload.get("date")
                    facts["slot"] = payload.get("slot")
                elif action == "address_update":
                    facts["pincode"] = payload.get("pincode")
                elif action == "prepaid":
                    facts["payment_link"] = (exec_res.sanitized_response or {}).get("payment_link")
                reply = render_template(
                    lang,
                    tone,
                    ReplySpec(
                        action_type="resolved",
                        facts=facts,
                        ops_contact_label=ops,
                        offer_optional_slot=(action == "address_update"),
                    ),
                )
            elif exec_res.error_code == "OPTED_OUT":
                conv.state = "OPTED_OUT"
                conv.outcome = "opt_out"
                conv.resolved_at = datetime.now(UTC)
                conv.next_reminder_at = None
                reply = render_template(
                    lang, tone, ReplySpec(action_type="opt_out_confirmed", ops_contact_label=ops)
                )
            elif exec_res.status == "REJECTED":
                conv.state = "COLLECTING"
                conv.pending_action = None
                conv.pending_payload_encrypted = None
                conv.pending_summary_masked = None
                if exec_res.error_code in ("BAD_PINCODE", "NOT_SERVICEABLE"):
                    reply = render_template(
                        lang,
                        tone,
                        ReplySpec(
                            action_type="reject_pincode",
                            facts={
                                "pincode": payload.get("pincode"),
                                "reason": "unserviceable"
                                if exec_res.error_code == "NOT_SERVICEABLE"
                                else "invalid",
                            },
                            ops_contact_label=ops,
                        ),
                    )
                elif exec_res.error_code in ("SUNDAY", "BAD_DATE"):
                    reply = render_template(
                        lang,
                        tone,
                        ReplySpec(
                            action_type="reject_date",
                            facts={"reason": exec_res.error_code, "suggested_date": ""},
                            ops_contact_label=ops,
                        ),
                    )
                else:
                    reply = render_template(
                        lang, tone, ReplySpec(action_type="writeback_failed", ops_contact_label=ops)
                    )
            else:
                # NEEDS_RECONCILIATION -> NEVER claim success!
                conv.state = "NEEDS_OPS_RECONCILIATION"
                conv.next_reminder_at = None
                reply = render_template(
                    lang, tone, ReplySpec(action_type="writeback_failed", ops_contact_label=ops)
                )

            reply, _ = self._guard_reply(reply, lang, tone, ops)
            await c_svc.append_message(
                tenant_id=tenant_id,
                conversation_id=conv.id,
                role="agent",
                raw_text=reply,
                masked_text=reply,
                channel=channel,
                language=lang,
            )
            await s3.commit()
            return TurnResponse(
                conversation_id=conv.id,
                state=conv.state,
                messages=[reply],
                outcome=conv.outcome,
            )

    def _stage_confirmation(
        self,
        conv: Conversation,
        *,
        action: str,
        payload: dict[str, Any],
        summary: str,
    ) -> None:
        conv.state = "AWAITING_CONFIRMATION"
        conv.pending_action = action
        conv.pending_payload_encrypted = self.crypto.encrypt_json(payload)
        conv.pending_summary_masked = summary

    async def _handle_pincode_and_address(
        self,
        session: AsyncSession,
        *,
        conv: Conversation,
        shipment: Shipment,
        client: Any,
        conv_svc: ConversationStateService,
        lang: LanguageCode,
        tone: BrandTone,
        ops: str,
        line1: str | None,
        landmark: str | None,
        pincode: str | None,
        city: str,
    ) -> str:
        draft: dict[str, Any] = {
            "line1": line1,
            "landmark": landmark,
            "city": city,
            "pincode": pincode,
        }
        conv.pending_action = "address_update"
        conv.pending_payload_encrypted = self.crypto.encrypt_json(draft)
        conv.pending_summary_masked = (
            f"has_line1={bool(line1)},has_landmark={bool(landmark)},pin={pincode or 'missing'}"
        )

        if not line1:
            conv.state = "COLLECTING"
            return render_template(
                lang,
                tone,
                ReplySpec(
                    action_type="ask_missing",
                    facts={"missing": "address_line1"},
                    ops_contact_label=ops,
                ),
            )
        if not landmark:
            conv.state = "COLLECTING"
            return render_template(
                lang,
                tone,
                ReplySpec(
                    action_type="ask_missing", facts={"missing": "landmark"}, ops_contact_label=ops
                ),
            )
        if not pincode:
            conv.state = "AWAITING_PINCODE_FIX"
            return render_template(
                lang,
                tone,
                ReplySpec(
                    action_type="ask_missing", facts={"missing": "pincode"}, ops_contact_label=ops
                ),
            )

        pin_res = await PincodeService(session).check(pincode, client)
        if not pin_res.valid:
            conv.state = "AWAITING_PINCODE_FIX"
            await conv_svc.timeline.record(
                tenant_id=conv.tenant_id,
                shipment_id=shipment.id,
                conversation_id=conv.id,
                awb=shipment.awb,
                event_type="PINCODE_REJECTED",
                source="system",
                actor="system",
                detail=f"Invalid pincode rejected ({pincode})",
                metadata={"pincode": pincode, "valid": False, "serviceable": False},
            )
            return render_template(
                lang,
                tone,
                ReplySpec(
                    action_type="reject_pincode",
                    facts={"pincode": pincode, "reason": "invalid"},
                    ops_contact_label=ops,
                ),
            )
        if not pin_res.serviceable:
            conv.state = "AWAITING_PINCODE_FIX"
            await conv_svc.timeline.record(
                tenant_id=conv.tenant_id,
                shipment_id=shipment.id,
                conversation_id=conv.id,
                awb=shipment.awb,
                event_type="PINCODE_REJECTED",
                source="system",
                actor="system",
                detail=f"Unserviceable pincode rejected ({pincode})",
                metadata={"pincode": pincode, "valid": True, "serviceable": False},
            )
            return render_template(
                lang,
                tone,
                ReplySpec(
                    action_type="reject_pincode",
                    facts={"pincode": pincode, "reason": "unserviceable"},
                    ops_contact_label=ops,
                ),
            )

        await conv_svc.timeline.record(
            tenant_id=conv.tenant_id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            awb=shipment.awb,
            event_type="PINCODE_CHECKED",
            source="system",
            actor="system",
            detail=f"Pincode {pincode} verified serviceable",
            metadata={"pincode": pincode, "from_cache": pin_res.from_cache},
        )
        self._stage_confirmation(
            conv,
            action="address_update",
            payload={"line1": line1, "landmark": landmark, "city": city, "pincode": pincode},
            summary=f"address_update pin={pincode}",
        )
        await conv_svc.timeline.record(
            tenant_id=conv.tenant_id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            awb=shipment.awb,
            event_type="CONFIRMATION_REQUESTED",
            source="agent",
            actor="ai_agent",
            detail=f"Confirmation requested for address update (pin={pincode})",
        )
        return render_template(
            lang,
            tone,
            ReplySpec(
                action_type="confirm_action",
                facts={
                    "action": "address_update",
                    "line1": line1,
                    "landmark": landmark,
                    "pincode": pincode,
                },
                ops_contact_label=ops,
            ),
        )

    async def _handle_reattempt(
        self,
        *,
        conv: Conversation,
        shipment: Shipment,
        conv_svc: ConversationStateService,
        lang: LanguageCode,
        tone: BrandTone,
        ops: str,
        extracted: ExtractionResult,
        pending_draft: dict[str, Any],
        today_ist: Any,
    ) -> str:
        if extracted.confidence < MIN_MUTATION_CONFIDENCE:
            conv.state = "COLLECTING"
            return render_template(
                lang, tone, ReplySpec(action_type="clarify", ops_contact_label=ops)
            )

        slot = extracted.slot or pending_draft.get("slot")
        date_val = validate_reattempt_date(
            day_offset=extracted.day_offset,
            requested_date=extracted.requested_date,
            today_ist=today_ist,
        )
        resolved_date = date_val.resolved_date
        if not date_val.ok and date_val.error_code != "MISSING_DATE":
            await conv_svc.timeline.record(
                tenant_id=conv.tenant_id,
                shipment_id=shipment.id,
                conversation_id=conv.id,
                awb=shipment.awb,
                event_type="DATE_REJECTED",
                source="system",
                actor="system",
                detail=f"Date rejected ({date_val.error_code})",
                metadata={"error_code": date_val.error_code},
            )
            conv.state = "COLLECTING"
            return render_template(
                lang,
                tone,
                ReplySpec(
                    action_type="reject_date",
                    facts={
                        "reason": date_val.error_code,
                        "suggested_date": date_val.suggested_date.isoformat()
                        if date_val.suggested_date
                        else "",
                    },
                    ops_contact_label=ops,
                ),
            )

        if resolved_date is None and pending_draft.get("date"):
            from datetime import date as _date

            resolved_date = _date.fromisoformat(pending_draft["date"])

        if resolved_date is None:
            conv.pending_action = "reattempt"
            conv.pending_payload_encrypted = self.crypto.encrypt_json({"slot": slot})
            conv.state = "COLLECTING"
            return render_template(
                lang,
                tone,
                ReplySpec(
                    action_type="ask_missing", facts={"missing": "date"}, ops_contact_label=ops
                ),
            )
        if not slot or slot not in VALID_SLOTS:
            conv.pending_action = "reattempt"
            conv.pending_payload_encrypted = self.crypto.encrypt_json(
                {"date": resolved_date.isoformat()}
            )
            conv.state = "COLLECTING"
            return render_template(
                lang,
                tone,
                ReplySpec(
                    action_type="ask_missing", facts={"missing": "slot"}, ops_contact_label=ops
                ),
            )

        payload = {
            "date": resolved_date.isoformat(),
            "slot": slot,
            "note": DEFAULT_REATTEMPT_NOTE,
        }
        self._stage_confirmation(
            conv,
            action="reattempt",
            payload=payload,
            summary=f"reattempt {resolved_date.isoformat()} {slot}",
        )
        await conv_svc.timeline.record(
            tenant_id=conv.tenant_id,
            shipment_id=shipment.id,
            conversation_id=conv.id,
            awb=shipment.awb,
            event_type="CONFIRMATION_REQUESTED",
            source="agent",
            actor="ai_agent",
            detail=f"Confirmation requested for reattempt ({resolved_date.isoformat()} {slot})",
        )
        return render_template(
            lang,
            tone,
            ReplySpec(
                action_type="confirm_action",
                facts={"action": "reattempt", "date": resolved_date.isoformat(), "slot": slot},
                ops_contact_label=ops,
            ),
        )

    async def trigger_silence_timeout(
        self,
        *,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> TurnResponse:
        """Enforce strictly 1 reminder max, then escalate to ESCALATED_NO_REPLY."""
        async with self.session_factory() as s:
            conv_svc = ConversationStateService(s, self.crypto)
            conv = await conv_svc.get_conversation(tenant_id, conversation_id)
            shipment = await conv_svc.shipments.get_for_update(tenant_id, conv.shipment_id)
            assert shipment is not None

            if (
                shipment.opted_out
                or shipment.opt_out_requested_at is not None
                or conv.human_takeover
                or conv.state
                in (
                    "OPTED_OUT",
                    "CLOSED_ABUSE",
                    "RESOLVED",
                    "ESCALATED_NO_REPLY",
                    "HUMAN_TAKEOVER",
                    "NEEDS_OPS_RECONCILIATION",
                )
            ):
                await s.commit()
                return TurnResponse(
                    conversation_id=conv.id, state=conv.state, messages=[], outcome=conv.outcome
                )

            tone, _, _, ops = await self._load_brand(s, conv.brand_name)
            lang: LanguageCode = conv.language  # type: ignore[assignment]

            if conv.reminder_count == 0:
                conv.previous_state = conv.state
                conv.state = "REMINDER_SENT"
                conv.reminder_count = 1
                conv.next_reminder_at = datetime.now(UTC) + timedelta(
                    minutes=self.escalate_after_minutes
                )
                reminder = render_template(
                    lang, tone, ReplySpec(action_type="reminder", ops_contact_label=ops)
                )
                await conv_svc.append_message(
                    tenant_id=tenant_id,
                    conversation_id=conv.id,
                    role="agent",
                    raw_text=reminder,
                    masked_text=reminder,
                    channel="chat",
                    language=lang,
                )
                await conv_svc.timeline.record(
                    tenant_id=tenant_id,
                    shipment_id=shipment.id,
                    conversation_id=conv.id,
                    awb=shipment.awb,
                    event_type="REMINDER_SENT",
                    source="agent",
                    actor="system",
                    detail="Single reminder sent after customer silence",
                )
                await s.commit()
                return TurnResponse(
                    conversation_id=conv.id, state="REMINDER_SENT", messages=[reminder]
                )

            conv.state = "ESCALATED_NO_REPLY"
            conv.outcome = "escalated_no_reply"
            conv.next_reminder_at = None
            await conv_svc.timeline.record(
                tenant_id=tenant_id,
                shipment_id=shipment.id,
                conversation_id=conv.id,
                awb=shipment.awb,
                event_type="ESCALATED_NO_REPLY",
                source="system",
                actor="system",
                detail="Escalated to Ops queue after 1 unanswered reminder",
            )
            await s.commit()
            return TurnResponse(
                conversation_id=conv.id,
                state="ESCALATED_NO_REPLY",
                messages=[],
                outcome="escalated_no_reply",
            )

    async def start_outbound_voice_call(
        self,
        *,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID,
        operator: str = "system",
    ) -> tuple[TurnResponse, VoiceCallSession]:
        """Initiate an outbound voice call (simulator or PSTN) for a non-responding customer."""
        async with self.session_factory() as s:
            conv_svc = ConversationStateService(s, self.crypto)
            conv = await conv_svc.get_conversation(tenant_id, conversation_id)
            shipment = await conv_svc.shipments.get_for_update(tenant_id, conv.shipment_id)
            assert shipment is not None

            if (
                shipment.opted_out
                or shipment.opt_out_requested_at is not None
                or conv.state == "OPTED_OUT"
            ):
                raise OptedOutError("Customer has opted out; outbound voice call blocked")
            if conv.human_takeover or conv.state == "HUMAN_TAKEOVER":
                raise ConcurrentActionConflictError(
                    "Conversation is under human takeover; resume automation first"
                )
            if conv.state not in ("ESCALATED_NO_REPLY", "REMINDER_SENT"):
                raise ConcurrentActionConflictError(
                    f"Voice call is only available for non-responders (current state: {conv.state})"
                )

            tone, _, _, ops = await self._load_brand(s, conv.brand_name)
            lang: LanguageCode = conv.language  # type: ignore[assignment]
            greeting = render_template(
                lang,
                tone,
                ReplySpec(
                    action_type="voice_opening",
                    facts={"brand": conv.brand_name, "awb": shipment.awb},
                    ops_contact_label=ops,
                ),
            )
            greeting, _ = self._guard_reply(greeting, lang, tone, ops)
            session_info = self.voice.start_session(lang=lang, greeting_text=greeting)

            conv.state = conv.previous_state or "COLLECTING"
            conv.previous_state = None
            conv.outcome = None
            conv.next_reminder_at = None

            await conv_svc.append_message(
                tenant_id=tenant_id,
                conversation_id=conv.id,
                role="agent",
                raw_text=greeting,
                masked_text=greeting,
                channel="voice_sim",
                language=lang,
            )
            await conv_svc.timeline.record(
                tenant_id=tenant_id,
                shipment_id=shipment.id,
                conversation_id=conv.id,
                awb=shipment.awb,
                event_type="VOICE_CALL_STARTED",
                source="ops",
                actor=f"operator:{operator}",
                detail=f"Outbound voice call started ({self.voice.provider_name}, lang={lang})",
                metadata={
                    "call_id": session_info.call_id,
                    "provider": session_info.provider,
                    "bcp47_lang": session_info.bcp47_lang,
                },
            )
            await s.commit()
            return (
                TurnResponse(
                    conversation_id=conv.id,
                    state=conv.state,
                    messages=[greeting],
                    outcome=conv.outcome,
                ),
                session_info,
            )

    async def end_outbound_voice_call(
        self,
        *,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID,
        operator: str = "system",
        reason: str = "completed",
    ) -> TurnResponse:
        """Record completion of an outbound voice call on the shipment timeline."""
        async with self.session_factory() as s:
            conv_svc = ConversationStateService(s, self.crypto)
            conv = await conv_svc.get_conversation(tenant_id, conversation_id)
            shipment = await conv_svc.shipments.get_for_update(tenant_id, conv.shipment_id)
            assert shipment is not None
            await conv_svc.timeline.record(
                tenant_id=tenant_id,
                shipment_id=shipment.id,
                conversation_id=conv.id,
                awb=shipment.awb,
                event_type="VOICE_CALL_ENDED",
                source="ops",
                actor=f"operator:{operator}",
                detail=f"Outbound voice call ended ({reason}, state={conv.state})",
                metadata={"reason": reason, "final_state": conv.state},
            )
            await s.commit()
            return TurnResponse(
                conversation_id=conv.id,
                state=conv.state,
                messages=[],
                outcome=conv.outcome,
            )

    async def lookup_conversation_tenant(self, conversation_id: uuid.UUID) -> uuid.UUID:
        """Internal helper for eval message endpoint (only takes conversation_id + text)."""
        async with self.session_factory() as s:
            stmt = select(Conversation.tenant_id).where(Conversation.id == conversation_id)
            tid = (await s.execute(stmt)).scalar_one_or_none()
            if tid is None:
                raise NotFoundError("Conversation not found")
            return tid


__all__ = ["ConversationOrchestrator", "TurnResponse", "NDREvent"]
