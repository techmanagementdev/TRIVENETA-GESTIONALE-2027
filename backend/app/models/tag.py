"""
Tag models
"""

from sqlalchemy import Column, String, DateTime, Text, ForeignKey, UniqueConstraint, Integer, Boolean
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from app.database import Base
import uuid

class Tag(Base):
    __tablename__ = "tags"
    __table_args__ = (
        UniqueConstraint("created_by", "name", name="uq_tags_created_by_name"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False, index=True)
    category = Column(String(100), index=True)
    color = Column(String(7))
    description = Column(Text)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class UserTagCategory(Base):
    """
    Per-account tag category catalog.
    Defaults are copied once per user; edits/deletes never affect other accounts.
    """
    __tablename__ = "user_tag_categories"
    __table_args__ = (
        UniqueConstraint("user_id", "value", name="uq_user_tag_categories_user_value"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    value = Column(String(100), nullable=False)  # stored on Tag.category
    label = Column(String(150), nullable=False)
    is_default = Column(Boolean, nullable=False, default=False)
    is_locked = Column(Boolean, nullable=False, default=False)  # system psychometric cats — no delete
    sort_order = Column(Integer, nullable=False, default=100)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class ContactTag(Base):
    __tablename__ = "contact_tags"
    
    contact_id = Column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True)
    tag_id = Column(UUID(as_uuid=True), ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    level = Column(String(50))
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class InterestGroup(Base):
    __tablename__ = "interest_groups"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False)
    description = Column(Text)
    tag_id = Column(UUID(as_uuid=True), ForeignKey("tags.id"))
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class ContactInterestGroup(Base):
    __tablename__ = "contact_interest_groups"
    
    contact_id = Column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True)
    interest_group_id = Column(UUID(as_uuid=True), ForeignKey("interest_groups.id", ondelete="CASCADE"), primary_key=True)
    role = Column(String(50))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
