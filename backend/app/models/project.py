"""
Project, Phase, Task models for multiproject dashboard
"""

from sqlalchemy import Column, String, Integer, Date, DateTime, ForeignKey, Text, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.sql import func
from app.database import Base
import uuid


class Project(Base):
    __tablename__ = "projects"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False, index=True)
    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    description = Column(Text)
    project_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"))


class Phase(Base):
    __tablename__ = "phases"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id = Column(UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    phase_order = Column(Integer, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class Task(Base):
    __tablename__ = "tasks"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    phase_id = Column(UUID(as_uuid=True), ForeignKey("phases.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(500))
    description = Column(Text)
    task_order = Column(Integer, default=0)
    priority = Column(String(50), default="media")  # alta, media, bassa
    assigned_to = Column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="SET NULL"))
    status = Column(String(50), default="todo")  # todo, in_progress, done
    note = Column(Text)
    completed_at = Column(DateTime(timezone=True))
    planned_progress = Column(Integer, default=0)  # 0-100
    actual_progress = Column(Integer, default=0)   # 0-100
    start_date = Column(Date)
    end_date = Column(Date)
    start_datetime = Column(DateTime(timezone=True))
    due_datetime = Column(DateTime(timezone=True))
    deadline_calendar_appointment_ids = Column(
        ARRAY(UUID(as_uuid=True)),
        nullable=False,
        server_default=text("ARRAY[]::uuid[]"),
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"))


class TaskActivity(Base):
    __tablename__ = "task_activity"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id = Column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    activity_type = Column(String(50), nullable=False)  # created, updated, comment
    field_name = Column(String(100))
    old_value = Column(Text)
    new_value = Column(Text)
    content = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
