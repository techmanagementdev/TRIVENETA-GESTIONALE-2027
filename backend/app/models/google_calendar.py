"""
Google Calendar connection model (OAuth tokens for two-way sync)
"""

from sqlalchemy import Column, String, Boolean, DateTime, Text, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from app.database import Base
import uuid


class GoogleCalendarConnection(Base):
    __tablename__ = "google_calendar_connections"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True)
    google_account_email = Column(String(255))
    access_token = Column(Text)
    refresh_token = Column(Text, nullable=False)
    token_expiry = Column(DateTime(timezone=True))
    calendar_id = Column(String(255), default="primary")
    granted_scopes = Column(Text)
    sync_token = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
