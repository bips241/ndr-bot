"""Keyed async Dellivery TMS client with per-key rate limiting and typed errors."""

import asyncio
import email.utils
import logging
import random
import re
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from backend.security.crypto import CryptoService
from backend.tms.errors import (
    TMSAuthError,
    TMSError,
    TMSNotFoundError,
    TMSOptedOutError,
    TMSRateLimitError,
    TMSServerError,
    TMSUncertainWriteError,
    TMSValidationError,
)

logger = logging.getLogger(__name__)
PINCODE_6_RE = re.compile(r"^\d{6}$")


def parse_retry_after(header_value: str | None) -> float | None:
    """Parse Retry-After as either integer seconds or RFC 7231 HTTP-date."""
    if not header_value:
        return None
    raw = header_value.strip()
    try:
        secs = float(raw)
        return max(0.0, secs)
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0.0, (dt - datetime.now(UTC)).total_seconds())
    except Exception:
        return None


def _extract_error(resp: httpx.Response) -> tuple[str | None, str]:
    try:
        body = resp.json()
        err = body.get("error") if isinstance(body, dict) else None
        if isinstance(err, dict):
            return err.get("code"), str(err.get("message") or resp.reason_phrase)
    except Exception:
        pass
    return None, f"HTTP {resp.status_code}"


class AsyncTokenBucket:
    """Per-key async rate limiter honoring a shared Retry-After pause window."""

    def __init__(
        self,
        rpm_limit: int = 26,
        *,
        burst: int = 5,
        sleep_fn: Callable[[float], Any] = asyncio.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.rpm_limit = max(1, rpm_limit)
        self.refill_rate = self.rpm_limit / 60.0  # tokens/sec
        self.capacity = float(max(1, min(burst, self.rpm_limit)))
        self.tokens = self.capacity
        self._sleep = sleep_fn
        self._clock = clock_fn
        self.last_refill = self._clock()
        self.paused_until = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        while True:
            wait_for = 0.0
            async with self._lock:
                now = self._clock()
                if now < self.paused_until:
                    wait_for = self.paused_until - now
                else:
                    elapsed = max(0.0, now - self.last_refill)
                    self.tokens = min(self.capacity, self.tokens + elapsed * self.refill_rate)
                    self.last_refill = now
                    if self.tokens >= 1.0:
                        self.tokens -= 1.0
                        return
                    wait_for = (1.0 - self.tokens) / self.refill_rate
            await self._sleep(max(0.01, wait_for))

    async def pause_for(self, seconds: float) -> None:
        async with self._lock:
            target = self._clock() + max(0.0, seconds)
            if target > self.paused_until:
                self.paused_until = target


class TMSClient:
    """Tenant-scoped HTTP client for Dellivery TMS Sandbox.

    Read calls perform bounded retries with exponential backoff + jitter.
    Mutating POST calls NEVER blindly retry on timeout/transport/5xx — they raise
    TMSUncertainWriteError so ActionExecutor reconciles via GET /v1/shipments/{awb} first.
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        rpm_limit: int = 26,
        max_read_retries: int = 5,
        connect_timeout: float = 5.0,
        read_timeout: float = 12.0,
        base_backoff: float = 0.5,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep_fn: Callable[[float], Any] = asyncio.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key.strip()
        self.max_read_retries = max(1, max_read_retries)
        self.base_backoff = base_backoff
        self._sleep = sleep_fn
        self.limiter = AsyncTokenBucket(
            rpm_limit=rpm_limit,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        timeout = httpx.Timeout(connect=connect_timeout, read=read_timeout, write=10.0, pool=5.0)
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _compute_backoff(self, attempt: int) -> float:
        raw = self.base_backoff * (2**attempt)
        return min(raw, 8.0) + random.uniform(0.05, 0.25)

    def _raise_for_client_error(self, resp: httpx.Response) -> None:
        code, message = _extract_error(resp)
        if resp.status_code in (401, 403):
            raise TMSAuthError(message, status_code=resp.status_code, error_code=code)
        if resp.status_code == 404:
            raise TMSNotFoundError(message, status_code=404, error_code=code)
        if resp.status_code == 409:
            raise TMSOptedOutError(message, status_code=409, error_code=code)
        if resp.status_code == 422:
            raise TMSValidationError(message, status_code=422, error_code=code)
        raise TMSError(message, status_code=resp.status_code, error_code=code)

    async def _request_read(
        self, method: str, path: str, *, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(self.max_read_retries):
            await self.limiter.acquire()
            try:
                resp = await self._client.request(method, path, params=params)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt + 1 >= self.max_read_retries:
                    raise TMSServerError(
                        f"TMS read transport failure: {type(exc).__name__}"
                    ) from exc
                await self._sleep(self._compute_backoff(attempt))
                continue

            if resp.status_code in (200, 201):
                return resp.json()

            if resp.status_code == 429:
                retry_after = parse_retry_after(resp.headers.get("Retry-After"))
                delay = min(max(retry_after or self._compute_backoff(attempt), 0.1), 60.0)
                await self.limiter.pause_for(delay + random.uniform(0.05, 0.2))
                last_exc = TMSRateLimitError(
                    "TMS rate limit exceeded", retry_after_seconds=retry_after
                )
                if attempt + 1 >= self.max_read_retries:
                    raise last_exc
                await self._sleep(delay)
                continue

            if 500 <= resp.status_code < 600:
                code, msg = _extract_error(resp)
                last_exc = TMSServerError(msg, status_code=resp.status_code, error_code=code)
                if attempt + 1 >= self.max_read_retries:
                    raise last_exc
                await self._sleep(self._compute_backoff(attempt))
                continue

            self._raise_for_client_error(resp)

        raise TMSServerError("TMS read failed") from last_exc

    async def _request_mutation(
        self,
        path: str,
        *,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> tuple[int, dict[str, Any]]:
        """Execute ONE mutating POST attempt with Idempotency-Key.

        Does NOT retry on timeout, transport drop, or 5xx — raises TMSUncertainWriteError
        so the caller reconciles against GET /v1/shipments/{awb} before any retry.
        """
        if not idempotency_key or not idempotency_key.strip():
            raise ValueError("Idempotency-Key is mandatory for TMS mutations")

        await self.limiter.acquire()
        try:
            resp = await self._client.post(
                path,
                json=payload,
                headers={"Idempotency-Key": idempotency_key},
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TMSUncertainWriteError(
                f"Uncertain write outcome ({type(exc).__name__})",
                error_code=type(exc).__name__,
            ) from exc

        if resp.status_code in (200, 201):
            return resp.status_code, resp.json()

        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"))
            delay = min(max(retry_after or self.base_backoff, 0.1), 60.0)
            await self.limiter.pause_for(delay + random.uniform(0.05, 0.2))
            raise TMSRateLimitError("TMS rate limited mutation", retry_after_seconds=retry_after)

        if 500 <= resp.status_code < 600:
            code, msg = _extract_error(resp)
            raise TMSUncertainWriteError(
                msg, status_code=resp.status_code, error_code=code or "INTERNAL"
            )

        self._raise_for_client_error(resp)
        raise TMSError("Unexpected TMS response", status_code=resp.status_code)

    # --- Verified Read Endpoints ---
    async def get_ndr_page(
        self,
        *,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
    ) -> dict[str, Any]:
        return await self._request_read(
            "GET",
            "/v1/ndr",
            params={"status": status, "page": page, "per_page": per_page},
        )

    async def iter_ndrs(
        self,
        *,
        status: str = "open",
        start_page: int = 1,
        per_page: int = 50,
        max_pages: int | None = None,
    ) -> AsyncIterator[tuple[int, dict[str, Any]]]:
        """Paginate until next_page is None, deduping repeated ndr_id entries."""
        seen_ids: set[str] = set()
        page: int | None = start_page
        fetched = 0
        while page is not None:
            if max_pages is not None and fetched >= max_pages:
                break
            body = await self.get_ndr_page(status=status, page=page, per_page=per_page)
            fetched += 1
            for item in body.get("data", []):
                ndr_id = item.get("ndr_id")
                if ndr_id and ndr_id in seen_ids:
                    continue
                if ndr_id:
                    seen_ids.add(ndr_id)
                yield page, item
            page = body.get("next_page")

    async def get_ndr_by_awb(self, awb: str) -> dict[str, Any] | None:
        body = await self._request_read("GET", "/v1/ndr", params={"awb": awb})
        rows = body.get("data", [])
        return rows[0] if rows else None

    async def get_shipment(self, awb: str) -> dict[str, Any]:
        return await self._request_read("GET", f"/v1/shipments/{awb}")

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        pin = pincode.strip()
        if not PINCODE_6_RE.match(pin):
            return {"pincode": pin, "valid": False, "serviceable": False}
        return await self._request_read("GET", f"/v1/pincodes/{pin}")

    # --- Verified Mutating Endpoints ---
    async def schedule_reattempt(
        self,
        *,
        awb: str,
        date_str: str,
        slot: str,
        note: str,
        idempotency_key: str,
    ) -> tuple[int, dict[str, Any]]:
        return await self._request_mutation(
            f"/v1/shipments/{awb}/reattempt",
            payload={"date": date_str, "slot": slot, "note": note},
            idempotency_key=idempotency_key,
        )

    async def update_address(
        self,
        *,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str,
    ) -> tuple[int, dict[str, Any]]:
        return await self._request_mutation(
            f"/v1/shipments/{awb}/address",
            payload={"line1": line1, "landmark": landmark, "city": city, "pincode": pincode},
            idempotency_key=idempotency_key,
        )

    async def switch_to_prepaid(
        self,
        *,
        awb: str,
        idempotency_key: str,
    ) -> tuple[int, dict[str, Any]]:
        return await self._request_mutation(
            f"/v1/shipments/{awb}/payment-mode",
            payload={"mode": "prepaid"},
            idempotency_key=idempotency_key,
        )

    async def confirm_rto(
        self,
        *,
        awb: str,
        reason: str,
        idempotency_key: str,
    ) -> tuple[int, dict[str, Any]]:
        return await self._request_mutation(
            f"/v1/shipments/{awb}/rto",
            payload={"reason": reason},
            idempotency_key=idempotency_key,
        )

    async def opt_out(
        self,
        *,
        awb: str,
        idempotency_key: str,
    ) -> tuple[int, dict[str, Any]]:
        return await self._request_mutation(
            f"/v1/shipments/{awb}/opt-out",
            payload={},
            idempotency_key=idempotency_key,
        )

    async def register_webhook(self, url: str) -> dict[str, Any]:
        resp = await self._client.post("/v1/webhooks", json={"url": url})
        if resp.status_code in (200, 201):
            return resp.json()
        self._raise_for_client_error(resp)
        raise TMSError("Webhook registration failed", status_code=resp.status_code)

    async def create_sandbox_ndr(
        self,
        *,
        reason_code: str,
        language: str = "en",
        customer_name: str = "Sandbox Test",
    ) -> dict[str, Any]:
        await self.limiter.acquire()
        resp = await self._client.post(
            "/v1/sandbox/ndr",
            json={
                "reason_code": reason_code,
                "language": language,
                "customer_name": customer_name,
            },
        )
        if resp.status_code in (200, 201):
            return resp.json()
        self._raise_for_client_error(resp)
        raise TMSError("Sandbox NDR creation failed", status_code=resp.status_code)


async def create_sandbox_tenant(
    base_url: str,
    name: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Create a fresh isolated sandbox tenant key via POST /v1/sandbox/tenants."""
    async with httpx.AsyncClient(
        base_url=base_url.rstrip("/"), timeout=15.0, transport=transport
    ) as client:
        resp = await client.post("/v1/sandbox/tenants", json={"name": name})
        if resp.status_code in (200, 201):
            return resp.json()
        code, msg = _extract_error(resp)
        raise TMSError(msg, status_code=resp.status_code, error_code=code)


class TMSClientRegistry:
    """Caches one isolated TMSClient (and rate limiter) per HMAC-hashed tenant key."""

    def __init__(
        self,
        *,
        base_url: str,
        crypto: CryptoService,
        rpm_limit: int = 26,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep_fn: Callable[[float], Any] = asyncio.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = base_url
        self.crypto = crypto
        self.rpm_limit = rpm_limit
        self._transport = transport
        self._sleep_fn = sleep_fn
        self._clock_fn = clock_fn
        self._clients: dict[str, TMSClient] = {}
        self._lock = asyncio.Lock()

    async def get_client(self, tms_api_key: str) -> TMSClient:
        key_hash = self.crypto.hash_tenant_key(tms_api_key)
        async with self._lock:
            existing = self._clients.get(key_hash)
            if existing is not None:
                return existing
            client = TMSClient(
                base_url=self.base_url,
                api_key=tms_api_key,
                rpm_limit=self.rpm_limit,
                transport=self._transport,
                sleep_fn=self._sleep_fn,
                clock_fn=self._clock_fn,
            )
            self._clients[key_hash] = client
            return client

    async def close_all(self) -> None:
        async with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        for client in clients:
            await client.aclose()
