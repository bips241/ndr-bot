# Discovery Note — Dellivery NDR Rescue Pilot

**Author:** Forward Deployed Engineer (5-day placement) · **Sponsor:** Ritu Malhotra, Head of Last-Mile Operations

## 1. Context & Problem Statement
About **18%** of Dellivery's cash-on-delivery (COD) shipments across **2,000 D2C brands** fail on the first delivery attempt, generating a Non-Delivery Report (NDR). Each return-to-origin (RTO) costs the brand **₹150–₹200** in two-way freight and drives brand churn.

Today, a **40-person NDR desk in Gurugram** calls customers manually from a spreadsheet, reaching only **~35%** of customers—frequently after the courier has already marked the shipment for return.

### Pilot Dataset Snapshot (`pilot_pack_v1.1`, 2,000 NDRs · 300 sample conversations)
- **Failure mix (all COD, `attempt_no` 1: 985, 2: 1,015):** `CUSTOMER_NOT_REACHABLE` (37.9%), `ADDRESS_ISSUE` (23.1%), `FUTURE_DELIVERY_REQUESTED` (13.5%), `CUSTOMER_REFUSED` (13.3%), `COD_NOT_READY` (12.3%).
- **Languages:** `hi` (33.8%), `en` (22.6%), `ta` (13.0%), **`null` / unknown (30.7%)** — auto-detection and mirroring are mandatory from turn 1.
- **Sampled brands (10):** The Souled Store, Bombay Shaving Co, boAt, Lenskart Lite, Sugar Cosmetics, Snitch, Wakefit, Bewakoof, Plum, Mamaearth. Order values: ₹199–₹1,649.

## 2. Users & Stakeholders
| User / Stakeholder | Goal | Key Friction Today |
| :--- | :--- | :--- |
| **Ritu Malhotra (Ops Head)** | Cut RTO rate, retain brands, control unit cost | No live rescue visibility or ₹ cost/rescue tracking |
| **Fatima (NDR Desk Lead)** | Prioritize hard cases, prevent angry escalations | Manual triage, no uniform rules for abuse/refusal |
| **40 NDR Desk Agents** | Resolve escalations & non-responders fast | Spreadsheet calling, late handoffs, repeated context-gathering |
| **Karan (TMS Engineer)** | Protect legacy TMS & prevent duplicate courier runs | 30 rpm cap, flaky 5xx responses, dropped webhooks, unkeyed retries |
| **D2C Brands** | Save ₹150–₹200 RTO cost without brand damage | Unauthorized discounts/refund promises from desk staff |
| **End COD Customers** | Quick, polite resolution in their own language | Spam calls, rigid English scripts, missed delivery windows |

## 3. Today's Process vs. Target Pilot Workflow
**Current:** Failed attempt → TMS logs NDR → Manual CSV export → Gurugram desk cold-calls (~35% reach, slow) → Late/ad-hoc TMS updates → Occasional double-booked re-attempts or verbal discount promises → High RTO.

**Target:** TMS NDR event (webhook + polling fallback) → Automated first outreach **< 30 min** on chat in customer's language → Deterministic validation (IST non-Sunday slot / serviceable 6-digit pincode) → **Explicit customer confirmation** → Idempotent TMS write-back with reconciliation → Unified shipment timeline → Ops Console (live filters, human takeover, KPIs, 1-reminder escalation).

## 4. Success Metrics & Guardrails (4-Week Pilot)
| Category | Metric | Baseline | 4-Week Target | Kill-Switch / Trigger |
| :--- | :--- | :--- | :--- | :--- |
| **North Star** | Pilot brand RTO rate | 31% | **< 24%** | Pause rollout if trending up week-over-week |
| **Delivery** | Re-attempt success rate | ~35% reach | **> 70%** | Review courier slot mapping if < 55% |
| **Speed** | Median time to resolve | Manual/late | **< 2 hours** (outreach < 30 min) | Alert if p90 outreach > 30 min |
| **Unit Cost** | AI + channel cost / rescued shipment | Manual labor | **< ₹10** (target < ₹1 chat) | Finance review if > ₹10 |
| **Reliability** | Double-booked re-attempts | Occurred last quarter | **0** | Halt automated writes if > 0.1% |
| **Compliance** | PII leaks / false promises / post-`STOP` msgs | Desk risk | **0 / 0 / 0** | Immediate P0 disable of affected flow |

## 5. Scope & Non-Scope (5-Day FDE Build)
**In Scope (Mandatory first):**
- Dual ingestion (webhook endpoint + paginated polling as source of truth).
- Resilient TMS client (per-key rate limit < 30 rpm, retries/backoff, persistent idempotency, uncertain-write reconciliation).
- Multilingual conversation orchestrator (English, Hinglish, Hindi Devanagari, Tamil script) with reason-specific openings, explicit confirmation, 1 reminder max, polite abuse close, intent-aware `STOP` opt-out.
- Pincode & serviceability validation (`GET /v1/pincodes/{pincode}`) and IST non-Sunday date checks (`today` to `+3d`).
- Unified shipment timeline, PostgreSQL transactional state + outbox, Ops Console with human takeover and KPIs.
- PII masking (LLM prompts + logs), no-promise guardrails, official `/api/eval/*` hooks, automated tests.
- **Good-to-have:** 300-conversation eval harness with ₹ cost/rescue, per-brand config (all 10 brands).
- **Bonus (only after mandatory passes):** Browser-based STT/TTS voice simulator for non-responders.

**Out of Scope (Non-Scope for Pilot):**
- Meta WhatsApp Business BSP onboarding & template approvals (simulated via WhatsApp-style web chat behind a swappable adapter).
- Live payment gateway collection/settlement (TMS issues `payment_link`).
- Refund processing, coupon issuance, or brand ERP modifications.
- Real PSTN outbound dialing / carrier DND compliance (deferred beyond browser simulator).
- Courier mobile app UI changes or dynamic route optimization.

## 6. Key Risks & Mitigations
| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **Lost TMS write response causes duplicate reschedule** | Courier penalties, brand loss | Pre-persisted deterministic `Idempotency-Key` + `GET /v1/shipments/{awb}` reconciliation before retry escalation |
| **Legacy TMS 30 rpm cap / 500s / dropped webhooks** | Missed NDRs, eval timeouts | Per-`api_key` token bucket (`26 rpm`), jittered retries honoring `Retry-After`, snapshot & pincode caching, polling source of truth |
| **Legal PII leak to LLM or logs** | Compliance breach | Reversible PII vault before every LLM call + global log redaction filter + trace verification |
| **False `STOP` opt-out on angry rant** (e.g., `"stop wasting my time"`) | Premature opt-out, lost rescue | Intent-aware opt-out vs. abuse classifier; tested against `CONV009`-style traps |
| **Hallucinated refund / discount promise** | Brand billing Dellivery | Deterministic refusal templates + post-LLM multilingual output guardrail |
| **UTC vs IST Sunday date error** | TMS `422 SUNDAY` / `BAD_DATE` | Explicit `Asia/Kolkata` date math + deterministic validation before confirmation |
| **Low-confidence extraction mis-books slot** | Wrong courier run | Explicit confirmation turn before every mutating action; ambiguity triggers clarification |

## 7. Week-1 Real Rollout Monitoring Plan
Start with a **10% shadow/pilot slice** of brands and track daily: (1) outreach SLA (`<30 min`), (2) reply & resolution rate by language/reason, (3) human override rate (trigger review if `>5%`), (4) duplicate write & reconciliation counts (must stay `0`), (5) ₹ cost per rescued shipment, and (6) customer opt-out/abuse rate.
