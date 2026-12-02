"""
Per-account tag category catalog.

Defaults are copied once into `user_tag_categories`. After that, the user can
rename/delete freely — including default rows — without affecting other accounts
and without the seed re-creating deleted defaults.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models.tag import Tag, UserTagCategory
from app.models.user import User

# (value, label, is_locked, sort_order)
# Locked = psychometric/system sections that should stay available for questionnaires.
DEFAULT_TAG_CATEGORIES: tuple[tuple[str, str, bool, int], ...] = (
    ("settore", "Settore", False, 10),
    ("interest_group", "Gruppo di interesse", False, 20),
    ("geographical", "Posizione", False, 30),
    ("engagement", "Engagement", True, 40),
    ("leadership", "Leadership", True, 50),
    ("influence", "Influenza", True, 60),
    ("enneagram", "Enneagram", True, 70),
    ("psychometric", "Psicometrico", True, 80),
)

SETTINGS_SEED_KEY = "tag_categories_ready"
SETTINGS_SEED_VERSION = 1

# Junk interest-group names cloned from the old shared catalog — remove once.
STALE_INTEREST_GROUP_NAMES = frozenset(
    {
        "migraines",
        "migraine",
        "emicrania",
        "emicranie",
    }
)


def _norm_value(raw: str) -> str:
    return (raw or "").strip().lower().replace(" ", "_")[:100]


def _norm_label(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return "Categoria"
    return s[:150]


async def ensure_user_tag_categories(db: AsyncSession, user_id: UUID) -> dict[str, Any]:
    """
    Ensure this account has a personal category catalog.
    First run: copy defaults + discover categories already used on the user's tags.
    Later runs: only discover brand-new category strings from tags (never re-add deleted defaults).
    """
    user = await db.get(User, user_id)
    if not user:
        return {"seeded": False, "created": 0}

    settings = dict(user.settings or {}) if isinstance(user.settings, dict) else {}
    already_ready = bool(settings.get(SETTINGS_SEED_KEY))

    existing_rows = (
        await db.execute(select(UserTagCategory).where(UserTagCategory.user_id == user_id))
    ).scalars().all()
    by_value = {row.value: row for row in existing_rows}
    created = 0

    if not already_ready:
        for value, label, is_locked, sort_order in DEFAULT_TAG_CATEGORIES:
            if value in by_value:
                # Upgrade lock flag if we tightened defaults
                row = by_value[value]
                if is_locked and not row.is_locked:
                    row.is_locked = True
                continue
            row = UserTagCategory(
                user_id=user_id,
                value=value,
                label=label,
                is_default=True,
                is_locked=is_locked,
                sort_order=sort_order,
            )
            db.add(row)
            by_value[value] = row
            created += 1

        # Discover leftover category strings from this user's tags (e.g. custom ones)
        tag_cats = (
            await db.execute(
                select(Tag.category)
                .where(Tag.created_by == user_id, Tag.category.isnot(None), Tag.category != "")
                .distinct()
            )
        ).all()
        next_order = 200
        for (raw,) in tag_cats:
            value = _norm_value(str(raw))
            if not value or value in by_value:
                continue
            # Skip known junk category names
            if value in STALE_INTEREST_GROUP_NAMES:
                continue
            label = _norm_label(str(raw).replace("_", " "))
            row = UserTagCategory(
                user_id=user_id,
                value=value,
                label=label,
                is_default=False,
                is_locked=False,
                sort_order=next_order,
            )
            db.add(row)
            by_value[value] = row
            created += 1
            next_order += 10

        settings[SETTINGS_SEED_KEY] = SETTINGS_SEED_VERSION
        user.settings = settings
        flag_modified(user, "settings")
    else:
        # Soft discovery: new category strings appearing on tags get a catalog row
        tag_cats = (
            await db.execute(
                select(Tag.category)
                .where(Tag.created_by == user_id, Tag.category.isnot(None), Tag.category != "")
                .distinct()
            )
        ).all()
        max_order = (
            await db.execute(
                select(func.coalesce(func.max(UserTagCategory.sort_order), 100)).where(
                    UserTagCategory.user_id == user_id
                )
            )
        ).scalar_one()
        next_order = int(max_order) + 10
        for (raw,) in tag_cats:
            value = _norm_value(str(raw))
            if not value or value in by_value:
                continue
            if value in STALE_INTEREST_GROUP_NAMES:
                continue
            # Never auto-recreate locked defaults the user deleted — only custom strings
            if value in {v for v, *_ in DEFAULT_TAG_CATEGORIES}:
                continue
            row = UserTagCategory(
                user_id=user_id,
                value=value,
                label=_norm_label(str(raw).replace("_", " ")),
                is_default=False,
                is_locked=False,
                sort_order=next_order,
            )
            db.add(row)
            by_value[value] = row
            created += 1
            next_order += 10

    if created:
        await db.flush()
    return {"seeded": not already_ready, "created": created}


async def upsert_user_category_for_value(
    db: AsyncSession,
    user_id: UUID,
    value: str,
    label: str | None = None,
) -> UserTagCategory | None:
    """Ensure a category row exists when the user assigns a category to a tag."""
    v = _norm_value(value)
    if not v:
        return None
    existing = (
        await db.execute(
            select(UserTagCategory).where(
                UserTagCategory.user_id == user_id,
                UserTagCategory.value == v,
            )
        )
    ).scalar_one_or_none()
    if existing:
        return existing
    max_order = (
        await db.execute(
            select(func.coalesce(func.max(UserTagCategory.sort_order), 100)).where(
                UserTagCategory.user_id == user_id
            )
        )
    ).scalar_one()
    row = UserTagCategory(
        user_id=user_id,
        value=v,
        label=_norm_label(label or v.replace("_", " ")),
        is_default=False,
        is_locked=False,
        sort_order=int(max_order) + 10,
    )
    db.add(row)
    await db.flush()
    return row
