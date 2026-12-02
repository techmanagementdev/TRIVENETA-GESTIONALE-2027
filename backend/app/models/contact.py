"""
Contact and Political/OSINT models
"""

from sqlalchemy import Column, String, Boolean, DateTime, Text, ForeignKey, Numeric, Integer, BigInteger
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.sql import func
# PostGIS is optional - use lat/lng if PostGIS not available
# from geoalchemy2 import Geometry
from app.database import Base
import uuid

class Contact(Base):
    __tablename__ = "contacts"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    first_name = Column(String(255))
    last_name = Column(String(255))
    phone = Column(String(50), index=True)
    email = Column(String(255), index=True)
    telegram_chat_id = Column(String(64), index=True, nullable=True)
    # Telegram @username from message.from (no @); optional — many users hide username.
    telegram_username = Column(String(64), index=True, nullable=True)
    address = Column(Text)
    province = Column(String(100), index=True)
    gender = Column(String(50), index=True)
    birth_date = Column(DateTime(timezone=True))
    birth_place = Column(String(255))
    marital_status = Column(String(100))
    citizenship = Column(String(255))
    tax_code = Column(String(50), index=True)
    # Removed passport fields per UI requirements
    emergency_contacts = Column(JSONB)  # List of emergency contact objects
    # Location: Use lat/lng instead of PostGIS Geometry
    # location = Column(Geometry('POINT', srid=4326))  # Uncomment if PostGIS available
    latitude = Column(Numeric(10, 8))  # Latitude
    longitude = Column(Numeric(11, 8))  # Longitude
    # Geocode queue: NULL = no address; pending | success | retryable_fail | permanent_fail
    geocode_status = Column(String(32), index=True, nullable=True)
    geocode_error = Column(Text, nullable=True)
    geocode_attempts = Column(Integer, default=0, nullable=False, server_default="0")
    geocoded_at = Column(DateTime(timezone=True), nullable=True)
    geocode_address_hash = Column(String(64), nullable=True)
    profile_photo_path = Column(Text)
    # Bytes of the stored profile photo (B2) — set on upload for storage accounting.
    profile_photo_size = Column(BigInteger, nullable=True)
    notes = Column(Text)
    confidence_level = Column(String(50), default='low')
    enrichment_status = Column(String(50), default='pending')
    # Rich profile data: AI-extracted + manually edited sections
    profile_data = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), index=True)

class OSINTData(Base):
    __tablename__ = "osint_data"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id = Column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="CASCADE"))
    source = Column(String(100))
    data_type = Column(String(100))
    raw_data = Column(JSONB)
    processed_data = Column(JSONB)
    confidence_score = Column(String(10))
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class ContactDocument(Base):
    __tablename__ = "contact_documents"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id = Column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="CASCADE"))
    file_path = Column(Text, nullable=False)
    file_name = Column(String(255))
    file_size = Column(Integer)
    mime_type = Column(String(100))
    title = Column(String(255))
    analysis_data = Column(JSONB)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


