"""
Central AI usage accounting.

Every paid/AI call in the platform (OpenRouter LLMs, Ollama, local Whisper,
Plaud transcription, Tavily search) is recorded as one `ai_usage_events` row so
the admin Usage dashboard can report exact per-user costs by model and module.

Cost resolution order (most → least precise):
  1. `provider`      — exact cost returned by OpenRouter usage accounting
                       (we send {"usage": {"include": true}} on every request)
  2. `pricing_table` — tokens × known per-model list price (below)
  3. `estimated`     — tokens × configurable default rate
  4. `free`          — local models (Ollama/Whisper) and :free OpenRouter slugs

User/module attribution uses a contextvar set at the API-route layer
(`usage_context(...)`), so deep service code does not need user_id threading.
Recording uses its own DB session and NEVER raises: usage tracking must not
break the product features it observes.
"""

from __future__ import annotations

import contextvars
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from uuid import UUID
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ROME_TZ = ZoneInfo("Europe/Rome")

# ---------------------------------------------------------------------------
# Request-scoped attribution context
# ---------------------------------------------------------------------------

_ctx_user_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "ai_usage_user_id", default=None
)
_ctx_module: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "ai_usage_module", default=None
)


def set_usage_context(user_id: Optional[UUID | str], module: Optional[str]) -> None:
    """Set attribution for all AI calls made while handling the current request/task."""
    _ctx_user_id.set(str(user_id) if user_id else None)
    _ctx_module.set(module)


@contextmanager
def usage_context(user_id: Optional[UUID | str], module: Optional[str]):
    """Scoped variant of set_usage_context (restores previous values on exit)."""
    t1 = _ctx_user_id.set(str(user_id) if user_id else None)
    t2 = _ctx_module.set(module)
    try:
        yield
    finally:
        _ctx_user_id.reset(t1)
        _ctx_module.reset(t2)


def current_usage_user_id() -> Optional[str]:
    return _ctx_user_id.get()


def current_usage_module() -> Optional[str]:
    return _ctx_module.get()


# ---------------------------------------------------------------------------
# Module registry (machine key → human-readable label, Italian UI)
# ---------------------------------------------------------------------------

MODULE_LABELS: Dict[str, str] = {
    "meeting_analysis": "Analisi riunioni (dashboard AI)",
    "meeting_transcription": "Trascrizione riunioni",
    "contact_extraction": "Estrazione profilo contatti",
    "questionnaire_fill": "Compilazione questionari psicometrici",
    "osint_enrichment": "Arricchimento OSINT contatti",
    "osint_web_research": "Ricerca web OSINT (Tavily)",
    "osint_report": "Report OSINT contatti",
    "contact_chat": "Chat contatto (advisor)",
    "project_chatbot": "Chatbot progetti (advisor)",
    "knowledge_graph": "Knowledge graph (insight AI)",
    "project_news": "Notizie progetto (ranking AI)",
    "plaud_sync": "Sincronizzazione Plaud",
    "other": "Altro",
}


def module_label(key: Optional[str]) -> str:
    return MODULE_LABELS.get(key or "other", key or "Altro")


# ---------------------------------------------------------------------------
# Model pricing — USD per 1M tokens (input, output).
# Fallback used only when OpenRouter does not return the exact cost.
# Matching is prefix-based after stripping the ":free" suffix.
# ---------------------------------------------------------------------------

MODEL_PRICING_PER_1M: Dict[str, Tuple[float, float]] = {
    "perplexity/sonar-reasoning-pro": (2.0, 8.0),
    "perplexity/sonar-reasoning": (1.0, 5.0),
    "perplexity/sonar-pro": (3.0, 15.0),
    "perplexity/sonar": (1.0, 1.0),
    "mistralai/mistral-7b-instruct": (0.028, 0.054),
    "meta-llama/llama-3.1-8b-instruct": (0.02, 0.03),
    "meta-llama/llama-3.3-70b-instruct": (0.12, 0.30),
    "qwen/qwen-2.5-7b-instruct": (0.04, 0.10),
    "qwen/qwen-2.5-72b-instruct": (0.12, 0.39),
    "google/gemma-2-9b-it": (0.03, 0.06),
    "deepseek/deepseek-chat": (0.27, 1.10),
    "deepseek/deepseek-r1": (0.55, 2.19),
    "openai/gpt-4o-mini": (0.15, 0.60),
    "openai/gpt-4o": (2.50, 10.00),
    "anthropic/claude-3.5-sonnet": (3.00, 15.00),
    "anthropic/claude-3.5-haiku": (0.80, 4.00),
}


def _float_env(name: str, default: float) -> float:
    try:
        raw = (os.getenv(name) or "").strip()
        return float(raw) if raw else default
    except (TypeError, ValueError):
        return default


def tavily_cost_per_credit_usd() -> float:
    """Tavily pay-as-you-go ≈ $0.008/credit (advanced search = 2 credits)."""
    return _float_env("TAVILY_COST_PER_CREDIT_USD", 0.008)


def plaud_cost_per_audio_minute_usd() -> float:
    """Plaud Embedded transcription rate; set env when your contract price is known."""
    return _float_env("PLAUD_COST_PER_AUDIO_MINUTE_USD", 0.0)


def whisper_local_cost_per_audio_minute_usd() -> float:
    """Local Whisper is free by default; set env to attribute infra cost per minute."""
    return _float_env("WHISPER_LOCAL_COST_PER_AUDIO_MINUTE_USD", 0.0)


def b2_storage_cost_per_gb_month_usd() -> float:
    """Backblaze B2 list price: $6/TB/month = $0.006/GB/month."""
    return _float_env("STORAGE_COST_PER_GB_MONTH_USD", 0.006)


def db_storage_cost_per_gb_month_usd() -> float:
    """Managed Postgres (Neon/Supabase) storage estimate; override via env."""
    return _float_env("DB_STORAGE_COST_PER_GB_MONTH_USD", 0.35)


# ---------------------------------------------------------------------------
# Recommended default account limits.
#
# Grounded in a one-off read-only query of real usage (2026-07-28): live
# tracking had only been on for 5 days, $1.49 total spend across all users
# ever, and the busiest real (non-admin) client so far spent ~$0.06-0.13 for
# the month with ~$0.85 the highest single day recorded (on an admin test
# account). Storage everywhere is still KB-scale. These defaults are set with
# deliberate headroom above that early peak — a starting point for admins to
# tune per client via the Usage dashboard, not a tight fit to today's numbers.
# Revisit once a full month of real client history exists.
# ---------------------------------------------------------------------------

DEFAULT_DAILY_AI_COST_LIMIT_USD = 1.00
DEFAULT_MONTHLY_AI_COST_LIMIT_USD = 15.00
DEFAULT_STORAGE_LIMIT_BYTES = 500_000_000  # 500 MB


def estimate_llm_cost_usd(
    model: str, prompt_tokens: int, completion_tokens: int
) -> Tuple[float, str]:
    """Return (cost_usd, cost_source) for an LLM call without provider-reported cost."""
    m = (model or "").strip()
    if m.endswith(":free"):
        return 0.0, "free"
    base = m.split(":", 1)[0].lower()
    for prefix, (p_in, p_out) in MODEL_PRICING_PER_1M.items():
        if base.startswith(prefix):
            cost = (prompt_tokens * p_in + completion_tokens * p_out) / 1_000_000.0
            return cost, "pricing_table"
    p_in = _float_env("AI_DEFAULT_PROMPT_COST_PER_1M_USD", 0.5)
    p_out = _float_env("AI_DEFAULT_COMPLETION_COST_PER_1M_USD", 1.5)
    cost = (prompt_tokens * p_in + completion_tokens * p_out) / 1_000_000.0
    return cost, "estimated"


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------

def _tracking_enabled() -> bool:
    return (os.getenv("AI_USAGE_TRACKING_ENABLED") or "true").strip().lower() != "false"


async def record_ai_usage(
    *,
    provider: str,
    model: str,
    module: Optional[str] = None,
    user_id: Optional[UUID | str] = None,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: Optional[int] = None,
    cost_usd: Optional[float] = None,
    cost_source: Optional[str] = None,
    audio_seconds: Optional[float] = None,
    request_units: float = 1.0,
    status: str = "success",
    duration_ms: Optional[int] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Persist one usage event. Uses a dedicated session; swallows every error so
    accounting can never break the calling feature.
    """
    if not _tracking_enabled():
        return
    try:
        from app.database import AsyncSessionLocal
        from app.models.usage import AiUsageEvent

        uid = str(user_id) if user_id else current_usage_user_id()
        mod = module or current_usage_module() or "other"

        pt = max(0, int(prompt_tokens or 0))
        ct = max(0, int(completion_tokens or 0))
        tt = int(total_tokens) if total_tokens is not None else pt + ct

        if cost_usd is None:
            cost_usd, resolved_source = estimate_llm_cost_usd(model, pt, ct)
            cost_source = cost_source or resolved_source
        else:
            cost_source = cost_source or "provider"

        event = AiUsageEvent(
            user_id=UUID(uid) if uid else None,
            module=mod,
            provider=(provider or "unknown")[:32],
            model=(model or "unknown")[:160],
            prompt_tokens=pt,
            completion_tokens=ct,
            total_tokens=max(tt, pt + ct),
            cost_usd=round(float(cost_usd or 0.0), 8),
            cost_source=(cost_source or "estimated")[:24],
            audio_seconds=float(audio_seconds) if audio_seconds is not None else None,
            request_units=float(request_units or 1.0),
            status=(status or "success")[:16],
            duration_ms=int(duration_ms) if duration_ms is not None else None,
            extra=extra or None,
        )
        async with AsyncSessionLocal() as session:
            session.add(event)
            await session.commit()
    except Exception:
        logger.exception("ai_usage: failed to record usage event (ignored)")


async def record_openrouter_usage(
    *,
    model: str,
    usage: Optional[Dict[str, Any]],
    module: Optional[str] = None,
    user_id: Optional[UUID | str] = None,
    duration_ms: Optional[int] = None,
    status: str = "success",
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Record from an OpenRouter `usage` object. When the request included
    {"usage": {"include": true}}, OpenRouter returns the exact billed cost in
    USD credits under usage["cost"] — that is the most precise source.
    """
    usage = usage if isinstance(usage, dict) else {}
    pt = int(usage.get("prompt_tokens") or 0)
    ct = int(usage.get("completion_tokens") or 0)
    tt = int(usage.get("total_tokens") or (pt + ct))
    raw_cost = usage.get("cost")
    cost: Optional[float]
    source: Optional[str]
    try:
        cost = float(raw_cost) if raw_cost is not None else None
        source = "provider" if cost is not None else None
    except (TypeError, ValueError):
        cost, source = None, None
    await record_ai_usage(
        provider="openrouter",
        model=model,
        module=module,
        user_id=user_id,
        prompt_tokens=pt,
        completion_tokens=ct,
        total_tokens=tt,
        cost_usd=cost,
        cost_source=source,
        status=status,
        duration_ms=duration_ms,
        extra=extra,
    )


def openrouter_usage_payload() -> Dict[str, Any]:
    """Merge into every OpenRouter request body to get exact billed cost back."""
    return {"usage": {"include": True}}


# ---------------------------------------------------------------------------
# Budget helpers (account restrictions)
# ---------------------------------------------------------------------------

def rome_month_start_utc(now: Optional[datetime] = None) -> datetime:
    """UTC instant of the start of the current calendar month in Europe/Rome."""
    now_rome = (now or datetime.now(timezone.utc)).astimezone(ROME_TZ)
    month_start_rome = now_rome.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return month_start_rome.astimezone(timezone.utc)


def rome_day_start_utc(now: Optional[datetime] = None) -> datetime:
    """UTC instant of the start of the current calendar day in Europe/Rome."""
    now_rome = (now or datetime.now(timezone.utc)).astimezone(ROME_TZ)
    day_start_rome = now_rome.replace(hour=0, minute=0, second=0, microsecond=0)
    return day_start_rome.astimezone(timezone.utc)


async def get_day_ai_cost_usd(db, user_id: UUID | str) -> float:
    """Total AI cost for the user in the current Europe/Rome calendar day."""
    from sqlalchemy import func as sa_func, select

    from app.models.usage import AiUsageEvent

    result = await db.execute(
        select(sa_func.coalesce(sa_func.sum(AiUsageEvent.cost_usd), 0)).where(
            AiUsageEvent.user_id == (UUID(str(user_id))),
            AiUsageEvent.created_at >= rome_day_start_utc(),
        )
    )
    return float(result.scalar_one() or 0)


async def get_month_ai_cost_usd(db, user_id: UUID | str) -> float:
    """Total AI cost for the user in the current Europe/Rome calendar month."""
    from sqlalchemy import func as sa_func, select

    from app.models.usage import AiUsageEvent

    result = await db.execute(
        select(sa_func.coalesce(sa_func.sum(AiUsageEvent.cost_usd), 0)).where(
            AiUsageEvent.user_id == (UUID(str(user_id))),
            AiUsageEvent.created_at >= rome_month_start_utc(),
        )
    )
    return float(result.scalar_one() or 0)


async def enforce_ai_budget(db, user) -> None:
    """
    Raise HTTP 429 when the account has enforced restrictions and either AI is
    disabled or the monthly Europe/Rome budget is exhausted. No-op otherwise
    (limits stay informational until `enforced` is turned on by the admin).
    Superusers are never blocked.
    """
    from fastapi import HTTPException

    from app.models.usage import UserUsageLimit

    if getattr(user, "is_superuser", False):
        return
    try:
        row = await db.get(UserUsageLimit, user.id)
    except Exception:
        logger.exception("ai_usage: budget lookup failed (allowing call)")
        return
    if row is None or not row.enforced:
        return
    if not row.ai_enabled:
        raise HTTPException(
            status_code=429,
            detail="Funzioni AI disabilitate per questo account. Contatta l'amministratore.",
        )
    if row.daily_ai_cost_limit_usd is not None:
        spent_today = await get_day_ai_cost_usd(db, user.id)
        if spent_today >= float(row.daily_ai_cost_limit_usd):
            raise HTTPException(
                status_code=429,
                detail=(
                    "Budget AI giornaliero esaurito per questo account "
                    f"(spesi ${spent_today:.2f} su ${float(row.daily_ai_cost_limit_usd):.2f} oggi). "
                    "Contatta l'amministratore."
                ),
            )
    if row.monthly_ai_cost_limit_usd is None:
        return
    spent = await get_month_ai_cost_usd(db, user.id)
    if spent >= float(row.monthly_ai_cost_limit_usd):
        raise HTTPException(
            status_code=429,
            detail=(
                "Budget AI mensile esaurito per questo account "
                f"(spesi ${spent:.2f} su ${float(row.monthly_ai_cost_limit_usd):.2f}). "
                "Contatta l'amministratore."
            ),
        )


async def enforce_storage_budget(db, user, extra_bytes: int = 0) -> None:
    """
    Raise HTTP 429 when the account has an enforced storage cap and the
    current usage plus an incoming upload of `extra_bytes` would exceed it.
    No-op when there's no cap or `enforced` is off. Superusers are never
    blocked. Mirrors `enforce_ai_budget`'s soft/hard semantics.
    """
    from fastapi import HTTPException

    from app.models.usage import UserUsageLimit
    from app.services.usage_query import storage_by_user

    if getattr(user, "is_superuser", False):
        return
    try:
        row = await db.get(UserUsageLimit, user.id)
    except Exception:
        logger.exception("ai_usage: storage budget lookup failed (allowing upload)")
        return
    if row is None or not row.enforced or row.storage_limit_bytes is None:
        return
    try:
        per_user = await storage_by_user(db, user_id=user.id)
        current_bytes = sum(
            cat.get("bytes", 0) for cats in per_user.values() for cat in cats.values()
        )
    except Exception:
        logger.exception("ai_usage: storage usage lookup failed (allowing upload)")
        return
    projected = current_bytes + max(0, int(extra_bytes or 0))
    if projected > int(row.storage_limit_bytes):
        limit_mb = int(row.storage_limit_bytes) / 1_000_000.0
        current_mb = current_bytes / 1_000_000.0
        raise HTTPException(
            status_code=429,
            detail=(
                "Limite di archiviazione raggiunto per questo account "
                f"({current_mb:.1f} MB su {limit_mb:.1f} MB). "
                "Contatta l'amministratore."
            ),
        )
