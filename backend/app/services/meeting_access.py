"""
Per-account meeting visibility.

Rule: a user sees and mutates only meetings where created_by = their user id.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.meeting import Meeting
from app.models.user import User


def meeting_accessible_filter(user_id: UUID):
    return Meeting.created_by == user_id


async def fetch_accessible_meeting(
    db: AsyncSession,
    meeting_id: UUID,
    user: User,
) -> Meeting:
    result = await db.execute(
        select(Meeting).where(Meeting.id == meeting_id, meeting_accessible_filter(user.id))
    )
    meeting = result.scalar_one_or_none()
    if not meeting:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    return meeting
