"""Async SQLAlchemy engine and session lifecycle helpers."""

from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from backend.config import Settings


def normalize_async_db_url(raw_url: str) -> str:
    """Ensure SQLAlchemy uses asyncpg driver (handles Render's postgres:// scheme)."""
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql+asyncpg://", 1)
    if raw_url.startswith("postgresql://"):
        return raw_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return raw_url


def create_engine_and_sessionmaker(
    settings: Settings,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    url = normalize_async_db_url(settings.database_url.get_secret_value())
    engine = create_async_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        echo=False,
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    return engine, session_factory


async def check_db_connection(engine: AsyncEngine) -> bool:
    async with engine.connect() as conn:
        result = await conn.execute(text("SELECT 1"))
        return result.scalar() == 1


async def get_db_revision(engine: AsyncEngine) -> str | None:
    async with engine.connect() as conn:
        exists = await conn.execute(text("SELECT to_regclass('public.alembic_version')"))
        if exists.scalar() is None:
            return None
        rev = await conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))
        return rev.scalar_one_or_none()


async def yield_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with session_factory() as session:
        yield session
