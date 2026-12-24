"""Cryptographic helpers for secrets, tenant hashing, and encryption at rest."""

import hashlib
import hmac
import json
from typing import Any

from cryptography.fernet import Fernet, MultiFernet


class CryptoService:
    """Provides MultiFernet encryption at rest and peppered HMAC tenant hashing."""

    def __init__(self, encryption_key: str, tenant_key_pepper: str) -> None:
        keys = [Fernet(k.strip().encode("utf-8")) for k in encryption_key.split(",") if k.strip()]
        if not keys:
            raise ValueError("At least one Fernet key is required")
        self._fernet = MultiFernet(keys)
        self._pepper = tenant_key_pepper.encode("utf-8")

    def encrypt_text(self, value: str) -> bytes:
        return self._fernet.encrypt(value.encode("utf-8"))

    def decrypt_text(self, token: bytes) -> str:
        return self._fernet.decrypt(token).decode("utf-8")

    def encrypt_json(self, value: dict[str, Any]) -> bytes:
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return self.encrypt_text(raw)

    def decrypt_json(self, token: bytes) -> dict[str, Any]:
        return json.loads(self.decrypt_text(token))

    def hash_tenant_key(self, tms_api_key: str) -> str:
        return hmac.new(
            self._pepper,
            tms_api_key.strip().encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    @staticmethod
    def tenant_short_id(tenant_key_hash: str) -> str:
        return tenant_key_hash[:8]

    @staticmethod
    def constant_time_equals(left: str, right: str) -> bool:
        return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def canonical_json(payload: dict[str, Any]) -> str:
    """Canonical deterministic JSON serialization for idempotency hashing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def build_idempotency_key(
    tenant_short: str,
    awb: str,
    action: str,
    intent_version: int,
    payload: dict[str, Any],
) -> tuple[str, str]:
    """Return (idempotency_key, payload_sha256) matching docs/tms_integration_design.md §5."""
    canonical = canonical_json(payload)
    payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    key = f"{tenant_short}:{awb}:{action}:v{intent_version}:{payload_hash[:20]}"
    return key, payload_hash
