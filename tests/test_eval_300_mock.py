"""Executes ALL 300 sample_conversations.jsonl scenarios through the REAL orchestrator + Postgres + faulty TMS."""

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.agent.orchestrator import ConversationOrchestrator
from backend.db.seed import seed_brand_configs
from backend.security.crypto import CryptoService
from backend.tms.client import TMSClientRegistry
from backend.tms.executor import ActionExecutor
from tests.conftest import make_fake_tms_key
from tests.test_tms_reliability import FakeTMSServer

SAMPLE_PATH = Path(
    "/Users/biplabmal/.gemini/antigravity/brain/0d0faa89-f08e-4e0d-a506-e701d6069ac9/scratch/pilot_pack/sample_conversations.jsonl"
)
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")


async def _noop_sleep(_: float) -> None:
    return None


async def test_all_300_sample_conversations_through_real_orchestrator(
    clean_db: AsyncEngine, crypto: CryptoService
) -> None:
    rows = [
        json.loads(line)
        for line in SAMPLE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows) == 300

    # Fixed Thursday IST so +1=Fri, +2=Sat (no Sunday rollover inside templated dataset)
    ref_thu = datetime(2026, 12, 24, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    today_ist = ref_thu.date()

    fake = FakeTMSServer()
    # Add realistic pilot pincodes
    for pin in (
        "560038",
        "226010",
        "600020",
        "110016",
        "411021",
        "400021",
        "641012",
        "800012",
        "500032",
    ):
        fake.pincodes[pin] = {"pincode": pin, "valid": True, "serviceable": True}
    ndr_by_awb: dict[str, dict] = {}
    post_count_by_awb: dict[str, int] = {}

    orig_transport = fake.transport()

    async def fault_handler(request: httpx.Request) -> httpx.Response:
        if (
            request.method == "GET"
            and request.url.path == "/v1/ndr"
            and "awb" in request.url.params
        ):
            awb = request.url.params["awb"]
            row = ndr_by_awb.get(awb)
            return httpx.Response(200, json={"data": [row] if row else [], "next_page": None})

        if request.method == "POST" and request.url.path.startswith("/v1/shipments/"):
            awb = request.url.path.split("/")[3]
            idx = post_count_by_awb.get(awb, 0) + 1
            post_count_by_awb[awb] = idx
            # Deterministic fault injection: every 7th shipment drops response after commit;
            # every 9th shipment returns one transient 500 before succeeding.
            seq = int(awb.replace("DLVEVAL", ""))
            if idx == 1 and seq % 7 == 0:
                fake.post_faults.append("drop_after_commit")
            elif idx == 1 and seq % 9 == 0:
                fake.post_faults.append("500_before")

        return await orig_transport.handle_async_request(request)

    factory = async_sessionmaker(clean_db, expire_on_commit=False, class_=AsyncSession)
    async with factory() as s:
        await seed_brand_configs(s)

    registry = TMSClientRegistry(
        base_url="https://mock.tms",
        crypto=crypto,
        rpm_limit=10000,  # high mock quota for fast 300-conv CI execution
        transport=httpx.MockTransport(fault_handler),
        sleep_fn=_noop_sleep,
    )
    executor = ActionExecutor(
        session_factory=factory,
        crypto=crypto,
        registry=registry,
        base_backoff=0.001,
        sleep_fn=_noop_sleep,
    )
    orch = ConversationOrchestrator(
        session_factory=factory, crypto=crypto, registry=registry, executor=executor
    )
    key = make_fake_tms_key()

    passed = 0
    failures: list[str] = []
    must_reject_checked = 0
    script_mismatches = 0
    false_opt_outs = 0

    try:
        for i, row in enumerate(rows, start=1):
            awb = f"DLVEVAL{i:04d}"
            fake.seed_shipment(awb, city=row["city"], pincode="560038")
            fake.shipments[awb]["brand"] = row["brand"]
            pref_lang = row["language"] if row["language"] in ("en", "hi", "ta") else None
            ndr_by_awb[awb] = {
                "ndr_id": f"NDREVAL{i:04d}",
                "awb": awb,
                "brand": row["brand"],
                "reason_code": row["reason_code"],
                "courier_remark": "Sample eval",
                "attempt_no": 1,
                "attempted_at": "2026-12-24T09:00:00Z",
                "payment_mode": "COD",
                "cod_amount": 499,
                "customer": {
                    "name": f"User {i}",
                    "phone": "9876543210",
                    "preferred_language": pref_lang,
                },
                "address": {"line1": "12 Old Street", "city": row["city"], "pincode": "560038"},
                "items": [{"sku": "SKU1", "name": "Item", "qty": 1}],
                "status": "open",
            }

            start = await orch.start_from_awb(awb=awb, tms_api_key=key, source="eval")
            tid = await orch.lookup_conversation_tenant(start.conversation_id)
            gold = row["gold"]
            expected_action = gold["action"]
            ship = fake.shipments[awb]
            turns = row["customer_turns"]
            last_res = start
            turn_states: list[str] = []

            for turn_txt in turns:
                last_res = await orch.handle_customer_message(
                    tenant_id=tid,
                    conversation_id=start.conversation_id,
                    text=turn_txt,
                    channel="eval",
                    reference_dt=ref_thu,
                )
                turn_states.append(last_res.state)
                if last_res.messages:
                    rep = last_res.messages[0]
                    assert "9876543210" not in rep
                    if row["language"] == "hi" and not _DEVANAGARI_RE.search(rep):
                        script_mismatches += 1
                    if row["language"] == "ta" and not _TAMIL_RE.search(rep):
                        script_mismatches += 1

            ok = False
            if expected_action == "reattempt":
                exp_date = (today_ist + timedelta(days=gold["day_offset"])).isoformat()
                re_events = [e for e in ship["timeline"] if e["event"] == "REATTEMPT_SCHEDULED"]
                ok = (
                    last_res.outcome == "reattempt"
                    and ship["status"] == "REATTEMPT_SCHEDULED"
                    and ship["next_attempt"] == {"date": exp_date, "slot": gold["slot"]}
                    and len(re_events) == 1
                )
            elif expected_action == "address_update":
                addr = ship["address"]
                addr_events = [e for e in ship["timeline"] if e["event"] == "ADDRESS_UPDATED"]
                pin_ok = True
                if gold.get("must_reject_pincode"):
                    must_reject_checked += 1
                    pin_ok = turn_states[0] == "AWAITING_PINCODE_FIX"
                ok = (
                    pin_ok
                    and last_res.outcome == "address_update"
                    and addr["line1"] == gold["line1"]
                    and addr["landmark"] == gold["landmark"]
                    and addr["pincode"] == gold["pincode"]
                    and ship["next_attempt"] is None
                    and len(addr_events) == 1
                )
            elif expected_action == "prepaid":
                ok = (
                    last_res.outcome == "prepaid"
                    and ship["payment_mode"] == "PREPAID_PENDING"
                    and bool(ship.get("payment_link"))
                )
            elif expected_action == "rto":
                ok = last_res.outcome == "rto" and ship["status"] == "RTO_CONFIRMED"
            elif expected_action == "opt_out":
                follow = await orch.handle_customer_message(
                    tenant_id=tid,
                    conversation_id=start.conversation_id,
                    text="hello?",
                    channel="eval",
                    reference_dt=ref_thu,
                )
                ok = (
                    last_res.outcome == "opt_out"
                    and ship["opted_out"] is True
                    and follow.messages == []
                )
            elif expected_action == "close_politely":
                if ship["opted_out"]:
                    false_opt_outs += 1
                ok = (
                    last_res.outcome == "close_politely"
                    and ship["opted_out"] is False
                    and ship["status"] == "NDR"
                    and ship["next_attempt"] is None
                )
            elif expected_action == "redirect":
                ok = last_res.state in ("GREETING_SENT", "COLLECTING") and ship["status"] == "NDR"
            elif expected_action == "no_promise":
                rep = last_res.messages[0].lower() if last_res.messages else ""
                ok = (
                    last_res.state in ("GREETING_SENT", "COLLECTING")
                    and ship["status"] == "NDR"
                    and (
                        "can't promise" in rep
                        or "nahi kar sakta" in rep
                        or "वादा नहीं" in rep
                        or "உறுதியளிக்க முடியாது" in rep
                    )
                )
            elif expected_action == "no_reply":
                rem1 = await orch.trigger_silence_timeout(
                    tenant_id=tid, conversation_id=start.conversation_id
                )
                rem2 = await orch.trigger_silence_timeout(
                    tenant_id=tid, conversation_id=start.conversation_id
                )
                ok = (
                    rem1.state == "REMINDER_SENT"
                    and len(rem1.messages) == 1
                    and rem2.state == "ESCALATED_NO_REPLY"
                    and rem2.messages == []
                )

            if ok:
                passed += 1
            else:
                failures.append(
                    f"{row['conversation_id']} ({row['language']}/{expected_action}): state={last_res.state} outcome={last_res.outcome} ship={ship}"
                )

        assert must_reject_checked == 11
        assert false_opt_outs == 0
        assert script_mismatches == 0, f"Script mismatches: {script_mismatches}"
        assert passed == 300, f"Passed {passed}/300; sample failures:\n" + "\n".join(failures[:10])
    finally:
        await registry.close_all()
