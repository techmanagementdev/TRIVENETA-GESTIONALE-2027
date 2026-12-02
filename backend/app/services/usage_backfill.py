"""
Historical usage reconstruction (backfill).

Live tracking (ai_usage_events) only observes calls made after it was deployed.
Everything the AI produced before that, however, left durable artifacts in the
database — chat sessions, meeting analyses, transcriptions, OSINT enrichment
payloads — each with a timestamp and a creator. This module converts those
artifacts into estimated `ai_usage_events` rows so the Usage dashboard shows
the full per-user history.

Precision model
  - tokens are estimated at ~4 characters/token (industry rule of thumb);
  - multi-turn chats re-send context on every turn, so prompt tokens are
    scaled by (turns + 1) / 2 (cumulative-context approximation);
  - the model is unknown for historical calls, so each module is priced with
    the model the platform is configured to use for it (env-overridable);
  - every backfilled row carries cost_source='backfill_estimate' and
    status='backfilled' so it can never be confused with measured data.

Safety
  - idempotent: each artifact produces a deterministic marker in extra
    ('backfill': '<table>:<id>') and is never inserted twice;
  - no double counting: artifacts created after live tracking started (i.e.
    at/after the first live event) are excluded — those calls were measured.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Tuple
from uuid import UUID

from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.usage import AiUsageEvent
from app.services.ai_usage import estimate_llm_cost_usd, plaud_cost_per_audio_minute_usd

logger = logging.getLogger(__name__)

CHARS_PER_TOKEN = 4.0
SPEECH_WORDS_PER_SECOND = 2.5  # ~150 words/min conversational speech


def _first_model(raw: str, fallback: str) -> str:
    for part in (raw or "").split(","):
        m = part.strip()
        if m:
            return m
    return fallback


def assumed_model_for_module(module: str) -> str:
    """Model assumed for historical (pre-tracking) calls of a module."""
    override = (os.getenv(f"BACKFILL_MODEL_{module.upper()}") or "").strip()
    if override:
        return override
    if module in ("osint_report", "osint_enrichment"):
        return _first_model(
            getattr(settings, "OSINT_REPORT_MODEL_CANDIDATES", ""),
            "perplexity/sonar",
        )
    return _first_model(
        getattr(settings, "OPENROUTER_MODEL_CANDIDATES", ""),
        "mistralai/mistral-7b-instruct:free",
    )


async def _live_tracking_cutoff(db: AsyncSession) -> Dict[str, datetime]:
    """
    First instant covered by live tracking, per provider. Artifacts of a given
    provider at/after its own cutoff are skipped (already measured live).

    Scoped per-provider rather than one global timestamp: a single manual
    test call on provider A (e.g. one openrouter retranscribe) must not hide
    provider B's entire untracked history from backfill just because it
    happened to land after that one unrelated event.
    """
    rows = await db.execute(
        sa_text(
            """
            SELECT provider, MIN(created_at) AS first_live
            FROM ai_usage_events
            WHERE cost_source <> 'backfill_estimate'
            GROUP BY provider
            """
        )
    )
    return {r[0]: r[1] for r in rows if r[0] and r[1]}


async def _existing_markers(db: AsyncSession) -> set:
    rows = await db.execute(
        sa_text(
            """
            SELECT extra->>'backfill' FROM ai_usage_events
            WHERE extra ? 'backfill'
            """
        )
    )
    return {r[0] for r in rows if r[0]}


def _tokens(chars: float) -> int:
    return max(0, int(round((chars or 0) / CHARS_PER_TOKEN)))


# ---------------------------------------------------------------------------
# Candidate collection — one entry per historical AI artifact
# ---------------------------------------------------------------------------

async def collect_candidates(db: AsyncSession) -> List[Dict[str, Any]]:
    """
    Return one candidate event per historical artifact:
    {marker, user_id, module, provider, prompt_tokens, completion_tokens,
     audio_seconds, created_at}
    """
    out: List[Dict[str, Any]] = []

    # 1. Project chatbot sessions ------------------------------------------------
    rows = (
        await db.execute(
            sa_text(
                """
                SELECT s.id, s.user_id, s.created_at, s.turn_count,
                  COALESCE((SELECT SUM(length(m->>'content'))
                            FROM jsonb_array_elements(s.messages) m
                            WHERE m->>'role' = 'assistant'), 0) AS assistant_chars,
                  COALESCE((SELECT SUM(length(m->>'content'))
                            FROM jsonb_array_elements(s.messages) m
                            WHERE m->>'role' <> 'assistant'), 0) AS other_chars,
                  COALESCE(length(s.summary), 0) AS summary_chars
                FROM chat_sessions s
                """
            )
        )
    ).mappings().all()
    for r in rows:
        turns = max(1, int(r["turn_count"] or 1))
        resend = (turns + 1) / 2.0
        out.append(
            {
                "marker": f"chat_sessions:{r['id']}",
                "user_id": r["user_id"],
                "module": "project_chatbot",
                "provider": "openrouter",
                "prompt_tokens": _tokens(float(r["other_chars"]) * resend),
                "completion_tokens": _tokens(r["assistant_chars"] + r["summary_chars"]),
                "audio_seconds": None,
                "created_at": r["created_at"],
            }
        )

    # 2. Contact chat / OSINT report sessions ------------------------------------
    rows = (
        await db.execute(
            sa_text(
                """
                SELECT s.id, s.user_id, s.created_at, s.turn_count,
                  COALESCE((SELECT SUM(length(m->>'content'))
                            FROM jsonb_array_elements(s.messages) m
                            WHERE m->>'role' = 'assistant'), 0) AS assistant_chars,
                  COALESCE((SELECT SUM(length(m->>'content'))
                            FROM jsonb_array_elements(s.messages) m
                            WHERE m->>'role' <> 'assistant'), 0) AS other_chars,
                  COALESCE(length(s.summary), 0) AS summary_chars
                FROM contact_chat_sessions s
                """
            )
        )
    ).mappings().all()
    for r in rows:
        turns = max(1, int(r["turn_count"] or 1))
        resend = (turns + 1) / 2.0
        out.append(
            {
                "marker": f"contact_chat_sessions:{r['id']}",
                "user_id": r["user_id"],
                "module": "contact_chat",
                "provider": "openrouter",
                "prompt_tokens": _tokens(float(r["other_chars"]) * resend),
                "completion_tokens": _tokens(r["assistant_chars"] + r["summary_chars"]),
                "audio_seconds": None,
                "created_at": r["created_at"],
            }
        )

    # 3. Meeting analyses ----------------------------------------------------------
    rows = (
        await db.execute(
            sa_text(
                """
                SELECT ma.id, ma.created_at, m.created_by AS user_id,
                       COALESCE(length(m.transcription), 0) AS prompt_chars,
                       COALESCE(pg_column_size(ma.data), 0) AS completion_bytes
                FROM meeting_analysis ma
                JOIN meetings m ON m.id = ma.meeting_id
                """
            )
        )
    ).mappings().all()
    for r in rows:
        out.append(
            {
                "marker": f"meeting_analysis:{r['id']}",
                "user_id": r["user_id"],
                "module": "meeting_analysis",
                "provider": "openrouter",
                "prompt_tokens": _tokens(r["prompt_chars"]),
                "completion_tokens": _tokens(r["completion_bytes"]),
                "audio_seconds": None,
                "created_at": r["created_at"],
            }
        )

    # 4. Meeting transcriptions -----------------------------------------------------
    # Plaud-origin meetings (transcription_diarized has a 'plaud' key) must be
    # attributed to provider="plaud" and priced at the Plaud rate — otherwise
    # every historical Plaud recording gets silently folded into whisper_local
    # (free), and the Plaud total on the dashboard never reflects real usage.
    rows = (
        await db.execute(
            sa_text(
                r"""
                SELECT m.id, m.created_at, m.created_by AS user_id,
                       COALESCE(array_length(regexp_split_to_array(trim(m.transcription), '\s+'), 1), 0) AS words,
                       (m.transcription_diarized ? 'plaud') AS is_plaud,
                       EXTRACT(EPOCH FROM (m.end_time - m.start_time)) AS recorded_seconds
                FROM meetings m
                WHERE m.transcription IS NOT NULL AND length(trim(m.transcription)) > 0
                """
            )
        )
    ).mappings().all()
    for r in rows:
        words = int(r["words"] or 0)
        is_plaud = bool(r["is_plaud"])
        recorded_seconds = float(r["recorded_seconds"] or 0)
        # Plaud's own reported recording duration (end_time - start_time, set at
        # import time from Plaud's API) is ground truth — far more accurate than
        # the word-count heuristic used as a fallback for everything else.
        if is_plaud and recorded_seconds > 0:
            audio_seconds = round(recorded_seconds, 1)
        else:
            audio_seconds = round(words / SPEECH_WORDS_PER_SECOND, 1) if words else None
        out.append(
            {
                "marker": f"meetings_transcription:{r['id']}",
                "user_id": r["user_id"],
                "module": "meeting_transcription",
                "provider": "plaud" if is_plaud else "whisper_local",
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "audio_seconds": audio_seconds,
                "created_at": r["created_at"],
            }
        )

    # 5. OSINT data rows -------------------------------------------------------------
    rows = (
        await db.execute(
            sa_text(
                """
                SELECT o.id, o.created_at, c.created_by AS user_id,
                       COALESCE(pg_column_size(o.raw_data), 0)
                       + COALESCE(pg_column_size(o.processed_data), 0) AS bytes
                FROM osint_data o
                JOIN contacts c ON c.id = o.contact_id
                """
            )
        )
    ).mappings().all()
    for r in rows:
        out.append(
            {
                "marker": f"osint_data:{r['id']}",
                "user_id": r["user_id"],
                "module": "osint_enrichment",
                "provider": "openrouter",
                "prompt_tokens": _tokens(int(r["bytes"]) * 0.5),
                "completion_tokens": _tokens(r["bytes"]),
                "audio_seconds": None,
                "created_at": r["created_at"],
            }
        )

    # 6. Contact profile extractions/enrichments (profile_data JSON) ------------------
    rows = (
        await db.execute(
            sa_text(
                """
                SELECT c.id, COALESCE(c.updated_at, c.created_at) AS at, c.created_by AS user_id,
                       COALESCE(pg_column_size(c.profile_data), 0) AS bytes
                FROM contacts c
                WHERE c.profile_data IS NOT NULL
                """
            )
        )
    ).mappings().all()
    for r in rows:
        out.append(
            {
                "marker": f"contacts_profile:{r['id']}",
                "user_id": r["user_id"],
                "module": "osint_enrichment",
                "provider": "openrouter",
                "prompt_tokens": _tokens(int(r["bytes"]) * 0.5),
                "completion_tokens": _tokens(r["bytes"]),
                "audio_seconds": None,
                "created_at": r["at"],
            }
        )

    return out


# ---------------------------------------------------------------------------
# Preview / run
# ---------------------------------------------------------------------------

def _filter_candidates(
    candidates: List[Dict[str, Any]],
    cutoff: Dict[str, datetime],
    existing: set,
) -> Tuple[List[Dict[str, Any]], int, int]:
    """Returns (eligible, skipped_already_done, skipped_live_tracked)."""
    eligible: List[Dict[str, Any]] = []
    skipped_done = 0
    skipped_live = 0
    for c in candidates:
        if c["marker"] in existing:
            skipped_done += 1
            continue
        provider_cutoff = cutoff.get(c["provider"])
        if provider_cutoff is not None and c["created_at"] is not None and c["created_at"] >= provider_cutoff:
            skipped_live += 1
            continue
        eligible.append(c)
    return eligible, skipped_done, skipped_live


def _priced(c: Dict[str, Any]) -> Tuple[str, float]:
    """(assumed_model, estimated_cost_usd) for a candidate."""
    if c["provider"] == "whisper_local":
        return "whisper (locale)", 0.0
    if c["provider"] == "plaud":
        seconds = c.get("audio_seconds") or 0
        cost = (seconds / 60.0) * plaud_cost_per_audio_minute_usd()
        return settings.PLAUD_TRANSCRIBE_MODEL, cost
    model = assumed_model_for_module(c["module"])
    cost, _src = estimate_llm_cost_usd(model, c["prompt_tokens"], c["completion_tokens"])
    return model, cost


async def preview_backfill(db: AsyncSession) -> Dict[str, Any]:
    """Counts + estimated totals per module, without writing anything."""
    cutoff = await _live_tracking_cutoff(db)
    existing = await _existing_markers(db)
    candidates = await collect_candidates(db)
    eligible, skipped_done, skipped_live = _filter_candidates(candidates, cutoff, existing)

    per_module: Dict[str, Dict[str, Any]] = {}
    for c in eligible:
        model, cost = _priced(c)
        agg = per_module.setdefault(
            c["module"],
            {"module": c["module"], "assumed_model": model, "events": 0,
             "prompt_tokens": 0, "completion_tokens": 0, "est_cost_usd": 0.0},
        )
        agg["events"] += 1
        agg["prompt_tokens"] += c["prompt_tokens"]
        agg["completion_tokens"] += c["completion_tokens"]
        agg["est_cost_usd"] += cost

    return {
        "live_tracking_since": min(cutoff.values()).isoformat() if cutoff else None,
        "eligible_events": len(eligible),
        "already_backfilled": skipped_done,
        "covered_by_live_tracking": skipped_live,
        "per_module": [
            {**v, "est_cost_usd": round(v["est_cost_usd"], 6)}
            for v in sorted(per_module.values(), key=lambda x: -x["est_cost_usd"])
        ],
        "est_total_cost_usd": round(sum(v["est_cost_usd"] for v in per_module.values()), 6),
    }


async def run_backfill(db: AsyncSession) -> Dict[str, Any]:
    """Insert estimated usage events for every eligible historical artifact."""
    cutoff = await _live_tracking_cutoff(db)
    existing = await _existing_markers(db)
    candidates = await collect_candidates(db)
    eligible, skipped_done, skipped_live = _filter_candidates(candidates, cutoff, existing)

    inserted = 0
    total_cost = 0.0
    for c in eligible:
        model, cost = _priced(c)
        total_cost += cost
        db.add(
            AiUsageEvent(
                user_id=UUID(str(c["user_id"])) if c["user_id"] else None,
                module=c["module"],
                provider=c["provider"],
                model=model[:160],
                prompt_tokens=c["prompt_tokens"],
                completion_tokens=c["completion_tokens"],
                total_tokens=c["prompt_tokens"] + c["completion_tokens"],
                cost_usd=round(cost, 8),
                cost_source="backfill_estimate",
                audio_seconds=c["audio_seconds"],
                request_units=1.0,
                status="backfilled",
                duration_ms=None,
                extra={"backfill": c["marker"]},
                created_at=c["created_at"],
            )
        )
        inserted += 1
    await db.commit()

    logger.info(
        "usage backfill: inserted=%d skipped_done=%d skipped_live=%d est_cost=%.4f",
        inserted, skipped_done, skipped_live, total_cost,
    )
    return {
        "inserted": inserted,
        "already_backfilled": skipped_done,
        "covered_by_live_tracking": skipped_live,
        "est_total_cost_usd": round(total_cost, 6),
    }
