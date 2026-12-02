"""
Maps and geospatial router
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from sqlalchemy.sql import text
from pydantic import BaseModel
from typing import List, Optional
from uuid import UUID

from app.database import get_db
from app.models.user import User
from app.models.contact import Contact
from app.models.property import Property
from app.models.tag import ContactTag, Tag
from app.core.security import verify_token
from app.services.contact_access import contact_accessible_filter

router = APIRouter()

@router.get("/contacts")
async def get_contacts_map(
    tag_ids: Optional[List[UUID]] = None,
    province: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get contacts for map visualization"""
    query = select(Contact).where(
        contact_accessible_filter(current_user.id),
        (Contact.latitude.isnot(None)) & (Contact.longitude.isnot(None)),
    )
    
    if province:
        query = query.where(Contact.province == province)
    
    if tag_ids:
        # Filter by tags
        query = query.join(ContactTag).where(ContactTag.tag_id.in_(tag_ids))
    
    result = await db.execute(query)
    contacts = result.scalars().all()
    
    # Get tags for each contact
    contact_data = []
    for contact in contacts:
        # Get contact tags
        tags_result = await db.execute(
            select(ContactTag, Tag)
            .join(Tag)
            .where(ContactTag.contact_id == contact.id)
        )
        tags = tags_result.all()
        
        contact_data.append({
            "id": str(contact.id),
            "name": f"{contact.first_name} {contact.last_name}".strip(),
            "location": {
                "lat": float(contact.latitude) if contact.latitude else None,
                "lng": float(contact.longitude) if contact.longitude else None
            },
            "tags": [{
                "id": str(tag.id),
                "name": tag.name,
                "color": tag.color,
                "level": ct.level
            } for ct, tag in tags]
        })
    
    return {"contacts": contact_data}

@router.get("/properties")
async def get_properties_map(
    zone: Optional[str] = None,
    is_active: Optional[bool] = True,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get properties for map visualization"""
    query = select(Property).where(
        (Property.latitude.isnot(None)) & (Property.longitude.isnot(None))
    )
    
    if zone:
        query = query.where(Property.zone == zone)
    if is_active is not None:
        query = query.where(Property.is_active == is_active)
    
    result = await db.execute(query)
    properties = result.scalars().all()
    
    return [{
        "id": str(p.id),
        "code": p.code,
        "address": p.address,
        "zone": p.zone,
        "price": float(p.price) if p.price else None,
        "location": {
            "lat": float(p.latitude) if p.latitude else None,
            "lng": float(p.longitude) if p.longitude else None
        }
    } for p in properties]

@router.get("/heatmap")
async def get_heatmap_data(
    province: Optional[str] = None,
    tag_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get heatmap data for interest groups"""
    # TODO: Implement heatmap aggregation by province/region
    # This would aggregate contacts by geographic area and tag
    
    return {"heatmap": []}


