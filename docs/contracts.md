# Technical Contracts — Dellivery NDR Rescue

**Stage 1 Contract Specification** · Every claim is explicitly tagged as `[VERIFIED]`, `[UNVERIFIED]`, or `[INTERNAL]`.

> **Note:** Expanded authoritative Stage 1 specifications now live in [api_contracts.md](./api_contracts.md) (incl. audit fixes for `day_offset: int | None` and `reveal-pii` auth) and [state_machine.md](./state_machine.md) (incl. `WRITING_BACK`, `NEEDS_OPS_RECONCILIATION`, and `previous_state`). This file is kept aligned for continuity.

---

## 1. Official Evaluation API Contracts (`[VERIFIED]` from Challenge Brief)

Gated by environment flag `ENABLE_EVAL_HOOKS=true|false` (returns `404` when `false`). Both endpoints invoke the **exact same production `ConversationOrchestrator`** as the web chat and ops flows.

### 1.1 Start Evaluation Conversation
- **Endpoint:** `POST /api/eval/conversations`
- **Request:**
  ```json
  {
    "awb": "DLV...",
    "tms_api_key": "tms_..."
  }
  ```
- **Response (`200 OK`):**
  ```json
  {
    "conversation_id": "conv_...",
    "messages": [
      { "text": "..." }
    ]
  }
  ```
- **Behavior Contract:**
  - Creates/reuses tenant scope keyed by `sha256(tms_api_key)` (key stored encrypted at rest; never logged).
  - Fetches NDR for `awb` via the keyed `TMSClient` (with retry/backoff).
  - Opens conversation with a reason-code-specific message in `preferred_language` (or clean English/Hinglish default when `preferred_language` is `null`).
  - Records `NDR_INGESTED`, `CONVERSATION_STARTED`, and `OUTBOUND_SENT` timeline events.
  - Errors: `404` if AWB not found in TMS, `502`/`503` if TMS remains unreachable after retries.

### 1.2 Send Customer Turn
- **Endpoint:** `POST /api/eval/conversations/{conversation_id}/messages`
- **Request:**
  ```json
  {
    "text": "..."
  }
  ```
- **Response (`200 OK`):**
  ```json
  {
    "messages": [
      { "text": "..." }
    ]
  }
  ```
- **Behavior Contract:**
  - Acquires DB lock for the conversation's `(tenant_id, awb)`.
  - Runs safety → extraction → policy → state machine → **synchronous `ActionExecutor` (including idempotent TMS write-back & reconciliation if needed)** → DB commit **before returning**.
  - Never returns fabricated confirmation of a TMS mutation if the write failed or remains unverified.
  - After `OPTED_OUT` confirmation was already sent once, subsequent messages are recorded without sending further automated messages (`{"messages": []}`).
  - Errors: `404` if unknown `conversation_id`, `409` only for unrecoverable conflicting state (normally handled gracefully with message reply).

---

## 2. Dellivery TMS Sandbox API Contracts (`https://d2fx6o52qv8n2b.cloudfront.net`)

Auth header: `Authorization: Bearer <tms_api_key>` · Limit: **30 req/min/key**.

### 2.1 Verified Endpoints (`[VERIFIED]` via live Stage 0 probes)
| Method & Path | Status | Verified Request / Response Schema |
| :--- | :---: | :--- |
| `POST /v1/sandbox/tenants` | `201` | Req: `{"name"}` → Res: `{"tenant_id","api_key","ndr_events":2000}` |
| `POST /v1/sandbox/ndr` | `201` | Req: `{"reason_code","language","customer_name"}` → Res: NDR object with fresh `ndr_id`, `awb` |
| `GET /v1/ndr?status=open\|closed&page=1&per_page=50` | `200` | Res: `{"data":[NDR...],"page":1,"per_page":50,"total":2000,"next_page":2\|null}` |
| `GET /v1/ndr?awb={awb}` | `200`/`500` | Res: `{"data":[{...,"status":"open"\|"closed"}],...}`; transient `500 INTERNAL` observed |
| `GET /v1/shipments/{awb}` | `200` | Res: `{"awb","brand","status","payment_mode","cod_amount","address","next_attempt","opted_out","timeline":[...],"payment_link"?}` |
| `GET /v1/pincodes/{pincode}` | `200` | Res: `{"pincode":"...","valid":bool,"serviceable":bool}` (returns `200` even for `41102` and `999999`!) |
| `POST /v1/shipments/{awb}/reattempt` | `200` | Req (`Idempotency-Key`): `{"date":"YYYY-MM-DD","slot":"morning\|afternoon\|evening","note":"..."}` → `status:"REATTEMPT_SCHEDULED"`, `next_attempt:{"date","slot"}` |
| `POST /v1/shipments/{awb}/address` | `200` | Req (`Idempotency-Key`): `{"line1","landmark","city","pincode"}` → updates `address`, leaves `status:"NDR"` |
| `POST /v1/shipments/{awb}/payment-mode` | `200` | Req (`Idempotency-Key`): `{"mode":"prepaid"}` → `payment_mode:"PREPAID_PENDING"`, `payment_link:"https://pay.dellivery.example/{awb}"` |
| `POST /v1/shipments/{awb}/rto` | `200` | Req (`Idempotency-Key`): `{"reason":"..."}` → `status:"RTO_CONFIRMED"`, `next_attempt:null` |
| `POST /v1/shipments/{awb}/opt-out` | `200` | Req (`Idempotency-Key`): `{}` → `opted_out:true` |
| `POST /v1/webhooks` | `200` | Req: `{"url":"..."}` → Res: `{"url":"..."}` |

### 2.2 Verified Error Payloads (`[VERIFIED]`)
All observed errors follow `{"error":{"code":"...","message":"..."}}`:
- `404 NOT_FOUND` — `"No such shipment"`
- `409 OPTED_OUT` — `"Customer opted out of messages"` (when calling `/rto` after `/opt-out`)
- `422 BAD_PINCODE` — `"pincode must be 6 digits"`
- `422 NOT_SERVICEABLE` — `"We do not deliver to this pincode"`
- `422 SUNDAY` — `"No deliveries on Sunday"`
- `422 BAD_DATE` — `"date must be between YYYY-MM-DD and YYYY-MM-DD"` (IST window)
- `500 INTERNAL` — `"Upstream timeout"`

### 2.3 Unverified Details (`[UNVERIFIED]` — Handle Defensively)
- **`ndr.created` webhook body & signature header:** Treat incoming payloads flexibly (accept event envelope or raw NDR fields; if `awb` present, enqueue/fetch canonical state via poller/client rather than trusting unverified webhook fields). Polling remains source of truth.
- **`429 Retry-After` header format:** Parse both numeric seconds and HTTP-date formats.
- **`GET /v1/ndr?awb={awb}` status after `/address`-only:** Verify in Stage 3 (does not affect mutation policy).
- **Repeated `POST /rto` or `POST /address` after `RTO_CONFIRMED`:** Verify error code before building manual Ops overrides.

---

## 3. Internal Ops, Chat & System APIs (`[INTERNAL]`)

| Endpoint | Purpose |
| :--- | :--- |
| `GET /health` | Liveness + DB connectivity check |
| `GET /ready` | Readiness check (DB migrations applied, config valid, poller state) |
| `POST /v1/webhooks/ndr` | Best-effort TMS webhook receiver (deduped via `webhook_receipts`) |
| `POST /api/chat/conversations` | Create interactive web-chat demo conversation (from seeded/synced NDR) |
| `GET /api/chat/conversations/{id}` | Fetch chat transcript & state |
| `POST /api/chat/conversations/{id}/messages` | Customer turn via same production orchestrator |
| `POST /api/chat/conversations/{id}/simulate-timeout` | Demo helper: advances `no_reply` timer to trigger 1 reminder → escalation |
| `GET /api/ops/metrics` | KPI summary (`contacted`, `resolved`, `rescued_pct`, `median_ttr_sec`, `cost_per_rescued_inr`, `freight_saved_inr`, `double_bookings`, `reconciliations`) |
| `GET /api/ops/conversations` | Paginated queue with filters: `status`, `state`, `reason_code`, `brand`, `language`, `attempt_no`, `human_takeover`, `q` (AWB search) |
| `GET /api/ops/conversations/{id}` | Full detail: messages, shipment snapshot, brand config, pending action, `timeline_events`, `idempotency_ledger`, PII-masked `llm_traces` |
| `POST /api/ops/conversations/{id}/takeover` | Toggle `human_takeover` (`{"active": true\|false, "operator": "..."}`) |
| `POST /api/ops/conversations/{id}/messages` | Human operator message (allowed when `human_takeover == true` and `opted_out == false`) |
| `POST /api/ops/conversations/{id}/actions` | Manual operator-confirmed TMS mutation (still uses `ActionExecutor` + `Idempotency-Key`!) |
| `GET /api/ops/brands` · `PUT /api/ops/brands/{brand}` | Read/update G2 per-brand config |
| `GET /api/ops/eval-summary` | Latest G1 eval harness results (if run) |
| `POST /api/ops/sync` | Trigger manual incremental NDR poll (rate-limit safe) |
| `POST /api/voice/conversations/{id}/turn` | Bonus: browser STT/TTS turn routed to same orchestrator (only enabled for `ESCALATED_NO_REPLY` or explicit Ops trigger) |

---

## 4. Conversation State Machine Contract (`[INTERNAL]`)

| State | Allowed Transitions | TMS Write? |
| :--- | :--- | :---: |
| `NEW` | → `GREETING_SENT` | No |
| `GREETING_SENT` | → `COLLECTING` \| `AWAITING_PINCODE_FIX` \| `AWAITING_CONFIRMATION` \| `OPTED_OUT` \| `CLOSED_ABUSE` \| `REMINDER_SENT` \| `HUMAN_TAKEOVER` | Only `OPTED_OUT` |
| `COLLECTING` | → `COLLECTING` \| `AWAITING_PINCODE_FIX` \| `AWAITING_CONFIRMATION` \| `OPTED_OUT` \| `CLOSED_ABUSE` \| `REMINDER_SENT` \| `HUMAN_TAKEOVER` | Only `OPTED_OUT` |
| `AWAITING_PINCODE_FIX` | → `AWAITING_PINCODE_FIX` \| `AWAITING_CONFIRMATION` \| `OPTED_OUT` \| `CLOSED_ABUSE` \| `HUMAN_TAKEOVER` | Only `OPTED_OUT` |
| `AWAITING_CONFIRMATION` | `confirm_yes` → `WRITING_BACK` → `RESOLVED` (`ADDRESS_UPDATED` allows optional follow-up slot → `COLLECTING`)<br/>`confirm_no` / new details → `COLLECTING` \| `AWAITING_CONFIRMATION`<br/>`opt_out` → `OPTED_OUT` · `abuse` → `CLOSED_ABUSE` | Yes (on `confirm_yes` / `opt_out`) |
| `WRITING_BACK` | `TMS 200 / reconciled OK` → `RESOLVED` · `TMS 422` → `COLLECTING` · `TMS 409 OPTED_OUT` → `OPTED_OUT` · `uncertain after retries` → `NEEDS_OPS_RECONCILIATION` | Active outbox lease |
| `NEEDS_OPS_RECONCILIATION` | Operator review → `HUMAN_TAKEOVER` (never claims success!) | Needs reconcile |
| `REMINDER_SENT` | Reply → resume prior step · Timeout again → `ESCALATED_NO_REPLY` · `opt_out` → `OPTED_OUT` | No (max **1** reminder) |
| `ESCALATED_NO_REPLY` | Ops takeover / Voice sim → `HUMAN_TAKEOVER` \| `COLLECTING` \| `AWAITING_CONFIRMATION` | No |
| `RESOLVED` | For `ADDRESS_UPDATED` only: customer volunteers slot → `COLLECTING` (second confirm before `/reattempt`). For `REATTEMPT_SCHEDULED`/`RTO_CONFIRMED`/`PREPAID_PENDING`: terminal unless Ops overrides. | Already written |
| `OPTED_OUT` | **Terminal for automation.** No reminders, no outbound messages, no `/rto`. | `/opt-out` once |
| `CLOSED_ABUSE` | **Terminal.** Polite close offering ops contact. | **No** |
| `HUMAN_TAKEOVER` | AI completely paused until operator explicitly releases lock. | Only via operator |

---

## 5. Structured LLM Extraction Schema (`[INTERNAL]`)

Input to LLM is **always PII-masked**. Output is validated by Pydantic:
```json
{
  "intent": "reattempt | address_update | prepaid | rto | confirm_yes | confirm_no | opt_out | abuse | ask_discount_or_refund | off_topic | provide_pincode | clarify",
  "confidence": 0.0,
  "detected_language": "en | hinglish | hi | ta",
  "day_offset": "integer (0..14) | null",
  "requested_date": "YYYY-MM-DD | null",
  "slot": "morning | afternoon | evening | null",
  "address_line1": "string | null",
  "landmark": "string | null",
  "pincode": "string | null",
  "city": "string | null",
  "rto_reason": "not_ordered | no_longer_needed | other | null"
}
```
**Policy Engine overrides:**
- `confidence < 0.65` for mutating intents → ask clarification instead of advancing to confirmation.
- `day_offset` / `requested_date` converted strictly in `Asia/Kolkata`: must satisfy `today_ist <= d <= today_ist + 3d` and `d.weekday() != 6` (Sunday).
- `pincode` must match `^\d{6}$` AND `GET /v1/pincodes/{pincode}` must return `valid == true && serviceable == true`.
- `address_update` requires `address_line1` (non-empty), `landmark` (non-empty), and validated `pincode`.
- `brand.allowed_actions` filters out disallowed actions per brand (e.g., if a brand disables `prepaid`).

---

## 6. Brand Config Schema (`[INTERNAL]`, G2 — 10 Pilot Brands)
```yaml
brand_name: "Bewakoof"
tone: "friendly_casual"         # friendly_casual | warm_trustworthy | crisp_modern
allowed_actions: ["reattempt", "address_update", "prepaid", "rto"]
languages: ["en", "hinglish", "hi", "ta"]
default_language: "hinglish"
max_reminders: 1
ops_contact_label: "Dellivery Support Desk (9 AM–8 PM IST)"
```

---

## 7. Unified Timeline Event Catalog (`[INTERNAL]`)
- **Mirrored TMS + system:** See [api_contracts.md](./api_contracts.md) §5 (also includes `PII_REVEALED`).
