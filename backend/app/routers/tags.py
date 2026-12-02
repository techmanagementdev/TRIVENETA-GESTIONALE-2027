"""
Tags router — per-account tag catalog + per-account category catalog.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete as sa_delete
from pydantic import BaseModel
from typing import Optional
from uuid import UUID

from app.database import get_db
from app.models.user import User
from app.models.tag import Tag, ContactTag, UserTagCategory, InterestGroup
from app.core.security import verify_token
from app.services.contact_access import fetch_accessible_contact
from app.services.tag_access import fetch_accessible_tag, tag_accessible_filter
from app.services.tag_seed import ensure_system_tags_for_user, SYSTEM_TAG_DEFS
from app.services.category_seed import (
    ensure_user_tag_categories,
    upsert_user_category_for_value,
    _norm_value,
    _norm_label,
)

router = APIRouter()

_SYSTEM_TAG_NAMES = {name for name, *_ in SYSTEM_TAG_DEFS}


class TagCreate(BaseModel):
    name: str
    category: Optional[str] = None
    color: Optional[str] = None
    description: Optional[str] = None


class TagUpdate(BaseModel):
    name: Optional[str] = None
    category: Optional[str] = None
    color: Optional[str] = None
    description: Optional[str] = None


class ContactTagAssign(BaseModel):
    contact_id: UUID
    tag_id: UUID
    level: Optional[str] = None


class CategoryCreate(BaseModel):
    label: str
    value: Optional[str] = None


class CategoryUpdate(BaseModel):
    label: Optional[str] = None
    value: Optional[str] = None
    sort_order: Optional[int] = None


def _tag_payload(t: Tag) -> dict:
    return {
        "id": str(t.id),
        "name": t.name,
        "category": t.category,
        "color": t.color,
        "description": t.description,
    }


def _category_payload(c: UserTagCategory) -> dict:
    return {
        "id": str(c.id),
        "value": c.value,
        "label": c.label,
        "is_default": bool(c.is_default),
        "is_locked": bool(c.is_locked),
        "sort_order": int(c.sort_order or 0),
    }


async def _list_tags_payload(category: Optional[str], db: AsyncSession, user: User) -> list:
    await ensure_system_tags_for_user(db, user.id)
    await ensure_user_tag_categories(db, user.id)
    await db.commit()
    query = select(Tag).where(tag_accessible_filter(user.id))
    if category:
        query = query.where(Tag.category == category)
    query = query.order_by(Tag.category.asc().nulls_last(), Tag.name.asc())
    result = await db.execute(query)
    return [_tag_payload(t) for t in result.scalars().all()]


@router.get("/")
async def list_tags(
    category: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """List tags for the current account (auto-seeds system tags if missing)."""
    return await _list_tags_payload(category, db, current_user)


@router.get("", include_in_schema=False)
async def list_tags_no_trailing_slash(
    category: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    return await _list_tags_payload(category, db, current_user)


# ── Categories (per-account) ───────────────────────────────────────────────

@router.get("/categories")
async def list_categories(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    await ensure_user_tag_categories(db, current_user.id)
    await db.commit()
    rows = (
        await db.execute(
            select(UserTagCategory)
            .where(UserTagCategory.user_id == current_user.id)
            .order_by(UserTagCategory.sort_order.asc(), UserTagCategory.label.asc())
        )
    ).scalars().all()
    return [_category_payload(c) for c in rows]


@router.post("/categories")
async def create_category(
    body: CategoryCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    await ensure_user_tag_categories(db, current_user.id)
    label = _norm_label(body.label)
    value = _norm_value(body.value or label)
    if not value:
        raise HTTPException(status_code=400, detail="value is required")
    dup = (
        await db.execute(
            select(UserTagCategory).where(
                UserTagCategory.user_id == current_user.id,
                UserTagCategory.value == value,
            )
        )
    ).scalar_one_or_none()
    if dup:
        raise HTTPException(status_code=400, detail="Category already exists")
    from sqlalchemy import func

    max_order = (
        await db.execute(
            select(func.coalesce(func.max(UserTagCategory.sort_order), 100)).where(
                UserTagCategory.user_id == current_user.id
            )
        )
    ).scalar_one()
    row = UserTagCategory(
        user_id=current_user.id,
        value=value,
        label=label,
        is_default=False,
        is_locked=False,
        sort_order=int(max_order) + 10,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _category_payload(row)


@router.patch("/categories/{category_id}")
async def update_category(
    category_id: UUID,
    body: CategoryUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    row = (
        await db.execute(
            select(UserTagCategory).where(
                UserTagCategory.id == category_id,
                UserTagCategory.user_id == current_user.id,
            )
        )
    ).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Category not found")

    old_value = row.value
    if body.label is not None:
        row.label = _norm_label(body.label)
    if body.sort_order is not None:
        row.sort_order = int(body.sort_order)
    if body.value is not None:
        new_value = _norm_value(body.value)
        if not new_value:
            raise HTTPException(status_code=400, detail="value cannot be empty")
        if new_value != old_value:
            if row.is_locked:
                raise HTTPException(
                    status_code=400,
                    detail="Cannot change the key of a locked system category",
                )
            dup = (
                await db.execute(
                    select(UserTagCategory).where(
                        UserTagCategory.user_id == current_user.id,
                        UserTagCategory.value == new_value,
                        UserTagCategory.id != category_id,
                    )
                )
            ).scalar_one_or_none()
            if dup:
                raise HTTPException(status_code=400, detail="Category already exists")
            # Remap this account's tags to the new category key
            await db.execute(
                update(Tag)
                .where(Tag.created_by == current_user.id, Tag.category == old_value)
                .values(category=new_value)
            )
            row.value = new_value

    await db.commit()
    await db.refresh(row)
    return _category_payload(row)


@router.delete("/categories/{category_id}")
async def delete_category(
    category_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """
    Delete a category from this account's catalog only.
    Tags keep their data; category field is cleared for this user's tags.
    Locked system categories cannot be deleted.
    """
    row = (
        await db.execute(
            select(UserTagCategory).where(
                UserTagCategory.id == category_id,
                UserTagCategory.user_id == current_user.id,
            )
        )
    ).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Category not found")
    if row.is_locked:
        raise HTTPException(
            status_code=400,
            detail="Cannot delete a locked system category (used by questionnaires)",
        )
    value = row.value
    await db.execute(
        update(Tag)
        .where(Tag.created_by == current_user.id, Tag.category == value)
        .values(category=None)
    )
    await db.delete(row)
    await db.commit()
    return {"status": "deleted", "value": value}


async def _create_tag_impl(tag_data: TagCreate, db: AsyncSession, user: User) -> dict:
    name = (tag_data.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    await ensure_user_tag_categories(db, user.id)
    result = await db.execute(
        select(Tag).where(Tag.name == name, tag_accessible_filter(user.id))
    )
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Tag already exists")
    category = (tag_data.category or "").strip() or None
    if category:
        await upsert_user_category_for_value(db, user.id, category)
        category = _norm_value(category)
    new_tag = Tag(
        name=name,
        category=category,
        color=tag_data.color,
        description=tag_data.description,
        created_by=user.id,
    )
    db.add(new_tag)
    await db.commit()
    await db.refresh(new_tag)
    return {"id": str(new_tag.id), "name": new_tag.name, "category": new_tag.category}


@router.post("/")
async def create_tag(
    tag_data: TagCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    return await _create_tag_impl(tag_data, db, current_user)


@router.post("", include_in_schema=False)
async def create_tag_no_trailing_slash(
    tag_data: TagCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    return await _create_tag_impl(tag_data, db, current_user)


async def _update_tag_impl(tag_id: UUID, tag_data: TagUpdate, db: AsyncSession, user: User) -> dict:
    tag = await fetch_accessible_tag(db, tag_id, user)
    patch = tag_data.dict(exclude_unset=True)
    if "name" in patch:
        new_name = (patch["name"] or "").strip()
        if not new_name:
            raise HTTPException(status_code=400, detail="name cannot be empty")
        if new_name != tag.name:
            dup = await db.execute(
                select(Tag).where(
                    Tag.name == new_name,
                    Tag.id != tag_id,
                    tag_accessible_filter(user.id),
                )
            )
            if dup.scalar_one_or_none():
                raise HTTPException(status_code=400, detail="Tag already exists")
        tag.name = new_name
    if "category" in patch:
        category = (patch["category"] or "").strip() or None
        if category:
            await upsert_user_category_for_value(db, user.id, category)
            category = _norm_value(category)
        tag.category = category
    if "color" in patch:
        tag.color = patch["color"]
    if "description" in patch:
        tag.description = patch["description"]
    await db.commit()
    await db.refresh(tag)
    return _tag_payload(tag)


@router.patch("/{tag_id}")
async def update_tag(
    tag_id: UUID,
    tag_data: TagUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    return await _update_tag_impl(tag_id, tag_data, db, current_user)


@router.patch("/{tag_id}/", include_in_schema=False)
async def update_tag_trailing_slash(
    tag_id: UUID,
    tag_data: TagUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    return await _update_tag_impl(tag_id, tag_data, db, current_user)


@router.delete("/{tag_id}")
async def delete_tag(
    tag_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    tag = await fetch_accessible_tag(db, tag_id, current_user)
    if tag.name in _SYSTEM_TAG_NAMES:
        raise HTTPException(status_code=400, detail="Cannot delete a system tag")
    # Detach optional IG link
    await db.execute(
        update(InterestGroup)
        .where(InterestGroup.tag_id == tag_id, InterestGroup.created_by == current_user.id)
        .values(tag_id=None)
    )
    await db.execute(sa_delete(ContactTag).where(ContactTag.tag_id == tag_id))
    await db.delete(tag)
    await db.commit()
    return {"status": "deleted"}


@router.delete("/{tag_id}/", include_in_schema=False)
async def delete_tag_trailing_slash(
    tag_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    return await delete_tag(tag_id, db, current_user)


@router.post("/assign")
async def assign_tag_to_contact(
    assignment: ContactTagAssign,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Assign a tag to a contact (both must belong to the current account)."""
    await fetch_accessible_contact(db, assignment.contact_id, current_user)
    await fetch_accessible_tag(db, assignment.tag_id, current_user)

    result = await db.execute(
        select(ContactTag).where(
            ContactTag.contact_id == assignment.contact_id,
            ContactTag.tag_id == assignment.tag_id,
        )
    )
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Tag already assigned to contact")

    db.add(
        ContactTag(
            contact_id=assignment.contact_id,
            tag_id=assignment.tag_id,
            level=assignment.level,
        )
    )
    await db.commit()
    return {"status": "assigned"}


@router.get("/contacts/{contact_id}")
async def get_contact_tags(
    contact_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    await fetch_accessible_contact(db, contact_id, current_user)
    result = await db.execute(
        select(ContactTag, Tag).join(Tag).where(ContactTag.contact_id == contact_id)
    )
    tags = result.all()
    return [
        {
            "tag_id": str(tag.id),
            "tag_name": tag.name,
            "category": tag.category,
            "color": tag.color,
            "level": ct.level,
        }
        for ct, tag in tags
    ]
