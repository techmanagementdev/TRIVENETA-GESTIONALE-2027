"""
Plaud Account Sync connection (personal web.plaud.ai session token, per user)
"""

from sqlalchemy import Boolean, Column, String, DateTime, Text, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.sql import func
from app.database import Base
import uuid


class PlaudConnection(Base):
    __tablename__ = "plaud_connections"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True)
    # "personal_token" (pasted api.plaud.ai session token) or "oauth" (mcp.plaud.ai OAuth grant)
    connection_mode = Column(String(20), nullable=False, default="personal_token")
    account_token = Column(Text)
    oauth_access_token = Column(Text)
    oauth_refresh_token = Column(Text)
    oauth_token_expiry = Column(DateTime(timezone=True))
    # client_id that issued the current grant (refresh tokens are bound to it)
    oauth_client_id = Column(String(255))
    # True after a fatal refresh failure (invalid_grant) — UI should prompt reconnect
    oauth_needs_reconnect = Column(Boolean, nullable=False, default=False, server_default="false")
    account_label = Column(String(255))
    # Background sync job status (queued/running/completed/failed + progress/result)
    sync_job = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
