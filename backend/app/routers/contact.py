from fastapi import APIRouter, UploadFile, File, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from app.database import get_db
from app.models.contact import Contact
from app.models.tag import Tag, ContactTag
from app.models.meeting import Meeting, MeetingParticipant
from app.models.psychometric import QuestionnaireResponse
from app.services.b2_service import upload_file_to_b2
from uuid import UUID
from typing import List
from pydantic import BaseModel
from typing import Optional, Union
from datetime import datetime

router = APIRouter()

# Pydantic Schemas
class ContactSchema(BaseModel):
    id: Union[str, UUID]
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    province: Optional[str] = None
    gender: Optional[str] = None
    birth_date: Optional[datetime] = None
    birth_place: Optional[str] = None
    marital_status: Optional[str] = None
    citizenship: Optional[str] = None
    tax_code: Optional[str] = None
    emergency_contacts: Optional[list] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    profile_photo_path: Optional[str] = None
    notes: Optional[str] = None
    confidence_level: Optional[str] = None
    enrichment_status: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    created_by: Union[str, UUID, None] = None
    # Add other fields as needed
    class Config:
        from_attributes = True

class TagSchema(BaseModel):
    id: str
    name: str
    category: str = None
    color: str = None
    description: str = None
    created_at: datetime = None
    class Config:
        from_attributes = True

class MeetingSchema(BaseModel):
    id: str
    title: str = None
    description: str = None
    start_time: datetime = None
    end_time: datetime = None
    scheduled_start: datetime = None
    audio_file_path: str = None
    transcription: str = None
    transcription_summary: str = None
    ai_summary: str = None
    main_topic: str = None
    status: str = None
    created_at: datetime = None
    updated_at: datetime = None
    created_by: str = None
    class Config:
        from_attributes = True

class QuestionnaireResponseSchema(BaseModel):
    id: str
    questionnaire_id: str = None
    contact_id: str = None
    meeting_id: str = None
    responses: dict = None
    class Config:
        from_attributes = True

@router.get("/contacts/{contact_id}")
@router.get("/contacts/{contact_id}")
async def get_contact_details(contact_id: UUID, db: AsyncSession = Depends(get_db)):
    contact = await db.get(Contact, contact_id)
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    from sqlalchemy import select
    tags_result = await db.execute(
        select(Tag).join(ContactTag, Tag.id == ContactTag.tag_id).where(ContactTag.contact_id == contact_id)
    )
    tags = tags_result.scalars().all()
    meetings_result = await db.execute(
        select(Meeting).join(MeetingParticipant, Meeting.id == MeetingParticipant.meeting_id).where(MeetingParticipant.contact_id == contact_id)
    )
    meetings = meetings_result.scalars().all()
    questionnaire_result = await db.execute(
        select(QuestionnaireResponse).where(QuestionnaireResponse.contact_id == contact_id)
    )
    questionnaire = questionnaire_result.scalars().all()
    return {
        "contact": ContactSchema.from_orm(contact),
        "tags": [TagSchema.from_orm(tag) for tag in tags],
        "meetings": [MeetingSchema.from_orm(m) for m in meetings],
        "questionnaire": [QuestionnaireResponseSchema.from_orm(q) for q in questionnaire],
    }

@router.put("/contacts/{contact_id}")
@router.put("/contacts/{contact_id}")
async def update_contact_details(contact_id: UUID, data: dict, db: AsyncSession = Depends(get_db)):
    contact = await db.get(Contact, contact_id)
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    for k, v in data.items():
        setattr(contact, k, v)
    await db.commit()
    await db.refresh(contact)
    return ContactSchema.from_orm(contact)

@router.post("/contacts/{contact_id}/photo")
@router.post("/contacts/{contact_id}/photo")
async def upload_profile_photo(contact_id: UUID, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    url = upload_file_to_b2(file, prefix=f"contacts/{contact_id}/photo-")
    contact = await db.get(Contact, contact_id)
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    contact.profile_photo_path = url
    await db.commit()
    await db.refresh(contact)
    return {"url": url}

@router.post("/contacts/{contact_id}/note")
@router.post("/contacts/{contact_id}/note")
async def upload_note(contact_id: UUID, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    url = upload_file_to_b2(file, prefix=f"contacts/{contact_id}/note-")
    contact = await db.get(Contact, contact_id)
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    # Save note in DB as needed (implement as required)
    await db.commit()
    await db.refresh(contact)
    return {"url": url}

@router.post("/contacts/{contact_id}/tags")
@router.post("/contacts/{contact_id}/tags")
async def add_tag(contact_id: UUID, tag_name: str, db: AsyncSession = Depends(get_db)):
    from sqlalchemy import select
    contact = await db.get(Contact, contact_id)
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    if not contact.created_by:
        raise HTTPException(status_code=400, detail="Contact has no account owner")
    name = (tag_name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="tag_name is required")
    result = await db.execute(
        select(Tag).where(Tag.name == name, Tag.created_by == contact.created_by)
    )
    tag = result.scalars().first()
    if not tag:
        tag = Tag(name=name, created_by=contact.created_by)
        db.add(tag)
        await db.commit()
        await db.refresh(tag)
    contact_tag = ContactTag(contact_id=contact_id, tag_id=tag.id)
    db.add(contact_tag)
    await db.commit()
    return {"tag": tag.name}

@router.delete("/contacts/{contact_id}/tags/{tag_id}")
@router.delete("/contacts/{contact_id}/tags/{tag_id}")
async def remove_tag(contact_id: UUID, tag_id: UUID, db: AsyncSession = Depends(get_db)):
    from sqlalchemy import delete
    await db.execute(delete(ContactTag).where(ContactTag.contact_id == contact_id, ContactTag.tag_id == tag_id))
    await db.commit()
    return {"removed": True}

# Add more endpoints for chronology, questionnaire, etc. as needed
