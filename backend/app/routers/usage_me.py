"""
Self-service usage router — every authenticated user can see their own AI
spend, storage use, and account limits (no admin/superuser check). Read-only:
limit edits stay admin-only (see `app/routers/admin_usage.py`).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import verify_token
from app.database import get_db
from app.models.user import User
from app.models.usage import UserUsageLimit
from app.services.ai_usage import get_day_ai_cost_usd, get_month_ai_cost_usd, rome_month_start_utc
from app.services.usage_query import STORAGE_CATEGORY_META, storage_by_user, usage_summary_data

router = APIRouter()

_GB = 1_000_000_000.0


def _parse_instant(value: Optional[str], fallback: datetime) -> datetime:
    if not value:
        return fallback
    try:
        v = value.strip().replace("Z", "+00:00")
        if " " in v and "+" not in v and v.count(":") >= 3:
            v = "+".join(v.rsplit(" ", 1))
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail=f"Data non valida: {value!r} (usa ISO 8601)")


@router.get("/summary")
async def my_usage_summary(
    start: Optional[str] = Query(None, description="ISO UTC instant (inclusive)"),
    end: Optional[str] = Query(None, description="ISO UTC instant (exclusive)"),
    granularity: str = Query("day", description="hour | day | week | month"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    now = datetime.now(timezone.utc)
    start_dt = _parse_instant(start, now - timedelta(days=30))
    end_dt = _parse_instant(end, now)
    if end_dt <= start_dt:
        raise HTTPException(status_code=400, detail="end deve essere successivo a start")
    return await usage_summary_data(
        db, start=start_dt, end=end_dt, granularity=granularity, user_id=current_user.id
    )


@router.get("/storage")
async def my_usage_storage(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    from app.services.ai_usage import b2_storage_cost_per_gb_month_usd, db_storage_cost_per_gb_month_usd

    per_user = await storage_by_user(db, user_id=current_user.id)
    cats = per_user.get(str(current_user.id), {})

    b2_rate = b2_storage_cost_per_gb_month_usd()
    db_rate = db_storage_cost_per_gb_month_usd()

    total_bytes = 0
    total_cost = 0.0
    cat_list = []
    for cat_key, meta in STORAGE_CATEGORY_META.items():
        data = cats.get(cat_key, {"bytes": 0, "items": 0, "unknown_items": 0})
        rate = b2_rate if meta["backend"] == "b2" else db_rate
        monthly_cost = (data["bytes"] / _GB) * rate
        total_bytes += data["bytes"]
        total_cost += monthly_cost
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

    return {
        "rates": {"b2_usd_per_gb_month": b2_rate, "db_usd_per_gb_month": db_rate},
        "user_id": str(current_user.id),
        "total_bytes": total_bytes,
        "est_monthly_cost_usd": round(total_cost, 6),
        "categories": cat_list,
    }


@router.get("/limits")
async def my_usage_limit(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """The caller's own limit row (or a no-limit placeholder) plus current spend."""
    row = await db.get(UserUsageLimit, current_user.id)
    day_spend = await get_day_ai_cost_usd(db, current_user.id)
    month_spend = await get_month_ai_cost_usd(db, current_user.id)
    return {
        "daily_ai_cost_limit_usd": (
            float(row.daily_ai_cost_limit_usd) if row and row.daily_ai_cost_limit_usd is not None else None
        ),
        "monthly_ai_cost_limit_usd": (
            float(row.monthly_ai_cost_limit_usd) if row and row.monthly_ai_cost_limit_usd is not None else None
        ),
        "storage_limit_bytes": row.storage_limit_bytes if row else None,
        "ai_enabled": bool(row.ai_enabled) if row else True,
        "enforced": bool(row.enforced) if row else False,
        "day_spend_usd": round(day_spend, 6),
        "month_spend_usd": round(month_spend, 6),
        "month_start_utc": rome_month_start_utc().isoformat(),
    }
