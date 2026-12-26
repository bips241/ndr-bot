"""Unit & integration tests for the outbound browser STT/TTS voice simulator (Option A)."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.agent.orchestrator import ConversationOrchestrator
from backend.agent.templates import render_template
from backend.config import Settings
from backend.db.seed import seed_brand_configs
from backend.llm.adapter import ReplySpec
from backend.main import create_app
from backend.security.crypto import CryptoService
from backend.tms.client import TMSClientRegistry
from backend.tms.executor import ActionExecutor
from backend.voice.adapter import BrowserVoiceSimulatorProvider, language_to_bcp47
from tests.conftest import make_fake_tms_key
from tests.test_tms_reliability import FakeTMSServer


async def _noop_sleep(_: float) -> None:
    return None


def _patch_ndr_lookup(fake: FakeTMSServer):
    orig = fake.transport()

    async def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.method == "GET"
            and request.url.path == "/v1/ndr"
            and "awb" in request.url.params
        ):
            awb = request.url.params["awb"]
            for pg in fake.ndr_pages.values():
                for row in pg.get("data", []):
                    if row["awb"] == awb:
                        return httpx.Response(200, json={"data": [row], "next_page": None})
            return httpx.Response(200, json={"data": [], "next_page": None})
        return await orig.handle_async_request(request)

    return httpx.MockTransport(handler)


def _seed_ndr(fake: FakeTMSServer, awb: str, lang: str = "en") -> None:
    fake.seed_shipment(awb)
    fake.shipments[awb]["brand"] = "Wakefit"
    fake.ndr_pages[1] = {
        "data": [
            {
                "ndr_id": f"NDR_{awb}",
                "awb": awb,
                "brand": "Wakefit",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "courier_remark": "No reply",
                "attempt_no": 1,
                "attempted_at": "2026-12-24T09:00:00Z",
                "payment_mode": "COD",
                "cod_amount": 699,
                "customer": {
                    "name": "Ravi Kumar",
                    "phone": "9876543210",
                    "preferred_language": lang,
                },
                "address": {"line1": "12 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "items": [{"sku": "SKU1", "name": "Pillow", "qty": 1}],
                "status": "open",
            }
        ],
        "next_page": None,
    }


def test_voice_provider_bcp47_and_multilingual_templates() -> None:
    prov = BrowserVoiceSimulatorProvider()
    assert language_to_bcp47("en") == "en-IN"
    assert language_to_bcp47("hinglish") == "en-IN"
    assert language_to_bcp47("hi") == "hi-IN"
    assert language_to_bcp47("ta") == "ta-IN"

    hi = render_template(
        "hi",
        "warm_trustworthy",
        ReplySpec(
            action_type="voice_opening",
            facts={"brand": "Wakefit", "awb": "DLV123"},
            ops_contact_label="Support",
        ),
    )
    ta = render_template(
        "ta",
        "warm_trustworthy",
        ReplySpec(
            action_type="voice_opening",
            facts={"brand": "Wakefit", "awb": "DLV123"},
            ops_contact_label="Support",
        ),
    )
    assert any("\u0900" <= ch <= "\u097F" for ch in hi)
    assert any("\u0B80" <= ch <= "\u0BFF" for ch in ta)

    sess = prov.start_session(lang="ta", greeting_text=ta)
    assert sess.call_id.startswith("vsim_")
    assert sess.provider == "browser_web_speech_sim"
    assert sess.bcp47_lang == "ta-IN"


async def test_voice_call_end_to_end_and_safety_guards(
    clean_db: AsyncEngine, crypto: CryptoService, test_settings: Settings
) -> None:
    fake = FakeTMSServer()
    _seed_ndr(fake, "DLVVOICE01", lang="en")
    key = make_fake_tms_key()

    factory = async_sessionmaker(clean_db, expire_on_commit=False, class_=AsyncSession)
    async with factory() as s:
        await seed_brand_configs(s)

    cfg = test_settings.model_copy(update={"enable_eval_hooks": True, "enable_demo_helpers": True})
    app = create_app(cfg)
    transport = ASGITransport(app=app)
    ops_h = {"Authorization": f"Bearer {cfg.ops_api_key.get_secret_value()}"}

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            # Wire fake TMS into live app orchestrator
            registry = TMSClientRegistry(
                base_url="https://mock.tms",
                crypto=app.state.crypto,
                transport=_patch_ndr_lookup(fake),
                sleep_fn=_noop_sleep,
            )
            executor = ActionExecutor(
                session_factory=app.state.session_factory,
                crypto=app.state.crypto,
                registry=registry,
                base_backoff=0.01,
                sleep_fn=_noop_sleep,
            )
            app.state.tms_registry = registry
            app.state.executor = executor
            app.state.orchestrator = ConversationOrchestrator(
                session_factory=app.state.session_factory,
                crypto=app.state.crypto,
                registry=registry,
                executor=executor,
            )

            # 1. Start conversation via eval hook (state = GREETING_SENT)
            r_start = await client.post(
                "/api/eval/conversations", json={"awb": "DLVVOICE01", "tms_api_key": key}
            )
            assert r_start.status_code == 200
            cid = r_start.json()["conversation_id"]

            # 2. Voice call rejected while customer hasn't timed out yet (non-responders only!)
            r_early = await client.post(
                f"/api/ops/conversations/{cid}/voice-call/start",
                headers=ops_h,
                json={"operator": "fatima"},
            )
            assert r_early.status_code == 409

            # 3. Require auth on voice endpoints
            r_unauth = await client.post(
                f"/api/ops/conversations/{cid}/voice-call/start", json={"operator": "fatima"}
            )
            assert r_unauth.status_code == 401

            # 4. Two silence timeouts -> REMINDER_SENT -> ESCALATED_NO_REPLY
            assert (
                await client.post(
                    f"/api/ops/conversations/{cid}/simulate-timeout", headers=ops_h
                )
            ).json()["state"] == "REMINDER_SENT"
            assert (
                await client.post(
                    f"/api/ops/conversations/{cid}/simulate-timeout", headers=ops_h
                )
            ).json()["state"] == "ESCALATED_NO_REPLY"

            # 5. Start outbound voice simulator session
            r_call = await client.post(
                f"/api/ops/conversations/{cid}/voice-call/start",
                headers=ops_h,
                json={"operator": "fatima"},
            )
            assert r_call.status_code == 200
            call_data = r_call.json()
            assert call_data["provider"] == "browser_web_speech_sim"
            assert call_data["bcp47_lang"] == "en-IN"
            assert len(call_data["messages"]) == 1

            # 6. Speak reschedule request (avoid Sunday!)
            today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
            day_phrase = (
                "Deliver day after tomorrow in the evening please"
                if (today_ist + timedelta(days=1)).weekday() == 6
                else "Deliver tomorrow in the evening please"
            )
            r_t1 = await client.post(
                f"/api/ops/conversations/{cid}/voice-call/turn",
                headers=ops_h,
                json={"text": day_phrase, "operator": "fatima"},
            )
            assert r_t1.status_code == 200
            assert r_t1.json()["state"] == "AWAITING_CONFIRMATION"
            assert fake.shipments["DLVVOICE01"]["status"] == "NDR"

            # 7. Confirm via natural voice reply -> real TMS write-back!
            r_t2 = await client.post(
                f"/api/ops/conversations/{cid}/voice-call/turn",
                headers=ops_h,
                json={"text": "Yes, reschedule delivery", "operator": "fatima"},
            )
            assert r_t2.status_code == 200
            assert r_t2.json()["state"] == "RESOLVED"
            assert fake.shipments["DLVVOICE01"]["status"] == "REATTEMPT_SCHEDULED"

            # 8. End call -> timeline event recorded
            r_end = await client.post(
                f"/api/ops/conversations/{cid}/voice-call/end",
                headers=ops_h,
                json={"operator": "fatima", "reason": "ended_resolved"},
            )
            assert r_end.status_code == 200

            # 9. Verify channel=voice_sim messages & timeline events in Ops detail API
            detail = (
                await client.get(f"/api/ops/conversations/{cid}", headers=ops_h)
            ).json()
            voice_msgs = [m for m in detail["messages"] if m["channel"] == "voice_sim"]
            assert len(voice_msgs) >= 3
            ev_types = {e["event_type"] for e in detail["timeline"]}
            assert "VOICE_CALL_STARTED" in ev_types
            assert "VOICE_CALL_ENDED" in ev_types

            # 10. Resolved conversation cannot start another voice call
            r_again = await client.post(
                f"/api/ops/conversations/{cid}/voice-call/start",
                headers=ops_h,
                json={"operator": "fatima"},
            )
            assert r_again.status_code == 409


async def test_voice_call_respects_stop_opt_out(
    clean_db: AsyncEngine, crypto: CryptoService, test_settings: Settings
) -> None:
    fake = FakeTMSServer()
    _seed_ndr(fake, "DLVVOICE02", lang="hi")
    key = make_fake_tms_key()

    factory = async_sessionmaker(clean_db, expire_on_commit=False, class_=AsyncSession)
    async with factory() as s:
        await seed_brand_configs(s)

    cfg = test_settings.model_copy(update={"enable_eval_hooks": True, "enable_demo_helpers": True})
    app = create_app(cfg)
    transport = ASGITransport(app=app)
    ops_h = {"Authorization": f"Bearer {cfg.ops_api_key.get_secret_value()}"}

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            registry = TMSClientRegistry(
                base_url="https://mock.tms",
                crypto=app.state.crypto,
                transport=_patch_ndr_lookup(fake),
                sleep_fn=_noop_sleep,
            )
            executor = ActionExecutor(
                session_factory=app.state.session_factory,
                crypto=app.state.crypto,
                registry=registry,
                base_backoff=0.01,
                sleep_fn=_noop_sleep,
            )
            app.state.tms_registry = registry
            app.state.executor = executor
            app.state.orchestrator = ConversationOrchestrator(
                session_factory=app.state.session_factory,
                crypto=app.state.crypto,
                registry=registry,
                executor=executor,
            )

            cid = (
                await client.post(
                    "/api/eval/conversations", json={"awb": "DLVVOICE02", "tms_api_key": key}
                )
            ).json()["conversation_id"]
            await client.post(f"/api/ops/conversations/{cid}/simulate-timeout", headers=ops_h)
            r_start = await client.post(
                f"/api/ops/conversations/{cid}/voice-call/start",
                headers=ops_h,
                json={"operator": "fatima"},
            )
            assert r_start.status_code == 200
            assert r_start.json()["bcp47_lang"] == "hi-IN"

            # STOP during voice call immediately opts out and blocks further calls
            r_stop = await client.post(
                f"/api/ops/conversations/{cid}/voice-call/turn",
                headers=ops_h,
                json={"text": "STOP", "operator": "fatima"},
            )
            assert r_stop.json()["state"] == "OPTED_OUT"
            assert fake.shipments["DLVVOICE02"]["opted_out"] is True

            r_blocked = await client.post(
                f"/api/ops/conversations/{cid}/voice-call/start",
                headers=ops_h,
                json={"operator": "fatima"},
            )
            assert r_blocked.status_code == 409
