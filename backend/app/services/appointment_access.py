"""
Per-account political appointment visibility.

Rule: a user sees and mutates only appointments where created_by = their user id.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.property import Appointment
from app.models.user import User


def appointment_accessible_filter(user_id: UUID):
    return Appointment.created_by == user_id


async def fetch_accessible_appointment(
    db: AsyncSession,
    appointment_id: UUID,
    user: User,
) -> Appointment:
    result = await db.execute(
        select(Appointment).where(
            Appointment.id == appointment_id,
            Appointment.property_id.is_(None),
            Appointment.client_id.is_(None),
            appointment_accessible_filter(user.id),
        )
    )
    appointment = result.scalar_one_or_none()
    if not appointment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Appointment not found")
    return appointment
