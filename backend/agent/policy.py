"""Deterministic business policy engine (IST dates, Sunday rule, brand permissions, confidence)."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
MIN_MUTATION_CONFIDENCE = 0.65
VALID_SLOTS = frozenset({"morning", "afternoon", "evening"})


def now_ist_date(reference_dt: datetime | None = None) -> date:
    if reference_dt is None:
        return datetime.now(IST).date()
    if reference_dt.tzinfo is None:
        return reference_dt.replace(tzinfo=IST).date()
    return reference_dt.astimezone(IST).date()


def nearest_valid_delivery_date(target: date, today_ist: date) -> date | None:
    """Return nearest valid Mon-Sat date within [today_ist, today_ist + 3d]."""
    max_date = today_ist + timedelta(days=3)
    candidates = [
        today_ist + timedelta(days=d)
        for d in range(0, 4)
        if (today_ist + timedelta(days=d)).weekday() != 6
    ]
    if not candidates:
        return None
    if target < today_ist:
        return candidates[0]
    if target > max_date:
        return candidates[-1]
    # Sunday -> prefer next valid day in window, else previous valid day in window
    after = [d for d in candidates if d > target]
    return after[0] if after else candidates[-1]


@dataclass(frozen=True)
class DateValidationResult:
    ok: bool
    resolved_date: date | None
    error_code: str | None = None  # SUNDAY | OUT_OF_WINDOW | MISSING_DATE
    suggested_date: date | None = None


def validate_reattempt_date(
    *,
    day_offset: int | None,
    requested_date: date | None,
    today_ist: date,
) -> DateValidationResult:
    if requested_date is not None:
        target = requested_date
    elif day_offset is not None:
        target = today_ist + timedelta(days=day_offset)
    else:
        return DateValidationResult(ok=False, resolved_date=None, error_code="MISSING_DATE")

    max_date = today_ist + timedelta(days=3)
    if target < today_ist or target > max_date:
        return DateValidationResult(
            ok=False,
            resolved_date=target,
            error_code="OUT_OF_WINDOW",
            suggested_date=nearest_valid_delivery_date(target, today_ist),
        )
    if target.weekday() == 6:
        return DateValidationResult(
            ok=False,
            resolved_date=target,
            error_code="SUNDAY",
            suggested_date=nearest_valid_delivery_date(target, today_ist),
        )
    return DateValidationResult(ok=True, resolved_date=target)


def is_action_allowed_for_brand(action: str, allowed_actions: list[str] | None) -> bool:
    if action == "opt_out":
        return True  # Legal mandate — brands cannot disable STOP opt-out!
    if allowed_actions is None:
        return True
    return action in allowed_actions
