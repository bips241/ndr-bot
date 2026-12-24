"""Idempotent seed for the 10 verified pilot brand configurations (G2)."""

from pathlib import Path

import yaml
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import BrandConfig

DEFAULT_BRANDS_PATH = Path(__file__).parent / "brands.yaml"


async def seed_brand_configs(
    session: AsyncSession, brands_path: Path = DEFAULT_BRANDS_PATH
) -> int:
    """Insert missing brand configs without overwriting existing operator edits."""
    data = yaml.safe_load(brands_path.read_text(encoding="utf-8"))
    brands = data.get("brands", [])
    if not brands:
        return 0

    stmt = (
        insert(BrandConfig)
        .values(brands)
        .on_conflict_do_nothing(index_elements=["brand_name"])
    )
    result = await session.execute(stmt)
    await session.commit()
    return result.rowcount or 0
