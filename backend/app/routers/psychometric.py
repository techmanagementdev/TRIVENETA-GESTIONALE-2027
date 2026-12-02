"""
Psychometric analysis router
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete
from pydantic import BaseModel
from typing import List, Optional, Dict, Any
from uuid import UUID

from app.database import get_db
from app.models.user import User
from app.models.contact import Contact
from app.models.psychometric import (
    PsychometricProfile,
    Questionnaire,
    QuestionnaireResponse,
    CommunicationStrategy
)
from app.models.tag import Tag, ContactTag
from app.core.security import verify_token
from app.services.psychometric_scoring import score_questionnaire
from app.services.contact_access import fetch_accessible_contact, assert_contact_writable

router = APIRouter()

class QuestionnaireResponseCreate(BaseModel):
    questionnaire_id: UUID
    responses: Dict[str, Any]
    meeting_id: Optional[UUID] = None

class QuestionnaireCreate(BaseModel):
    name: str
    type: str
    questions: List[Dict[str, Any]]
    scoring_algorithm: Optional[str] = None

@router.get("/profiles/{contact_id}")
async def get_psychometric_profiles(
    contact_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get all psychometric profiles for a contact"""
    await fetch_accessible_contact(db, contact_id, current_user)
    result = await db.execute(
        select(PsychometricProfile).where(PsychometricProfile.contact_id == contact_id)
    )
    profiles = result.scalars().all()
    
    return [{
        "id": str(p.id),
        "profile_type": p.profile_type,
        "scores": p.scores,
        "analysis_text": p.analysis_text,
        "confidence_level": p.confidence_level,
        "source": p.source
    } for p in profiles]

@router.get("/questionnaires")
async def list_questionnaires(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """List available questionnaires"""
    result = await db.execute(select(Questionnaire))
    questionnaires = result.scalars().all()
    
    return [{
        "id": str(q.id),
        "name": q.name,
        "type": q.type,
        "questions": q.questions,
        "scoring_algorithm": q.scoring_algorithm
    } for q in questionnaires]

@router.post("/questionnaires")
async def create_questionnaire(
    questionnaire_data: QuestionnaireCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Create a new questionnaire"""
    questionnaire = Questionnaire(
        name=questionnaire_data.name,
        type=questionnaire_data.type,
        questions=questionnaire_data.questions,
        scoring_algorithm=questionnaire_data.scoring_algorithm
    )
    
    db.add(questionnaire)
    await db.commit()
    await db.refresh(questionnaire)
    
    return {
        "id": str(questionnaire.id),
        "name": questionnaire.name,
        "type": questionnaire.type
    }

@router.get("/questionnaires/{questionnaire_id}")
async def get_questionnaire(
    questionnaire_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get questionnaire details"""
    result = await db.execute(
        select(Questionnaire).where(Questionnaire.id == questionnaire_id)
    )
    questionnaire = result.scalar_one_or_none()
    
    if not questionnaire:
        raise HTTPException(status_code=404, detail="Questionnaire not found")
    
    return {
        "id": str(questionnaire.id),
        "name": questionnaire.name,
        "type": questionnaire.type,
        "questions": questionnaire.questions,
        "scoring_algorithm": questionnaire.scoring_algorithm
    }

@router.post("/questionnaires/{questionnaire_id}/respond")
async def submit_questionnaire_response(
    questionnaire_id: UUID,
    contact_id: UUID,
    response_data: QuestionnaireResponseCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Submit questionnaire response and calculate scores"""
    # Get questionnaire
    q_result = await db.execute(
        select(Questionnaire).where(Questionnaire.id == questionnaire_id)
    )
    questionnaire = q_result.scalar_one_or_none()
    
    if not questionnaire:
        raise HTTPException(status_code=404, detail="Questionnaire not found")
    
    contact = await fetch_accessible_contact(db, contact_id, current_user)
    assert_contact_writable(contact, current_user)
    
    # Score the questionnaire
    questions = questionnaire.questions if isinstance(questionnaire.questions, list) else []
    scoring_result = score_questionnaire(
        instrument_type=questionnaire.type,
        questions=questions,
        responses=response_data.responses
    )
    
    # Save response
    response = QuestionnaireResponse(
        questionnaire_id=questionnaire_id,
        contact_id=contact_id,
        meeting_id=response_data.meeting_id,
        responses=response_data.responses,
        scores={
            "category_averages": scoring_result["category_averages"],
            "domain_scores": scoring_result["domain_scores"],
            "dominant_category": scoring_result["dominant_category"]
        }
    )
    
    db.add(response)
    
    # Create or update psychometric profile
    existing_profile = await db.execute(
        select(PsychometricProfile).where(
            PsychometricProfile.contact_id == contact_id,
            PsychometricProfile.profile_type == questionnaire.type
        )
    )
    profile = existing_profile.scalar_one_or_none()
    
    if profile:
        profile.scores = scoring_result["category_averages"]
        profile.analysis_text = scoring_result["profile_summary"]
        profile.source = "questionnaire"
    else:
        profile = PsychometricProfile(
            contact_id=contact_id,
            profile_type=questionnaire.type,
            scores=scoring_result["category_averages"],
            analysis_text=scoring_result["profile_summary"],
            confidence_level="high",
            source="questionnaire"
        )
        db.add(profile)

    # Auto-tagging based on instrument scores (account-scoped tag catalog)
    owner_id = contact.created_by or current_user.id
    from app.services.tag_seed import ensure_system_tags_for_user
    from app.services.tag_access import tag_accessible_filter

    await ensure_system_tags_for_user(db, owner_id)

    async def replace_category_tag(category: str, tag_name: str, level: Optional[str] = None):
        # Remove existing tags in this category for the contact (this account only)
        tags_result = await db.execute(
            select(Tag).where(Tag.category == category, tag_accessible_filter(owner_id))
        )
        category_tags = tags_result.scalars().all()
        if category_tags:
            await db.execute(
                delete(ContactTag).where(
                    ContactTag.contact_id == contact_id,
                    ContactTag.tag_id.in_([t.id for t in category_tags])
                )
            )
        # Assign desired tag if present
        desired_result = await db.execute(
            select(Tag).where(Tag.name == tag_name, tag_accessible_filter(owner_id))
        )
        desired_tag = desired_result.scalar_one_or_none()
        if desired_tag:
            # Check if already assigned
            existing_ct = await db.execute(
                select(ContactTag).where(
                    ContactTag.contact_id == contact_id,
                    ContactTag.tag_id == desired_tag.id
                )
            )
            ct = existing_ct.scalar_one_or_none()
            if ct:
                ct.level = level
            else:
                db.add(ContactTag(contact_id=contact_id, tag_id=desired_tag.id, level=level))
    
    # Umbrella tag: Profilo Psicometrico
    umbrella_result = await db.execute(
        select(Tag).where(Tag.name == "Profilo Psicometrico", tag_accessible_filter(owner_id))
    )
    umbrella_tag = umbrella_result.scalar_one_or_none()
    if umbrella_tag:
        existing_umbrella = await db.execute(
            select(ContactTag).where(
                ContactTag.contact_id == contact_id,
                ContactTag.tag_id == umbrella_tag.id
            )
        )
        if not existing_umbrella.scalar_one_or_none():
            db.add(ContactTag(contact_id=contact_id, tag_id=umbrella_tag.id))

    # Compute overall levels and assign category tags
    cat_avgs = scoring_result.get("category_averages", {})
    overall = None
    if cat_avgs:
        vals = [v for v in cat_avgs.values() if isinstance(v, (int, float))]
        if vals:
            overall = sum(vals) / len(vals)
    
    def level_from_avg(avg: Optional[float]):
        if avg is None:
            return None
        if avg >= 0.3:
            return "alto"
        if avg >= -0.1:
            return "medio"
        return "basso"
    
    if questionnaire.type == "Engagement" and overall is not None:
        lvl = level_from_avg(overall)
        if lvl == "alto":
            await replace_category_tag("engagement", "Engagement: Alto", level=lvl)
        elif lvl == "medio":
            await replace_category_tag("engagement", "Engagement: Medio", level=lvl)
        else:
            await replace_category_tag("engagement", "Engagement: Basso", level=lvl)
    
    if questionnaire.type == "Leadership" and overall is not None:
        # Map to Forte/Sviluppo/Limitata
        if overall >= 0.3:
            await replace_category_tag("leadership", "Leadership: Forte", level="forte")
        elif overall >= -0.1:
            await replace_category_tag("leadership", "Leadership: Sviluppo", level="sviluppo")
        else:
            await replace_category_tag("leadership", "Leadership: Limitata", level="limitata")
    
    if questionnaire.type == "Influence" and overall is not None:
        lvl = level_from_avg(overall)
        if lvl == "alto":
            await replace_category_tag("influence", "Influenza: Alta", level=lvl)
        elif lvl == "medio":
            await replace_category_tag("influence", "Influenza: Media", level=lvl)
        else:
            await replace_category_tag("influence", "Influenza: Bassa", level=lvl)
    
    if questionnaire.type == "Enneagram":
        dom = scoring_result.get("dominant_category")
        if dom and isinstance(dom, str) and dom != "Undetermined":
            await replace_category_tag("enneagram", f"Enneagram: {dom}")
    
    await db.commit()
    await db.refresh(response)
    
    return {
        "id": str(response.id),
        "scores": scoring_result["category_averages"],
        "domain_scores": scoring_result["domain_scores"],
        "dominant_category": scoring_result["dominant_category"],
        "profile_summary": scoring_result["profile_summary"]
    }

@router.get("/questionnaires/{questionnaire_id}/responses/{contact_id}")
async def get_questionnaire_responses(
    questionnaire_id: UUID,
    contact_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get questionnaire responses for a contact"""
    await fetch_accessible_contact(db, contact_id, current_user)
    result = await db.execute(
        select(QuestionnaireResponse).where(
            QuestionnaireResponse.questionnaire_id == questionnaire_id,
            QuestionnaireResponse.contact_id == contact_id
        ).order_by(QuestionnaireResponse.created_at.desc())
    )
    responses = result.scalars().all()
    
    return [{
        "id": str(r.id),
        "responses": r.responses,
        "scores": r.scores,
        "meeting_id": str(r.meeting_id) if r.meeting_id else None,
        "created_at": r.created_at.isoformat()
    } for r in responses]

@router.get("/strategies/{contact_id}")
async def get_communication_strategy(
    contact_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get communication strategy for a contact"""
    await fetch_accessible_contact(db, contact_id, current_user)
    result = await db.execute(
        select(CommunicationStrategy).where(CommunicationStrategy.contact_id == contact_id)
    )
    strategy = result.scalar_one_or_none()
    
    if not strategy:
        # TODO: Generate strategy using AI based on psychometric profiles
        return {"message": "No strategy found. Generate one using AI analysis."}
    
    return {
        "id": str(strategy.id),
        "strategy_type": strategy.strategy_type,
        "recommendations": strategy.recommendations,
        "tone_of_voice": strategy.tone_of_voice,
        "topics_of_interest": strategy.topics_of_interest,
        "topics_to_avoid": strategy.topics_to_avoid,
        "key_talking_points": strategy.key_talking_points,
        "emotional_triggers": strategy.emotional_triggers
    }

@router.post("/strategies/{contact_id}/generate")
async def generate_communication_strategy(
    contact_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Generate communication strategy using AI"""
    await fetch_accessible_contact(db, contact_id, current_user)
    # TODO: Implement AI strategy generation
    # This would analyze:
    # - Psychometric profiles
    # - OSINT data
    # - Meeting history
    # - Behavioral patterns
    
    return {"status": "generation_queued", "contact_id": str(contact_id)}




