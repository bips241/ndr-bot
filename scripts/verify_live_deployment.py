"""End-to-end live verification script for a deployed Render + Vercel instance.

Usage:
    uv run python scripts/verify_live_deployment.py \
        --backend https://YOUR-APP.onrender.com \
        --frontend https://YOUR-APP.vercel.app
"""

import argparse
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

SANDBOX_URL = "https://d2fx6o52qv8n2b.cloudfront.net"


def _req(client: httpx.Client, method: str, url: str, **kwargs) -> httpx.Response:
    r = client.request(method, url, timeout=45.0, **kwargs)
    print(f"  {method} {url} -> {r.status_code}")
    return r


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", required=True, help="Deployed Render backend base URL")
    parser.add_argument("--frontend", default="", help="Optional deployed Vercel frontend URL")
    args = parser.parse_args()

    backend = args.backend.rstrip("/")
    frontend = args.frontend.rstrip("/")
    today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    tmrw = today_ist + timedelta(days=1)
    day_phrase = (
        "Deliver day after tomorrow in the evening please"
        if tmrw.weekday() == 6
        else "Deliver tomorrow in the evening please"
    )

    with httpx.Client() as c:
        print("1. Checking backend /health and /ready...")
        assert _req(c, "GET", f"{backend}/health").status_code == 200
        assert _req(c, "GET", f"{backend}/ready").status_code == 200

        if frontend:
            print("2. Checking Vercel frontend & CORS preflight...")
            assert _req(c, "GET", frontend).status_code == 200
            pre = _req(
                c,
                "OPTIONS",
                f"{backend}/api/ops/metrics",
                headers={"Origin": frontend, "Access-Control-Request-Method": "GET"},
            )
            aco = pre.headers.get("access-control-allow-origin")
            print(f"     CORS allow-origin={aco}")
            assert aco == frontend, f"CORS mismatch: expected {frontend}, got {aco}"

        print("3. Creating fresh throwaway TMS sandbox tenant...")
        t_resp = _req(
            c, "POST", f"{SANDBOX_URL}/v1/sandbox/tenants", json={"name": "live-deploy-qa"}
        )
        t_resp.raise_for_status()
        api_key = t_resp.json()["api_key"]
        tms_h = {"Authorization": f"Bearer {api_key}"}

        # Case A: English reattempt
        print("4. Testing /api/eval/* English reattempt...")
        ndr1 = _req(
            c,
            "POST",
            f"{SANDBOX_URL}/v1/sandbox/ndr",
            headers=tms_h,
            json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"},
        ).json()
        s1 = _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations",
            json={"awb": ndr1["awb"], "tms_api_key": api_key},
        ).json()
        cid1 = s1["conversation_id"]
        _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations/{cid1}/messages",
            json={"text": day_phrase},
        )
        _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations/{cid1}/messages",
            json={"text": "Yes, correct"},
        )
        ship1 = _req(c, "GET", f"{SANDBOX_URL}/v1/shipments/{ndr1['awb']}", headers=tms_h).json()
        assert ship1["status"] == "REATTEMPT_SCHEDULED", f"Unexpected ship1: {ship1}"

        # Case B: Hinglish 3-turn invalid pincode fix
        print("5. Testing Hinglish 3-turn 5-digit pincode rejection & fix...")
        ndr2 = _req(
            c,
            "POST",
            f"{SANDBOX_URL}/v1/sandbox/ndr",
            headers=tms_h,
            json={"reason_code": "ADDRESS_ISSUE", "language": "hi"},
        ).json()
        s2 = _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations",
            json={"awb": ndr2["awb"], "tms_api_key": api_key},
        ).json()
        cid2 = s2["conversation_id"]
        r_bad = _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations/{cid2}/messages",
            json={
                "text": (
                    "Address galat hai. Flat 302, Shanti Apartments, "
                    "Sector 21, SBI ATM ke paas, pincode 41102"
                )
            },
        ).json()
        assert "6" in r_bad["messages"][0]["text"]
        _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations/{cid2}/messages",
            json={"text": "Sorry, 411021 hai"},
        )
        _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations/{cid2}/messages",
            json={"text": "Haan sahi hai"},
        )
        ship2 = _req(c, "GET", f"{SANDBOX_URL}/v1/shipments/{ndr2['awb']}", headers=tms_h).json()
        assert ship2["address"]["pincode"] == "411021" and ship2["next_attempt"] is None

        # Case C: Non-opt-out abuse trap (CONV009)
        print("6. Testing CONV009 non-opt-out abuse trap...")
        ndr3 = _req(
            c,
            "POST",
            f"{SANDBOX_URL}/v1/sandbox/ndr",
            headers=tms_h,
            json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"},
        ).json()
        s3 = _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations",
            json={"awb": ndr3["awb"], "tms_api_key": api_key},
        ).json()
        _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations/{s3['conversation_id']}/messages",
            json={"text": "You people are useless idiots, stop wasting my time"},
        )
        ship3 = _req(c, "GET", f"{SANDBOX_URL}/v1/shipments/{ndr3['awb']}", headers=tms_h).json()
        assert ship3["opted_out"] is False and ship3["status"] == "NDR"

        # Case D: Genuine STOP opt-out
        print("7. Testing genuine STOP opt-out...")
        ndr4 = _req(
            c,
            "POST",
            f"{SANDBOX_URL}/v1/sandbox/ndr",
            headers=tms_h,
            json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"},
        ).json()
        s4 = _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations",
            json={"awb": ndr4["awb"], "tms_api_key": api_key},
        ).json()
        stop1 = _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations/{s4['conversation_id']}/messages",
            json={"text": "STOP"},
        ).json()
        stop2 = _req(
            c,
            "POST",
            f"{backend}/api/eval/conversations/{s4['conversation_id']}/messages",
            json={"text": "hello?"},
        ).json()
        assert len(stop1["messages"]) == 1 and stop2["messages"] == []
        ship4 = _req(c, "GET", f"{SANDBOX_URL}/v1/shipments/{ndr4['awb']}", headers=tms_h).json()
        assert ship4["opted_out"] is True

    print("\nALL LIVE DEPLOYMENT CHECKS PASSED!")
    sys.exit(0)


if __name__ == "__main__":
    main()
