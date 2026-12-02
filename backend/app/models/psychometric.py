"""
Psychometric analysis models
"""

from sqlalchemy import Column, String, DateTime, Text, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.sql import func
from app.database import Base
import uuid

class PsychometricProfile(Base):
    __tablename__ = "psychometric_profiles"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id = Column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    profile_type = Column(String(100), index=True)
    scores = Column(JSONB, nullable=False)
    analysis_text = Column(Text)
    confidence_level = Column(String(50))
    source = Column(String(100))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class Questionnaire(Base):
    __tablename__ = "questionnaires"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False)
    type = Column(String(100), nullable=False)
    questions = Column(JSONB, nullable=False)
    scoring_algorithm = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class QuestionnaireResponse(Base):
    __tablename__ = "questionnaire_responses"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    questionnaire_id = Column(UUID(as_uuid=True), ForeignKey("questionnaires.id"))
    contact_id = Column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="CASCADE"))
    meeting_id = Column(UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="SET NULL"))
    responses = Column(JSONB, nullable=False)
    scores = Column(JSONB)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class CommunicationStrategy(Base):
    __tablename__ = "communication_strategies"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id = Column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="CASCADE"))
    strategy_type = Column(String(100))
    recommendations = Column(JSONB, nullable=False)
    tone_of_voice = Column(String(255))
    topics_of_interest = Column(Text)
    topics_to_avoid = Column(Text)
    key_talking_points = Column(Text)
    emotional_triggers = Column(JSONB)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())




