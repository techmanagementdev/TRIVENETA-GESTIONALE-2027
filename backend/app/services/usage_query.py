"""
Shared usage-accounting queries used by both the admin Usage dashboard
(`app/routers/admin_usage.py`, any user_id) and the self-service usage API
(`app/routers/usage_me.py`, forced to the caller's own user_id).

Kept here so the two routers don't duplicate the same SQL.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional
from uuid import UUID

from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.ai_usage import MODULE_LABELS, module_label

PROVIDER_LABELS: Dict[str, str] = {
    "openrouter": "OpenRouter (LLM cloud)",
    "ollama": "Ollama (LLM locale)",
    "whisper_local": "Whisper (trascrizione locale)",
    "plaud": "Plaud (trascrizione cloud)",
    "tavily": "Tavily (ricerca web)",
}

_ALLOWED_GRANULARITIES = {"hour", "day", "week", "month"}


async def usage_summary_data(
    db: AsyncSession,
    *,
    start: datetime,
    end: datetime,
    granularity: str,
    user_id: Optional[UUID] = None,
) -> Dict[str, Any]:
    gran = (granularity or "day").strip().lower()
    if gran not in _ALLOWED_GRANULARITIES:
        gran = "day"

    where_user = "AND e.user_id = :uid" if user_id else ""
    params: Dict[str, Any] = {"start": start, "end": end}
    if user_id:
        params["uid"] = str(user_id)

    base_where = f"e.created_at >= :start AND e.created_at < :end {where_user}"

    totals_row = (
        await db.execute(
            sa_text(
                f"""
                SELECT
                  COALESCE(SUM(e.cost_usd), 0) AS cost_usd,
                  COALESCE(SUM(e.prompt_tokens), 0) AS prompt_tokens,
                  COALESCE(SUM(e.completion_tokens), 0) AS completion_tokens,
                  COALESCE(SUM(e.total_tokens), 0) AS total_tokens,
                  COUNT(*) AS events,
                  COALESCE(SUM(e.audio_seconds), 0) AS audio_seconds,
                  COALESCE(SUM(e.request_units) FILTER (WHERE e.provider = 'tavily'), 0) AS tavily_credits
                FROM ai_usage_events e
                WHERE {base_where}
                """
            ),
            params,
        )
    ).mappings().one()

    by_model = (
        await db.execute(
            sa_text(
                f"""
                SELECT e.model, e.provider,
                       COALESCE(SUM(e.cost_usd), 0) AS cost_usd,
                       COALESCE(SUM(e.prompt_tokens), 0) AS prompt_tokens,
                       COALESCE(SUM(e.completion_tokens), 0) AS completion_tokens,
                       COALESCE(SUM(e.total_tokens), 0) AS total_tokens,
                       COUNT(*) AS events
                FROM ai_usage_events e
                WHERE {base_where}
                GROUP BY e.model, e.provider
                ORDER BY cost_usd DESC, total_tokens DESC
                """
            ),
            params,
        )
    ).mappings().all()

    by_module = (
        await db.execute(
            sa_text(
                f"""
                SELECT e.module,
                       COALESCE(SUM(e.cost_usd), 0) AS cost_usd,
                       COALESCE(SUM(e.total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(e.audio_seconds), 0) AS audio_seconds,
                       COUNT(*) AS events
                FROM ai_usage_events e
                WHERE {base_where}
                GROUP BY e.module
                ORDER BY cost_usd DESC, total_tokens DESC
                """
            ),
            params,
        )
    ).mappings().all()

    by_user = (
        await db.execute(
            sa_text(
                f"""
                SELECT e.user_id, u.email, u.full_name,
                       COALESCE(SUM(e.cost_usd), 0) AS cost_usd,
                       COALESCE(SUM(e.prompt_tokens), 0) AS prompt_tokens,
                       COALESCE(SUM(e.completion_tokens), 0) AS completion_tokens,
                       COALESCE(SUM(e.total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(e.audio_seconds), 0) AS audio_seconds,
                       COUNT(*) AS events
                FROM ai_usage_events e
                LEFT JOIN users u ON u.id = e.user_id
                WHERE {base_where}
                GROUP BY e.user_id, u.email, u.full_name
                ORDER BY cost_usd DESC, total_tokens DESC
                """
            ),
            params,
        )
    ).mappings().all()

    by_user_module = (
        await db.execute(
            sa_text(
                f"""
                SELECT e.user_id, e.module,
                       COALESCE(SUM(e.cost_usd), 0) AS cost_usd,
                       COALESCE(SUM(e.total_tokens), 0) AS total_tokens,
                       COUNT(*) AS events
                FROM ai_usage_events e
                WHERE {base_where}
                GROUP BY e.user_id, e.module
                ORDER BY cost_usd DESC
                """
            ),
            params,
        )
    ).mappings().all()

    timeseries = (
        await db.execute(
            sa_text(
                f"""
                SELECT
                  to_char(
                    date_trunc(:gran, timezone('Europe/Rome', e.created_at)),
                    'YYYY-MM-DD"T"HH24:MI:SS'
                  ) AS bucket,
                  COALESCE(SUM(e.cost_usd), 0) AS cost_usd,
                  COALESCE(SUM(e.total_tokens), 0) AS total_tokens,
                  COUNT(*) AS events
                FROM ai_usage_events e
                WHERE {base_where}
                GROUP BY 1
                ORDER BY 1
                """
            ),
            {**params, "gran": gran},
        )
    ).mappings().all()

    timeseries_by_module = (
        await db.execute(
            sa_text(
                f"""
                SELECT
                  to_char(
                    date_trunc(:gran, timezone('Europe/Rome', e.created_at)),
                    'YYYY-MM-DD"T"HH24:MI:SS'
                  ) AS bucket,
                  e.module,
                  COALESCE(SUM(e.cost_usd), 0) AS cost_usd,
                  COALESCE(SUM(e.total_tokens), 0) AS total_tokens,
                  COUNT(*) AS events
                FROM ai_usage_events e
                WHERE {base_where}
                GROUP BY 1, 2
                ORDER BY 1
                """
            ),
            {**params, "gran": gran},
        )
    ).mappings().all()

    by_cost_source = (
        await db.execute(
            sa_text(
                f"""
                SELECT e.cost_source,
                       COALESCE(SUM(e.cost_usd), 0) AS cost_usd,
                       COUNT(*) AS events
                FROM ai_usage_events e
                WHERE {base_where}
                GROUP BY e.cost_source
                ORDER BY cost_usd DESC
                """
            ),
            params,
        )
    ).mappings().all()

    return {
        "range": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "granularity": gran,
            "timezone": "Europe/Rome",
        },
        "totals": {
            "cost_usd": float(totals_row["cost_usd"]),
            "prompt_tokens": int(totals_row["prompt_tokens"]),
            "completion_tokens": int(totals_row["completion_tokens"]),
            "total_tokens": int(totals_row["total_tokens"]),
            "events": int(totals_row["events"]),
            "audio_seconds": float(totals_row["audio_seconds"]),
            "tavily_credits": float(totals_row["tavily_credits"]),
        },
        "by_model": [
            {
                "model": r["model"],
                "provider": r["provider"],
                "provider_label": PROVIDER_LABELS.get(r["provider"], r["provider"]),
                "cost_usd": float(r["cost_usd"]),
                "prompt_tokens": int(r["prompt_tokens"]),
                "completion_tokens": int(r["completion_tokens"]),
                "total_tokens": int(r["total_tokens"]),
                "events": int(r["events"]),
            }
            for r in by_model
        ],
        "by_module": [
            {
                "module": r["module"],
                "label": module_label(r["module"]),
                "cost_usd": float(r["cost_usd"]),
                "total_tokens": int(r["total_tokens"]),
                "audio_seconds": float(r["audio_seconds"]),
                "events": int(r["events"]),
            }
            for r in by_module
        ],
        "by_user": [
            {
                "user_id": str(r["user_id"]) if r["user_id"] else None,
                "email": r["email"],
                "full_name": r["full_name"],
                "cost_usd": float(r["cost_usd"]),
                "prompt_tokens": int(r["prompt_tokens"]),
                "completion_tokens": int(r["completion_tokens"]),
                "total_tokens": int(r["total_tokens"]),
                "audio_seconds": float(r["audio_seconds"]),
                "events": int(r["events"]),
            }
            for r in by_user
        ],
        "by_user_module": [
            {
                "user_id": str(r["user_id"]) if r["user_id"] else None,
                "module": r["module"],
                "label": module_label(r["module"]),
                "cost_usd": float(r["cost_usd"]),
                "total_tokens": int(r["total_tokens"]),
                "events": int(r["events"]),
            }
            for r in by_user_module
        ],
        "timeseries": [
            {
                "bucket": r["bucket"],
                "cost_usd": float(r["cost_usd"]),
                "total_tokens": int(r["total_tokens"]),
                "events": int(r["events"]),
            }
            for r in timeseries
        ],
        "timeseries_by_module": [
            {
                "bucket": r["bucket"],
                "module": r["module"],
                "label": module_label(r["module"]),
                "cost_usd": float(r["cost_usd"]),
                "total_tokens": int(r["total_tokens"]),
                "events": int(r["events"]),
            }
            for r in timeseries_by_module
        ],
        "by_cost_source": [
            {"cost_source": r["cost_source"], "cost_usd": float(r["cost_usd"]), "events": int(r["events"])}
            for r in by_cost_source
        ],
        "module_labels": MODULE_LABELS,
    }


STORAGE_CATEGORY_META: Dict[str, Dict[str, Any]] = {
    "meeting_recordings": {"label": "Registrazioni riunioni (audio)", "backend": "b2"},
    "meeting_documents": {"label": "Documenti riunioni", "backend": "b2"},
    "contact_documents": {"label": "Documenti contatti", "backend": "b2"},
    "contact_photos": {"label": "Foto profilo contatti", "backend": "b2"},
    "enrichment_db": {"label": "Arricchimento OSINT & profili (DB)", "backend": "db"},
    "transcriptions_db": {"label": "Trascrizioni & analisi riunioni (DB)", "backend": "db"},
    "tasks_db": {"label": "Attività progetti (DB)", "backend": "db"},
    "chat_sessions_db": {"label": "Sessioni chat AI (DB)", "backend": "db"},
}


async def storage_by_user(
    db: AsyncSession, *, user_id: Optional[UUID] = None
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """
    Returns {user_id: {category: {"bytes": int, "items": int, "unknown_items": int}}}.
    unknown_items = stored objects whose size is not yet known (needs recompute).

    Always aggregates across every user (the underlying GROUP BY queries are
    cheap at this platform's scale) and filters the result down to `user_id`
    when given, rather than special-casing each of the 8 category queries
    with a WHERE clause.
    """
    import logging

    logger = logging.getLogger(__name__)

    out: Dict[str, Dict[str, Dict[str, Any]]] = {}

    def bucket(uid: Any, category: str, nbytes: Any, items: Any, unknown: Any = 0) -> None:
        key = str(uid) if uid else "__none__"
        cat = out.setdefault(key, {}).setdefault(
            category, {"bytes": 0, "items": 0, "unknown_items": 0}
        )
        cat["bytes"] += int(nbytes or 0)
        cat["items"] += int(items or 0)
        cat["unknown_items"] += int(unknown or 0)

    queries = [
        (
            "meeting_recordings",
            """
            SELECT m.created_by AS uid,
                   COALESCE(SUM(m.audio_file_size), 0) AS bytes,
                   COUNT(*) FILTER (WHERE m.audio_file_path IS NOT NULL) AS items,
                   COUNT(*) FILTER (WHERE m.audio_file_path IS NOT NULL AND m.audio_file_size IS NULL) AS unknown
            FROM meetings m
            GROUP BY m.created_by
            """,
        ),
        (
            "meeting_documents",
            """
            SELECT m.created_by AS uid,
                   COALESCE(SUM(md.file_size), 0) AS bytes,
                   COUNT(*) AS items,
                   COUNT(*) FILTER (WHERE md.file_size IS NULL) AS unknown
            FROM meeting_documents md
            JOIN meetings m ON m.id = md.meeting_id
            GROUP BY m.created_by
            """,
        ),
        (
            "contact_documents",
            """
            SELECT c.created_by AS uid,
                   COALESCE(SUM(cd.file_size), 0) AS bytes,
                   COUNT(*) AS items,
                   COUNT(*) FILTER (WHERE cd.file_size IS NULL) AS unknown
            FROM contact_documents cd
            JOIN contacts c ON c.id = cd.contact_id
            GROUP BY c.created_by
            """,
        ),
        (
            "contact_photos",
            """
            SELECT c.created_by AS uid,
                   COALESCE(SUM(c.profile_photo_size), 0) AS bytes,
                   COUNT(*) FILTER (WHERE c.profile_photo_path IS NOT NULL) AS items,
                   COUNT(*) FILTER (WHERE c.profile_photo_path IS NOT NULL AND c.profile_photo_size IS NULL) AS unknown
            FROM contacts c
            GROUP BY c.created_by
            """,
        ),
        (
            "enrichment_db",
            """
            SELECT uid, SUM(bytes) AS bytes, SUM(items) AS items, 0 AS unknown FROM (
              SELECT c.created_by AS uid,
                     COALESCE(SUM(pg_column_size(c.profile_data)), 0) AS bytes,
                     COUNT(*) FILTER (WHERE c.profile_data IS NOT NULL) AS items
              FROM contacts c GROUP BY c.created_by
              UNION ALL
              SELECT c.created_by AS uid,
                     COALESCE(SUM(COALESCE(pg_column_size(o.raw_data), 0) + COALESCE(pg_column_size(o.processed_data), 0)), 0) AS bytes,
                     COUNT(*) AS items
              FROM osint_data o JOIN contacts c ON c.id = o.contact_id
              GROUP BY c.created_by
            ) t GROUP BY uid
            """,
        ),
        (
            "transcriptions_db",
            """
            SELECT uid, SUM(bytes) AS bytes, SUM(items) AS items, 0 AS unknown FROM (
              SELECT m.created_by AS uid,
                     COALESCE(SUM(
                       COALESCE(pg_column_size(m.transcription), 0)
                       + COALESCE(pg_column_size(m.transcription_diarized), 0)
                       + COALESCE(pg_column_size(m.transcription_summary), 0)
                       + COALESCE(pg_column_size(m.ai_summary), 0)
                     ), 0) AS bytes,
                     COUNT(*) FILTER (WHERE m.transcription IS NOT NULL) AS items
              FROM meetings m GROUP BY m.created_by
              UNION ALL
              SELECT m.created_by AS uid,
                     COALESCE(SUM(pg_column_size(ma.data)), 0) AS bytes,
                     COUNT(*) AS items
              FROM meeting_analysis ma JOIN meetings m ON m.id = ma.meeting_id
              GROUP BY m.created_by
            ) t GROUP BY uid
            """,
        ),
        (
            "tasks_db",
            """
            SELECT t.created_by AS uid,
                   COALESCE(SUM(
                     COALESCE(pg_column_size(t.name), 0)
                     + COALESCE(pg_column_size(t.description), 0)
                     + COALESCE(pg_column_size(t.note), 0)
                   ), 0) AS bytes,
                   COUNT(*) AS items,
                   0 AS unknown
            FROM tasks t
            GROUP BY t.created_by
            """,
        ),
        (
            "chat_sessions_db",
            """
            SELECT uid, SUM(bytes) AS bytes, SUM(items) AS items, 0 AS unknown FROM (
              SELECT s.user_id AS uid,
                     COALESCE(SUM(COALESCE(pg_column_size(s.messages), 0) + COALESCE(pg_column_size(s.summary), 0)), 0) AS bytes,
                     COUNT(*) AS items
              FROM chat_sessions s GROUP BY s.user_id
              UNION ALL
              SELECT s.user_id AS uid,
                     COALESCE(SUM(COALESCE(pg_column_size(s.messages), 0) + COALESCE(pg_column_size(s.summary), 0)), 0) AS bytes,
                     COUNT(*) AS items
              FROM contact_chat_sessions s GROUP BY s.user_id
            ) t GROUP BY uid
            """,
        ),
    ]

    for category, sql in queries:
        try:
            rows = (await db.execute(sa_text(sql))).mappings().all()
        except Exception:
            logger.exception("storage aggregate failed for category=%s (skipped)", category)
            continue
        for r in rows:
            bucket(r["uid"], category, r["bytes"], r["items"], r.get("unknown", 0))

    if user_id is not None:
        key = str(user_id)
        return {key: out.get(key, {})}
    return out
