"""NDR paginated poller and best-effort webhook deduplication service."""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import WebhookReceipt
from backend.security.crypto import CryptoService
from backend.services.core import ConversationStateService
from backend.tms.client import TMSClient


def parse_iso_utc(raw: str | None) -> datetime:
    if not raw:
        return datetime.now(UTC)
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


class NDRIngestionService:
    """Ingests NDR events from paginated polling (source of truth) or webhooks (best-effort)."""

    def __init__(self, session: AsyncSession, crypto: CryptoService) -> None:
        self.session = session
        self.crypto = crypto
        self.conv_svc = ConversationStateService(session, crypto)

    async def ingest_ndr_payload(
        self,
        *,
        tenant_id: uuid.UUID,
        ndr: dict[str, Any],
        ingest_source: str,
    ) -> tuple[uuid.UUID, bool]:
        customer = ndr.get("customer") or {}
        address = ndr.get("address") or {}
        shipment, _, created = await self.conv_svc.ingest_ndr_snapshot(
            tenant_id=tenant_id,
            ndr_id=ndr["ndr_id"],
            awb=ndr["awb"],
            brand_name=ndr.get("brand") or "Unknown",
            reason_code=ndr["reason_code"],
            attempt_no=int(ndr.get("attempt_no", 1)),
            attempted_at=parse_iso_utc(ndr.get("attempted_at")),
            ingest_source=ingest_source,
            cod_amount=ndr.get("cod_amount"),
            city=address.get("city"),
            pincode=address.get("pincode"),
            courier_remark=ndr.get("courier_remark"),
            preferred_language=customer.get("preferred_language"),
            customer_name=customer.get("name"),
            customer_phone=customer.get("phone"),
            address_line1=address.get("line1"),
            items_json=ndr.get("items") or [],
            raw_payload=ndr,
        )
        return shipment.id, created

    async def poll_open_ndrs(
        self,
        *,
        tenant_id: uuid.UUID,
        client: TMSClient,
        start_page: int = 1,
        per_page: int = 50,
        max_pages: int | None = None,
    ) -> dict[str, int]:
        ingested = 0
        duplicates = 0
        pages_seen = 0
        last_page = start_page

        async for page, ndr in client.iter_ndrs(
            status="open",
            start_page=start_page,
            per_page=per_page,
            max_pages=max_pages,
        ):
            if page != last_page or pages_seen == 0:
                last_page = page
                pages_seen += 1
            _, created = await self.ingest_ndr_payload(
                tenant_id=tenant_id, ndr=ndr, ingest_source="poll"
            )
            if created:
                ingested += 1
            else:
                duplicates += 1

        return {"ingested": ingested, "duplicates": duplicates, "last_page": last_page}

    async def record_webhook_receipt(self, payload: dict[str, Any]) -> tuple[bool, str | None]:
        """Deduplicate incoming webhooks (payload shape is defensive/[UNVERIFIED])."""
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        dedupe_key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        awb = data.get("awb") if isinstance(data, dict) else None
        event_type = payload.get("event") or payload.get("type")

        stmt = (
            pg_insert(WebhookReceipt)
            .values(
                id=uuid.uuid4(),
                dedupe_key=dedupe_key,
                event_type=str(event_type) if event_type else None,
                awb=str(awb) if awb else None,
            )
            .on_conflict_do_nothing(index_elements=["dedupe_key"])
            .returning(WebhookReceipt.id)
        )
        inserted = (await self.session.execute(stmt)).scalar_one_or_none()
        return inserted is not None, (str(awb) if awb else None)
