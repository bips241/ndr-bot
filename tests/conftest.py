"""Pytest fixtures for Stage 2 unit and PostgreSQL 16 integration tests."""

import os
import uuid
from collections.abc import AsyncIterator

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.config import Settings
from backend.db.session import create_engine_and_sessionmaker
from backend.security.crypto import CryptoService

TEST_DB_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://ndr_user:ndr_local_dev_password@localhost:5432/ndr_rescue",
)

# Provide ephemeral test environment defaults before backend.main is imported.
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("DATABASE_URL", TEST_DB_URL)
os.environ.setdefault("ENCRYPTION_KEY", Fernet.generate_key().decode("utf-8"))
os.environ.setdefault("TENANT_KEY_PEPPER", "test-pepper-at-least-32-characters-long-1234")
os.environ.setdefault("OPS_API_KEY", "test-ops-key-at-least-32-characters-long-1234")
os.environ.setdefault("OPS_ADMIN_KEY", "test-admin-key-at-least-32-characters-long-5678")
os.environ.setdefault("LLM_PROVIDER", "mock")


@pytest.fixture(scope="session")
def test_fernet_key() -> str:
    return Fernet.generate_key().decode("utf-8")


@pytest.fixture(scope="session")
def test_settings(test_fernet_key: str) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        database_url=TEST_DB_URL,
        encryption_key=test_fernet_key,
        tenant_key_pepper="test-pepper-at-least-32-characters-long-1234",
        ops_api_key="test-ops-key-at-least-32-characters-long-1234",
        ops_admin_key="test-admin-key-at-least-32-characters-long-5678",
        llm_provider="mock",
    )


@pytest.fixture(scope="session")
def crypto(test_settings: Settings) -> CryptoService:
    return CryptoService(
        encryption_key=test_settings.encryption_key.get_secret_value(),
        tenant_key_pepper=test_settings.tenant_key_pepper.get_secret_value(),
    )


@pytest.fixture
async def db_engine(test_settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine, _ = create_engine_and_sessionmaker(test_settings)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def clean_db(test_settings: Settings) -> AsyncIterator[AsyncEngine]:
    """Ensure clean tables before and after each integration test."""
    engine, _ = create_engine_and_sessionmaker(test_settings)
    tables = (
        "ops_audit_log, webhook_receipts, llm_traces, pincode_cache, "
        "timeline_events, outbox_jobs, idempotency_ledger, messages, "
        "conversations, ndr_events, shipments, brand_configs, tenants"
    )
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE TABLE {tables} CASCADE"))
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE TABLE {tables} CASCADE"))
        await engine.dispose()


@pytest.fixture
async def db_session(clean_db: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with AsyncSession(clean_db, expire_on_commit=False) as session:
        yield session


def make_fake_tms_key() -> str:
    return f"tms_{uuid.uuid4().hex}"
