"""
Admin Usage router — superuser-only cost & storage accounting dashboard API.

Exposes precise per-user AI usage (cost per model / module / time bucket, all
buckets computed in Europe/Rome) and storage accounting per category
(meeting recordings, meeting documents, contact documents/photos, enrichment
and transcription data stored in Postgres, project task data), plus per-account
usage limits (informational by default, hard-blocking when `enforced`).
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import verify_token
from app.database import get_db
from app.models.usage import UserUsageLimit
from app.models.user import User
from app.services.ai_usage import (
    DEFAULT_DAILY_AI_COST_LIMIT_USD,
    DEFAULT_MONTHLY_AI_COST_LIMIT_USD,
    DEFAULT_STORAGE_LIMIT_BYTES,
    b2_storage_cost_per_gb_month_usd,
    db_storage_cost_per_gb_month_usd,
    get_day_ai_cost_usd,
    get_month_ai_cost_usd,
    module_label,
    rome_month_start_utc,
)
from app.services.usage_query import (
    STORAGE_CATEGORY_META,
    storage_by_user,
    usage_summary_data,
)

logger = logging.getLogger(__name__)
router = APIRouter()

_GB = 1_000_000_000.0


async def require_admin(current_user: User = Depends(verify_token)) -> User:
    """Only superusers (admin role) can access the Usage dashboard."""
    if not getattr(current_user, "is_superuser", False):
        raise HTTPException(status_code=403, detail="Riservato agli amministratori")
    return current_user


def _parse_instant(value: Optional[str], fallback: datetime) -> datetime:
    if not value:
        return fallback
    try:
        v = value.strip().replace("Z", "+00:00")
        # A '+' in an unencoded query string arrives as a space ("...T10:00:00 02:00")
        if " " in v and "+" not in v and v.count(":") >= 3:
            v = "+".join(v.rsplit(" ", 1))
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail=f"Data non valida: {value!r} (usa ISO 8601)")


def _parse_user_id(value: Optional[str]) -> Optional[UUID]:
    if not value:
        return None
    try:
        return UUID(value)
    except ValueError:
        raise HTTPException(status_code=400, detail="user_id non valido")


_ALLOWED_GRANULARITIES = {"hour", "day", "week", "month"}


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

@router.get("/users")
async def list_users(
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    result = await db.execute(
        select(User).order_by(User.created_at.asc())
    )
    users = result.scalars().all()
    return [
        {
            "id": str(u.id),
            "email": u.email,
            "full_name": u.full_name,
            "is_active": bool(u.is_active),
            "is_superuser": bool(u.is_superuser),
            "is_anonymous": bool(getattr(u, "is_anonymous", False)),
            "device_id": (u.device_id[:12] if getattr(u, "device_id", None) else None),
            "created_at": u.created_at.isoformat() if u.created_at else None,
        }
        for u in users
    ]


# ---------------------------------------------------------------------------
# AI usage summary
# ---------------------------------------------------------------------------

@router.get("/summary")
async def usage_summary(
    start: Optional[str] = Query(None, description="ISO UTC instant (inclusive)"),
    end: Optional[str] = Query(None, description="ISO UTC instant (exclusive)"),
    granularity: str = Query("day", description="hour | day | week | month"),
    user_id: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    now = datetime.now(timezone.utc)
    start_dt = _parse_instant(start, now - timedelta(days=1))
    end_dt = _parse_instant(end, now)
    if end_dt <= start_dt:
        raise HTTPException(status_code=400, detail="end deve essere successivo a start")
    gran = (granularity or "day").strip().lower()
    if gran not in _ALLOWED_GRANULARITIES:
        raise HTTPException(status_code=400, detail=f"granularity non valida: {granularity!r}")
    uid = _parse_user_id(user_id)
    return await usage_summary_data(db, start=start_dt, end=end_dt, granularity=gran, user_id=uid)


# ---------------------------------------------------------------------------
# Raw events (drill-down / audit)
# ---------------------------------------------------------------------------

@router.get("/events")
async def usage_events(
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    user_id: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    now = datetime.now(timezone.utc)
    start_dt = _parse_instant(start, now - timedelta(days=1))
    end_dt = _parse_instant(end, now)
    uid = _parse_user_id(user_id)

    where_user = "AND e.user_id = :uid" if uid else ""
    params: Dict[str, Any] = {
        "start": start_dt,
        "end": end_dt,
        "limit": limit,
        "offset": offset,
    }
    if uid:
        params["uid"] = str(uid)

    rows = (
        await db.execute(
            sa_text(
                f"""
                SELECT e.id, e.user_id, u.email, e.module, e.provider, e.model,
                       e.prompt_tokens, e.completion_tokens, e.total_tokens,
                       e.cost_usd, e.cost_source, e.audio_seconds, e.request_units,
                       e.status, e.duration_ms, e.created_at
                FROM ai_usage_events e
                LEFT JOIN users u ON u.id = e.user_id
                WHERE e.created_at >= :start AND e.created_at < :end {where_user}
                ORDER BY e.created_at DESC
                LIMIT :limit OFFSET :offset
                """
            ),
            params,
        )
    ).mappings().all()

    return [
        {
            "id": str(r["id"]),
            "user_id": str(r["user_id"]) if r["user_id"] else None,
            "email": r["email"],
            "module": r["module"],
            "module_label": module_label(r["module"]),
            "provider": r["provider"],
            "model": r["model"],
            "prompt_tokens": int(r["prompt_tokens"] or 0),
            "completion_tokens": int(r["completion_tokens"] or 0),
            "total_tokens": int(r["total_tokens"] or 0),
            "cost_usd": float(r["cost_usd"] or 0),
            "cost_source": r["cost_source"],
            "audio_seconds": float(r["audio_seconds"]) if r["audio_seconds"] is not None else None,
            "request_units": float(r["request_units"] or 1),
            "status": r["status"],
            "duration_ms": r["duration_ms"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Usage sessions (activity grouped by inactivity gaps) + usage patterns
# ---------------------------------------------------------------------------

@router.get("/sessions")
async def usage_sessions(
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    user_id: Optional[str] = Query(None),
    gap_minutes: int = Query(30, ge=1, le=240, description="Inactivity gap that splits two sessions"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """
    Consumption per usage session: consecutive AI events of the same user are
    grouped into one session until there is an inactivity gap of `gap_minutes`.
    Returns exact start/end instants (UTC; render in Europe/Rome client-side),
    duration, cost, tokens and the modules touched in each session.
    """
    now = datetime.now(timezone.utc)
    start_dt = _parse_instant(start, now - timedelta(days=1))
    end_dt = _parse_instant(end, now)
    if end_dt <= start_dt:
        raise HTTPException(status_code=400, detail="end deve essere successivo a start")
    uid = _parse_user_id(user_id)

    where_user = "AND e.user_id = :uid" if uid else ""
    params: Dict[str, Any] = {
        "start": start_dt,
        "end": end_dt,
        "gap": gap_minutes,
        "limit": limit,
        "offset": offset,
    }
    if uid:
        params["uid"] = str(uid)

    rows = (
        await db.execute(
            sa_text(
                f"""
                WITH ordered AS (
                  SELECT e.user_id, e.created_at, e.cost_usd, e.total_tokens,
                         e.audio_seconds, e.module, e.duration_ms,
                         LAG(e.created_at) OVER (PARTITION BY e.user_id ORDER BY e.created_at) AS prev_at
                  FROM ai_usage_events e
                  WHERE e.created_at >= :start AND e.created_at < :end {where_user}
                ),
                marked AS (
                  SELECT *,
                         CASE
                           WHEN prev_at IS NULL
                             OR created_at - prev_at > make_interval(mins => :gap)
                           THEN 1 ELSE 0
                         END AS is_new
                  FROM ordered
                ),
                numbered AS (
                  SELECT *,
                         SUM(is_new) OVER (
                           PARTITION BY user_id ORDER BY created_at
                           ROWS UNBOUNDED PRECEDING
                         ) AS session_seq
                  FROM marked
                )
                SELECT n.user_id, u.email, u.full_name, u.created_at AS registered_at,
                       MIN(n.created_at) AS started_at,
                       MAX(n.created_at) AS ended_at,
                       COUNT(*) AS events,
                       COALESCE(SUM(n.cost_usd), 0) AS cost_usd,
                       COALESCE(SUM(n.total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(n.audio_seconds), 0) AS audio_seconds,
                       COALESCE(SUM(n.duration_ms), 0) AS ai_duration_ms,
                       ARRAY_AGG(DISTINCT n.module) AS modules
                FROM numbered n
                LEFT JOIN users u ON u.id = n.user_id
                GROUP BY n.user_id, u.email, u.full_name, u.created_at, n.session_seq
                ORDER BY started_at DESC
                LIMIT :limit OFFSET :offset
                """
            ),
            params,
        )
    ).mappings().all()

    out = []
    for r in rows:
        started = r["started_at"]
        ended = r["ended_at"]
        out.append(
            {
                "user_id": str(r["user_id"]) if r["user_id"] else None,
                "email": r["email"],
                "full_name": r["full_name"],
                "registered_at": r["registered_at"].isoformat() if r["registered_at"] else None,
                "started_at": started.isoformat() if started else None,
                "ended_at": ended.isoformat() if ended else None,
                "duration_seconds": (
                    max(0.0, (ended - started).total_seconds()) if started and ended else 0.0
                ),
                "events": int(r["events"]),
                "cost_usd": float(r["cost_usd"]),
                "total_tokens": int(r["total_tokens"]),
                "audio_seconds": float(r["audio_seconds"]),
                "ai_duration_ms": int(r["ai_duration_ms"]),
                "modules": [
                    {"module": m, "label": module_label(m)} for m in (r["modules"] or []) if m
                ],
            }
        )
    return {"gap_minutes": gap_minutes, "sessions": out}


@router.get("/patterns")
async def usage_patterns(
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    user_id: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """
    Usage patterns: events/cost/tokens per (ISO weekday × hour of day) computed
    on the Europe/Rome wall clock, so daily/weekly habits are visible at a glance.
    """
    now = datetime.now(timezone.utc)
    start_dt = _parse_instant(start, now - timedelta(days=7))
    end_dt = _parse_instant(end, now)
    if end_dt <= start_dt:
        raise HTTPException(status_code=400, detail="end deve essere successivo a start")
    uid = _parse_user_id(user_id)

    where_user = "AND e.user_id = :uid" if uid else ""
    params: Dict[str, Any] = {"start": start_dt, "end": end_dt}
    if uid:
        params["uid"] = str(uid)

    rows = (
        await db.execute(
            sa_text(
                f"""
                SELECT
                  EXTRACT(ISODOW FROM timezone('Europe/Rome', e.created_at))::int AS dow,
                  EXTRACT(HOUR FROM timezone('Europe/Rome', e.created_at))::int AS hour,
                  COUNT(*) AS events,
                  COALESCE(SUM(e.cost_usd), 0) AS cost_usd,
                  COALESCE(SUM(e.total_tokens), 0) AS total_tokens
                FROM ai_usage_events e
                WHERE e.created_at >= :start AND e.created_at < :end {where_user}
                GROUP BY 1, 2
                ORDER BY 1, 2
                """
            ),
            params,
        )
    ).mappings().all()

    return {
        "timezone": "Europe/Rome",
        "cells": [
            {
                "dow": int(r["dow"]),  # 1 = Monday … 7 = Sunday (ISO)
                "hour": int(r["hour"]),
                "events": int(r["events"]),
                "cost_usd": float(r["cost_usd"]),
                "total_tokens": int(r["total_tokens"]),
            }
            for r in rows
        ],
    }


# ---------------------------------------------------------------------------
# Storage accounting
# ---------------------------------------------------------------------------


@router.get("/storage")
async def storage_summary(
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    per_user = await storage_by_user(db)

    users_rows = (await db.execute(select(User))).scalars().all()
    users_by_id = {str(u.id): u for u in users_rows}

    b2_rate = b2_storage_cost_per_gb_month_usd()
    db_rate = db_storage_cost_per_gb_month_usd()

    users_out: List[Dict[str, Any]] = []
    grand_total_bytes = 0
    grand_total_cost = 0.0
    category_totals: Dict[str, Dict[str, Any]] = {
        k: {"bytes": 0, "items": 0, "unknown_items": 0} for k in STORAGE_CATEGORY_META
    }

    for uid_key, cats in per_user.items():
        u = users_by_id.get(uid_key)
        total_bytes = 0
        total_cost = 0.0
        cat_list: List[Dict[str, Any]] = []
        for cat_key, meta in STORAGE_CATEGORY_META.items():
            data = cats.get(cat_key, {"bytes": 0, "items": 0, "unknown_items": 0})
            rate = b2_rate if meta["backend"] == "b2" else db_rate
            monthly_cost = (data["bytes"] / _GB) * rate
            total_bytes += data["bytes"]
            total_cost += monthly_cost
            category_totals[cat_key]["bytes"] += data["bytes"]
            category_totals[cat_key]["items"] += data["items"]
            category_totals[cat_key]["unknown_items"] += data["unknown_items"]
            cat_list.append(
                {
                    "category": cat_key,
                    "label": meta["label"],
                    "backend": meta["backend"],
                    "bytes": data["bytes"],
                    "items": data["items"],
                    "unknown_items": data["unknown_items"],
                    "est_monthly_cost_usd": round(monthly_cost, 6),
                }
            )
        grand_total_bytes += total_bytes
        grand_total_cost += total_cost
        users_out.append(
            {
                "user_id": uid_key if uid_key != "__none__" else None,
                "email": u.email if u else None,
                "full_name": u.full_name if u else None,
                "total_bytes": total_bytes,
                "est_monthly_cost_usd": round(total_cost, 6),
                "categories": cat_list,
            }
        )

    users_out.sort(key=lambda x: x["total_bytes"], reverse=True)

    return {
        "rates": {
            "b2_usd_per_gb_month": b2_rate,
            "db_usd_per_gb_month": db_rate,
        },
        "totals": {
            "bytes": grand_total_bytes,
            "est_monthly_cost_usd": round(grand_total_cost, 6),
        },
        "category_totals": [
            {
                "category": k,
                "label": STORAGE_CATEGORY_META[k]["label"],
                "backend": STORAGE_CATEGORY_META[k]["backend"],
                **v,
                "est_monthly_cost_usd": round(
                    (v["bytes"] / _GB)
                    * (b2_rate if STORAGE_CATEGORY_META[k]["backend"] == "b2" else db_rate),
                    6,
                ),
            }
            for k, v in category_totals.items()
        ],
        "users": users_out,
    }


def _b2_key_from_stored_value(value: str) -> Optional[str]:
    """Extract the B2 object key from `b2:<key>` values or stored B2 URLs."""
    v = (value or "").strip()
    if not v:
        return None
    if v.startswith("b2:"):
        key = v[3:].lstrip("/")
        return key or None
    if v.startswith("http"):
        try:
            path = unquote(urlparse(v).path).lstrip("/")
        except Exception:
            return None
        if not path:
            return None
        # Path-style URLs include the bucket as the first segment; strip it when present.
        from app.utils.political_b2_storage import effective_meeting_b2_bucket

        bucket_name = effective_meeting_b2_bucket()
        if path.startswith(f"{bucket_name}/"):
            path = path[len(bucket_name) + 1 :]
        return path or None
    return None


@router.post("/storage/recompute")
async def storage_recompute(
    limit: int = Query(300, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """
    Backfill missing object sizes (uploads made before size tracking existed)
    by HEAD-requesting the objects on Backblaze B2.
    """
    import asyncio

    from app.models.contact import Contact
    from app.models.meeting import Meeting
    from app.utils.political_b2_storage import effective_meeting_b2_bucket, get_political_s3_client

    try:
        client = get_political_s3_client()
        bucket_name = effective_meeting_b2_bucket()
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"B2 non configurato: {e}")

    def _head_size(key: str) -> Optional[int]:
        try:
            resp = client.head_object(Bucket=bucket_name, Key=key)
            return int(resp.get("ContentLength") or 0)
        except Exception:
            return None

    updated_meetings = 0
    failed_meetings = 0
    meetings = (
        (
            await db.execute(
                select(Meeting)
                .where(Meeting.audio_file_path.isnot(None), Meeting.audio_file_size.is_(None))
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    for m in meetings:
        key = _b2_key_from_stored_value(m.audio_file_path or "")
        if not key:
            failed_meetings += 1
            continue
        size = await asyncio.to_thread(_head_size, key)
        if size is not None and size > 0:
            m.audio_file_size = size
            updated_meetings += 1
        else:
            failed_meetings += 1

    updated_photos = 0
    failed_photos = 0
    contacts = (
        (
            await db.execute(
                select(Contact)
                .where(Contact.profile_photo_path.isnot(None), Contact.profile_photo_size.is_(None))
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    for c in contacts:
        key = _b2_key_from_stored_value(c.profile_photo_path or "")
        if not key:
            failed_photos += 1
            continue
        size = await asyncio.to_thread(_head_size, key)
        if size is not None and size > 0:
            c.profile_photo_size = size
            updated_photos += 1
        else:
            failed_photos += 1

    await db.commit()
    return {
        "updated_meeting_recordings": updated_meetings,
        "failed_meeting_recordings": failed_meetings,
        "updated_contact_photos": updated_photos,
        "failed_contact_photos": failed_photos,
    }


# ---------------------------------------------------------------------------
# Historical backfill (reconstruct pre-tracking usage from DB artifacts)
# ---------------------------------------------------------------------------

@router.get("/backfill/preview")
async def backfill_preview(
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """
    Dry-run: how many historical AI artifacts (chats, analyses, transcriptions,
    enrichments) can be converted into estimated usage events, per module,
    without writing anything.
    """
    from app.services.usage_backfill import preview_backfill

    return await preview_backfill(db)


@router.post("/backfill/run")
async def backfill_run(
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """
    Insert estimated usage events for every historical artifact not yet
    backfilled and not already covered by live tracking. Idempotent: each
    artifact is marked (extra->>'backfill') and never inserted twice.
    """
    from app.services.usage_backfill import run_backfill

    return await run_backfill(db)


# ---------------------------------------------------------------------------
# OpenRouter account reconciliation (exact billed numbers from the provider)
# ---------------------------------------------------------------------------

@router.get("/openrouter")
async def openrouter_account(
    _admin: User = Depends(require_admin),
):
    """
    Live account data straight from OpenRouter:
      - key:      usage billed to the platform API key (works with the normal key)
      - credits:  credits purchased vs used, whole account
      - activity: exact per-day per-model history, last 30 completed UTC days
                  (requires a provisioning/management key in
                   OPENROUTER_PROVISIONING_KEY; the normal key returns 401)
    This is account-wide ground truth to reconcile the per-user estimates with.
    """
    import httpx

    from app.core.config import settings

    api_key = (getattr(settings, "OPENROUTER_API_KEY", "") or "").strip()
    prov_key = (os.getenv("OPENROUTER_PROVISIONING_KEY") or "").strip()
    base = (getattr(settings, "OPENROUTER_BASE_URL", "") or "https://openrouter.ai/api/v1").rstrip("/")

    if not api_key and not prov_key:
        raise HTTPException(status_code=503, detail="OPENROUTER_API_KEY non configurata")

    out: Dict[str, Any] = {"key": None, "credits": None, "activity": None, "errors": {}}

    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
        async def fetch(path: str, key: str) -> Any:
            r = await client.get(f"{base}{path}", headers={"Authorization": f"Bearer {key}"})
            r.raise_for_status()
            return r.json()

        if api_key:
            try:
                out["key"] = (await fetch("/key", api_key)).get("data")
            except Exception as e:
                out["errors"]["key"] = str(e)[:200]
            try:
                out["credits"] = (await fetch("/credits", api_key)).get("data")
            except Exception as e:
                out["errors"]["credits"] = str(e)[:200]

        activity_key = prov_key or api_key
        if activity_key:
            try:
                out["activity"] = (await fetch("/activity", activity_key)).get("data")
            except Exception as e:
                out["errors"]["activity"] = (
                    "Richiede una provisioning key (env OPENROUTER_PROVISIONING_KEY): "
                    + str(e)[:160]
                )

    return out


# ---------------------------------------------------------------------------
# Per-account limits (restrictions)
# ---------------------------------------------------------------------------

class LimitBody(BaseModel):
    daily_ai_cost_limit_usd: Optional[float] = Field(None, ge=0)
    monthly_ai_cost_limit_usd: Optional[float] = Field(None, ge=0)
    storage_limit_bytes: Optional[int] = Field(None, ge=0)
    ai_enabled: bool = True
    enforced: bool = False
    notes: Optional[str] = None


@router.get("/limit-defaults")
async def limit_defaults(_admin: User = Depends(require_admin)):
    """
    Recommended starting values for a brand-new client's limits (see the
    reasoning next to the constants in services/ai_usage.py). The admin UI
    pre-fills a client's first limit form with these instead of a blank/zero
    form, and offers a button to reset back to them at any time.
    """
    return {
        "daily_ai_cost_limit_usd": DEFAULT_DAILY_AI_COST_LIMIT_USD,
        "monthly_ai_cost_limit_usd": DEFAULT_MONTHLY_AI_COST_LIMIT_USD,
        "storage_limit_bytes": DEFAULT_STORAGE_LIMIT_BYTES,
    }


@router.get("/limits")
async def list_limits(
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    rows = (await db.execute(select(UserUsageLimit))).scalars().all()
    out = []
    for r in rows:
        day_spend = await get_day_ai_cost_usd(db, r.user_id)
        month_spend = await get_month_ai_cost_usd(db, r.user_id)
        out.append(
            {
                "user_id": str(r.user_id),
                "daily_ai_cost_limit_usd": (
                    float(r.daily_ai_cost_limit_usd) if r.daily_ai_cost_limit_usd is not None else None
                ),
                "monthly_ai_cost_limit_usd": (
                    float(r.monthly_ai_cost_limit_usd) if r.monthly_ai_cost_limit_usd is not None else None
                ),
                "storage_limit_bytes": r.storage_limit_bytes,
                "ai_enabled": bool(r.ai_enabled),
                "enforced": bool(r.enforced),
                "notes": r.notes,
                "day_spend_usd": round(day_spend, 6),
                "month_spend_usd": round(month_spend, 6),
                "month_start_utc": rome_month_start_utc().isoformat(),
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
        )
    return out


@router.put("/limits/{user_id}")
async def upsert_limit(
    user_id: str,
    body: LimitBody,
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    uid = _parse_user_id(user_id)
    if uid is None:
        raise HTTPException(status_code=400, detail="user_id richiesto")
    target = (await db.execute(select(User).where(User.id == uid))).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="Utente non trovato")

    row = await db.get(UserUsageLimit, uid)
    if row is None:
        row = UserUsageLimit(user_id=uid)
        db.add(row)
    row.daily_ai_cost_limit_usd = body.daily_ai_cost_limit_usd
    row.monthly_ai_cost_limit_usd = body.monthly_ai_cost_limit_usd
    row.storage_limit_bytes = body.storage_limit_bytes
    row.ai_enabled = body.ai_enabled
    row.enforced = body.enforced
    row.notes = (body.notes or "").strip() or None
    await db.commit()

    day_spend = await get_day_ai_cost_usd(db, uid)
    month_spend = await get_month_ai_cost_usd(db, uid)
    return {
        "user_id": str(uid),
        "daily_ai_cost_limit_usd": (
            float(row.daily_ai_cost_limit_usd) if row.daily_ai_cost_limit_usd is not None else None
        ),
        "monthly_ai_cost_limit_usd": (
            float(row.monthly_ai_cost_limit_usd) if row.monthly_ai_cost_limit_usd is not None else None
        ),
        "storage_limit_bytes": row.storage_limit_bytes,
        "ai_enabled": bool(row.ai_enabled),
        "enforced": bool(row.enforced),
        "notes": row.notes,
        "day_spend_usd": round(day_spend, 6),
        "month_spend_usd": round(month_spend, 6),
    }


@router.delete("/limits/{user_id}")
async def delete_limit(
    user_id: str,
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    uid = _parse_user_id(user_id)
    row = await db.get(UserUsageLimit, uid)
    if row is not None:
        await db.delete(row)
        await db.commit()
    return {"status": "deleted"}
