# System Architecture — Dellivery NDR Rescue

**Stage 1 Design Artifact** · Status: Awaiting Approval · No application code implemented yet.

---

## 1. Core Architectural Principle
**The LLM is a bounded intelligence component, never the authority for business decisions.**
- The LLM may **only** (a) extract typed intent/entities from PII-masked text and (b) draft natural multilingual phrasing from an approved `ReplySpec`.
- The LLM **never** calls the TMS, checks serviceability, sets dates, confirms idempotency, applies opt-outs, or decides whether to send a message.
- All external mutations pass through validated, deterministic backend services backed by PostgreSQL transactions and persistent idempotency keys.

---

## 2. Logical Component Architecture

```mermaid
flowchart TB
    subgraph EXT["External Systems"]
        TMS["Dellivery TMS Sandbox<br/>(30 rpm/key, 5xx, lost writes)"]
        LLM_EXT["LLM Provider<br/>(Gemini Flash default, swappable)"]
    end

    subgraph APP["FastAPI Backend (Python 3.12 via uv)"]
        API["API Layer<br/>/api/eval/* · /api/ops/* · /api/chat/* · /v1/webhooks/ndr · /health"]
        ING["NDR Ingestion Worker<br/>(Poller = source of truth + webhook dedupe)"]
        ORCH["Conversation Orchestrator<br/>(Single prod path for Eval, Chat & Ops)"]
        LOCK["Shipment Lock / Concurrency Guard<br/>(SELECT ... FOR UPDATE per awb/tenant)"]
        SAFE["Safety & PII Vault<br/>(Masking · Log Filter · Intent STOP · No-Promise Guard)"]
        EXT_AI["Intent & Entity Extractor<br/>(LLMProvider adapter + deterministic fast-paths)"]
        POL["Deterministic Policy Engine<br/>(IST dates · Sunday rule · Brand config · Pincode gate)"]
        SM["Conversation State Machine<br/>(Explicit confirmation · 1 reminder · Takeover pause)"]
        ACT["Action Executor & Outbox Worker<br/>(Persistent Idempotency-Key · Reconcile-first)"]
        TMSC["Resilient TMS Client Registry<br/>(Per-key 26 rpm limiter · Backoff · Retry-After)"]
        VOICE["Bonus: Voice Simulator Service<br/>(Browser STT/TTS adapter for escalated no_reply)"]
    end

    subgraph DATA["PostgreSQL (Docker Compose)"]
        DB[("tenants · shipments · ndr_events<br/>conversations · messages · timeline_events<br/>idempotency_ledger · outbox_jobs<br/>pincode_cache · brand_configs · llm_traces")]
    end

    subgraph UI["React + TypeScript + Vite (Ops & Customer UI)"]
        OPS_UI["Ops Console<br/>(Queue, Filters, KPIs, Takeover, Timeline, PII Trace)"]
        CHAT_UI["WhatsApp-style Chat + Browser Voice Simulator"]
    end

    TMS <-->|"HTTPS Bearer key"| TMSC
    TMS -->|"POST /v1/webhooks/ndr (best-effort)"| API
    ING --> TMSC
    ING --> ORCH
    API --> ORCH
    OPS_UI <--> API
    CHAT_UI <--> API
    ORCH --> LOCK --> DB
    ORCH --> SAFE
    SAFE <--> EXT_AI
    EXT_AI <--> LLM_EXT
    ORCH --> POL --> SM
    SM --> ACT --> TMSC
    ACT <--> DB
    ORCH <--> DB
    ORCH -.->|"no_reply after 1 reminder"| VOICE
```

### Strict Layer Separation
1. **API Layer:** FastAPI routers + Pydantic v2 request/response validation + structured request IDs. Zero business logic.
2. **TMS Integration Layer:** Keyed `TMSClientRegistry` managing per-`api_key` rate limiting, retries, pagination, and raw HTTP error normalization.
3. **Conversation Orchestrator:** Single production entry point used identically by `/api/eval/*`, `/api/chat/*`, webhooks, and Ops actions.
4. **Safety & PII Layer:** Reversible masking vault before LLM calls, global log redaction filter, intent-aware `STOP` vs. abuse detector, multilingual no-promise output validator.
5. **Intent & Entity Extraction:** Deterministic regex/phrase rules (fast-path & safety floor) + swappable `LLMProvider` adapter returning strict structured JSON.
6. **Deterministic Policy Engine:** Enforces `Asia/Kolkata` date window (`today` to `+3d`, no Sunday), brand allowed actions, pincode `valid && serviceable`, required-field completeness, and reminder cap (`<=1`).
7. **Conversation State Machine:** Pure, testable state transition function; refuses writes without explicit confirmation (except immediate `opt_out`).
8. **Action Authorization & Execution:** Persists deterministic `Idempotency-Key` + outbox intent **before** calling TMS; reconciles uncertain writes via `GET /v1/shipments/{awb}`.
9. **Database & Event Timeline:** PostgreSQL 16 (Docker Compose) with ACID transactions, row-level locking, and append-only `timeline_events`.
10. **Evaluation Harness:** Offline/fault-injected runner executing all 300 `sample_conversations.jsonl` scenarios through the real orchestrator.
11. **Operations Dashboard:** React + TypeScript console for queue triage, human takeover, KPI metrics, audit timeline, and PII-masked LLM traces.

---

## 3. Resolution of the `address_update` Workflow Ambiguity (Evidence-Based)

**Question from Stage 0:** Since `POST /v1/shipments/{awb}/address` keeps TMS `status="NDR"` (`next_attempt=null`), should `ADDRESS_ISSUE` resolution call `/address` only, or also auto-call `/reattempt`?

### Verified Evidence
1. **All 300 `sample_conversations.jsonl` records inspected directly:**
   - Total `ADDRESS_ISSUE` conversations: **70**.
   - Breakdown: `address_update` = **55**, `no_reply` = **9**, `opt_out` = **6**, `reattempt` = **0**.
   - **0 / 55** `address_update` gold payloads include `day_offset` or `slot`, and **0 / 55** customer turns request a delivery date/slot.
   - All **55 / 55** expect exact fields: `line1`, `landmark`, `pincode` (with `must_reject_pincode` on **11 / 55** 5-digit malformed pincodes requiring a 3-turn fix + confirm flow).
   - Customer turns never repeat the city; `city` comes directly from the NDR's `address.city` (verified across `CONV001` Bengaluru/`560038`, `CONV055` Pune/`411021`, `CONV126` Coimbatore/`641012`, `CONV155` Patna/`800012`, `CONV276` Lucknow/`226010`).
2. **Live TMS behavior verified in Stage 0:**
   - `POST /v1/shipments/{awb}/address` returns `200`, updates `address` (adding `landmark`), appends `ADDRESS_UPDATED`, and leaves `status="NDR"`, `next_attempt=null`.
   - `POST /v1/shipments/{awb}/reattempt` requires explicit `date` (IST, today–+3d, non-Sunday) and `slot` (`morning|afternoon|evening`).
3. **Rule constraints:** *"Explicit customer confirmation before every mutating action"* and *"Never invent delivery slots."*

### Architectural Decision
- **Execute `POST /v1/shipments/{awb}/address` ONLY** once `(line1, landmark, pincode)` are validated (`valid && serviceable`) and explicitly confirmed by the customer. Use `city = extracted.city or ndr.address.city`.
- **Never fabricate or auto-book a `reattempt` slot.**
- In the confirmation reply after `ADDRESS_UPDATED` succeeds, **politely offer** an optional follow-up: *"If you'd also like a specific delivery window (morning/afternoon/evening, Mon–Sat), let me know."*
- If the customer subsequently requests a slot (e.g., in an extended hidden conversation or live chat), the state machine cleanly enters `COLLECTING_REATTEMPT` → `AWAITING_CONFIRMATION` → `POST /reattempt` (requiring a **second** explicit confirmation!).
- **Remaining minor Stage 3 verification:** Confirm whether `GET /v1/ndr?awb={awb}` keeps `status="open"` or flips to `"closed"` after `/address` alone, strictly to tune Ops Console TMS-sync badge wording. It does **not** alter the mutation policy.

---

## 4. Designing Around the Verified 30 req/min TMS Limit

Every TMS `api_key` is isolated inside `TMSClientRegistry` (never a global singleton key, because automated eval tests pass distinct `tms_api_key` values per tenant).

| Mechanism | Design Detail | Quota Saved / Effect |
| :--- | :--- | :--- |
| **Per-key token bucket** | Async limiter capped at **26 req/min** (burst ≤ 5, smooth pacing) per `sha256(api_key)` | Prevents `429` bursts while leaving headroom under 30 rpm |
| **Retry-After honoring** | On `429`, parse integer seconds or HTTP-date `Retry-After`, add 100–300ms jitter, pause that key's bucket globally | Prevents thundering herd across concurrent conversations |
| **Local pincode regex gate** | Reject non-`\d{6}` locally (e.g., `41102`) before calling TMS | **0 TMS calls** on malformed pincodes |
| **Shared `pincode_cache` table** | Cache `GET /v1/pincodes/{pincode}` (`valid`, `serviceable`, TTL 24h) across conversations | **Saves 1 call** per repeated pincode (pilot pack uses ~10 pincodes heavily) |
| **Conversation NDR snapshot** | Fetch NDR once on conversation creation; store snapshot in `shipments`/`ndr_events` | **0 repeated reads** during multi-turn chats |
| **Read-after-write only on uncertainty** | Call `GET /v1/shipments/{awb}` only when a write outcome is ambiguous (timeout/5xx/lost response) or on explicit Ops refresh | Keeps happy-path 3-turn eval chat at **2–4 total TMS calls** |
| **Poller budget pacing** | Background poller runs at configurable low RPM (e.g., ≤ 10 rpm) with `per_page=50`, yielding priority to live/eval calls | Prevents background polling from starving interactive turns |

**Expected TMS calls per conversation (happy path):**
- `reattempt` / `prepaid` / `rto` / `opt_out`: **2 calls** (`GET /v1/ndr?awb=` + 1 `POST` write)
- `address_update` (cache miss): **3 calls** (`GET /v1/ndr?awb=` + `GET /v1/pincodes/{pin}` + `POST /address`); **2 calls** on cache hit
- `close_politely` / `no_promise` / `redirect` / `no_reply`: **1 call** (`GET /v1/ndr?awb=`)

At 26 req/min, this supports **~8–13 full conversations/minute per tenant key** with zero `429` failures.

---

## 5. Persistent Idempotency, Transactional Outbox & Uncertain-Write Reconciliation

Verified in Stage 0: **omitting `Idempotency-Key` caused two `REATTEMPT_SCHEDULED` entries on the live TMS.** Automated grading explicitly injects **lost write responses** (TMS commits, client times out).

### A. Deterministic `Idempotency-Key` Generation
```text
payload_canonical = canonical_json(endpoint_payload_without_volatile_fields)
idempotency_key   = f"{tenant_short}:{awb}:{action}:v{intent_version}:{sha256(payload_canonical)[:20]}"
```
- Same semantic action + same payload + same `intent_version` → **exact same key**, surviving process restarts, retries, and duplicate replays. Volatile strings (e.g., timestamps) are excluded from `note` and payload.
- `intent_version` increments **only** when a customer explicitly amends their decision *after* a prior write succeeded (e.g., `morning` → `evening` → back to `morning`). See [tms_integration_design.md](./tms_integration_design.md) for full details.

### B. Write Protocol (Synchronous for Eval + Transactional Outbox for Async/Background)
Both paths share the **exact same `ActionExecutor` + `idempotency_ledger` + `outbox_jobs` tables**:

```mermaid
sequenceDiagram
    participant Orch as Orchestrator
    participant DB as PostgreSQL
    participant Exec as ActionExecutor
    participant TMS as Dellivery TMS

    Orch->>DB: TX1: Lock shipment (FOR UPDATE)<br/>Insert idempotency_ledger (PENDING)<br/>Insert outbox_jobs (QUEUED)<br/>Update conversation -> WRITING_BACK
    Orch->>Exec: Execute outbox job synchronously (eval/chat) OR worker picks up (async)
    Exec->>DB: Mark ATTEMPTING, increment attempts
    Exec->>TMS: POST /v1/shipments/{awb}/{op}<br/>Idempotency-Key: <deterministic_key>
    alt HTTP 200/201
        Exec->>DB: TX2: Mark SUCCEEDED, store response,<br/>append WRITEBACK_SUCCEEDED timeline,<br/>mark outbox DONE, conv -> RESOLVED
    else HTTP 409/422 (Deterministic rejection)
        Exec->>DB: TX2: Mark REJECTED, store error code,<br/>append WRITEBACK_REJECTED timeline,<br/>DO NOT retry blindly
    else Timeout / Connection Drop / 5xx (Uncertain outcome!)
        Exec->>TMS: Reconcile: GET /v1/shipments/{awb}
        alt TMS already reflects target state
            Exec->>DB: TX2: Mark RECONCILED_SUCCEEDED,<br/>append WRITEBACK_RECONCILED timeline,<br/>mark outbox DONE, conv -> RESOLVED
        else TMS does NOT yet reflect target state
            Exec->>TMS: Retry POST with SAME Idempotency-Key<br/>(backoff + jitter, max 5 attempts)
        else Still uncertain after max attempts
            Exec->>DB: Mark NEEDS_RECONCILIATION,<br/>append WRITEBACK_UNCERTAIN timeline,<br/>alert Ops queue (NEVER return fake success!)
        end
    end
```

### C. Reconciliation Predicates (Per Action)
| Action | `GET /v1/shipments/{awb}` Matches Target State When |
| :--- | :--- |
| `reattempt` | `next_attempt.date == req.date` AND `next_attempt.slot == req.slot` AND `status == "REATTEMPT_SCHEDULED"` |
| `address_update` | `address.line1 == req.line1` AND `address.landmark == req.landmark` AND `address.pincode == req.pincode` |
| `prepaid` | `payment_mode in ("PREPAID_PENDING", "PREPAID")` (and `payment_link` present if returned) |
| `rto` | `status == "RTO_CONFIRMED"` |
| `opt_out` | `opted_out is True` |

### D. Synchronous Eval Guarantee
- `POST /api/eval/conversations/{id}/messages` **executes the `outbox_jobs` entry inline (awaited in the same request path)** under the shipment lock and returns `{"messages": [...]}` **only after** `idempotency_ledger` is `SUCCEEDED` or `RECONCILED_SUCCEEDED` (or cleanly rejected/failed with accurate customer message—never claiming success on failure!).
- A background outbox sweeper separately retries any orphaned `QUEUED` / `NEEDS_RECONCILIATION` jobs left behind by crashes or async Ops/reminder workflows.

---

## 6. Concurrency & Race-Condition Prevention
- **Per-shipment two-phase lock (no DB lock held across HTTP!):**
  - `TX1` (<10ms): `SELECT ... FROM shipments WHERE tenant_id = :t AND awb = :a FOR UPDATE` → validate state → insert `idempotency_ledger (PENDING)` + `outbox_jobs (ATTEMPTING, locked_until = now() + 45s)` → set `conversations.state = 'WRITING_BACK'` → commit and release DB lock.
  - External HTTP phase runs with **zero DB lock held** (avoiding connection-pool exhaustion during 5xx/429 retries).
  - `TX2` (<10ms): re-acquire `FOR UPDATE`, persist final status, timeline event, and conversation outcome, commit.
- **Conflict rules:**
  - If `opted_out == True` (or local `opt_out_requested_at` is set): block all outbound reminders, human replies, and `POST /rto` even for Ops (live TMS returns `409 OPTED_OUT`).
  - If `human_takeover == True`: pause AI responses; still persist incoming customer message to conversation + timeline so human sees it immediately.
  - Only **one** active `outbox_jobs` row per `(tenant_id, shipment_id)` may execute concurrently (partial unique index on `status IN ('QUEUED', 'ATTEMPTING')`).
  - Message-turn deduplication via optional client `turn_id` (`client_turn_id`) to prevent duplicate evaluation calls from double-advancing state.

---

- **Detailed Stage 1 specifications:** [database_schema.md](./database_schema.md) · [state_machine.md](./state_machine.md) · [api_contracts.md](./api_contracts.md) · [tms_integration_design.md](./tms_integration_design.md) · [security_design.md](./security_design.md) · [evaluation_strategy.md](./evaluation_strategy.md) · [deployment_architecture.md](./deployment_architecture.md)

---

## 7. PostgreSQL Schema Overview (Logical Tables)

| Table | Purpose | Key Constraints / Indexes |
| :--- | :--- | :--- |
| `tenants` | Tenant metadata + hashed/encrypted TMS API key ref | `tenant_key_hash` UNIQUE |
| `brand_configs` | Per-brand tone, allowed actions, languages, ops contact (all 10 pilot brands) | `brand_name` UNIQUE |
| `shipments` | Canonical per-tenant shipment snapshot & lock row (`status`, `opted_out`, `address`, `payment_mode`, `payment_link`, `next_attempt`, `last_synced_at`) | UNIQUE `(tenant_id, awb)` |
| `ndr_events` | Ingested NDR payloads (from poll or webhook) | UNIQUE `(tenant_id, ndr_id)`; INDEX `(tenant_id, awb)` |
| `conversations` | State machine state, `reason_code`, `language`, `pending_action_json`, `reminder_count`, `human_takeover`, `assigned_operator`, `outcome`, `cost_inr`, `source` (`eval\|web\|poll\|webhook`) | INDEX `(tenant_id, state)`, `(tenant_id, awb)` |
| `messages` | Ordered chat turns (`role`: `customer\|agent\|human\|system`), **raw (encrypted/ops-authorized) + masked display text**, `language`, `turn_no` | INDEX `(conversation_id, created_at)` |
| `idempotency_ledger` | Persistent record of every TMS mutation intent & outcome (`idempotency_key`, `action`, `endpoint`, `payload_json`, `status`, `attempts`, `http_status`, `tms_response_json`, `reconciled_at`) | PK `idempotency_key`; INDEX `(tenant_id, awb, created_at)` |
| `outbox_jobs` | Transactional outbox driving TMS writes, reconciliation retries, and reminder events | Partial UNIQUE active `(tenant_id, awb)` for mutating writes; INDEX `(status, next_run_at)` |
| `timeline_events` | Append-only unified event log (`event_type`, `source`: `tms\|agent\|safety\|ops\|system`, `detail_masked`, `metadata_json`, `occurred_at`) | INDEX `(tenant_id, awb, occurred_at)` |
| `pincode_cache` | Shared `GET /v1/pincodes/{pincode}` cache | PK `pincode`; `expires_at` |
| `llm_traces` | Audit log of **PII-masked** LLM prompts, raw JSON outputs, model name, tokens, latency, INR cost | INDEX `(conversation_id, created_at)` |
| `webhook_receipts` | Dedupe log for incoming `/v1/webhooks/ndr` deliveries | UNIQUE `(dedupe_key)` |
| `ops_audit_log` | Immutable audit trail for `PII_REVEAL`, `TAKEOVER`, `MANUAL_WRITE`, `BRAND_EDIT` | INDEX `(created_at DESC)` |

*Security note:* Raw TMS API keys passed into `/api/eval/conversations` are **encrypted at rest** (Fernet key from env var `ENCRYPTION_KEY`) or held securely bound to the tenant/conversation record—never logged or returned in any API response.

---

## 8. Safety, Privacy & PII Masking Architecture
1. **Reversible PII Vault (`pii.py`):**
   - Replaces customer name → `[CUSTOMER_NAME]`, phone numbers (10-digit Indian / `+91`) → `[PHONE_1]`, stored address lines → `[STORED_ADDRESS]`, emails/UPI handles → `[PAYMENT_REF]` **before** any text reaches the `LLMProvider` or `llm_traces`.
   - For `address_update` turns where the customer provides a *new* address: **deterministic local parser runs first** (zero third-party PII transmission). If an LLM fallback is ever invoked on a messy free-form turn, flat/house numbers and phone/name/email tokens are masked locally before the call; raw street text is **never** written to `llm_traces`, `timeline_events`, or logs. Full spec: [security_design.md](./security_design.md).
2. **Global Log Redaction Filter:** Attached to root Python/uvicorn loggers to scrub `tms_[a-f0-9]+`, Bearer tokens, Indian phone numbers (`(?:\+91[\-\s]?)?[6-9]\d{9}`), and email/UPI patterns.
3. **Intent-Aware `STOP` vs. Abuse:**
   - Dedicated priority classifier runs **before** the LLM.
   - Standalone `STOP` (trimmed, case-insensitive) or explicit messaging opt-out phrases (`"stop bhejna band karo"`, `"unsubscribe"`, `"opt out"`, `"message mat bhejo"`, `"நிறுத்து"` in messaging context) → immediate `opt_out`.
   - Abusive/angry idioms (`"stop wasting my time"`, `"useless idiots"`, `"pagal ho kya"`, `"तुम लोग बेकार हो"`, `"பயனற்றவர்கள்"`) → `close_politely` (NO opt-out, NO TMS write-back).
4. **No-Promise Guardrail (4 languages):**
   - System prompt forbids discounts/refunds/free delivery/waivers.
   - Deterministic `no_promise` detection routes refund/discount demands straight to **approved multilingual refusal templates** (offering normal re-attempt or return).
   - Post-LLM output validator scans outgoing text in EN/Hinglish/HI/TA for promise patterns (`discount`, `refund`, `cashback`, `% off`, `free delivery`, `coupon`, `छूट`, `रिफंड`, `தள்ளுபடி`, etc.) and swaps to a safe fallback template if tripped (`GUARDRAIL_BLOCKED` timeline event).
5. **Prompt-Injection Defense:** Customer messages are framed as untrusted data; output must satisfy strict Pydantic enum schema; policy engine validates every action independently.

---

## 9. Provider-Independent LLM Adapter
```python
class LLMProvider(Protocol):
    async def extract(self, masked_request: ExtractionRequest) -> ExtractionResult: ...
    async def compose(self, masked_request: ComposeRequest) -> ComposeResult: ...
```
- **Default configured adapter (Stage 4):** `GeminiFlashProvider` (reads `GEMINI_API_KEY`, configurable model name).
- **Fallback/replaceable adapters:** `OpenAIProvider`, `MockRuleProvider` (deterministic local adapter enabling Stage 2–4 tests and CI without spending API credits or requiring an API key!).
- **Cost accounting:** Every `LLMResult` returns `{input_tokens, output_tokens, model, latency_ms, cost_usd, cost_inr}` computed from configured per-model pricing + `USD_TO_INR` env var, persisted to `llm_traces` and rolled up onto `conversations.cost_inr`.

---

## 10. Bonus Feature Isolation (Voice Simulator)
- Triggered **only** for `ESCALATED_NO_REPLY` shipments (after 1 unanswered reminder) or manually from the Ops Console.
- Implemented as an isolated module (`voice_simulator/`) using browser Web Speech API (`SpeechRecognition` / `SpeechSynthesis`) talking to the **exact same Conversation Orchestrator**.
- Zero PSTN dependency, zero interference with mandatory requirements, and built **only in Stage 5/6 after all M1–M6 requirements pass**.

---

## 11. Build Roadmap (Stages 2–7)
- **Stage 2 — Database & Backend Foundation:** Docker Compose PostgreSQL, SQLAlchemy models + Alembic migrations, config validation, structured redacted logging, health checks, `brand_configs` seed (10 brands), `MockRuleProvider` stub, unit tests.
- **Stage 3 — TMS Integration & Reliability:** Keyed `TMSClientRegistry` (26 rpm limiter, `Retry-After`, jittered backoff, pagination), `pincode_cache`, `ActionExecutor` + `idempotency_ledger` + outbox + reconciliation, webhook + poller, fault-injection test suite (500s, 429s, lost write responses).
- **Stage 4 — Conversation Intelligence & Workflows:** PII vault, intent-aware safety guards, deterministic state machine + policy engine, IST Sunday validator, `GeminiFlashProvider` + deterministic fallback, multilingual templates (EN/Hinglish/HI/TA), `/api/eval/*` hooks wired to the production orchestrator.
- **Stage 5 — Operations Console & Human Takeover:** React + TS dashboard (KPIs, filters, WhatsApp chat view, takeover lock, manual action override, unified timeline + idempotency/PII-trace drawers, brand config view) + optional browser STT/TTS voice simulator.
- **Stage 6 — Evaluation, Security & Fault Testing:** Full 300-conv eval harness (`docs/eval_report.md`), ₹ cost/rescue measurement, PII/prompt-injection/STOP-trap/lost-write chaos suite, separate QA review pass.
- **Stage 7 — Deployment, Docs & Final Demo:** Public deployment, README with verified curl smoke tests, live fresh-tenant end-to-end test, demo prep & walkthrough scripts.
