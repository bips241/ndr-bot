"""Typed exceptions for Dellivery TMS HTTP and protocol outcomes."""


class TMSError(Exception):
    """Base TMS client exception."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


class TMSAuthError(TMSError):
    """401/403 authentication or authorization failure."""


class TMSNotFoundError(TMSError):
    """404 shipment/resource not found."""


class TMSOptedOutError(TMSError):
    """409 OPTED_OUT — customer opted out of messages."""


class TMSValidationError(TMSError):
    """422 deterministic validation rejection (BAD_PINCODE, NOT_SERVICEABLE, SUNDAY, BAD_DATE)."""


class TMSRateLimitError(TMSError):
    """429 rate-limit response after retries exhausted."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
        status_code: int = 429,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code, error_code=error_code)
        self.retry_after_seconds = retry_after_seconds


class TMSServerError(TMSError):
    """5xx error after bounded retries exhausted (reads)."""


class TMSUncertainWriteError(TMSError):
    """Raised when a mutating POST times out, drops connection, or returns 5xx.

    Callers MUST reconcile via GET /v1/shipments/{awb} before retrying with the same
    Idempotency-Key.
    """
