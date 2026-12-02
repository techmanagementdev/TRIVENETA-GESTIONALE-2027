"""
Per-account project / task visibility.

Rule: a user sees and mutates only projects where owner_id or created_by = their user id.
Tasks inherit access through their parent phase's project.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Phase, Project, Task
from app.models.user import User


def project_accessible_filter(user_id: UUID):
    return or_(Project.owner_id == user_id, Project.created_by == user_id)


async def fetch_accessible_project(
    db: AsyncSession,
    project_id: UUID,
    user: User,
) -> Project:
    result = await db.execute(
        select(Project).where(Project.id == project_id, project_accessible_filter(user.id))
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return project


async def fetch_accessible_task(
    db: AsyncSession,
    task_id: UUID,
    user: User,
) -> Task:
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    phase = await db.get(Phase, task.phase_id)
    if not phase:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await fetch_accessible_project(db, phase.project_id, user)
    return task
