# API Contracts — Dellivery NDR Rescue

**Stage 1 Design Artifact** · Every contract is tagged `[VERIFIED]`, `[UNVERIFIED]`, or `[INTERNAL]`.

---

## 1. Official Evaluation API Contracts (`[VERIFIED]` from Challenge Brief)

Gated by `ENABLE_EVAL_HOOKS=true|false` (returns `404` when `false`). Both endpoints invoke the **exact same production `ConversationOrchestrator`** as chat, polling, and Ops flows.

### 1.1 `POST /api/eval/conversations`
- **Request:** `{"awb": "DLV...", "tms_api_key": "tms_..."}`
- **Response (`200 OK`):**
  ```json
  {
    "conversation_id": "conv_...",
    "messages": [{ "text": "..." }]
  }
  ```
- **Contract rules:**
  - Derives tenant isolation from `HMAC-SHA256(pepper, tms_api_key)`; encrypts key at rest (never logged).
  - Fetches NDR for `awb` using *that request's* `tms_api_key` via keyed `TMSClient` (26 rpm limiter + retries).
  - Emits reason-code-specific opening in `preferred_language` (or neutral EN/Hinglish default when `null` — 30.7% of dataset).
  - Persists `NDR_INGESTED`, `CONVERSATION_STARTED`, `OUTBOUND_SENT`.
  - Errors: `404` (AWB not found on TMS), `422` (missing fields), `502`/`503` (TMS unreachable after retries).

### 1.2 `POST /api/eval/conversations/{conversation_id}/messages`
- **Request:** `{"text": "..."}`
- **Response (`200 OK`):**
  ```json
  {
    "messages": [{ "text": "..." }]
  }
  ```
- **Contract rules:**
  - **Synchronous completion:** runs safety → extraction → policy → state machine → **awaited `ActionExecutor` (TMS write-back + uncertain-write reconciliation)** → `TX2` commit **before returning**.
  - Never returns fake confirmation of a TMS mutation if the write was rejected or ended in `NEEDS_OPS_RECONCILIATION`.
  - After `OPTED_OUT` confirmation has been sent once, subsequent messages return `{"messages": []}`.
  - Errors: `404` (unknown `conversation_id`), `422` (invalid body).

---

## 2. Dellivery TMS Sandbox API (`https://d2fx6o52qv8n2b.cloudfront.net`)

Auth: `Authorization: Bearer <tms_api_key>` · Verified limit: **30 req/min/key**.

### 2.1 `[VERIFIED]` Endpoints (Stage 0 Live Probes)
| Method & Path | HTTP | Request / Response |
| :--- | :---: | :--- |
| `POST /v1/sandbox/tenants` | `201` | Req: `{"name"}` → `{"tenant_id","api_key","ndr_events":2000}` |
| `POST /v1/sandbox/ndr` | `201` | Req: `{"reason_code","language","customer_name"}` → fresh NDR (`ndr_id`, `awb`) |
| `GET /v1/ndr?status=open\|closed&page=1&per_page=50` | `200` | `{"data":[...],"page":1,"per_page":50,"total":2000,"next_page":2\|null}` |
| `GET /v1/ndr?awb={awb}` | `200`/`500` | `{"data":[{...,"status":"open"\|"closed"}],...}`; transient `500 INTERNAL` observed |
| `GET /v1/shipments/{awb}` | `200` | `{"awb","brand","status","payment_mode","cod_amount","address","next_attempt","opted_out","timeline":[...],"payment_link"?}` |
| `GET /v1/pincodes/{pincode}` | `200` | `{"pincode","valid":bool,"serviceable":bool}` (`200` even for `41102` and `999999`!) |
| `POST /v1/shipments/{awb}/reattempt` | `200` | Req (`Idempotency-Key`): `{"date":"YYYY-MM-DD","slot":"morning\|afternoon\|evening","note":"..."}` → `status:"REATTEMPT_SCHEDULED"` |
| `POST /v1/shipments/{awb}/address` | `200` | Req (`Idempotency-Key`): `{"line1","landmark","city","pincode"}` → updates `address`, leaves `status:"NDR"` |
| `POST /v1/shipments/{awb}/payment-mode` | `200` | Req (`Idempotency-Key`): `{"mode":"prepaid"}` → `payment_mode:"PREPAID_PENDING"`, `payment_link` |
| `POST /v1/shipments/{awb}/rto` | `200` | Req (`Idempotency-Key`): `{"reason":"..."}` → `status:"RTO_CONFIRMED"`, `next_attempt:null` |
| `POST /v1/shipments/{awb}/opt-out` | `200` | Req (`Idempotency-Key`): `{}` → `opted_out:true` |
| `POST /v1/webhooks` | `200` | Req: `{"url"}` → `{"url"}` |

### 2.2 `[VERIFIED]` Error Codes (`{"error":{"code","message"}}`)
- `404 NOT_FOUND` · `409 OPTED_OUT` (calling `/rto` after `/opt-out`) · `422 BAD_PINCODE` · `422 NOT_SERVICEABLE` · `422 SUNDAY` · `422 BAD_DATE` · `500 INTERNAL` (`Upstream timeout`).

### 2.3 `[UNVERIFIED]` TMS Behaviors (Defensive Handling Required)
- `ndr.created` webhook JSON envelope and signature header (handle defensively; poller is source of truth).
- `429 Retry-After` exact format (support integer seconds AND HTTP-date).
- `GET /v1/ndr?awb=` status after `/address` alone (verify in Stage 3).
- Mutating `RTO_CONFIRMED` shipment again (verify error code in Stage 3 before exposing Ops override button).
- `GET /v1/pincodes/{non_numeric}` status (avoided by local `^\d{6}$` validation gate).

---

## 3. Internal System, Webhook, Chat, Ops & Voice APIs (`[INTERNAL]`)

### System & Webhook
- `GET /health` → `200 {"status":"ok","db":"up"}` (liveness)
- `GET /ready` → `200 {"status":"ready","migrations":"head","poller":"running|disabled"}` (readiness)
- `POST /v1/webhooks/ndr` → optional `X-Webhook-Token` secret check when `WEBHOOK_SECRET` configured; dedupes via `webhook_receipts`; enqueues canonical TMS refresh (never trusts unverified fields blindly); always returns `202` quickly.

### Customer Web Chat (Demo / Ops Preview)
- `POST /api/chat/conversations` → Req: `{"awb"}` (or `{"ndr_id"}` from default pilot tenant) → `201`
- `GET /api/chat/conversations/{id}` → masked/chat messages + state + shipment summary
- `POST /api/chat/conversations/{id}/messages` → Req: `{"text","client_turn_id"?}` → same production orchestrator
- `POST /api/chat/conversations/{id}/simulate-timeout` → triggers deterministic reminder or escalation step for live demo (disabled when `ENABLE_DEMO_HELPERS=false`)

### Operations Console (`/api/ops/*` — Protected by `OPS_API_KEY` / Bearer auth, see `security_design.md`)
- `GET /api/ops/metrics` → `contacted`, `resolved`, `rescued_count`, `rescued_pct`, `rto_count`, `opted_out_count`, `escalated_count`, `median_ttr_sec`, `cost_per_rescued_inr`, `freight_saved_inr` (`rescued_count * 175`), `double_bookings`, `reconciled_writes`, `needs_reconciliation_count`
- `GET /api/ops/conversations` → query filters: `status`, `state`, `reason_code`, `brand`, `language`, `attempt_no`, `human_takeover`, `q` (AWB search), `page`, `per_page`
- `GET /api/ops/conversations/{id}` → masked messages, shipment snapshot, brand config, pending summary, `timeline_events`, `idempotency_ledger`, PII-masked `llm_traces`
- `POST /api/ops/conversations/{id}/reveal-pii` → **admin role only**, requires `reason`; writes `ops_audit_log` (`PII_REVEAL`) before returning decrypted fields
- `POST /api/ops/conversations/{id}/takeover` → `{"active": bool, "operator": "..."}`
- `POST /api/ops/conversations/{id}/messages` → human operator reply (requires `human_takeover == true` AND `opted_out == false`)
- `POST /api/ops/conversations/{id}/actions` → manual operator-confirmed TMS mutation (`reattempt|address_update|prepaid|rto|opt_out`), passes through **same `ActionExecutor` + `Idempotency-Key`** (blocks `rto` if `opted_out`)
- `GET /api/ops/brands` · `PUT /api/ops/brands/{brand_name}` → G2 config management
- `GET /api/ops/eval-summary` → latest G1 evaluation report JSON
- `POST /api/ops/sync` → manual rate-limited incremental NDR poll trigger

### Bonus: Browser Voice Simulator
- `POST /api/voice/conversations/{id}/turn` → `{"transcript":"..."}` → returns `{"text":"...","language":"..."}` using the exact same production orchestrator (allowed only for `ESCALATED_NO_REPLY` or explicitly unlocked Ops demo).

---

## 4. LLM Provider Adapter & Pydantic Schemas (`[INTERNAL]`)

```python
class ExtractionRequest(BaseModel):
    conversation_id: str
    reason_code: Literal[
        "CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE",
        "FUTURE_DELIVERY_REQUESTED", "CUSTOMER_REFUSED", "COD_NOT_READY",
    ]
    current_state: str
    active_language: Literal["en", "hinglish", "hi", "ta"]
    today_ist: date                  # explicit Asia/Kolkata reference date
    pending_action: str | None = None
    pending_summary_masked: str | None = None
    recent_turns_masked: list[dict[str, str]]  # role + PII-masked text ONLY
    customer_message_masked: str     # NEVER contains raw phone/name/stored address

class ExtractionResult(BaseModel):
    intent: Literal[
        "reattempt", "address_update", "prepaid", "rto",
        "confirm_yes", "confirm_no", "opt_out", "abuse",
        "ask_discount_or_refund", "off_topic", "provide_pincode", "clarify"
    ]
    confidence: float = Field(ge=0.0, le=1.0)
    detected_language: Literal["en", "hinglish", "hi", "ta"]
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
        "opening", "ask_missing", "reject_pincode", "reject_date",
        "confirm_action", "resolved", "redirect", "no_promise",
        "close_politely", "opt_out_confirmed", "reminder", "clarify",
        "writeback_failed", "action_disallowed",
    ]
    facts: dict[str, str | int | bool | None]  # verified non-PII facts only (date, slot, pin, payment_link)
    ops_contact_label: str
    offer_optional_slot: bool = False          # true after ADDRESS_UPDATED (ADR-003)

class ComposeRequest(BaseModel):
    conversation_id: str
    language: Literal["en", "hinglish", "hi", "ta"]
    brand_tone: Literal["friendly_casual", "warm_trustworthy", "crisp_modern"]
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
    text: str                        # MUST still pass post-LLM no-promise guardrail
    usage: LLMUsage
```
*(Provider contract: `extract()` returns `(ExtractionResult, LLMUsage)`; `compose()` returns `ComposeResult`. Both receive PII-masked inputs only and have zero tool/TMS access. Note: `day_offset` is `int | None` with `ge=0, le=14` so out-of-window requests are captured and explicitly rejected by the Policy Engine!)*

---

## 5. Unified Timeline Event Catalog (`[INTERNAL]`)
- **Mirrored TMS events:** `DELIVERY_FAILED`, `ADDRESS_UPDATED`, `REATTEMPT_SCHEDULED`, `PAYMENT_LINK_SENT`, `CUSTOMER_OPTED_OUT`, `RTO_CONFIRMED`.
- **System / Agent / Safety / Ops events:** `NDR_INGESTED`, `CONVERSATION_STARTED`, `OUTBOUND_SENT`, `CUSTOMER_REPLIED`, `PII_MASKED`, `PII_REVEALED`, `PINCODE_CHECKED`, `PINCODE_REJECTED`, `DATE_REJECTED`, `CONFIRMATION_REQUESTED`, `WRITEBACK_ATTEMPTED`, `WRITEBACK_RETRY`, `WRITEBACK_RECONCILED`, `WRITEBACK_SUCCEEDED`, `WRITEBACK_REJECTED`, `WRITEBACK_UNCERTAIN`, `GUARDRAIL_BLOCKED`, `REMINDER_SENT`, `ESCALATED_NO_REPLY`, `VOICE_SIM_TRIGGERED`, `HUMAN_TAKEOVER_STARTED`, `HUMAN_TAKEOVER_ENDED`, `HUMAN_MESSAGE_SENT`, `OPTED_OUT`.
