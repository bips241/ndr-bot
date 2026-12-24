# Database Schema Design — PostgreSQL 16 (Docker Compose)

**Stage 1 Design Artifact** · Source of Truth for Stage 2 SQLAlchemy Models & Alembic Migrations.

---

## 1. Design Goals & Conventions
- **Database:** PostgreSQL 16 via Docker Compose (`asyncpg` + SQLAlchemy 2.x + Alembic).
- **Timestamps:** Always `TIMESTAMPTZ` stored in **UTC**; all business date rules (`today` to `+3d`, no Sunday) convert explicitly to `Asia/Kolkata` in Python.
- **Primary keys:** `UUID` (v4 / `gen_random_uuid()`) for internal records; deterministic string PK for `idempotency_ledger.idempotency_key` and `pincode_cache.pincode`.
- **Money:** `NUMERIC(10, 4)` for `cost_usd` and `cost_inr` (never float); `INTEGER` rupees for `cod_amount` (verified range ₹199–₹1,649 in `ndr_events.jsonl`).
- **Privacy:** Sensitive raw values (`tms_api_key`, `messages.raw_text`, customer phone/stored address) encrypted at rest with Fernet (`ENCRYPTION_KEY`) or referenced via vault/redaction. Never expose encrypted blobs or raw phone numbers in API logs.

---

## 2. Entity Relationship Diagram

```mermaid
erDiagram
    tenants ||--o{ shipments : owns
    tenants ||--o{ ndr_events : ingests
    tenants ||--o{ conversations : runs
    brand_configs ||--o{ conversations : governs
    shipments ||--o{ ndr_events : has
    shipments ||--o{ conversations : resolves
    shipments ||--o{ idempotency_ledger : tracks
    shipments ||--o{ outbox_jobs : queues
    shipments ||--o{ timeline_events : logs
    conversations ||--o{ messages : contains
    conversations ||--o{ llm_traces : audits
    conversations ||--o{ timeline_events : emits
    idempotency_ledger ||--o| outbox_jobs : executed_by
```

---

## 3. Table Specifications

### 3.1 `tenants`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | Internal tenant ID |
| `name` | `TEXT` | NOT NULL | e.g., `default-pilot`, `eval-<hash8>` |
| `tenant_key_hash` | `CHAR(64)` | UNIQUE, NOT NULL | `HMAC-SHA256(pepper, tms_api_key)` — lookup key |
| `tms_api_key_encrypted` | `BYTEA` | NOT NULL | Fernet-encrypted TMS Bearer key; never logged/returned |
| `source` | `TEXT` | NOT NULL | `pilot \| eval \| ops` |
| `last_poll_page` | `INT` | NOT NULL DEFAULT 1 | Poller checkpoint |
| `last_polled_at` | `TIMESTAMPTZ` | NULL | Last successful poll completion |
| `created_at` | `TIMESTAMPTZ` | NOT NULL DEFAULT `now()` | |

### 3.2 `brand_configs` (G2 — Seeded with all 10 verified pilot brands)
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | |
| `brand_name` | `TEXT` | UNIQUE, NOT NULL | Exact match to NDR `brand` |
| `tone` | `TEXT` | NOT NULL | `friendly_casual \| warm_trustworthy \| crisp_modern` |
| `allowed_actions` | `JSONB` | NOT NULL | e.g. `["reattempt","address_update","prepaid","rto"]` |
| `languages` | `JSONB` | NOT NULL | Subset of `["en","hinglish","hi","ta"]` |
| `default_language` | `TEXT` | NOT NULL | Fallback when NDR `preferred_language` is `null` |
| `max_reminders` | `SMALLINT` | NOT NULL DEFAULT 1 | CHECK (`max_reminders BETWEEN 0 AND 1`) |
| `ops_contact_label` | `TEXT` | NOT NULL | Shown on polite close/escalation |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL DEFAULT `now()` | |

### 3.3 `shipments` (Canonical snapshot + concurrency lock anchor)
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | |
| `tenant_id` | `UUID` | FK → `tenants.id`, NOT NULL | |
| `awb` | `TEXT` | NOT NULL | Unique per tenant |
| `brand_name` | `TEXT` | NOT NULL | Matches `brand_configs.brand_name` (soft ref for unseen brands) |
| `status` | `TEXT` | NOT NULL | `NDR \| REATTEMPT_SCHEDULED \| RTO_CONFIRMED \| UNKNOWN` |
| `payment_mode` | `TEXT` | NOT NULL | `COD \| PREPAID_PENDING \| PREPAID` |
| `payment_link` | `TEXT` | NULL | Verified TMS field on prepaid switch |
| `cod_amount` | `INT` | NULL | INR rupees |
| `customer_name_encrypted` | `BYTEA` | NULL | Fernet-encrypted PII |
| `customer_phone_encrypted` | `BYTEA` | NULL | Fernet-encrypted PII |
| `customer_phone_last4` | `CHAR(4)` | NULL | Safe masked display suffix (`******1521`) |
| `address_line1_encrypted` | `BYTEA` | NULL | Fernet-encrypted PII |
| `address_landmark_encrypted` | `BYTEA` | NULL | Fernet-encrypted PII |
| `city` | `TEXT` | NULL | Non-PII operational city (used on `/address`) |
| `pincode` | `TEXT` | NULL | 6-digit serviceability key |
| `next_attempt_date` | `DATE` | NULL | IST calendar date from TMS |
| `next_attempt_slot` | `TEXT` | NULL | `morning \| afternoon \| evening` |
| `opted_out` | `BOOLEAN` | NOT NULL DEFAULT `false` | Mirrored from TMS + set immediately on local opt-out intent |
| `opt_out_requested_at` | `TIMESTAMPTZ` | NULL | Immediate local suppression guard even before TMS write finishes |
| `attempt_no` | `SMALLINT` | NULL | 1 or 2 (latest NDR) |
| `preferred_language` | `TEXT` | NULL | `en \| hi \| ta \| null` (30.7% null in dataset) |
| `last_synced_at` | `TIMESTAMPTZ` | NULL | Last TMS read/write sync |
| `version` | `INT` | NOT NULL DEFAULT 1 | Optimistic check / audit increment |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | NOT NULL | |

**Constraints / Indexes:** `UNIQUE (tenant_id, awb)`; `INDEX (tenant_id, status)`; `INDEX (tenant_id, opted_out)`.

### 3.4 `ndr_events`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | |
| `tenant_id` | `UUID` | FK → `tenants.id`, NOT NULL | |
| `shipment_id` | `UUID` | FK → `shipments.id`, NOT NULL | |
| `ndr_id` | `TEXT` | NOT NULL | TMS identifier |
| `awb` | `TEXT` | NOT NULL | |
| `reason_code` | `TEXT` | NOT NULL | One of 5 verified codes |
| `courier_remark` | `TEXT` | NULL | |
| `attempt_no` | `SMALLINT` | NOT NULL | |
| `attempted_at` | `TIMESTAMPTZ` | NOT NULL | |
| `tms_status` | `TEXT` | NOT NULL DEFAULT `'open'` | `open \| closed` |
| `ingest_source` | `TEXT` | NOT NULL | `poll \| webhook \| eval` |
| `items_json` | `JSONB` | NOT NULL DEFAULT `'[]'` | SKU/name/qty (non-PII) |
| `raw_payload_encrypted` | `BYTEA` | NULL | Full NDR encrypted (no raw PII in JSONB!) |
| `created_at` | `TIMESTAMPTZ` | NOT NULL | |

**Constraints / Indexes:** `UNIQUE (tenant_id, ndr_id)`; `INDEX (tenant_id, awb, attempted_at DESC)`.

### 3.5 `conversations`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | Exposed as `conv_<uuid>` on API |
| `tenant_id` | `UUID` | FK → `tenants.id`, NOT NULL | |
| `shipment_id` | `UUID` | FK → `shipments.id`, NOT NULL | |
| `ndr_event_id` | `UUID` | FK → `ndr_events.id`, NOT NULL | |
| `awb` | `TEXT` | NOT NULL | Denormalized for fast Ops filter |
| `brand_name` | `TEXT` | NOT NULL | |
| `reason_code` | `TEXT` | NOT NULL | |
| `source` | `TEXT` | NOT NULL | `eval \| web \| poll \| webhook \| voice_sim` |
| `state` | `TEXT` | NOT NULL | See `docs/state_machine.md` |
| `previous_state` | `TEXT` | NULL | Used to resume cleanly after `REMINDER_SENT` / `HUMAN_TAKEOVER` |
| `language` | `TEXT` | NOT NULL | Active mirrored language (`en \| hinglish \| hi \| ta`) |
| `pending_action` | `TEXT` | NULL | `reattempt \| address_update \| prepaid \| rto \| opt_out` |
| `pending_payload_encrypted` | `BYTEA` | NULL | Encrypted pending address/slot draft (may contain new address!) |
| `pending_summary_masked` | `TEXT` | NULL | Safe non-PII summary (`slot=evening`, `pin=560038`) |
| `intent_version` | `INT` | NOT NULL DEFAULT 1 | Incremented on explicit customer decision change post-success |
| `outcome` | `TEXT` | NULL | `reattempt \| address_update \| prepaid \| rto \| opt_out \| close_politely \| escalated_no_reply` |
| `reminder_count` | `SMALLINT` | NOT NULL DEFAULT 0 | CHECK (`reminder_count BETWEEN 0 AND 1`) |
| `next_reminder_at` | `TIMESTAMPTZ` | NULL | Scheduled timer for reminder/escalation |
| `human_takeover` | `BOOLEAN` | NOT NULL DEFAULT `false` | AI paused while `true` |
| `assigned_operator` | `TEXT` | NULL | Operator identifier |
| `cost_usd` | `NUMERIC(10,4)` | NOT NULL DEFAULT 0 | Rolled up from `llm_traces` |
| `cost_inr` | `NUMERIC(10,4)` | NOT NULL DEFAULT 0 | Rolled up from `llm_traces` |
| `started_at` | `TIMESTAMPTZ` | NOT NULL DEFAULT `now()` | Used for TTR metric |
| `resolved_at` | `TIMESTAMPTZ` | NULL | Used for median TTR metric |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL DEFAULT `now()` | |

**Constraints / Indexes:** `INDEX (tenant_id, state, updated_at DESC)`; `INDEX (tenant_id, awb)`; `INDEX (next_reminder_at) WHERE next_reminder_at IS NOT NULL`; `INDEX (tenant_id, reason_code, brand_name, language)`.

### 3.6 `messages`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | |
| `conversation_id` | `UUID` | FK → `conversations.id`, NOT NULL | |
| `turn_no` | `INT` | NOT NULL | Monotonic per conversation |
| `client_turn_id` | `TEXT` | NULL | Optional dedupe token |
| `role` | `TEXT` | NOT NULL | `customer \| agent \| human \| system` |
| `channel` | `TEXT` | NOT NULL DEFAULT `'chat'` | `chat \| eval \| voice_sim` |
| `raw_text_encrypted` | `BYTEA` | NOT NULL | Fernet-encrypted message content |
| `masked_text` | `TEXT` | NOT NULL | Safe PII-masked display/audit text |
| `language` | `TEXT` | NULL | Detected/used language |
| `is_pii_redacted` | `BOOLEAN` | NOT NULL DEFAULT `true` | |
| `created_at` | `TIMESTAMPTZ` | NOT NULL DEFAULT `now()` | |

**Constraints / Indexes:** `UNIQUE (conversation_id, turn_no)`; `UNIQUE (conversation_id, client_turn_id) WHERE client_turn_id IS NOT NULL`; `INDEX (conversation_id, created_at)`.

### 3.7 `idempotency_ledger`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `idempotency_key` | `TEXT` | PK | `{tenant_short}:{awb}:{action}:v{intent_version}:{sha256[:20]}` |
| `tenant_id` | `UUID` | FK → `tenants.id`, NOT NULL | |
| `shipment_id` | `UUID` | FK → `shipments.id`, NOT NULL | |
| `conversation_id` | `UUID` | FK → `conversations.id`, NULL | Nullable for manual Ops override |
| `awb` | `TEXT` | NOT NULL | |
| `action` | `TEXT` | NOT NULL | `reattempt \| address_update \| prepaid \| rto \| opt_out` |
| `endpoint` | `TEXT` | NOT NULL | e.g., `POST /v1/shipments/{awb}/reattempt` |
| `payload_hash` | `CHAR(64)` | NOT NULL | SHA-256 of canonicalized payload |
| `payload_encrypted` | `BYTEA` | NOT NULL | Encrypted payload for exact replay |
| `status` | `TEXT` | NOT NULL | `PENDING \| ATTEMPTING \| SUCCEEDED \| RECONCILED_SUCCEEDED \| REJECTED \| NEEDS_RECONCILIATION` |
| `attempts` | `INT` | NOT NULL DEFAULT 0 | |
| `last_http_status` | `INT` | NULL | |
| `last_error_code` | `TEXT` | NULL | Verified TMS error code (`SUNDAY`, `OPTED_OUT`, etc.) |
| `tms_response_sanitized` | `JSONB` | NULL | Non-PII fields (`status`, `payment_mode`, `next_attempt`, `opted_out`) |
| `reconciled_at` | `TIMESTAMPTZ` | NULL | Set when verified via `GET /v1/shipments/{awb}` |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | NOT NULL | |

**Indexes:** `INDEX (tenant_id, awb, created_at DESC)`; `INDEX (status) WHERE status IN ('PENDING','ATTEMPTING','NEEDS_RECONCILIATION')`.

### 3.8 `outbox_jobs` (Transactional Outbox + Lease Claim)
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | |
| `tenant_id` | `UUID` | FK → `tenants.id`, NOT NULL | |
| `shipment_id` | `UUID` | FK → `shipments.id`, NOT NULL | |
| `idempotency_key` | `TEXT` | FK → `idempotency_ledger.idempotency_key`, NULL | Populated for TMS write jobs |
| `job_type` | `TEXT` | NOT NULL | `TMS_WRITE \| TMS_RECONCILE \| SEND_REMINDER` |
| `status` | `TEXT` | NOT NULL | `QUEUED \| ATTEMPTING \| DONE \| REJECTED \| FAILED_NEEDS_OPS` |
| `attempts` | `INT` | NOT NULL DEFAULT 0 | |
| `max_attempts` | `INT` | NOT NULL DEFAULT 5 | |
| `locked_by` | `TEXT` | NULL | Worker / request ID lease owner |
| `locked_until` | `TIMESTAMPTZ` | NULL | Prevents stale crash locks (30s–60s lease) |
| `next_run_at` | `TIMESTAMPTZ` | NOT NULL DEFAULT `now()` | Backoff schedule |
| `last_error` | `TEXT` | NULL | Redacted error summary |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | NOT NULL | |

**Critical Partial Unique Index (prevents concurrent conflicting mutations on the same shipment):**
```sql
CREATE UNIQUE INDEX uq_active_tms_write_per_shipment
ON outbox_jobs (tenant_id, shipment_id)
WHERE job_type IN ('TMS_WRITE', 'TMS_RECONCILE')
  AND status IN ('QUEUED', 'ATTEMPTING');
```
`INDEX (status, next_run_at) WHERE status = 'QUEUED'`.

### 3.9 `timeline_events` (Append-only Audit Feed)
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | |
| `tenant_id` | `UUID` | FK → `tenants.id`, NOT NULL | |
| `shipment_id` | `UUID` | FK → `shipments.id`, NOT NULL | |
| `conversation_id` | `UUID` | FK → `conversations.id`, NULL | |
| `awb` | `TEXT` | NOT NULL | |
| `event_type` | `TEXT` | NOT NULL | See `docs/api_contracts.md` catalog |
| `source` | `TEXT` | NOT NULL | `tms \| agent \| safety \| ops \| system` |
| `actor` | `TEXT` | NOT NULL | `ai_agent \| tms_sync \| operator:<id> \| system` |
| `detail_masked` | `TEXT` | NOT NULL | PII-free summary |
| `metadata_json` | `JSONB` | NOT NULL DEFAULT `'{}'` | Structured non-PII facts (`idempotency_key`, `pincode`, `http_status`, `retry_no`) |
| `dedupe_key` | `TEXT` | UNIQUE NULL | Prevents duplicate mirrored TMS timeline entries |
| `occurred_at` | `TIMESTAMPTZ` | NOT NULL | Event timestamp |

**Indexes:** `INDEX (tenant_id, awb, occurred_at ASC)`.

### 3.10 Supporting Tables
- **`pincode_cache`**: `pincode TEXT PK`, `valid BOOLEAN NOT NULL`, `serviceable BOOLEAN NOT NULL`, `checked_at TIMESTAMPTZ`, `expires_at TIMESTAMPTZ`. (TTL 24h for valid/serviceable; 1h for unserviceable).
- **`llm_traces`**: `id UUID PK`, `conversation_id UUID FK`, `stage TEXT` (`extract \| compose`), `provider TEXT`, `model TEXT`, `prompt_masked TEXT`, `response_json JSONB`, `input_tokens INT`, `output_tokens INT`, `latency_ms INT`, `cost_usd NUMERIC(10,4)`, `cost_inr NUMERIC(10,4)`, `guardrail_triggered BOOLEAN DEFAULT false`, `created_at TIMESTAMPTZ`.
- **`webhook_receipts`**: `id UUID PK`, `dedupe_key TEXT UNIQUE NOT NULL`, `event_type TEXT`, `awb TEXT`, `received_at TIMESTAMPTZ`, `processed_at TIMESTAMPTZ NULL`.
- **`ops_audit_log`**: `id UUID PK`, `operator TEXT NOT NULL`, `role TEXT NOT NULL`, `action TEXT NOT NULL` (`PII_REVEAL \| TAKEOVER \| MANUAL_WRITE \| BRAND_EDIT`), `target_awb TEXT`, `reason TEXT`, `created_at TIMESTAMPTZ`.

---

## 4. Two-Transaction Outbox Pattern (No DB Lock Held During HTTP!)
Fixes concurrency risk identified in Stage 1 audit:
1. **`TX1` (<10ms):** `SELECT ... FROM shipments WHERE id = :id FOR UPDATE` → validate state/opt-out → insert `idempotency_ledger (PENDING)` + `outbox_jobs (ATTEMPTING, locked_by, locked_until = now() + 45s)` → update `conversations.state = 'WRITING_BACK'` → append `WRITEBACK_ATTEMPTED` → **`COMMIT` (lock released!)**.
2. **External I/O (no DB lock held):** `TMSClient` executes `POST` (with `Idempotency-Key`) and, on timeout/5xx, executes `GET /v1/shipments/{awb}` reconciliation + bounded retries.
3. **`TX2` (<10ms):** `SELECT ... FROM shipments FOR UPDATE` → update `idempotency_ledger`, `outbox_jobs`, `shipments` snapshot, `conversations.state`/`outcome`/`resolved_at`, append timeline event → **`COMMIT`**.

If the process crashes between `TX1` and `TX2`, the background sweeper reclaims `outbox_jobs` once `locked_until < now()` and runs reconciliation first using the **same** `idempotency_key`.
