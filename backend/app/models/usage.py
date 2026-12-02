"""
AI usage + account limit models (admin Usage dashboard).

Every AI/paid-service call (OpenRouter LLM, Ollama, Whisper, Plaud, Tavily) records
one AiUsageEvent row so the admin dashboard can report precise per-user costs by
model and module. UserUsageLimit stores per-account budget/storage restrictions
(soft by default; hard-blocking only when `enforced` is on).
"""

import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.sql import func

from app.database import Base


class AiUsageEvent(Base):
    __tablename__ = "ai_usage_events"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Nullable: background/system jobs without a user context still get recorded.
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    # Machine key of the feature/integration (see MODULE_LABELS in services/ai_usage.py).
    module = Column(String(64), nullable=False, index=True)
    # openrouter | ollama | whisper_local | plaud | tavily
    provider = Column(String(32), nullable=False, index=True)
    model = Column(String(160), nullable=False, index=True)

    prompt_tokens = Column(Integer, nullable=False, default=0)
    completion_tokens = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)

    # USD. NUMERIC to keep cent-fraction precision for micro-priced calls.
    cost_usd = Column(Numeric(14, 8), nullable=False, default=0)
    # provider = exact cost returned by the API (OpenRouter usage accounting)
    # pricing_table = tokens x known per-model price
    # estimated = tokens x fallback default price (model not in table)
    # free = local/free-tier call (cost 0)
    cost_source = Column(String(24), nullable=False, default="free")

    # For transcription events (Whisper/Plaud).
    audio_seconds = Column(Float, nullable=True)
    # For per-request billed services (Tavily credits).
    request_units = Column(Float, nullable=False, default=1)

    status = Column(String(16), nullable=False, default="success")
    duration_ms = Column(Integer, nullable=True)
    extra = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)


class UserUsageLimit(Base):
    __tablename__ = "user_usage_limits"

    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    # NULL = no limit. Calendar-day / calendar-month budgets evaluated in Europe/Rome.
    daily_ai_cost_limit_usd = Column(Numeric(12, 4), nullable=True)
    monthly_ai_cost_limit_usd = Column(Numeric(12, 4), nullable=True)
    storage_limit_bytes = Column(BigInteger, nullable=True)
    ai_enabled = Column(Boolean, nullable=False, default=True)
    # When False the limits are informational only (dashboard percentages).
    # When True, AI endpoints refuse new calls once the monthly budget is exhausted.
    enforced = Column(Boolean, nullable=False, default=False)
    notes = Column(Text, nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
