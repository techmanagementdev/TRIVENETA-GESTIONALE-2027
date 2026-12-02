"""
User model
"""

from sqlalchemy import Column, String, Boolean, DateTime
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.sql import func
from app.database import Base
import uuid

class User(Base):
    __tablename__ = "users"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email = Column(String(255), unique=True, nullable=True, index=True)  # Nullable for anonymous users
    password_hash = Column(String(255), nullable=True)  # Nullable for biometric-only users
    # Multi-password hashes for secure mode-based access
    real_password_hash = Column(String(255), nullable=True)
    mock_password_hash = Column(String(255), nullable=True)
    purge_password_hash = Column(String(255), nullable=True)
    # Per-application password sets
    re_real_password_hash = Column(String(255), nullable=True)
    re_mock_password_hash = Column(String(255), nullable=True)
    re_purge_password_hash = Column(String(255), nullable=True)
    po_real_password_hash = Column(String(255), nullable=True)
    po_mock_password_hash = Column(String(255), nullable=True)
    po_purge_password_hash = Column(String(255), nullable=True)
    full_name = Column(String(255))
    is_active = Column(Boolean, default=True, index=True)
    is_superuser = Column(Boolean, default=False)
    two_factor_enabled = Column(Boolean, default=False)
    two_factor_secret = Column(String(255))
    is_anonymous = Column(Boolean, default=False, index=True)
    device_id = Column(String(255), nullable=True, index=True)  # For anonymous users
    biometric_enabled = Column(Boolean, default=False)
    settings = Column(JSONB, nullable=True, default=dict)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())




