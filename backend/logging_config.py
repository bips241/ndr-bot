"""Structured JSON logging with global PII and secret redaction."""

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)
sensitive_literals_ctx: ContextVar[tuple[str, ...]] = ContextVar(
    "sensitive_literals", default=()
)

_TMS_KEY_RE = re.compile(r"\btms_[A-Za-z0-9]{8,}\b")
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._\-+/=]+", re.IGNORECASE)
_EMAIL_UPI_RE = re.compile(r"\b[\w.\-+]+@[\w.\-]+\b")
_IN_PHONE_RE = re.compile(r"(?<![A-Za-z0-9])(?:\+91[\-\s]?|91[\-\s]?)?[6-9]\d{9}(?![A-Za-z0-9])")
_SECRET_FIELD_KEYS = frozenset(
    {
        "authorization",
        "tms_api_key",
        "api_key",
        "phone",
        "customer_phone",
        "customer_name",
        "address",
        "line1",
        "address_line1",
        "landmark",
        "raw_text",
        "password",
        "secret",
        "token",
        "encryption_key",
    }
)


def redact_text(value: str) -> str:
    """Scrub API keys, Bearer headers, Indian phone numbers, emails/UPI, and vault literals."""
    text = _TMS_KEY_RE.sub("[REDACTED_TMS_KEY]", value)
    text = _BEARER_RE.sub("Bearer [REDACTED]", text)
    text = _EMAIL_UPI_RE.sub("[PAYMENT_REF_REDACTED]", text)
    text = _IN_PHONE_RE.sub("[PHONE_REDACTED]", text)
    for literal in sensitive_literals_ctx.get():
        if literal and len(literal) >= 3:
            text = re.sub(re.escape(literal), "[PII_REDACTED]", text, flags=re.IGNORECASE)
    return text


def redact_value(key: str | None, value: Any) -> Any:
    """Recursively redact values in structured log extras."""
    if key and key.lower() in _SECRET_FIELD_KEYS:
        return "[REDACTED]"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(None, item) for item in value]
    return value


class PIIRedactionFilter(logging.Filter):
    """Logging filter that redacts message text, formatting args, and custom extras."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = redact_text(rendered)
        record.args = ()

        if hasattr(record, "structured") and isinstance(record.structured, dict):
            record.structured = redact_value(None, record.structured)
        return True


class JSONFormatter(logging.Formatter):
    """Single-line JSON log formatter safe for container log collectors."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        req_id = request_id_ctx.get()
        if req_id:
            payload["request_id"] = req_id
        structured = getattr(record, "structured", None)
        if isinstance(structured, dict):
            payload.update(structured)
        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    """Install global redacted JSON logging across root, uvicorn, and httpx loggers."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JSONFormatter())
    redactor = PIIRedactionFilter()
    handler.addFilter(redactor)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "sqlalchemy.engine"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
        logger.addFilter(redactor)
