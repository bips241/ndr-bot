"""Pincode format validation and PostgreSQL-backed serviceability cache."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import PincodeCache
from backend.tms.client import PINCODE_6_RE, TMSClient


@dataclass(frozen=True)
class PincodeResult:
    pincode: str
    valid: bool
    serviceable: bool
    from_cache: bool
    tms_called: bool


class PincodeService:
    """Checks ^\\d{6}$ locally first, then pincode_cache, then GET /v1/pincodes/{pin}."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        valid_ttl_hours: int = 24,
        invalid_ttl_hours: int = 1,
    ) -> None:
        self.session = session
        self.valid_ttl_hours = valid_ttl_hours
        self.invalid_ttl_hours = invalid_ttl_hours

    async def check(self, pincode: str, client: TMSClient) -> PincodeResult:
        pin = pincode.strip()
        if not PINCODE_6_RE.match(pin):
            return PincodeResult(
                pincode=pin,
                valid=False,
                serviceable=False,
                from_cache=False,
                tms_called=False,
            )

        now = datetime.now(UTC)
        cached = await self.session.get(PincodeCache, pin)
        if cached is not None and cached.expires_at > now:
            return PincodeResult(
                pincode=pin,
                valid=cached.valid,
                serviceable=cached.serviceable,
                from_cache=True,
                tms_called=False,
            )

        remote = await client.check_pincode(pin)
        valid = bool(remote.get("valid", False))
        serviceable = bool(remote.get("serviceable", False))
        ttl = timedelta(
            hours=self.valid_ttl_hours if (valid and serviceable) else self.invalid_ttl_hours
        )

        stmt = (
            pg_insert(PincodeCache)
            .values(
                pincode=pin,
                valid=valid,
                serviceable=serviceable,
                checked_at=now,
                expires_at=now + ttl,
            )
            .on_conflict_do_update(
                index_elements=["pincode"],
                set_={
                    "valid": valid,
                    "serviceable": serviceable,
                    "checked_at": now,
                    "expires_at": now + ttl,
                },
            )
        )
        await self.session.execute(stmt)
        await self.session.flush()
        return PincodeResult(
            pincode=pin,
            valid=valid,
            serviceable=serviceable,
            from_cache=False,
            tms_called=True,
        )
