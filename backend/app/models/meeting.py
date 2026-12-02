"""
Meeting models
"""

from sqlalchemy import Column, String, Boolean, DateTime, Text, ForeignKey, Integer, BigInteger
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.sql import func
from app.database import Base
import uuid

class Meeting(Base):
    __tablename__ = "meetings"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title = Column(String(255))
    description = Column(Text)
    start_time = Column(DateTime(timezone=True), nullable=False, index=True)
    end_time = Column(DateTime(timezone=True))
    scheduled_start = Column(DateTime(timezone=True))
    audio_file_path = Column(Text)
    # Bytes of the stored recording (B2). Set on upload; backfilled via the admin Usage dashboard.
    audio_file_size = Column(BigInteger, nullable=True)
    transcription = Column(Text)
    transcription_diarized = Column(JSONB)
    speaker_contact_map = Column(JSONB)
    transcription_summary = Column(Text)
    ai_summary = Column(Text)
    main_topic = Column(String(255))
    status = Column(String(50), default='scheduled', index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"))

class MeetingParticipant(Base):
    __tablename__ = "meeting_participants"
    
    meeting_id = Column(UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="CASCADE"), primary_key=True)
    contact_id = Column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True)
    voice_id = Column(String(255))
    participation_data = Column(JSONB)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class MeetingDocument(Base):
    __tablename__ = "meeting_documents"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id = Column(UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="CASCADE"))
    file_path = Column(Text, nullable=False)
    file_name = Column(String(255))
    file_size = Column(Integer)
    mime_type = Column(String(100))
    analysis_data = Column(JSONB)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class MeetingAnalysis(Base):
    __tablename__ = "meeting_analysis"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id = Column(UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="CASCADE"))
    contact_id = Column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="CASCADE"))
    analysis_type = Column(String(100))
    data = Column(JSONB, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class MeetingModelType(Base):
    __tablename__ = "meeting_model_types"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False, unique=True)
    description = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"))



