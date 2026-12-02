"""
Tag / Interest Group per-account access helpers.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tag import InterestGroup, Tag
from app.models.user import User


def tag_accessible_filter(user_id: UUID):
    return Tag.created_by == user_id


def interest_group_accessible_filter(user_id: UUID):
    return InterestGroup.created_by == user_id


async def fetch_accessible_tag(db: AsyncSession, tag_id: UUID, user: User) -> Tag:
    result = await db.execute(
        select(Tag).where(Tag.id == tag_id, tag_accessible_filter(user.id))
    )
    tag = result.scalar_one_or_none()
    if not tag:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tag not found")
    return tag


async def fetch_accessible_interest_group(
    db: AsyncSession, group_id: UUID, user: User
) -> InterestGroup:
    result = await db.execute(
        select(InterestGroup).where(
            InterestGroup.id == group_id,
            interest_group_accessible_filter(user.id),
        )
    )
    group = result.scalar_one_or_none()
    if not group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interest group not found")
    return group
