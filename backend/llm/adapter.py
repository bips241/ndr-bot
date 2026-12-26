"""Pydantic schemas and LLMProvider protocol matching docs/api_contracts.md §4."""

from datetime import date
from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel, Field

LanguageCode = Literal["en", "hinglish", "hi", "ta"]
ReasonCode = Literal[
    "CUSTOMER_NOT_REACHABLE",
    "ADDRESS_ISSUE",
    "FUTURE_DELIVERY_REQUESTED",
    "CUSTOMER_REFUSED",
    "COD_NOT_READY",
]
BrandTone = Literal["friendly_casual", "warm_trustworthy", "crisp_modern"]


class ExtractionRequest(BaseModel):
    conversation_id: str
    reason_code: ReasonCode
    current_state: str
    active_language: LanguageCode
    today_ist: date
    pending_action: str | None = None
    pending_summary_masked: str | None = None
    recent_turns_masked: list[dict[str, str]] = Field(default_factory=list)
    customer_message_masked: str


class ExtractionResult(BaseModel):
    intent: Literal[
        "reattempt",
        "address_update",
        "prepaid",
        "rto",
        "confirm_yes",
        "confirm_no",
        "opt_out",
        "abuse",
        "ask_discount_or_refund",
        "off_topic",
        "provide_pincode",
        "clarify",
    ]
    confidence: float = Field(ge=0.0, le=1.0)
    detected_language: LanguageCode
    day_offset: int | None = Field(default=None, ge=0, le=14)
    requested_date: date | None = None
    slot: Literal["morning", "afternoon", "evening"] | None = None
    address_line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    city: str | None = None
    rto_reason: Literal["not_ordered", "no_longer_needed", "other"] | None = None


class ReplySpec(BaseModel):
    action_type: Literal[
        "opening",
        "voice_opening",
        "ask_missing",
        "reject_pincode",
        "reject_date",
        "confirm_action",
        "resolved",
        "redirect",
        "no_promise",
        "close_politely",
        "opt_out_confirmed",
        "reminder",
        "clarify",
        "writeback_failed",
        "action_disallowed",
    ]
    facts: dict[str, str | int | bool | None] = Field(default_factory=dict)
    ops_contact_label: str
    offer_optional_slot: bool = False


class ComposeRequest(BaseModel):
    conversation_id: str
    language: LanguageCode
    brand_tone: BrandTone
    reply_spec: ReplySpec


class LLMUsage(BaseModel):
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    cost_usd: Decimal = Decimal("0")
    cost_inr: Decimal = Decimal("0")


class ComposeResult(BaseModel):
    text: str
    usage: LLMUsage


class LLMProvider(Protocol):
    """Replaceable LLM adapter interface; never receives raw PII or TMS access."""

    async def extract(self, request: ExtractionRequest) -> tuple[ExtractionResult, LLMUsage]: ...

    async def compose(self, request: ComposeRequest) -> ComposeResult: ...


class MockRuleProvider:
    """Zero-cost deterministic stub used in Stage 2 tests before Stage 4 agent build."""

    async def extract(self, request: ExtractionRequest) -> tuple[ExtractionResult, LLMUsage]:
        result = ExtractionResult(
            intent="clarify",
            confidence=0.0,
            detected_language=request.active_language,
        )
        return result, LLMUsage(provider="mock", model="stub-v0")

    async def compose(self, request: ComposeRequest) -> ComposeResult:
        return ComposeResult(
            text=f"[{request.reply_spec.action_type}]",
            usage=LLMUsage(provider="mock", model="stub-v0"),
        )
