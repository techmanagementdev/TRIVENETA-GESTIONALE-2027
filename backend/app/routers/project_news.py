"""
Project news API — shared daily Global Economy News cache.

GET always reads the DB. Stale/missing global cache enqueues a background
RapidAPI refresh (once/day for all users). Category preference changes only
re-rank from the shared pool — never call RapidAPI per project.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import verify_token
from app.database import get_db
from app.models.user import User
from app.services.project_access import fetch_accessible_project
from app.services.project_news_service import (
    enqueue_global_news_refresh,
    enqueue_project_news_refresh,
    get_aggregated_project_news,
    get_cached_project_news,
    project_news_configured,
    update_project_news_categories,
)

router = APIRouter()


class ProjectNewsItemOut(BaseModel):
    id: str
    title: str
    url: str
    source: Optional[str] = None
    image_url: Optional[str] = None
    summary: Optional[str] = None
    category: Optional[str] = None
    published_at: Optional[str] = None
    relevance_score: float = 0.0
    is_featured: bool = False
    rank_order: int = 0
    project_id: Optional[str] = None
    project_name: Optional[str] = None


class ProjectNewsCatalogEntry(BaseModel):
    id: str
    label: str
    enabled: bool = False
    custom: bool = False


class ProjectNewsProjectRef(BaseModel):
    id: str
    name: str
    item_count: int = 0
    categories: List[str] = []


class ProjectNewsResponse(BaseModel):
    project_id: str
    status: str
    stale: bool = False
    configured: bool = False
    topic_query: Optional[str] = None
    fetched_at: Optional[str] = None
    expires_at: Optional[str] = None
    error_message: Optional[str] = None
    categories: List[str] = []
    catalog: List[ProjectNewsCatalogEntry] = []
    active_category: Optional[str] = None
    items: List[ProjectNewsItemOut] = []


class AggregatedNewsResponse(BaseModel):
    status: str
    stale: bool = False
    configured: bool = False
    categories: List[str] = []
    catalog: List[ProjectNewsCatalogEntry] = []
    active_category: Optional[str] = None
    active_project_id: Optional[str] = None
    projects: List[ProjectNewsProjectRef] = []
    items: List[ProjectNewsItemOut] = []


class ProjectNewsCategoriesBody(BaseModel):
    categories: List[str] = Field(
        ...,
        min_length=1,
        max_length=8,
        description=(
            "Enabled catalog category ids for this project "
            "(Economy, Business, …). Filters shared cache only — no RapidAPI."
        ),
    )


@router.get("/news", response_model=AggregatedNewsResponse)
async def get_all_news(
    project_id: Optional[UUID] = Query(default=None),
    category: Optional[str] = Query(default=None),
    limit: int = Query(default=60, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
) -> Dict[str, Any]:
    """All cached news across the user's projects (nav Notizie page)."""
    return await get_aggregated_project_news(
        db,
        current_user.id,
        project_id=project_id,
        category_filter=category,
        limit=limit,
        trigger_refresh_if_stale=True,
    )


@router.get("/projects/{project_id}/news", response_model=ProjectNewsResponse)
async def get_project_news(
    project_id: UUID,
    category: Optional[str] = Query(default=None),
    limit: Optional[int] = Query(default=None, ge=1, le=40),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
) -> Dict[str, Any]:
    """Return cached, AI-ranked news for a project (no live RapidAPI call)."""
    await fetch_accessible_project(db, project_id, current_user)
    return await get_cached_project_news(
        db,
        project_id,
        trigger_refresh_if_stale=True,
        category_filter=category,
        limit=limit,
    )


@router.put("/projects/{project_id}/news/categories", response_model=ProjectNewsResponse)
async def put_project_news_categories(
    project_id: UUID,
    body: ProjectNewsCategoriesBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
) -> Dict[str, Any]:
    """Save category preferences and re-rank from the shared global cache."""
    await fetch_accessible_project(db, project_id, current_user)
    try:
        return await update_project_news_categories(
            db, project_id, body.categories, trigger_refresh=True
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/projects/{project_id}/news/refresh", response_model=ProjectNewsResponse)
async def refresh_project_news_endpoint(
    project_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
) -> Dict[str, Any]:
    """
    Enqueue project re-rank from the shared cache. If the daily global cache is
    expired, refreshes RapidAPI; if it is still fresh (or in RapidAPI error
    cooldown), re-enriches missing preview images from article HTML for both
    global and project rows (no RapidAPI). Returns current cache immediately.
    """
    await fetch_accessible_project(db, project_id, current_user)
    if project_news_configured():
        enqueue_global_news_refresh(force=False)
        enqueue_project_news_refresh(project_id)
    return await get_cached_project_news(db, project_id, trigger_refresh_if_stale=False)
