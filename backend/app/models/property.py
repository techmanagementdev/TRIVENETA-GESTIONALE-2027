"""
Real Estate Property models
"""

from sqlalchemy import Column, String, Boolean, DateTime, Text, Numeric, ForeignKey, Integer
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.sql import func
# PostGIS is optional - use lat/lng if PostGIS not available
# from geoalchemy2 import Geometry
from app.database import Base
import uuid

class Property(Base):
    __tablename__ = "properties"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code = Column(String(100), unique=True, nullable=False, index=True)
    owner = Column(String(255))
    address = Column(Text, nullable=False)
    zone = Column(String(255), index=True)
    cadastral_data = Column(Text)
    description = Column(Text)
    sensible_notes = Column(Text)
    price = Column(Numeric(12, 2))
    status = Column(String(50), default='active', index=True)
    is_active = Column(Boolean, default=True, index=True)
    # Location: Use lat/lng instead of PostGIS Geometry
    # location = Column(Geometry('POINT', srid=4326))  # Uncomment if PostGIS available
    latitude = Column(Numeric(10, 8))  # Latitude
    longitude = Column(Numeric(11, 8))  # Longitude
    geocoding_data = Column(JSONB)  # Store full geocoding response (Photon/Nominatim)
    billquant_site_visit_id = Column(String(255))  # Query ID for billquantai site planner (folder name in bucket)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"))

class PropertyPhoto(Base):
    __tablename__ = "property_photos"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    property_id = Column(UUID(as_uuid=True), ForeignKey("properties.id", ondelete="CASCADE"))
    file_path = Column(Text, nullable=False)
    file_name = Column(String(255))
    file_size = Column(Integer)
    mime_type = Column(String(100))
    order_index = Column(Integer, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class PropertyDocument(Base):
    __tablename__ = "property_documents"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    property_id = Column(UUID(as_uuid=True), ForeignKey("properties.id", ondelete="CASCADE"))
    file_path = Column(Text, nullable=False)
    file_name = Column(String(255))
    file_size = Column(Integer)
    mime_type = Column(String(100))
    document_type = Column(String(100))
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class RealEstateClient(Base):
    __tablename__ = "real_estate_clients"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    first_name = Column(String(255))
    last_name = Column(String(255))
    phone = Column(String(50), index=True)
    email = Column(String(255), index=True)
    area_of_interest = Column(String(255))
    budget = Column(Numeric(12, 2))
    notes = Column(Text)
    status = Column(String(50))
    transaction_type = Column(String(20), index=True)  # 'buy' or 'rent'; null means unspecified
    # Location: Use lat/lng for geocoding area_of_interest
    latitude = Column(Numeric(10, 8))  # Latitude
    longitude = Column(Numeric(11, 8))  # Longitude
    geocoding_data = Column(JSONB)  # Store full geocoding response (Photon/Nominatim)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"))

class Appointment(Base):
    __tablename__ = "appointments"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    property_id = Column(UUID(as_uuid=True), ForeignKey("properties.id", ondelete="SET NULL"), index=True)
    client_id = Column(UUID(as_uuid=True), ForeignKey("real_estate_clients.id", ondelete="SET NULL"), index=True)
    contact_id = Column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="SET NULL"), index=True)  # For political module
    meeting_id = Column(UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="SET NULL"), index=True)  # Link to recording/meeting
    title = Column(String(255))
    start_time = Column(DateTime(timezone=True), nullable=False, index=True)
    end_time = Column(DateTime(timezone=True))
    notes = Column(Text)
    location = Column(Text)
    is_online_meeting = Column(Boolean, default=False)
    status = Column(String(50), default='scheduled')
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"))
    # Google Calendar two-way sync
    google_event_id = Column(String(255))
    google_calendar_id = Column(String(255))
    google_etag = Column(String(255))
    last_synced_at = Column(DateTime(timezone=True))
    source = Column(String(50), default='local')  # 'local' | 'google'
    needs_google_sync = Column(Boolean, default=False)

