# Dellivery NDR Rescue

AI-powered, reliability-first NDR recovery system for Dellivery COD shipments (**India AI Open, Round 2 — FDE Build**).
Reaches customers in **English, Hinglish, Hindi (Devanagari), and Tamil script**, enforces explicit confirmation and strict safety guardrails, validates IST delivery windows and pincode serviceability, and writes back idempotently to the Dellivery TMS with uncertain-write reconciliation.

---

## Verified Scorecard ([`docs/eval_report.md`](./docs/eval_report.md))

| Metric | Verified Result |
| :--- | :---: |
| **300 Sample Conversations** *(under injected `500`s & lost writes)* | **300 / 300 (100.0%)** |
| **Adversarial / Hidden Edge Suite** | **28 / 28 (100.0%)** |
| **5-digit `must_reject_pincode` (3-turn flow)** | **11 / 11** |
| **False `STOP` Opt-Outs** (`CONV009` *"stop wasting my time"* etc.) | **0** |
| **Script Mismatches** (`en` / `hinglish` / `hi` / `ta`) | **0** |
| **Double-Booked Re-attempts** *(31 lost responses + 23 HTTP 500s)* | **0** |
| **PII Leaks in `llm_traces`, `timeline_events`, Logs** | **0** |
| **AI Cost / Rescued Shipment** *(fast-path vs ₹10 ceiling)* | **₹0.00** |
| **Automated Test Suite** *(PostgreSQL 16 + fault injection + live TMS)* | **39 offline + 3 live passed** |

> **Live Deployment URLs:**
> - Backend API (Render): `https://<your-render-service>.onrender.com` *(update after deploy)*
> - Operations Console (Vercel): `https://<your-vercel-app>.vercel.app` *(update after deploy)*

---

## Architecture

```mermaid
flowchart LR
    TMS["Dellivery TMS Sandbox<br/>(30 rpm/key, 5xx, lost writes)"]
    API["FastAPI Backend (Render)<br/>/api/eval/* · /api/ops/* · /v1/webhooks/ndr"]
    ORCH["ConversationOrchestrator<br/>(Deterministic SM + Policy + Safety)"]
    SAFE["PII Vault · Intent STOP<br/>No-Promise Guard · Local NLU"]
    LLM["GeminiFlashProvider<br/>(gemini-3.5-flash-lite fallback)"]
    EXEC["ActionExecutor<br/>(26 rpm/key · Idempotency-Key · Reconcile-First)"]
    DB[("PostgreSQL 16<br/>Ledger · Outbox · Timeline · Cache")]
    UI["React + TS Ops Console<br/>(Vercel)"]

    TMS <--> EXEC
    TMS --> API
    API --> ORCH
    ORCH --> SAFE
    SAFE -.->|"only on low-conf clarify"| LLM
    ORCH --> EXEC
    ORCH <--> DB
    EXEC <--> DB
    UI <-->|"CORS + Bearer RBAC"| API
```

**Core principle:** The LLM never calls the TMS directly. All mutations require explicit customer confirmation (except immediate `STOP` opt-out) and flow through deterministic validation, two-phase shipment locking (`TX1 → unlocked HTTP/reconcile → TX2`), and persistent `Idempotency-Key` records.

---

## Official Evaluation Test Hooks (Env-Gated via `ENABLE_EVAL_HOOKS=true`)

### 1. Start Conversation
```bash
curl -X POST https://<your-backend>/api/eval/conversations \
  -H "Content-Type: application/json" \
  -d '{"awb":"DLV...","tms_api_key":"tms_..."}'
```
Response: `{"conversation_id":"conv_...","messages":[{"text":"..."}]}`

### 2. Send Customer Turn (synchronous — awaits TMS write-back & reconciliation)
```bash
curl -X POST https://<your-backend>/api/eval/conversations/conv_.../messages \
  -H "Content-Type: application/json" \
  -d '{"text":"Tomorrow evening please"}'
```
Response: `{"messages":[{"text":"..."}]}`

---

## Local Development

```bash
# 1. Start PostgreSQL 16
docker compose up -d --wait db

# 2. Configure env (copy & fill secrets — never commit .env!)
cp .env.example .env

# 3. Install Python 3.12 deps & run migrations
uv sync --python 3.12
set -a && source .env && set +a
uv run alembic upgrade head

# 4. Run backend
uv run uvicorn backend.main:app --reload --port 8000

# 5. Run frontend Ops Console (separate terminal)
cd frontend && npm install && npm run dev
```

### Run Tests & Evaluation Harness
```bash
uv run ruff check backend tests alembic scripts
uv run pytest -v -m "not live_sandbox"          # 39 unit, DB, fault-injection, security & 300-conv tests
uv run pytest -v -m live_sandbox                # 3 real live TMS sandbox integration tests
PYTHONPATH=. uv run python scripts/run_eval.py  # regenerates docs/eval_report.md & docs/eval_summary.json
```

---

## Hosting Guide (Render + Vercel + Keep-Alive Cron)

### A. Backend + PostgreSQL 16 on Render
1. Push `main` to your public GitHub repo.
2. In **Render Dashboard → New → Blueprint**, select this repo (`render.yaml`).
3. Render automatically creates **PostgreSQL 16 (`ndr-rescue-db`)** and **Web Service (`dellivery-ndr-rescue-api`)** running `Dockerfile` + `start.sh` (`alembic upgrade head` runs on boot).
4. Set these manual secret env vars in Render Dashboard:
   - `ENCRYPTION_KEY`: generate locally via `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
   - `GEMINI_API_KEY`: your Gemini API key
   - `CORS_ALLOWED_ORIGINS`: your Vercel URL once created (e.g. `https://ndr-bot.vercel.app`)
   - `DEFAULT_TMS_API_KEY`: *(optional)* a sandbox tenant key for the Ops Console **"Sync Live TMS"** button
5. `GEMINI_MODEL` is pre-configured to `gemini-3.5-flash-lite` and `ENABLE_EVAL_HOOKS=true`.

### B. Prevent Render Free-Tier Sleep
- Option 1 *(included)*: In GitHub **Settings → Secrets and variables → Actions → Variables**, add `RENDER_HEALTH_URL` = `https://<your-render-service>.onrender.com/health`. `.github/workflows/keepalive.yml` pings it every 10 minutes.
- Option 2 *(recommended exact timing)*: Add a free HTTP monitor on `cron-job.org` or `UptimeRobot` hitting `GET https://<your-render-service>.onrender.com/health` every **10 minutes**.

### C. Frontend Ops Console on Vercel
1. In **Vercel → Add New Project**, import this repo.
2. Set **Root Directory** to `frontend` (auto-detects Vite + `frontend/vercel.json` SPA rewrites).
3. Add env var: `VITE_API_BASE_URL` = `https://<your-render-service>.onrender.com` (no trailing slash).
4. Deploy → copy your Vercel URL back into Render's `CORS_ALLOWED_ORIGINS` and redeploy Render.

### D. Verify Live Hosted Deployment End-to-End
```bash
uv run python scripts/verify_live_deployment.py \
  --backend https://<your-render-service>.onrender.com \
  --frontend https://<your-vercel-app>.vercel.app
```

---

## Documentation Index
- [Discovery Note (M1, ≤ 2 pages)](./docs/discovery.md)
- [System Architecture](./docs/architecture.md)
- [Database Schema (PostgreSQL 16 + Outbox)](./docs/database_schema.md)
- [State Machine, Shipment Lifecycle & Recovery Matrix](./docs/state_machine.md)
- [TMS Integration & Reconciliation Design](./docs/tms_integration_design.md)
- [API & LLM Adapter Contracts](./docs/api_contracts.md)
- [Security, Privacy & Safety Design](./docs/security_design.md)
- [Deployment Architecture](./docs/deployment_architecture.md)
- [Evaluation Report (300 + 28 Adversarial + Live Gemini)](./docs/eval_report.md)
- [ADRs](./docs/adr/001-key-decisions.md)
