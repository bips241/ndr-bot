"""Application exceptions mapped to clear domain failure semantics."""


class DomainError(Exception):
    """Base domain error."""


class NotFoundError(DomainError):
    """Raised when a tenant-scoped entity does not exist."""


class TenantIsolationError(DomainError):
    """Raised on attempted cross-tenant access."""


class OptedOutError(DomainError):
    """Raised when an operation is blocked because the customer opted out."""


class HumanTakeoverActiveError(DomainError):
    """Raised when automated actions are attempted while an operator holds takeover."""


class InvalidStateTransitionError(DomainError):
    """Raised when an entity state transition violates the approved state machine."""


class IdempotencyConflictError(DomainError):
    """Raised when the same idempotency key is reused with a mismatched payload."""


class ConcurrentActionConflictError(DomainError):
    """Raised when a shipment already has an active mutating TMS write/reconcile job."""
