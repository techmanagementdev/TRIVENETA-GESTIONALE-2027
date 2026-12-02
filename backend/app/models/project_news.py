"""
Shared global news cache (RapidAPI once/day) + per-project prefs / AI ranking.
"""

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.sql import func
from app.database import Base
import uuid


class GlobalNewsRefresh(Base):
    """Singleton row tracking the last successful global RapidAPI refresh."""

    __tablename__ = "global_news_refresh"

    # Always a single row with id=1.
    id = Column(Integer, primary_key=True, default=1)
    status = Column(String(32), nullable=False, default="empty")  # empty|ok|error|disabled
    error_message = Column(Text)
    # Catalog ids fetched in the last refresh, e.g. ["Economy","Markets"]
    categories_fetched = Column(JSONB, nullable=False, server_default="[]")
    # How many RapidAPI HTTP calls this refresh used (for monthly budget).
    request_count = Column(Integer, nullable=False, default=0)
    fetched_at = Column(DateTime(timezone=True))
    expires_at = Column(DateTime(timezone=True))
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class GlobalNewsItem(Base):
    """Shared daily news pool — one copy for all users/projects."""

    __tablename__ = "global_news_items"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id = Column(String(512))
    title = Column(String(1000), nullable=False)
    url = Column(Text, nullable=False, unique=True)
    source = Column(String(255))
    image_url = Column(Text)
    summary = Column(Text)
    # App catalog id (may be inferred from content after a single-category fetch).
    category = Column(String(64))
    # RapidAPI slug actually queried, e.g. "economy".
    api_category = Column(String(64))
    published_at = Column(DateTime(timezone=True))
    fetched_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class ProjectNewsRefresh(Base):
    """Per-project category prefs + ranking metadata (never stores RapidAPI traffic)."""

    __tablename__ = "project_news_refresh"

    project_id = Column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        primary_key=True,
    )
    topic_query = Column(Text)
    # Enabled catalog categories for this project, e.g. ["Economy","Politics"]
    categories = Column(JSONB, nullable=False, server_default="[]")
    status = Column(String(32), nullable=False, default="empty")  # empty|ok|error|disabled
    error_message = Column(Text)
    fetched_at = Column(DateTime(timezone=True))
    expires_at = Column(DateTime(timezone=True))
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ProjectNewsItem(Base):
    """Per-project AI/keyword-ranked slice of the shared global cache."""

    __tablename__ = "project_news_items"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id = Column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    external_id = Column(String(512))
    title = Column(String(1000), nullable=False)
    url = Column(Text, nullable=False)
    source = Column(String(255))
    image_url = Column(Text)
    summary = Column(Text)
    category = Column(String(64))
    published_at = Column(DateTime(timezone=True))
    relevance_score = Column(Float, nullable=False, default=0.0)
    is_featured = Column(Boolean, nullable=False, default=False)
    rank_order = Column(Integer, nullable=False, default=0)
    fetched_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_at = Column(DateTime(timezone=True), server_default=func.now())
