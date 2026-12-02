"""
One-time migration: clone shared tags / interest groups per user account.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import text

logger = logging.getLogger(__name__)

MIGRATION_NAME = "tag_ig_account_scoping_v1"


async def run_tag_ig_account_scoping(conn) -> None:
    """
    Clone globally shared tags/interest groups for every user, remap junction
    tables by contact owner, delete shared originals, and switch uniqueness to
    (created_by, name). Idempotent via schema_migrations.
    """
    await conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "name VARCHAR(255) PRIMARY KEY, "
            "applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
    )
    await conn.execute(
        text("ALTER TABLE tags ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES users(id)")
    )
    await conn.execute(
        text(
            "ALTER TABLE interest_groups ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES users(id)"
        )
    )
    await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tags_created_by ON tags(created_by)"))
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS idx_interest_groups_created_by ON interest_groups(created_by)"
        )
    )

    already = await conn.execute(
        text("SELECT 1 FROM schema_migrations WHERE name = :n"),
        {"n": MIGRATION_NAME},
    )
    if already.first():
        logger.info("%s already applied — skipping", MIGRATION_NAME)
        return

    # Must drop global UNIQUE(name) before cloning the same names per user
    await conn.execute(text("ALTER TABLE tags DROP CONSTRAINT IF EXISTS tags_name_key"))
    await conn.execute(text("DROP INDEX IF EXISTS tags_name_key"))

    users = (await conn.execute(text("SELECT id FROM users"))).fetchall()
    shared_tags = (
        await conn.execute(text("SELECT id, name, category, color, description, created_at FROM tags WHERE created_by IS NULL"))
    ).mappings().all()
    shared_groups = (
        await conn.execute(
            text(
                "SELECT id, name, description, tag_id, created_at FROM interest_groups WHERE created_by IS NULL"
            )
        )
    ).mappings().all()

    # user_id -> {old_tag_id -> new_tag_id}
    tag_maps: dict[Any, dict[Any, Any]] = {}
    # user_id -> {old_group_id -> new_group_id}
    ig_maps: dict[Any, dict[Any, Any]] = {}

    for (user_id,) in users:
        tmap: dict[Any, Any] = {}
        for t in shared_tags:
            new_id = uuid.uuid4()
            await conn.execute(
                text(
                    "INSERT INTO tags (id, name, category, color, description, created_at, created_by) "
                    "VALUES (:id, :name, :category, :color, :description, COALESCE(:created_at, NOW()), :created_by)"
                ),
                {
                    "id": new_id,
                    "name": t["name"],
                    "category": t["category"],
                    "color": t["color"],
                    "description": t["description"],
                    "created_at": t["created_at"],
                    "created_by": user_id,
                },
            )
            tmap[t["id"]] = new_id
        tag_maps[user_id] = tmap

        gmap: dict[Any, Any] = {}
        for g in shared_groups:
            new_gid = uuid.uuid4()
            mapped_tag = tmap.get(g["tag_id"]) if g["tag_id"] is not None else None
            await conn.execute(
                text(
                    "INSERT INTO interest_groups (id, name, description, tag_id, created_at, created_by) "
                    "VALUES (:id, :name, :description, :tag_id, COALESCE(:created_at, NOW()), :created_by)"
                ),
                {
                    "id": new_gid,
                    "name": g["name"],
                    "description": g["description"],
                    "tag_id": mapped_tag,
                    "created_at": g["created_at"],
                    "created_by": user_id,
                },
            )
            gmap[g["id"]] = new_gid
        ig_maps[user_id] = gmap

    # Remap contact_tags by contact owner
    for user_id, tmap in tag_maps.items():
        for old_id, new_id in tmap.items():
            await conn.execute(
                text(
                    "UPDATE contact_tags ct SET tag_id = :new_id "
                    "FROM contacts c "
                    "WHERE ct.contact_id = c.id AND c.created_by = :uid "
                    "AND ct.tag_id = :old_id"
                ),
                {"new_id": new_id, "uid": user_id, "old_id": old_id},
            )

    await conn.execute(
        text(
            "DELETE FROM contact_tags ct USING tags t "
            "WHERE ct.tag_id = t.id AND t.created_by IS NULL"
        )
    )

    for user_id, gmap in ig_maps.items():
        for old_id, new_id in gmap.items():
            await conn.execute(
                text(
                    "UPDATE contact_interest_groups cig SET interest_group_id = :new_id "
                    "FROM contacts c "
                    "WHERE cig.contact_id = c.id AND c.created_by = :uid "
                    "AND cig.interest_group_id = :old_id"
                ),
                {"new_id": new_id, "uid": user_id, "old_id": old_id},
            )

    await conn.execute(
        text(
            "DELETE FROM contact_interest_groups cig USING interest_groups g "
            "WHERE cig.interest_group_id = g.id AND g.created_by IS NULL"
        )
    )

    await conn.execute(text("DELETE FROM interest_groups WHERE created_by IS NULL"))
    await conn.execute(text("DELETE FROM tags WHERE created_by IS NULL"))

    await conn.execute(text("ALTER TABLE tags DROP CONSTRAINT IF EXISTS uq_tags_created_by_name"))
    await conn.execute(
        text(
            "ALTER TABLE tags ADD CONSTRAINT uq_tags_created_by_name UNIQUE (created_by, name)"
        )
    )

    await conn.execute(
        text("INSERT INTO schema_migrations (name) VALUES (:n)"),
        {"n": MIGRATION_NAME},
    )
    logger.info("%s applied successfully", MIGRATION_NAME)
