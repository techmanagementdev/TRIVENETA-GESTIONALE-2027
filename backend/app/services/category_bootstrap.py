"""Bootstrap per-account category catalogs for all existing users (one-time)."""

from __future__ import annotations

import logging

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.services.category_seed import ensure_user_tag_categories

logger = logging.getLogger(__name__)

MIGRATION_NAME = "user_tag_categories_bootstrap_v1"


async def bootstrap_all_user_categories(db: AsyncSession) -> int:
    """
    Seed category catalogs for every user that has not been initialized yet.
    Safe to call repeatedly — ensure_user_tag_categories is idempotent per user.
    """
    done = await db.execute(
        text("SELECT 1 FROM schema_migrations WHERE name = :n"),
        {"n": MIGRATION_NAME},
    )
    if done.first():
        return 0

    users = (await db.execute(select(User.id))).scalars().all()
    total_created = 0
    for uid in users:
        result = await ensure_user_tag_categories(db, uid)
        total_created += int(result.get("created") or 0)

    await db.execute(
        text("INSERT INTO schema_migrations (name) VALUES (:n) ON CONFLICT DO NOTHING"),
        {"n": MIGRATION_NAME},
    )
    await db.commit()
    logger.info(
        "user_tag_categories_bootstrap_v1: users=%s categories_created=%s",
        len(users),
        total_created,
    )
    return total_created
