# TMS Integration & Reliability Design

**Stage 1 Design Artifact** · Built directly around verified Stage 0 live probes of `https://d2fx6o52qv8n2b.cloudfront.net`.

---

## 1. Threat / Failure Model (Verified + Challenge-Stated)
1. **Hard rate limit:** `30 req/min` per `api_key` (`429 + Retry-After`).
2. **Frequent `5xx` upstream timeouts:** Observed live (`500 {"error":{"code":"INTERNAL","message":"Upstream timeout"}}`) even on `GET /v1/ndr?awb=...`.
3. **Dropped webhooks:** Stated explicitly by Karan (TMS engineer) in `kickoff_transcript.md`; payload format & signature are `[UNVERIFIED]`.
4. **Non-idempotent writes without header:** Verified live in Stage 0 — repeating `POST /reattempt` without `Idempotency-Key` appended **two** `REATTEMPT_SCHEDULED` events.
5. **Lost write responses (grading harness):** Server commits the mutation, client loses the response (timeout/reset). Blind retry without reconciliation or persistent key risks duplicate bookings or false error messages.
6. **Multi-tenant keys during evaluation:** Automated tests supply arbitrary `tms_api_key` values per request — a global singleton client would leak state or starve quotas.

---

## 2. Keyed Client Architecture (`TMSClientRegistry`)
- Clients are cached per `HMAC-SHA256(pepper, tms_api_key)` inside an async registry.
- Each keyed client owns:
  - Its own `httpx.AsyncClient` connection pool (connect timeout `5s`, read timeout `12s`, keepalive enabled).
  - Its own **async token-bucket rate limiter** capped at **26 req/min** (burst ≤ 5, minimum spacing ~0.4s) leaving 4 req/min safety buffer below 30 rpm.
  - A **shared cooldown timestamp (`paused_until`)**: when any request receives `429`, all concurrent callers for that key wait until `paused_until`.

### Quota Budget Allocation
| Operation | Calls (Happy Path) | Guard / Optimization |
| :--- | :---: | :--- |
| Interactive/Eval turn `reattempt`/`prepaid`/`rto`/`opt_out` | 2 (`GET /ndr?awb=` + `POST`) | Highest priority lane |
| Interactive/Eval turn `address_update` | 2–3 (`+ GET /pincodes/{pin}`) | Local `^\d{6}$` regex gate + shared DB `pincode_cache` (24h valid / 1h invalid) |
| Background NDR poller | ≤ 10 rpm (configurable) | Yields when interactive waiters exist; `per_page=50` |
| Reconciliation `GET /shipments/{awb}` | 0 happy path, 1 per uncertain write | Triggered **only** on timeout/5xx/lost response |

---

## 3. Retry, Backoff & `Retry-After` Policy
| Outcome | Retryable? | Strategy |
| :--- | :---: | :--- |
| `200`, `201` | No | Success |
| `400`, `401`, `403`, `404` | No | Permanent client/auth/not-found error |
| `409 OPTED_OUT` | No | Sync local `opted_out=true`, stop automation, never retry |
| `422 BAD_PINCODE / NOT_SERVICEABLE / SUNDAY / BAD_DATE` | No | Deterministic validation rejection → surface fix prompt to customer/ops |
| `429` | Yes | Parse `Retry-After` (both integer seconds AND HTTP-date RFC 7231), clamp `[1s, 60s]`, add 100–300ms jitter, set key-wide `paused_until` |
| `500`, `502`, `503`, `504` | Yes | Exponential backoff `0.5s, 1s, 2s, 4s, 8s` + full jitter (max 5 attempts) |
| `TimeoutException` / `TransportError` | Yes *(write: reconcile first!)* | For GET: normal backoff. For POST: **run reconciliation `GET /v1/shipments/{awb}` before retrying** |

---

## 4. Pagination & Dual Ingestion (Poller + Webhook)
- **Authoritative Poller:**
  - Calls `GET /v1/ndr?status=open&page=N&per_page=50` until `next_page is None`.
  - Verified live: 2,000 events across 40 pages; page 40 returns `next_page: null`.
  - Upserts `shipments` + `ndr_events` deduped on `(tenant_id, ndr_id)`.
  - Stores checkpoint `tenants.last_poll_page` and resets to page 1 each cycle once `next_page is None`.
- **Best-Effort Webhook Receiver (`POST /v1/webhooks/ndr`):**
  - Deduplicates via `webhook_receipts.dedupe_key`.
  - Validates optional `X-Webhook-Token` if `WEBHOOK_SECRET` is set.
  - Extracts `awb` defensively (supports envelope or flat payload) and triggers targeted refresh via keyed `TMSClient`; returns `202` immediately.

---

## 5. Persistent Idempotency Key Specification (Audit-Fixed)
```python
canonical_payload = json.dumps(payload_without_volatile_fields, sort_keys=True, separators=(",", ":"))
payload_hash = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()
idempotency_key = f"{tenant_short}:{awb}:{action}:v{intent_version}:{payload_hash[:20]}"
```
- **Why `note` is canonicalized:** Never put timestamps or random UUIDs inside `reattempt.note` (use deterministic `"Customer confirmed via NDR chat"`). That guarantees identical retries produce the **exact same `payload_hash` and `idempotency_key`**.
- **Why `v{intent_version}` is included:** Prevents colliding with a superseded earlier write if a customer legitimately changes their decision *after* a prior write succeeded (e.g., `morning` → `evening` → back to `morning`). While retrying the *same* pending/uncertain write, `intent_version` never changes.

---

## 6. Two-Transaction Execution & Uncertain-Write Reconciliation
See `docs/database_schema.md` §4 for exact SQL/lease mechanics:
- **No DB row lock is held across HTTP calls.**
- **TX1:** Claim `idempotency_ledger (PENDING)` + `outbox_jobs (ATTEMPTING, locked_until = now()+45s)`.
- **Network phase:**
  1. Send `POST` with `Idempotency-Key`.
  2. On timeout / network reset / `5xx`: **immediately call `GET /v1/shipments/{awb}`** and check the action's reconciliation predicate:
     - `reattempt`: `status == "REATTEMPT_SCHEDULED"` and `next_attempt.date == req.date` and `next_attempt.slot == req.slot`
     - `address_update`: `address.line1 == req.line1` and `address.landmark == req.landmark` and `address.pincode == req.pincode`
     - `prepaid`: `payment_mode in ("PREPAID_PENDING", "PREPAID")`
     - `rto`: `status == "RTO_CONFIRMED"`
     - `opt_out`: `opted_out is True`
  3. If matched → **stop retrying immediately**, mark `RECONCILED_SUCCEEDED`, record `WRITEBACK_RECONCILED`.
  4. If NOT matched → retry `POST` with the **exact same `Idempotency-Key`** (up to 5 attempts).
  5. If still uncertain after max attempts → mark `NEEDS_RECONCILIATION`, `outbox_jobs.status = 'FAILED_NEEDS_OPS'`, conversation → `NEEDS_OPS_RECONCILIATION` (**never** return fake success!).
- **TX2:** Persist final ledger/outbox/shipment/timeline/conversation state atomically.
- **Note on `opt_out` reconciliation safety:** Local `shipments.opt_out_requested_at` is committed in TX1, guaranteeing zero outbound reminders even if the TMS `POST /opt-out` response is lost or delayed!

---

## 7. Open Stage 3 Verification Item
- Probe `GET /v1/ndr?awb={awb}` after `POST /address` *alone* (without `/reattempt`) to verify whether TMS `ndr.status` stays `"open"` or becomes `"closed"` (affects Ops Console sync badge wording only).
- Probe mutating an already `RTO_CONFIRMED` shipment to document the exact TMS error code before enabling Ops override buttons.
