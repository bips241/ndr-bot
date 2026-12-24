# Architecture Decision Records (ADRs) — Stage 1

## ADR-001: PostgreSQL via Docker Compose (Not SQLite)
- **Decision:** Use PostgreSQL 16 via Docker Compose for local development and deployment.
- **Why:** User decision + matches production-grade concurrency (`SELECT ... FOR UPDATE` row locking per shipment, partial unique indexes for active `outbox_jobs`, JSONB trace inspection, clean Alembic migrations).
- **Trade-off:** Slightly heavier local setup than SQLite, mitigated by a single `docker compose up -d db` command.

## ADR-002: Deterministic State Machine + Bounded LLM Adapter
- **Decision:** Use a pure Python state machine and deterministic policy engine as the sole authority. The LLM sits behind an `LLMProvider` protocol (Gemini Flash initial target, replaceable with OpenAI or `MockRuleProvider`).
- **Why:** Free-form tool-calling agents risk unauthorized TMS mutations, missed confirmations, hallucinated discounts, and inconsistent multi-turn pincode rejection.
- **Trade-off:** Slightly more structured code up front; massive gains in eval accuracy, safety guarantees, testability without API keys, and sub-₹1/rescue cost.

## ADR-003: `address_update` Does NOT Auto-Book `reattempt`
- **Decision:** On confirmed `ADDRESS_ISSUE`, execute `POST /v1/shipments/{awb}/address` only (using NDR `address.city` when omitted). Offer an optional delivery-slot follow-up in the reply, requiring a second explicit confirmation before any `POST /reattempt`.
- **Evidence:** All 55/55 `address_update` gold conversations in `sample_conversations.jsonl` omit slot/date and include 0 `reattempt` expectations; TMS `/address` keeps `status="NDR"` without error.
- **Why:** Avoids inventing delivery slots and avoids violating explicit confirmation rules.

## ADR-004: Persistent `Idempotency-Key` + Outbox + Reconcile-First on Uncertain Writes
- **Decision:** Persist deterministic `Idempotency-Key` + `outbox_jobs` before calling any TMS mutation. On timeout/5xx/lost response, call `GET /v1/shipments/{awb}` to reconcile before retrying or failing. Execute outbox synchronously inside `/api/eval/conversations/{id}/messages`.
- **Evidence:** Live Stage 0 probe proved duplicate `POST /reattempt` without `Idempotency-Key` creates two `REATTEMPT_SCHEDULED` timeline events.

## ADR-005: Priority Intent-Aware `STOP` Opt-Out vs. Abuse Classifier
- **Decision:** Never match `"stop"` as a naive substring. Route standalone `STOP` and explicit messaging-cessation phrases to immediate `/opt-out` (once, persistent), while routing abusive idioms (`"stop wasting my time"`) to `close_politely` with zero TMS mutation.
- **Evidence:** `CONV009`, `CONV105`, `CONV159`, `CONV186` vs. `CONV242` in `sample_conversations.jsonl`.

## ADR-006: Browser STT/TTS Simulator for Outbound Voice Bonus
- **Decision:** Implement bonus voice fallback strictly as a browser-based STT/TTS simulator attached to `ESCALATED_NO_REPLY`, built only after mandatory M1–M6 pass.
- **Why:** Avoids carrier DND blocks, PSTN verification delays, and distraction from core rubric points (100 core pts).

## ADR-007: Polling as Source of Truth Alongside Webhook Receiver
- **Decision:** Provide `POST /v1/webhooks/ndr` for low-latency ingest, but rely on rate-budgeted paginated `GET /v1/ndr` polling deduped by `ndr_id` as the authoritative feed.
- **Evidence:** Kick-off transcript explicitly states webhooks drop events; exact webhook payload schema is unverified.
