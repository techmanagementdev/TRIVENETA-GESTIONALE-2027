"""
One-time cleanup of stale interest groups / tag categories cloned from the old shared catalog.
"""

from __future__ import annotations

import logging
from sqlalchemy.ext.asyncio import AsyncConnection

from app.services.category_seed import STALE_INTEREST_GROUP_NAMES

logger = logging.getLogger(__name__)

MIGRATION_NAME = "cleanup_stale_interest_groups_v1"


async def run_stale_interest_group_cleanup(conn: AsyncConnection) -> None:
    """Idempotent: delete junk interest groups (e.g. Migraines) for all accounts."""
    from sqlalchemy import text

    done = await conn.execute(
        text("SELECT 1 FROM schema_migrations WHERE name = :n"),
        {"n": MIGRATION_NAME},
    )
    if done.first():
        return

    names = sorted(STALE_INTEREST_GROUP_NAMES)
    if not names:
        await conn.execute(
            text("INSERT INTO schema_migrations (name) VALUES (:n) ON CONFLICT DO NOTHING"),
            {"n": MIGRATION_NAME},
        )
        return

    # Explicit literals — memberships CASCADE via FK
    in_list = ", ".join(f"'{n.replace(chr(39), '')}'" for n in names)
    result = await conn.execute(
        text(
            f"""
            DELETE FROM interest_groups
            WHERE lower(trim(name)) IN ({in_list})
            RETURNING id, name, created_by
            """
        ),
    )
    deleted = result.fetchall()
    logger.info(
        "cleanup_stale_interest_groups_v1: deleted %s groups %s",
        len(deleted),
        [(str(r[0]), r[1]) for r in deleted[:20]],
    )

    await conn.execute(
        text(
            f"""
            UPDATE tags
            SET category = NULL
            WHERE category IS NOT NULL
              AND lower(trim(category)) IN ({in_list})
            """
        ),
    )

    await conn.execute(
        text("INSERT INTO schema_migrations (name) VALUES (:n) ON CONFLICT DO NOTHING"),
        {"n": MIGRATION_NAME},
    )
