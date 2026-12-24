# Deployment Architecture — Dellivery NDR Rescue

**Stage 1 Design Artifact** · Covers local Docker Compose topology, production hosting topology, startup order, environment variable matrix, observability, and rollback/kill-switches.

---

## 1. Deployment Principles
- **Single deployable web container (plus PostgreSQL):** Serve the built React/TypeScript/Vite frontend as static assets from FastAPI (same origin → zero CORS issues, simpler TLS/auth, fewer moving parts for a 5-day build).
- **Always-on runtime (no cold sleep):** Automated evaluation hooks (`POST /api/eval/*`) must never hit a sleeping free-tier spin-up timeout.
- **Fail-fast config validation:** Missing/weak required secrets stop startup immediately via Pydantic `BaseSettings`.
- **No DB locks during external I/O; safe crash recovery:** Background poller and outbox sweeper run as decoupled async tasks (inside FastAPI lifespan in single-instance pilot, or split into a dedicated `worker` container using the exact same image when scaling horizontally).

---

## 2. Topology Diagram

### 2.1 Local Development (`docker compose up`)
```mermaid
flowchart LR
    DEV["Developer / Browser<br/>http://localhost:8000"]
    subgraph COMPOSE["Docker Compose Network"]
        APP["app container<br/>FastAPI + Uvicorn (Python 3.12 via uv)<br/>+ built React/Vite static UI<br/>+ async Poller & Outbox Sweeper"]
        DB[("db container<br/>PostgreSQL 16-alpine<br/>named volume pgdata")]
    end
    TMS["Dellivery TMS Sandbox<br/>https://d2fx6o52qv8n2b.cloudfront.net"]
    LLM["LLM Provider API<br/>(Gemini Flash / Mock)"]

    DEV <--> APP
    APP <-->|"asyncpg :5432"| DB
    APP <-->|"HTTPS Bearer (26 rpm/key)"| TMS
    APP <-->|"HTTPS (PII-masked)"| LLM
```

### 2.2 Production / Contest Hosting (Railway, Render, or Fly.io)
- **Web Service (`app`):** Built from multi-stage `Dockerfile`:
  - Stage 1 (`node:22-alpine`): `npm ci && npm run build` → `frontend/dist`.
  - Stage 2 (`python:3.12-slim` + `uv`): install locked Python deps, copy `backend/` + `alembic/` + `frontend/dist`, run non-root user.
  - Exposes port `${PORT:-8000}`; HTTPS terminated by platform proxy.
  - Health checks: Liveness `GET /health` · Readiness `GET /ready`.
- **Managed PostgreSQL 16:** Private network URL (`DATABASE_URL`), automated daily snapshots, connection pool tuned safely (`pool_size=10, max_overflow=5` on single instance; two-phase transactions keep connections idle during HTTP calls!).
- **Optional Dedicated Worker (Horizontal Scale Path):** Same Docker image invoked with `python -m backend.worker` (runs NDR poller, outbox sweeper, and reminder timer); set `ENABLE_BACKGROUND_TASKS=false` on web replicas.

---

## 3. Startup & Migration Order
Every container launch executes:
1. Wait for PostgreSQL TCP/readiness (Compose `depends_on: condition: service_healthy`).
2. Validate all environment variables (`Settings()` fails fast on missing secrets in `APP_ENV!=test`).
3. Run `alembic upgrade head` (idempotent; single advisory lock when multiple instances start).
4. Run idempotent `brand_configs` seed (all 10 verified pilot brands; does not overwrite operator edits).
5. Start `uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}` with redacted structured JSON logging.
6. If `ENABLE_BACKGROUND_TASKS=true`, launch background `outbox_sweeper`, `reminder_scheduler`, and (if `ENABLE_POLLER=true`) `ndr_poller`.
7. Serve `/ready` `200` only once DB check and migrations pass.

---

## 4. Environment Variable Matrix

| Variable | Required | Default / Example | Purpose |
| :--- | :---: | :--- | :--- |
| `APP_ENV` | Yes | `dev \| prod \| test` | Controls strict secret validation & Swagger exposure |
| `PORT` | No | `8000` | HTTP bind port |
| `DATABASE_URL` | Yes | `postgresql+asyncpg://...` | PostgreSQL 16 connection URI |
| `TMS_BASE_URL` | Yes | `https://d2fx6o52qv8n2b.cloudfront.net` | Verified TMS sandbox URL |
| `DEFAULT_TMS_API_KEY` | No | *(optional)* | Pilot tenant key for poller/demo chat (eval passes per-request key) |
| `TMS_RPM_LIMIT` | No | `26` | Per-key rate-limit cap (buffer under verified `30 rpm`) |
| `POLLER_RPM_LIMIT` | No | `10` | Lower-priority cap for background poller |
| `ENCRYPTION_KEY` | Yes | *(Fernet 32-byte b64)* | Encrypts TMS keys, raw messages, and PII at rest |
| `TENANT_KEY_PEPPER` | Yes | *(random 32+ chars)* | Secret pepper for `HMAC-SHA256` tenant lookup hashes |
| `OPS_API_KEY` | Yes | *(random 32+ chars)* | Bearer token for `operator` Ops Console endpoints |
| `OPS_ADMIN_KEY` | Yes | *(random 32+ chars)* | Bearer token for `admin` (`brand` edits, `reveal-pii`) |
| `WEBHOOK_SECRET` | No | *(optional)* | Validates `X-Webhook-Token` on `POST /v1/webhooks/ndr` |
| `ENABLE_EVAL_HOOKS` | Yes | `true` *(eval deploy)* | Gates `/api/eval/*`; returns `404` when `false` |
| `ENABLE_DEMO_HELPERS` | No | `true` *(demo only)* | Gates `/api/chat/conversations/{id}/simulate-timeout` |
| `ENABLE_BACKGROUND_TASKS` | No | `true` | Runs outbox sweeper & reminder timer inside app lifespan |
| `ENABLE_POLLER` | No | `false` *(until key set)* | Enables continuous background `GET /v1/ndr` polling |
| `LLM_PROVIDER` | No | `mock \| gemini \| openai` | Active adapter (`mock` requires zero API key) |
| `GEMINI_API_KEY` | Cond. | *(secret)* | Required only when `LLM_PROVIDER=gemini` |
| `GEMINI_MODEL` | No | `gemini-2.5-flash` | Configurable model identifier |
| `GEMINI_INPUT_USD_PER_M` | No | *(env config)* | Input token rate (`[VERIFY CURRENT MODEL PRICING BEFORE STAGE 6]`) |
| `GEMINI_OUTPUT_USD_PER_M` | No | *(env config)* | Output token rate (`[VERIFY CURRENT MODEL PRICING BEFORE STAGE 6]`) |
| `USD_TO_INR` | No | *(env config)* | FX rate for ₹ cost/rescue reporting |
| `MSG_COST_INR` | No | `0.00` | Simulated messaging fee per outbound message (web chat = 0; WhatsApp BSP configurable) |
| `REMINDER_AFTER_MINUTES` | No | `30` | Silence delay before single reminder |
| `ESCALATE_AFTER_MINUTES` | No | `60` | Silence delay after reminder before `ESCALATED_NO_REPLY` |
| `DISABLE_AUTO_WRITEBACK` | No | `false` | Emergency kill-switch: queues writes for human review instead of calling TMS |

**Third-party AI data privacy:** Configure Gemini/OpenAI API accounts on paid/enterprise tier with zero-data-retention / no-model-training settings where supported, complementing local PII masking (`docs/security_design.md` §2).

---

## 5. Observability, Kill-Switches & Rollback
- **Structured JSON logs:** Emit `request_id`, `tenant_short`, `awb`, `conversation_id`, `event`, `latency_ms`, `http_status` through the global PII/key redaction filter (no raw phones, addresses, or Bearer tokens).
- **Operational probes:** `GET /health` (liveness), `GET /ready` (DB + migrations + background loop heartbeat), `GET /api/ops/metrics` (live KPIs, `double_bookings`, `reconciled_writes`, `needs_reconciliation_count`).
- **Emergency kill-switches (no redeploy needed; env restart only):**
  - `DISABLE_AUTO_WRITEBACK=true` → immediately pauses automated TMS mutations on suspected anomaly (e.g., duplicate rate > 0.1%).
  - `ENABLE_POLLER=false` → halts background polling to protect TMS quota during incidents.
  - `ENABLE_EVAL_HOOKS=false` → closes evaluation hooks outside grading windows.
- **Database rollback:** Additive Alembic migrations where possible; before destructive migrations, snapshot PostgreSQL and keep previous container image tag pinned for instant revert.
- **Graceful shutdown (`SIGTERM`):** Stop accepting new requests → cancel poller loop → wait up to 15s for in-flight `ActionExecutor` HTTP calls to finish `TX2` (any interrupted job is safely reclaimed by `outbox_jobs.locked_until` expiry on next boot).
