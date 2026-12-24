# Conversation State Machine Design

**Stage 1 Design Artifact** · Pure, deterministic state transition contract governing every conversation channel (`eval`, `chat`, `voice_sim`, Ops).

---

## 1. Design Principles
1. **Explicit confirmation before every mutating TMS action** (`reattempt`, `address_update`, `prepaid`, `rto`).
2. **Immediate persistent opt-out (`opt_out`)** requires **no** confirmation turn; sends exactly one confirmation message and permanently suppresses automated outreach/reminders.
3. **Abuse (`close_politely`)** performs **zero** TMS mutations, never argues, and offers Ops contact.
4. **Ambiguity or low confidence (`< 0.65`)** never guesses—transitions stay in collecting/confirmation state and ask one focused clarifying question.
5. **Human takeover pauses automation completely** until explicitly released.
6. **One reminder maximum** on silence (`reminder_count <= 1`), enforced by both Python policy and PostgreSQL `CHECK` constraint.

---

## 2. State Diagram

```mermaid
stateDiagram-v2
    [*] --> NEW
    NEW --> GREETING_SENT : NDR ingested / eval start

    GREETING_SENT --> COLLECTING : partial details / off_topic / no_promise
    GREETING_SENT --> AWAITING_PINCODE_FIX : invalid or unserviceable pincode
    GREETING_SENT --> AWAITING_CONFIRMATION : complete valid action extracted
    GREETING_SENT --> REMINDER_SENT : silence timeout (count=0)
    GREETING_SENT --> OPTED_OUT : opt_out intent
    GREETING_SENT --> CLOSED_ABUSE : abuse intent
    GREETING_SENT --> HUMAN_TAKEOVER : operator takeover

    COLLECTING --> COLLECTING : missing field / date invalid / off_topic / no_promise
    COLLECTING --> AWAITING_PINCODE_FIX : invalid or unserviceable pincode
    COLLECTING --> AWAITING_CONFIRMATION : complete valid action extracted
    COLLECTING --> REMINDER_SENT : silence timeout (count=0)
    COLLECTING --> OPTED_OUT : opt_out intent
    COLLECTING --> CLOSED_ABUSE : abuse intent
    COLLECTING --> HUMAN_TAKEOVER : operator takeover

    AWAITING_PINCODE_FIX --> AWAITING_PINCODE_FIX : still invalid/unserviceable
    AWAITING_PINCODE_FIX --> AWAITING_CONFIRMATION : valid + serviceable pincode
    AWAITING_PINCODE_FIX --> OPTED_OUT : opt_out intent
    AWAITING_PINCODE_FIX --> CLOSED_ABUSE : abuse intent
    AWAITING_PINCODE_FIX --> HUMAN_TAKEOVER : operator takeover

    AWAITING_CONFIRMATION --> WRITING_BACK : confirm_yes
    AWAITING_CONFIRMATION --> COLLECTING : confirm_no
    AWAITING_CONFIRMATION --> AWAITING_CONFIRMATION : amended valid action
    AWAITING_CONFIRMATION --> AWAITING_PINCODE_FIX : amended bad pincode
    AWAITING_CONFIRMATION --> REMINDER_SENT : silence timeout (count=0)
    AWAITING_CONFIRMATION --> OPTED_OUT : opt_out intent
    AWAITING_CONFIRMATION --> CLOSED_ABUSE : abuse intent
    AWAITING_CONFIRMATION --> HUMAN_TAKEOVER : operator takeover

    WRITING_BACK --> RESOLVED : TMS 200 or reconciled OK
    WRITING_BACK --> COLLECTING : TMS 422 rejected (ask fix)
    WRITING_BACK --> NEEDS_OPS_RECONCILIATION : uncertain after max retries
    WRITING_BACK --> OPTED_OUT : TMS 409 OPTED_OUT

    REMINDER_SENT --> COLLECTING : customer replies (restores previous_state)
    REMINDER_SENT --> ESCALATED_NO_REPLY : second silence timeout
    REMINDER_SENT --> OPTED_OUT : opt_out intent

    RESOLVED --> COLLECTING : ADDRESS_UPDATED only + customer volunteers slot
    ESCALATED_NO_REPLY --> HUMAN_TAKEOVER : operator claim
    ESCALATED_NO_REPLY --> COLLECTING : bonus voice sim connects
    NEEDS_OPS_RECONCILIATION --> HUMAN_TAKEOVER : operator review
    HUMAN_TAKEOVER --> COLLECTING : operator releases lock (if non-terminal)

    OPTED_OUT --> [*]
    CLOSED_ABUSE --> [*]
```

---

## 3. Complete State Inventory & Transition Rules

| State | Terminal for AI? | `previous_state` Saved? | Allowed Outbound Action |
| :--- | :---: | :---: | :--- |
| `NEW` | No | No | Immediately sends reason-code opening → `GREETING_SENT` |
| `GREETING_SENT` | No | No | Reason-code opening sent; awaits turn 1 |
| `COLLECTING` | No | No | Ask only for missing/invalid field; redirect off-topic; refuse discount/refund |
| `AWAITING_PINCODE_FIX` | No | No | Hold already-extracted `line1` + `landmark`; ask only for valid 6-digit serviceable pincode |
| `AWAITING_CONFIRMATION` | No | No | Summarize exact pending action (IST date+weekday+slot, full address+landmark+pincode, prepaid link trigger, or RTO cancellation); wait for yes/no |
| `WRITING_BACK` | Transient | No | Active `outbox_jobs` executing TMS write; concurrent turns return brief "processing" or wait for lock/lease |
| `RESOLVED` | Yes (except `ADDRESS_UPDATED` optional slot follow-up) | No | Confirm completed TMS write; if `ADDRESS_UPDATED`, offer optional slot follow-up (requires **second** confirmation before `/reattempt`) |
| `REMINDER_SENT` | No | **Yes** | Exactly 1 reminder sent; reply resumes `previous_state` logic seamlessly |
| `ESCALATED_NO_REPLY` | Yes (until Ops/voice) | No | Handed to Gurugram Ops queue; eligible for bonus browser STT/TTS simulator |
| `NEEDS_OPS_RECONCILIATION` | Yes (until reconciled) | No | Never claims success; surfaced with red badge in Ops Console |
| `OPTED_OUT` | **Yes (permanent)** | No | First STOP triggers `POST /opt-out` + single confirmation; later messages yield `[]` |
| `CLOSED_ABUSE` | **Yes** | No | Single polite close offering `brand.ops_contact_label`; **zero** TMS writes |
| `HUMAN_TAKEOVER` | **Yes (while locked)** | **Yes** | AI completely silent; human messages & manual TMS actions logged to timeline |

---

## 4. Priority Order on Every Incoming Customer Turn
Evaluated strictly top-to-bottom so safety invariants can never be bypassed:

1. **Already `OPTED_OUT` (local `opted_out` or `opt_out_requested_at` set):** persist message to DB/timeline, return `messages: []`.
2. **`human_takeover == true`:** persist message to DB/timeline, return `messages: []` (AI silent).
3. **`OPT_OUT` priority intent check (intent-aware, NOT naive substring):**
   - Standalone `STOP` (trimmed, punctuation-stripped, case-insensitive)
   - Explicit messaging cessation: `"stop bhejna band karo"`, `"message mat bhejo"`, `"unsubscribe"`, `"opt out"`, `"do not message"`, `"stop messaging"`, `"sms band karo"`, `"मेसेज बंद करो"`, `"நிறுத்து"` (in messaging context).
   - **Explicit exclusions:** `"stop wasting my time"`, `"stop troubling"`, `"stop calling me stupid"` (abusive idioms) → fall through to step 4 (`ABUSE`).
   - Action: set `shipments.opt_out_requested_at` immediately → run `POST /opt-out` via `ActionExecutor` → transition to `OPTED_OUT` → send **one** confirmation in customer's language.
4. **`ABUSE` intent check** (e.g., `"useless idiots"`, `"go to hell"`, `"pagal ho kya"`, `"bekaar ho"`, `"बेकार हो"`, `"பயனற்றவர்கள்"`): transition to `CLOSED_ABUSE`, **no TMS write**, polite close + Ops contact.
5. **`NO_PROMISE` intent check** (demands discount, refund, cashback, free delivery, coupon, `छूट`, `रिफंड`, `தள்ளுபடி`): keep current state (do NOT close or mutate), reply with **deterministic refusal template** offering normal re-attempt or return.
6. **Already terminal (`CLOSED_ABUSE`, or `RESOLVED` non-`address_update`):** polite reminder of finalized status / Ops contact; never re-mutate silently.
7. **State-specific slot/intent handling** (deterministic fast-path + PII-masked `LLMProvider.extract`):
   - `OFF_TOPIC` (cricket score, phone recommendation, weather): polite redirect back to the shipment delivery; preserve current state.
   - `AWAITING_CONFIRMATION`:
     - `confirm_yes` (`Yes, correct`, `Haan sahi hai`, `हाँ, सही है`, `ஆம், சரி`, etc.) → `WRITING_BACK` → `ActionExecutor`.
     - `confirm_no` → clear pending action → `COLLECTING` (ask what to change).
     - Customer submits updated details (e.g., different slot or pincode) → re-validate & replace pending action → re-confirm.
   - `AWAITING_PINCODE_FIX`: extract 6-digit pincode candidate while preserving `pending_line1` + `pending_landmark`; run local `\d{6}` check + `pincode_cache` / `GET /v1/pincodes/{pin}`.
   - `GREETING_SENT` / `COLLECTING` / `RESOLVED(address_update)`:
     - Check `brand.allowed_actions` (if disallowed, e.g. `prepaid` disabled for a brand, explain politely and offer allowed alternatives).
     - Validate required fields:
       - `reattempt`: valid IST date (`today <= d <= today+3d`, not Sunday) + `slot ∈ {morning, afternoon, evening}`.
       - `address_update`: `line1` (house/flat no + street) + `landmark` + `pincode` (`\d{6}` AND `valid && serviceable`). `city` defaults to `shipment.city`.
       - `prepaid`: confirmation required (no extra fields; TMS generates `payment_link`).
       - `rto`: confirmation required (`rto_reason` defaults to `not_ordered` or `no_longer_needed` from turn).
     - When `confidence < 0.65` or any field missing/invalid → stay in `COLLECTING` / `AWAITING_PINCODE_FIX` and ask specifically for the missing/invalid piece.
     - When complete & valid → `AWAITING_CONFIRMATION`.

---

## 5. `address_update` Verified Rule (Cross-Reference ADR-003)
- **55 / 55** `address_update` rows in `sample_conversations.jsonl` end immediately after confirmed address update (`0` request a slot, `0` include `day_offset`/`slot`).
- After `POST /address` succeeds: set `outcome = "address_update"`, `state = "RESOLVED"`, reply confirming the saved address + landmark + pincode, and add an optional sentence: *"If you'd also like a specific delivery slot (morning/afternoon/evening, Mon–Sat), let me know."*
- If the customer later volunteers a slot, transition `RESOLVED → COLLECTING → AWAITING_CONFIRMATION → WRITING_BACK (POST /reattempt)` (incrementing `intent_version`).

---

## 6. Reminder & Escalation Timers (Configurable)
- `REMINDER_AFTER_MINUTES` (default `30` min in pilot; overrideable via env or `/api/chat/conversations/{id}/simulate-timeout`).
- `ESCALATE_AFTER_MINUTES` (default `60` min after reminder).
- Before sending the single reminder, re-check under shipment lock: `opted_out == false`, `opt_out_requested_at is null`, `human_takeover == false`, `reminder_count == 0`, and state ∈ `{GREETING_SENT, COLLECTING, AWAITING_CONFIRMATION}`.
- After second timeout → `ESCALATED_NO_REPLY` + timeline `ESCALATED_NO_REPLY` (eligible for human takeover or bonus browser voice simulator).

---

## 7. Shipment Lifecycle (TMS-Synced Status & Locks)

Distinct from the *conversation* state machine above, each `shipments` row tracks the canonical TMS shipment state (verified via Stage 0 live probes):

```mermaid
stateDiagram-v2
    [*] --> NDR : DELIVERY_FAILED ingested
    NDR --> NDR : POST /address (updates address + landmark; status stays NDR)
    NDR --> REATTEMPT_SCHEDULED : POST /reattempt (valid IST non-Sunday date + slot)
    NDR --> RTO_CONFIRMED : POST /rto (confirmed; not opted out)
    REATTEMPT_SCHEDULED --> REATTEMPT_SCHEDULED : POST /reattempt (amended date/slot; intent_version++)
    REATTEMPT_SCHEDULED --> RTO_CONFIRMED : POST /rto (customer changes mind & confirms; not opted out)
    RTO_CONFIRMED --> [*] : Terminal (re-mutation error code [UNVERIFIED] — check Stage 3)
```

**Orthogonal shipment flags (verified live):**
- **`payment_mode`:** `COD` → `PREPAID_PENDING` (via `POST /payment-mode`, sets `payment_link`) → `PREPAID` (external payment gateway; out of pilot scope). Can occur while shipment is `NDR` or `REATTEMPT_SCHEDULED`.
- **`opted_out` / `opt_out_requested_at`:** `false` → `true` (via `POST /opt-out`, **irreversible**). Verified live: once `opted_out == true`, `POST /rto` fails with `409 OPTED_OUT`, and all outbound AI/reminder/Ops messages are permanently suppressed.
- **`UNKNOWN`:** Internal placeholder only if an NDR row exists before initial `GET /v1/shipments/{awb}` read completes; never triggers optimistic mutations.

---

## 8. Recovery Workflow Matrix by NDR Failure Reason

All 5 verified `reason_code` values in `ndr_events.jsonl` (2,000 rows) and `sample_conversations.jsonl` (300 rows):

| `reason_code` (Pilot %) | Opening Message Intent (in customer language) | Required Info Before Confirmation | Primary Resolution(s) & TMS Call | Fallback / Edge Handling |
| :--- | :--- | :--- | :--- | :--- |
| **`CUSTOMER_NOT_REACHABLE`** (37.9%) | Friendly missed-attempt notice ("we couldn't reach you for your `{brand}` COD order"); ask if they still want it & preferred day/slot | Valid IST date (`today..+3d`, not Sunday) + `slot` (`morning\|afternoon\|evening`) | `reattempt` → `POST /reattempt` | Also accepts `prepaid`, `address_update`, or confirmed `rto`; 1 reminder → `ESCALATED_NO_REPLY` |
| **`ADDRESS_ISSUE`** (23.1%) | Notice courier couldn't locate/complete delivery (`courier_remark`); ask for house/flat no., landmark & 6-digit pincode | `line1` + `landmark` + `pincode` (`^\d{6}$` AND `valid && serviceable`); `city` defaults to NDR `address.city` | `address_update` → `POST /address` *(no unsolicited `reattempt` per ADR-003)* | 5-digit or unserviceable 6-digit pin → `AWAITING_PINCODE_FIX` preserving `line1`+`landmark`; optional slot follow-up after save |
| **`FUTURE_DELIVERY_REQUESTED`** (13.5%) | Confirm they asked to deliver later; offer valid Mon–Sat window (`today..+3d` IST) & slots | Valid IST non-Sunday date + `slot` | `reattempt` → `POST /reattempt` | Out-of-window (`>3d` / past) or Sunday → `DATE_REJECTED`, propose nearest valid Mon–Sat slot |
| **`CUSTOMER_REFUSED`** (13.3%) | Calm, non-pushy check ("courier noted you refused / didn't order — is this correct or was it placed by family?") | Explicit confirmation before cancellation (or slot/prepaid if customer actually wants it) | `rto` → `POST /rto` *(do not argue!)* | Discount/refund demand → `no_promise` template; abuse → `CLOSED_ABUSE` (no write-back); accepts `reattempt`/`prepaid` if customer reverses refusal |
| **`COD_NOT_READY`** (12.3%) | Mention cash wasn't ready for `₹{cod_amount}` order; offer switching to online payment (prepaid link) **or** a fresh COD slot | Explicit confirmation for `prepaid` (no extra fields); or valid IST date+slot for COD `reattempt` | `prepaid` → `POST /payment-mode` *(checks `brand.allowed_actions`)* | If brand disables `prepaid`, offer COD `reattempt` or `rto`; discount bait → `no_promise` template; shares verified TMS `payment_link` |
