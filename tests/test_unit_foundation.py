"""Unit tests for config validation, crypto, PII log redaction, and LLM adapter stub."""

import json
import logging
from datetime import date

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from backend.config import Settings
from backend.llm.adapter import (
    ComposeRequest,
    ExtractionRequest,
    MockRuleProvider,
    ReplySpec,
)
from backend.logging_config import (
    JSONFormatter,
    PIIRedactionFilter,
    redact_text,
    sensitive_literals_ctx,
)
from backend.security.crypto import CryptoService, build_idempotency_key


def _base_kwargs() -> dict:
    return {
        "_env_file": None,
        "app_env": "dev",
        "database_url": "postgresql+asyncpg://u:p@localhost:5432/db",
        "encryption_key": Fernet.generate_key().decode("utf-8"),
        "tenant_key_pepper": "p" * 32,
        "ops_api_key": "o" * 32,
        "ops_admin_key": "a" * 32,
    }


def test_settings_rejects_bad_fernet_key() -> None:
    kw = _base_kwargs()
    kw["encryption_key"] = "not-a-valid-fernet-key"
    with pytest.raises(ValidationError, match="Fernet"):
        Settings(**kw)


def test_settings_rejects_prod_weak_and_identical_keys() -> None:
    kw = _base_kwargs()
    kw["app_env"] = "prod"
    kw["ops_api_key"] = "short"
    with pytest.raises(ValidationError, match="32 characters"):
        Settings(**kw)

    kw = _base_kwargs()
    kw["app_env"] = "prod"
    kw["ops_admin_key"] = kw["ops_api_key"]
    with pytest.raises(ValidationError, match="must differ"):
        Settings(**kw)


def test_settings_rejects_gemini_without_api_key() -> None:
    kw = _base_kwargs()
    kw["llm_provider"] = "gemini"
    with pytest.raises(ValidationError, match="GEMINI_API_KEY"):
        Settings(**kw)


def test_settings_rejects_poller_rpm_gte_tms_rpm() -> None:
    kw = _base_kwargs()
    kw["tms_rpm_limit"] = 20
    kw["poller_rpm_limit"] = 20
    with pytest.raises(ValidationError, match="strictly less"):
        Settings(**kw)


def test_settings_rejects_sqlite_url() -> None:
    kw = _base_kwargs()
    kw["database_url"] = "sqlite+aiosqlite:///test.db"
    with pytest.raises(ValidationError, match="postgresql"):
        Settings(**kw)


def test_crypto_roundtrip_and_multifernet_rotation() -> None:
    old_key = Fernet.generate_key().decode("utf-8")
    new_key = Fernet.generate_key().decode("utf-8")
    old_crypto = CryptoService(old_key, "pepper-1")
    rotated = CryptoService(f"{new_key},{old_key}", "pepper-1")

    token = old_crypto.encrypt_text("9876543210")
    assert rotated.decrypt_text(token) == "9876543210"
    assert b"9876543210" not in token

    payload = {"line1": "Flat 302, Shanti Apartments", "pincode": "560038"}
    enc_json = rotated.encrypt_json(payload)
    assert rotated.decrypt_json(enc_json) == payload


def test_crypto_tenant_hash_is_peppered_and_deterministic() -> None:
    c1 = CryptoService(Fernet.generate_key().decode("utf-8"), "pepper-A")
    c2 = CryptoService(Fernet.generate_key().decode("utf-8"), "pepper-B")
    key = "tms_0123456789abcdef0123456789abcdef"
    assert c1.hash_tenant_key(key) == c1.hash_tenant_key(f" {key} ")
    assert c1.hash_tenant_key(key) != c2.hash_tenant_key(key)
    assert len(c1.hash_tenant_key(key)) == 64


def test_idempotency_key_determinism_and_version_bump() -> None:
    k1, h1 = build_idempotency_key(
        "abcd1234", "DLV100", "reattempt", 1, {"slot": "morning", "date": "2026-12-25"}
    )
    k2, h2 = build_idempotency_key(
        "abcd1234", "DLV100", "reattempt", 1, {"date": "2026-12-25", "slot": "morning"}
    )
    k3, h3 = build_idempotency_key(
        "abcd1234", "DLV100", "reattempt", 2, {"date": "2026-12-25", "slot": "morning"}
    )
    assert k1 == k2 and h1 == h2
    assert k3 != k1 and h3 == h1
    assert k1.startswith("abcd1234:DLV100:reattempt:v1:")


def test_pii_redaction_filter_scrubs_all_sensitive_patterns() -> None:
    token = sensitive_literals_ctx.set(("Kavya Sharma", "Flat 302 Shanti"))
    try:
        raw = (
            "Calling Kavya Sharma at +91 9876543210, addr Flat 302 Shanti, "
            "email kavya@upi, key tms_42905212ffe3ec027ee5c1631cb2c62b, "
            "header Bearer secret_tok_xyz"
        )
        scrubbed = redact_text(raw)
        assert "Kavya Sharma" not in scrubbed
        assert "9876543210" not in scrubbed
        assert "Flat 302 Shanti" not in scrubbed
        assert "kavya@upi" not in scrubbed
        assert "tms_42905212" not in scrubbed
        assert "secret_tok_xyz" not in scrubbed

        rec = logging.LogRecord("test", logging.INFO, __file__, 1, raw, (), None)
        rec.structured = {
            "customer_phone": "9876543210",
            "address": "108 Civil Lines",
            "awb": "DLV123",
            "note": "Key tms_abcdef1234567890",
        }
        assert PIIRedactionFilter().filter(rec) is True
        line = JSONFormatter().format(rec)
        parsed = json.loads(line)
        assert "9876543210" not in line
        assert "108 Civil Lines" not in line
        assert "tms_abcdef1234567890" not in line
        assert parsed["awb"] == "DLV123"
        assert parsed["customer_phone"] == "[REDACTED]"
    finally:
        sensitive_literals_ctx.reset(token)


async def test_mock_llm_provider_stub_contract() -> None:
    provider = MockRuleProvider()
    ext, usage = await provider.extract(
        ExtractionRequest(
            conversation_id="conv_1",
            reason_code="ADDRESS_ISSUE",
            current_state="GREETING_SENT",
            active_language="hinglish",
            today_ist=date(2026, 12, 24),
            customer_message_masked="Address galat hai",
        )
    )
    assert ext.intent == "clarify"
    assert ext.detected_language == "hinglish"
    assert usage.provider == "mock"

    comp = await provider.compose(
        ComposeRequest(
            conversation_id="conv_1",
            language="en",
            brand_tone="crisp_modern",
            reply_spec=ReplySpec(
                action_type="opening",
                facts={"brand": "boAt"},
                ops_contact_label="Support",
            ),
        )
    )
    assert comp.text == "[opening]"
    assert comp.usage.cost_inr == 0
