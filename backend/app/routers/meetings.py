"""
Meetings router
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status, UploadFile, File, Form, WebSocket, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete, func
from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any, Tuple
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID
import logging
import os
import tempfile

from botocore.exceptions import ClientError
from app.core.config import settings
from app.database import get_db
from app.models.user import User
from app.models.meeting import (
    Meeting,
    MeetingParticipant,
    MeetingDocument,
    MeetingModelType,
    MeetingAnalysis,
)
from app.models.property import Appointment
from app.models.contact import Contact
from app.models.google_calendar import GoogleCalendarConnection
from app.services.google_calendar_service import create_event, update_event, delete_event
from app.services.google_service_account import is_configured as sa_configured, get_calendar_id as sa_get_calendar_id
from app.services.meeting_analysis_service import generate_meeting_analysis, MEETING_ANALYSIS_TYPE
from app.services.contact_intel_service import refresh_contact_intel
from app.core.security import verify_token
from app.services.meeting_access import fetch_accessible_meeting, meeting_accessible_filter
from app.utils.document_upload import (
    upload_document_to_backblaze,
    delete_document_from_backblaze,
    fresh_presigned_meeting_document_url,
)
from app.utils.political_b2_storage import (
    upload_political_meeting_recording,
    audio_playback_url_from_stored,
)
from app.services.meeting_cleanup import purge_meeting_record
from app.services.ai_usage import (
    enforce_ai_budget,
    plaud_cost_per_audio_minute_usd,
    record_ai_usage,
    set_usage_context,
    whisper_local_cost_per_audio_minute_usd,
)
from app.utils.datetime_api import datetime_to_api_iso

router = APIRouter()


def _diarized_audio_seconds(diarized: Optional[Dict[str, Any]]) -> Optional[float]:
    """Best-effort audio length from diarized utterances (max end_ms)."""
    try:
        utterances = (diarized or {}).get("utterances") or []
        end_ms = max((int(u.get("end_ms") or 0) for u in utterances if isinstance(u, dict)), default=0)
        return end_ms / 1000.0 if end_ms > 0 else None
    except Exception:
        return None


async def _record_transcription_usage(
    *,
    backend: str,
    audio_seconds: Optional[float],
    created_by: Optional[UUID],
    meeting_id: Optional[UUID],
    extra_model: Optional[str] = None,
) -> None:
    """One usage event per completed transcription (Plaud paid / Whisper local free)."""
    minutes = (audio_seconds or 0.0) / 60.0
    if backend == "plaud":
        provider, model = "plaud", extra_model or settings.PLAUD_TRANSCRIBE_MODEL
        cost = minutes * plaud_cost_per_audio_minute_usd()
        source = "pricing_table" if cost > 0 else "free"
    else:
        provider, model = "whisper_local", extra_model or f"whisper-{settings.WHISPER_MODEL}"
        cost = minutes * whisper_local_cost_per_audio_minute_usd()
        source = "pricing_table" if cost > 0 else "free"
    await record_ai_usage(
        provider=provider,
        model=model,
        module="meeting_transcription",
        user_id=created_by,
        audio_seconds=audio_seconds,
        cost_usd=cost,
        cost_source=source,
        extra={"meeting_id": str(meeting_id) if meeting_id else None, "backend": backend},
    )


async def _require_meeting(db: AsyncSession, meeting_id: UUID, user: User) -> Meeting:
    return await fetch_accessible_meeting(db, meeting_id, user)


def _build_diarized_from_whisper_segments(
    segments: List[Dict[str, Any]],
    full_text: str,
) -> Dict[str, Any]:
    """
    When full whisper-diarization is not configured, still return timestamped lines
    (one row per Whisper segment) so the UI can show mm:ss, avatar, and participant mapping.

    Whisper transcribes text and timing only; it does not identify *who* spoke. Without a
    separate diarization pass on the audio (see ``run_whisper_diarization``), all rows use
    ``Speaker 0``. Heuristics based on pauses or alternating segments are unreliable for
    natural online conversation, so we do not synthesize multiple speakers here.
    """
    utterances: List[Dict[str, Any]] = []
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        t = (seg.get("text") or "").strip()
        if not t:
            continue
        start = float(seg.get("start") or 0)
        end_s = seg.get("end")
        end = float(end_s) if end_s is not None else start
        if end < start:
            end = start
        utterances.append(
            {
                "start_ms": int(round(start * 1000)),
                "end_ms": int(round(end * 1000)),
                "speaker_label": "Speaker 0",
                "text": t,
            }
        )
    plain = (full_text or "").strip()
    if not utterances and plain:
        utterances.append(
            {
                "start_ms": 0,
                "end_ms": 0,
                "speaker_label": "Speaker 0",
                "text": plain,
            }
        )
    return {
        "utterances": utterances,
        "plain_text": plain,
        "diarization_backend": "whisper-segments",
    }


async def _meeting_participant_speaker_hint(db: AsyncSession, meeting_id: UUID) -> Optional[int]:
    """How many contacts are on the meeting — soft hint for diarization max speakers."""
    r = await db.execute(
        select(func.count())
        .select_from(MeetingParticipant)
        .where(MeetingParticipant.meeting_id == meeting_id)
    )
    n = r.scalar_one()
    try:
        c = int(n)
    except (TypeError, ValueError):
        return None
    return c if c > 0 else None


def _normalize_transcription_language(value: Optional[str]) -> Optional[str]:
    """Map client form values to Whisper / diarization language codes (it | en).

    Unknown values and explicit auto-detect tokens return None so Whisper can infer
    language (dominant language in the clip; may still struggle with mid-call switches).
    """
    if not value or not isinstance(value, str):
        return None
    v = value.strip().lower()
    if v in ("auto", "detect", "multi", "any"):
        return None
    if v in ("it", "ita", "italian"):
        return "it"
    if v in ("en", "eng", "english"):
        return "en"
    return None


async def _transcribe_meeting_audio(
    tmp_path: str,
    transcription_language: Optional[str] = None,
    speaker_count_hint: Optional[int] = None,
    *,
    plaud_user_id: Optional[str] = None,
    db: Optional[AsyncSession] = None,
    meeting_id: Optional[UUID] = None,
    created_by: Optional[UUID] = None,
) -> Tuple[str, str, Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """
    Prefer Plaud Embedded (when configured); else whisper-diarization; else pyannote+Whisper;
    else Whisper segments.

    Returns (transcription_plain, summary, transcription_diarized_or_none, speaker_contact_map_or_none).
    """
    import asyncio

    from app.services.speaker_diarization_pyannote import (
        align_whisper_segments_with_pyannote,
        merge_adjacent_diarization_utterances,
    )
    from app.services.whisper_diarization_service import run_whisper_diarization
    from app.services.whisper_service import whisper_service
    from app.services.plaud_client import plaud_transcription_preferred
    from app.services.plaud_speaker_identity import (
        match_speakers_to_contacts,
        merge_speaker_maps,
        persist_speaker_assignments,
    )
    from app.services.plaud_transcription_service import transcribe_with_plaud

    lang = _normalize_transcription_language(transcription_language)

    # --- Plaud Embedded (primary when credentials configured) ---
    if plaud_transcription_preferred():
        try:
            uid = (plaud_user_id or (str(created_by) if created_by else "osint-meeting-user")).strip()
            plain, summary, diarized, spk_map = await transcribe_with_plaud(
                tmp_path,
                user_id=uid,
                language=lang or None,
            )
            auto_map: Dict[str, str] = {}
            if db is not None and isinstance(diarized, dict):
                candidate_ids: Optional[List[UUID]] = None
                if meeting_id is not None:
                    pr = await db.execute(
                        select(MeetingParticipant.contact_id).where(
                            MeetingParticipant.meeting_id == meeting_id
                        )
                    )
                    candidate_ids = [row[0] for row in pr.all()]
                    if not candidate_ids:
                        candidate_ids = None
                auto_map = await match_speakers_to_contacts(
                    db,
                    diarized=diarized,
                    candidate_contact_ids=candidate_ids,
                    created_by=created_by,
                )
                spk_map = merge_speaker_maps(spk_map, auto_map)
                if meeting_id is not None and spk_map:
                    await persist_speaker_assignments(
                        db,
                        meeting_id=meeting_id,
                        speaker_contact_map=spk_map,
                        diarized=diarized,
                    )
            plaud_meta = diarized.get("plaud") if isinstance(diarized, dict) else {}
            plaud_duration = None
            if isinstance(plaud_meta, dict) and plaud_meta.get("duration"):
                try:
                    plaud_duration = float(plaud_meta["duration"])
                except (TypeError, ValueError):
                    plaud_duration = None
            await _record_transcription_usage(
                backend="plaud",
                audio_seconds=plaud_duration or _diarized_audio_seconds(diarized),
                created_by=created_by,
                meeting_id=meeting_id,
            )
            return plain, summary, diarized, spk_map or {}
        except Exception as e:
            logging.exception(
                "Plaud transcription failed; falling back to local Whisper pipeline: %s", e
            )

    diarized = await asyncio.to_thread(run_whisper_diarization, tmp_path, lang)
    if diarized and isinstance(diarized.get("utterances"), list) and len(diarized["utterances"]) > 0:
        plain = (diarized.get("plain_text") or "").strip()
        if not plain:
            plain = "\n\n".join(
                f'{u.get("speaker_label", "").strip()}: {(u.get("text") or "").strip()}'.strip()
                for u in diarized["utterances"]
                if (u.get("text") or "").strip()
            )
        n = len(diarized["utterances"])
        summary = (
            f"Diarized ({diarized.get('diarization_backend', 'whisper-diarization')}), segments={n}"
        )
        await _record_transcription_usage(
            backend="whisper",
            audio_seconds=_diarized_audio_seconds(diarized),
            created_by=created_by,
            meeting_id=meeting_id,
            extra_model="whisper-diarization",
        )
        return plain, summary, diarized, {}

    transcription_result = await whisper_service.transcribe_audio(tmp_path, language=lang)
    transcription = transcription_result["text"]
    raw_segments = transcription_result.get("segments") or []
    segments_list: List[Dict[str, Any]] = [s for s in raw_segments if isinstance(s, dict)]
    summary = (
        f"Language: {transcription_result.get('language', 'unknown')}, "
        f"Duration: {transcription_result.get('duration', 0):.2f}s"
    )
    await _record_transcription_usage(
        backend="whisper",
        audio_seconds=float(transcription_result.get("duration") or 0) or None,
        created_by=created_by,
        meeting_id=meeting_id,
    )

    py_diarized = await asyncio.to_thread(
        align_whisper_segments_with_pyannote,
        tmp_path,
        segments_list,
        speaker_count_hint,
    )
    if py_diarized and isinstance(py_diarized.get("utterances"), list) and len(py_diarized["utterances"]) > 0:
        merged_u = merge_adjacent_diarization_utterances(py_diarized["utterances"])
        py_diarized["utterances"] = merged_u
        py_diarized["plain_text"] = "\n\n".join(
            f'{u.get("speaker_label", "").strip()}: {(u.get("text") or "").strip()}'.strip()
            for u in merged_u
            if (u.get("text") or "").strip()
        )
        n = len(merged_u)
        summary = f"{summary} | Diarized (pyannote-whisper-align), segments={n}"
        return transcription, summary, py_diarized, {}

    diarized_from_segments = _build_diarized_from_whisper_segments(segments_list, transcription)
    if diarized_from_segments.get("utterances"):
        merged_mono = merge_adjacent_diarization_utterances(diarized_from_segments["utterances"])
        diarized_from_segments["utterances"] = merged_mono
        diarized_from_segments["plain_text"] = (diarized_from_segments.get("plain_text") or transcription).strip()
        summary = f"{summary} | Whisper segments merged={len(merged_mono)}"
        return transcription, summary, diarized_from_segments, {}
    return transcription, summary, None, None


# Block executables and programming/script uploads for meeting documents (defense in depth; validate MIME separately if needed).
_MEETING_UPLOAD_BLOCKED_SUFFIXES = frozenset({
    ".exe", ".bat", ".cmd", ".com", ".msi", ".scr", ".pif", ".dll", ".so", ".dylib",
    ".sh", ".bash", ".ps1", ".psm1",
    ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".vue", ".wasm",
    ".py", ".pyc", ".pyo", ".pyw", ".rb", ".php", ".pl", ".lua", ".r", ".jar", ".war",
    ".sql", ".html", ".htm", ".go", ".rs", ".cpp", ".c", ".h", ".hpp", ".cs", ".swift", ".kt",
})

class MeetingCreate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    start_time: datetime
    scheduled_start: Optional[datetime] = None
    participant_ids: Optional[List[UUID]] = []

class MeetingUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    start_time: Optional[datetime] = None
    scheduled_start: Optional[datetime] = None
    end_time: Optional[datetime] = None
    transcription: Optional[str] = None
    transcription_diarized: Optional[Dict[str, Any]] = None
    speaker_contact_map: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Maps diarization speaker_label to contact id; per-line overrides use keys "
        "__u__{start_ms}_{end_ms}_{utterance_index} (see frontend DiarizedTranscriptPanel).",
    )
    main_topic: Optional[str] = None
    participant_contact_ids: Optional[List[UUID]] = None


async def _google_oauth_conn(db: AsyncSession, user_id: UUID):
    if sa_configured():
        return None
    r = await db.execute(select(GoogleCalendarConnection).where(GoogleCalendarConnection.user_id == user_id))
    return r.scalar_one_or_none()


async def _political_appointment_for_meeting(db: AsyncSession, meeting_id: UUID) -> Optional[Appointment]:
    r = await db.execute(
        select(Appointment).where(
            Appointment.meeting_id == meeting_id,
            Appointment.property_id.is_(None),
            Appointment.client_id.is_(None),
        )
    )
    return r.scalar_one_or_none()


async def _meeting_participant_google_payload(db: AsyncSession, meeting_id: UUID) -> tuple[list[str], list[str]]:
    r = await db.execute(
        select(Contact)
        .join(MeetingParticipant, MeetingParticipant.contact_id == Contact.id)
        .where(MeetingParticipant.meeting_id == meeting_id)
    )
    emails: list[str] = []
    names: list[str] = []
    for c in r.scalars().all():
        if c.email:
            emails.append(c.email)
        nm = " ".join(p for p in [c.first_name or "", c.last_name or ""] if p).strip()
        if nm and c.email:
            names.append(f"{nm} ({c.email})")
        elif nm:
            names.append(nm)
        elif c.email:
            names.append(c.email)
    return emails, names


async def _primary_contact_google_bits(db: AsyncSession, contact_id: Optional[UUID]) -> tuple[list[str], list[str]]:
    if not contact_id:
        return [], []
    r = await db.execute(select(Contact).where(Contact.id == contact_id))
    c = r.scalar_one_or_none()
    if not c:
        return [], []
    emails = [c.email] if c.email else []
    nm = " ".join(p for p in [c.first_name or "", c.last_name or ""] if p).strip()
    if nm and c.email:
        names = [f"{nm} ({c.email})"]
    elif nm:
        names = [nm]
    elif c.email:
        names = [c.email]
    else:
        names = []
    return emails, names


async def _google_emails_names_for_appointment(db: AsyncSession, appointment: Appointment) -> tuple[list[str], list[str]]:
    em, nm = await _meeting_participant_google_payload(db, appointment.meeting_id)
    if not em and appointment.contact_id:
        return await _primary_contact_google_bits(db, appointment.contact_id)
    return em, nm


async def _attach_google_event_to_political_appointment(
    db: AsyncSession, appointment: Appointment, user_id: UUID
) -> None:
    conn = await _google_oauth_conn(db, user_id)
    if not sa_configured() and conn is None:
        return
    if appointment.source == "google":
        return
    emails, names = await _google_emails_names_for_appointment(db, appointment)
    result = create_event(
        conn=conn,
        title=appointment.title or "Appuntamento",
        start_time=appointment.start_time,
        end_time=appointment.end_time,
        description=appointment.notes,
        location=appointment.location,
        participant_emails=emails or None,
        participant_names=names or None,
        is_online_meeting=bool(appointment.is_online_meeting),
    )
    if result:
        appointment.google_event_id = result["id"]
        appointment.google_etag = result.get("etag")
        appointment.google_calendar_id = sa_get_calendar_id() if sa_configured() else (conn.calendar_id or "primary")
        appointment.last_synced_at = datetime.now(timezone.utc)
        appointment.needs_google_sync = False
    else:
        appointment.needs_google_sync = True


async def _push_google_update_for_political_appointment(
    db: AsyncSession, appointment: Appointment, user_id: UUID
) -> None:
    conn = await _google_oauth_conn(db, user_id)
    if appointment.source == "google" or not (sa_configured() or conn):
        return
    emails, names = await _google_emails_names_for_appointment(db, appointment)
    end = appointment.end_time or appointment.start_time
    if appointment.google_event_id:
        res = update_event(
            conn,
            google_event_id=appointment.google_event_id,
            title=appointment.title or "Appuntamento",
            start_time=appointment.start_time,
            end_time=end,
            description=appointment.notes,
            location=appointment.location,
            participant_emails=emails or None,
            participant_names=names or None,
            is_online_meeting=bool(appointment.is_online_meeting),
        )
        if res:
            appointment.google_etag = res.get("etag")
            appointment.last_synced_at = datetime.now(timezone.utc)
            appointment.needs_google_sync = False
        else:
            appointment.needs_google_sync = True
    else:
        await _attach_google_event_to_political_appointment(db, appointment, user_id)

@router.post("/")
async def create_meeting(
    meeting_data: MeetingCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Create a new meeting"""
    new_meeting = Meeting(
        title=meeting_data.title,
        description=meeting_data.description,
        start_time=meeting_data.start_time,
        scheduled_start=meeting_data.scheduled_start,
        status='scheduled',
        created_by=current_user.id
    )
    
    db.add(new_meeting)
    await db.flush()
    
    # Add participants
    if meeting_data.participant_ids:
        for participant_id in meeting_data.participant_ids:
            participant = MeetingParticipant(
                meeting_id=new_meeting.id,
                contact_id=participant_id
            )
            db.add(participant)
    
    await db.commit()
    await db.refresh(new_meeting)
    
    return {"id": str(new_meeting.id), "status": new_meeting.status}

@router.get("/")
async def list_meetings(
    skip: int = 0,
    limit: int = 100,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    status: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """List meetings"""
    from app.models.contact import Contact
    
    query = select(Meeting).where(meeting_accessible_filter(current_user.id))
    
    if start_date:
        query = query.where(Meeting.start_time >= start_date)
    if end_date:
        query = query.where(Meeting.start_time <= end_date)
    if status:
        query = query.where(Meeting.status == status)
    
    query = query.order_by(Meeting.start_time.desc()).offset(skip).limit(limit)
    result = await db.execute(query)
    meetings = result.scalars().all()
    
    meetings_list = []
    for m in meetings:
        # Get participants with contact details
        participants_result = await db.execute(
            select(MeetingParticipant, Contact)
            .join(Contact, MeetingParticipant.contact_id == Contact.id)
            .where(MeetingParticipant.meeting_id == m.id)
        )
        participants_data = participants_result.all()
        
        participants = []
        for participant, contact in participants_data:
            participants.append({
                "contact_id": str(contact.id),
                "contact": {
                    "id": str(contact.id),
                    "first_name": contact.first_name,
                    "last_name": contact.last_name,
                    "phone": contact.phone,
                    "email": contact.email
                }
            })

        political_appt = await _political_appointment_for_meeting(db, m.id)
        political_appointment_id = str(political_appt.id) if political_appt else None

        meetings_list.append({
            "id": str(m.id),
            "title": m.title,
            "start_time": datetime_to_api_iso(m.start_time),
            "scheduled_start": datetime_to_api_iso(m.scheduled_start),
            "end_time": datetime_to_api_iso(m.end_time),
            "status": m.status,
            "main_topic": m.main_topic,
            "participants": participants,
            "political_appointment_id": political_appointment_id,
        })
    
    return meetings_list

# Meeting Model Types endpoints - MUST be before /{meeting_id} routes
class MeetingModelTypeCreate(BaseModel):
    name: str
    description: Optional[str] = None

class MeetingModelTypeDelete(BaseModel):
    reassign_to: Optional[str] = None  # If provided, reassign meetings with this model to another model

@router.get("/model-types")
async def list_meeting_model_types(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """List all meeting model types"""
    result = await db.execute(select(MeetingModelType).order_by(MeetingModelType.name))
    model_types = result.scalars().all()
    
    return [{
        "id": str(mt.id),
        "name": mt.name,
        "description": mt.description,
        "created_at": mt.created_at.isoformat() if mt.created_at else None
    } for mt in model_types]

@router.post("/model-types")
async def create_meeting_model_type(
    model_data: MeetingModelTypeCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Create a new meeting model type"""
    # Check if name already exists
    existing = await db.execute(
        select(MeetingModelType).where(MeetingModelType.name == model_data.name)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Meeting model type with this name already exists")
    
    new_model_type = MeetingModelType(
        name=model_data.name,
        description=model_data.description,
        created_by=current_user.id
    )
    
    db.add(new_model_type)
    await db.commit()
    await db.refresh(new_model_type)
    
    return {
        "id": str(new_model_type.id),
        "name": new_model_type.name,
        "description": new_model_type.description,
        "created_at": new_model_type.created_at.isoformat() if new_model_type.created_at else None
    }

@router.delete("/model-types/{model_type_id}")
async def delete_meeting_model_type(
    model_type_id: UUID,
    reassign_to: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete a meeting model type. If meetings use this model, reassign them to another model."""
    # Get the model type
    result = await db.execute(select(MeetingModelType).where(MeetingModelType.id == model_type_id))
    model_type = result.scalar_one_or_none()
    
    if not model_type:
        raise HTTPException(status_code=404, detail="Meeting model type not found")
    
    # Check if any meetings use this model type
    meetings_result = await db.execute(
        select(Meeting).where(
            Meeting.main_topic == model_type.name,
            meeting_accessible_filter(current_user.id),
        )
    )
    meetings_using_model = meetings_result.scalars().all()
    
    # If meetings use this model and no reassignment target provided, return error
    if meetings_using_model and not reassign_to:
        # Return list of meetings that need to be reassigned
        return {
            "error": "meetings_exist",
            "message": f"{len(meetings_using_model)} meeting(s) use this model type. Please specify a model type to reassign them to.",
            "meeting_count": len(meetings_using_model),
            "meetings": [{"id": str(m.id), "title": m.title} for m in meetings_using_model]
        }
    
    # If reassignment target provided, verify it exists and reassign meetings
    if reassign_to:
        target_model = await db.execute(
            select(MeetingModelType).where(MeetingModelType.name == reassign_to)
        )
        target = target_model.scalar_one_or_none()
        
        if not target:
            raise HTTPException(status_code=404, detail=f"Target model type '{reassign_to}' not found")
        
        # Reassign all meetings
        for meeting in meetings_using_model:
            meeting.main_topic = reassign_to
        await db.flush()
    
    # Delete the model type
    await db.delete(model_type)
    await db.commit()
    
    return {
        "status": "deleted",
        "id": str(model_type_id),
        "reassigned_count": len(meetings_using_model) if reassign_to else 0
    }


async def _load_meeting_participants(db: AsyncSession, meeting_id: UUID) -> List[Dict[str, Any]]:
    participants_result = await db.execute(
        select(MeetingParticipant, Contact)
        .join(Contact, MeetingParticipant.contact_id == Contact.id)
        .where(MeetingParticipant.meeting_id == meeting_id)
    )
    participants_data = participants_result.all()
    participants: List[Dict[str, Any]] = []
    for participant, contact in participants_data:
        participants.append(
            {
                "contact_id": str(participant.contact_id),
                "contact": {
                    "id": str(contact.id),
                    "first_name": contact.first_name,
                    "last_name": contact.last_name,
                    "phone": contact.phone,
                    "email": contact.email,
                },
                "participation_data": participant.participation_data,
            }
        )
    return participants


async def _load_meeting_documents(db: AsyncSession, meeting_id: UUID) -> List[Dict[str, Any]]:
    documents_result = await db.execute(
        select(MeetingDocument).where(MeetingDocument.meeting_id == meeting_id)
    )
    documents_data = documents_result.scalars().all()
    documents: List[Dict[str, Any]] = []
    for doc in documents_data:
        documents.append(
            {
                "id": str(doc.id),
                "file_name": doc.file_name,
                "file_path": fresh_presigned_meeting_document_url(
                    doc.file_path, doc.file_name or ""
                ),
                "file_size": doc.file_size,
                "mime_type": doc.mime_type,
                "analysis_data": doc.analysis_data,
                "created_at": doc.created_at.isoformat() if doc.created_at else None,
            }
        )
    return documents


async def _latest_meeting_analysis(
    db: AsyncSession,
    meeting_id: UUID,
) -> Optional[MeetingAnalysis]:
    r = await db.execute(
        select(MeetingAnalysis)
        .where(
            MeetingAnalysis.meeting_id == meeting_id,
            MeetingAnalysis.analysis_type == MEETING_ANALYSIS_TYPE,
        )
        .order_by(MeetingAnalysis.created_at.desc())
        .limit(1)
    )
    return r.scalar_one_or_none()

@router.get("/{meeting_id}")
async def get_meeting(
    meeting_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get meeting details"""
    meeting = await _require_meeting(db, meeting_id, current_user)
    
    participants = await _load_meeting_participants(db, meeting_id)
    documents = await _load_meeting_documents(db, meeting_id)
    latest_analysis = await _latest_meeting_analysis(db, meeting_id)

    audio_playback_url = audio_playback_url_from_stored(meeting.audio_file_path)

    return {
        "id": str(meeting.id),
        "title": meeting.title,
        "description": meeting.description,
        "start_time": datetime_to_api_iso(meeting.start_time),
        "scheduled_start": datetime_to_api_iso(meeting.scheduled_start),
        "end_time": datetime_to_api_iso(meeting.end_time),
        "transcription": meeting.transcription,
        "transcription_diarized": meeting.transcription_diarized,
        "speaker_contact_map": meeting.speaker_contact_map or {},
        "transcription_summary": meeting.transcription_summary,
        "ai_summary": meeting.ai_summary,
        "main_topic": meeting.main_topic,
        "status": meeting.status,
        "duration": meeting.end_time and meeting.start_time and int((meeting.end_time - meeting.start_time).total_seconds() / 60) or None,
        "language": "Italiano (Globale)",  # TODO: Extract from transcription
        "participants": participants,
        "documents": documents,
        "audio_file_path": meeting.audio_file_path,
        "audio_playback_url": audio_playback_url,
        "analysis_dashboard": latest_analysis.data if latest_analysis else None,
        "analysis_updated_at": (
            latest_analysis.created_at.isoformat() if latest_analysis and latest_analysis.created_at else None
        ),
    }


@router.get("/{meeting_id}/audio-playback-url")
async def get_meeting_audio_playback_url(
    meeting_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Fresh presigned URL for HTML5 audio (e.g. after expiry)."""
    meeting = await _require_meeting(db, meeting_id, current_user)
    url = audio_playback_url_from_stored(meeting.audio_file_path)
    if not url:
        raise HTTPException(status_code=404, detail="No audio for this meeting")
    return {"audio_playback_url": url}


@router.post("/{meeting_id}/audio")
async def upload_meeting_audio(
    meeting_id: UUID,
    file: UploadFile = File(...),
    transcription_language: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Upload meeting audio file and transcribe"""
    meeting = await _require_meeting(db, meeting_id, current_user)

    content = await file.read()

    from app.services.ai_usage import enforce_storage_budget
    await enforce_storage_budget(db, current_user, extra_bytes=len(content))

    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            suffix=Path(file.filename or "recording.webm").suffix or ".webm", delete=False
        ) as tmp:
            tmp.write(content)
            tmp_path = tmp.name

        try:
            spk_hint = await _meeting_participant_speaker_hint(db, meeting_id)
            transcription, t_summary, diarized, spk_map = await _transcribe_meeting_audio(
                tmp_path,
                transcription_language=transcription_language,
                speaker_count_hint=spk_hint,
                plaud_user_id=str(current_user.id),
                db=db,
                meeting_id=meeting_id,
                created_by=current_user.id,
            )
            meeting.transcription = transcription
            meeting.transcription_summary = t_summary
            meeting.transcription_diarized = diarized
            meeting.speaker_contact_map = spk_map
        except Exception as e:
            import logging
            logging.error(f"Whisper transcription failed: {e}")
            transcription = f"Transcription failed: {str(e)}"
            meeting.transcription = transcription
            meeting.transcription_diarized = None
            meeting.speaker_contact_map = None

        try:
            meeting.audio_file_path = upload_political_meeting_recording(
                content, str(meeting_id), Path(file.filename or "recording.webm").name
            )
            meeting.audio_file_size = len(content)
        except (ValueError, RuntimeError) as e:
            await db.rollback()
            raise HTTPException(status_code=503, detail=str(e)) from e
        except ClientError as e:
            await db.rollback()
            logging.exception("Meeting recording B2 upload failed")
            raise HTTPException(
                status_code=503,
                detail="Could not store meeting recording (B2 upload failed).",
            ) from e
        meeting.status = "completed"
        await db.commit()

        playback = audio_playback_url_from_stored(meeting.audio_file_path)
        return {
            "transcription": meeting.transcription,
            "transcription_diarized": meeting.transcription_diarized,
            "speaker_contact_map": meeting.speaker_contact_map or {},
            "audio_file_path": meeting.audio_file_path,
            "audio_playback_url": playback,
        }
    finally:
        if tmp_path and os.path.isfile(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

@router.post("/start-recording")
async def start_recording(
    contact_id: Optional[UUID] = Query(None),
    appointment_id: Optional[UUID] = Query(None),
    participant_ids: Optional[List[UUID]] = Query(None),
    create_calendar_appointment: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Start a new meeting recording. With create_calendar_appointment, also create a political agenda row + Google event (when configured)."""
    new_meeting = Meeting(
        title="Recording in progress",
        start_time=datetime.now(timezone.utc),
        status='recording',
        created_by=current_user.id
    )

    db.add(new_meeting)
    await db.flush()  # Flush to get the ID

    if participant_ids:
        for participant_id in participant_ids:
            db.add(
                MeetingParticipant(
                    meeting_id=new_meeting.id,
                    contact_id=participant_id,
                )
            )

    created_appointment_id: Optional[UUID] = None

    if appointment_id:
        appointment_result = await db.execute(
            select(Appointment).where(
                Appointment.id == appointment_id,
                Appointment.property_id.is_(None),
                Appointment.client_id.is_(None),
            )
        )
        appointment = appointment_result.scalar_one_or_none()
        if appointment:
            appointment.meeting_id = new_meeting.id
    elif create_calendar_appointment:
        now = datetime.now(timezone.utc)
        end_slot = now + timedelta(minutes=30)
        if contact_id and contact_id not in set(participant_ids or []):
            db.add(
                MeetingParticipant(
                    meeting_id=new_meeting.id,
                    contact_id=contact_id,
                )
            )
            await db.flush()
        primary_contact = (participant_ids[0] if participant_ids else None) or contact_id
        cal_appointment = Appointment(
            contact_id=primary_contact,
            title="Registrazione in corso",
            start_time=now,
            end_time=end_slot,
            meeting_id=new_meeting.id,
            status="scheduled",
            created_by=current_user.id,
            source="local",
            needs_google_sync=False,
        )
        db.add(cal_appointment)
        await db.flush()
        await db.refresh(cal_appointment)
        await _attach_google_event_to_political_appointment(db, cal_appointment, current_user.id)
        created_appointment_id = cal_appointment.id
    elif contact_id:
        new_appointment = Appointment(
            contact_id=contact_id,
            title="Registrazione in corso",
            start_time=datetime.now(timezone.utc),
            meeting_id=new_meeting.id,
            status="scheduled",
            created_by=current_user.id,
        )
        db.add(new_appointment)
        await db.flush()
        created_appointment_id = new_appointment.id

    await db.commit()
    await db.refresh(new_meeting)

    out: dict = {"meeting_id": str(new_meeting.id), "status": "recording"}
    if created_appointment_id:
        out["appointment_id"] = str(created_appointment_id)
    return out

@router.post("/stop-recording")
async def stop_recording(
    file: UploadFile = File(...),
    meeting_id: Optional[UUID] = Form(None),
    transcription_language: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Stop recording and upload audio file"""
    # If meeting_id not provided, find the most recent recording meeting
    if not meeting_id:
        result = await db.execute(
            select(Meeting)
            .where(Meeting.status == 'recording', Meeting.created_by == current_user.id)
            .order_by(Meeting.start_time.desc())
            .limit(1)
        )
        meeting = result.scalar_one_or_none()
        if not meeting:
            raise HTTPException(status_code=404, detail="No active recording found")
        meeting_id = meeting.id
    else:
        meeting = await _require_meeting(db, meeting_id, current_user)
    
    content = await file.read()

    from app.services.ai_usage import enforce_storage_budget
    await enforce_storage_budget(db, current_user, extra_bytes=len(content))

    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".webm", delete=False) as tmp:
            tmp.write(content)
            tmp_path = tmp.name

        meeting.status = "completed"
        meeting.end_time = datetime.now(timezone.utc)

        appt_live = await _political_appointment_for_meeting(db, meeting.id)
        if appt_live:
            appt_live.end_time = meeting.end_time

        try:
            spk_hint = await _meeting_participant_speaker_hint(db, meeting.id)
            transcription, t_summary, diarized, spk_map = await _transcribe_meeting_audio(
                tmp_path,
                transcription_language=transcription_language,
                speaker_count_hint=spk_hint,
                plaud_user_id=str(current_user.id),
                db=db,
                meeting_id=meeting.id,
                created_by=current_user.id,
            )
            meeting.transcription = transcription
            meeting.transcription_summary = t_summary
            meeting.transcription_diarized = diarized
            meeting.speaker_contact_map = spk_map
        except FileNotFoundError as e:
            import logging
            if "ffmpeg" in str(e).lower():
                logging.error("FFmpeg not found. See FFMPEG_SETUP.md for instructions.")
                meeting.transcription = (
                    "Transcription failed: FFmpeg is not installed. "
                    "Please install FFmpeg and restart the server. See FFMPEG_SETUP.md for instructions."
                )
            else:
                logging.error(f"Whisper transcription failed: {e}")
                meeting.transcription = f"Transcription failed: {str(e)}"
            meeting.transcription_diarized = None
            meeting.speaker_contact_map = None
        except Exception as e:
            import logging
            logging.error(f"Whisper transcription failed: {e}")
            meeting.transcription = f"Transcription failed: {str(e)}"
            meeting.transcription_diarized = None
            meeting.speaker_contact_map = None

        try:
            meeting.audio_file_path = upload_political_meeting_recording(
                content, str(meeting_id), "recording.webm"
            )
            meeting.audio_file_size = len(content)
        except (ValueError, RuntimeError) as e:
            await db.rollback()
            raise HTTPException(status_code=503, detail=str(e)) from e
        except ClientError as e:
            await db.rollback()
            logging.exception("Meeting recording B2 upload failed")
            raise HTTPException(
                status_code=503,
                detail="Could not store meeting recording (B2 upload failed).",
            ) from e

        if appt_live:
            await _push_google_update_for_political_appointment(db, appt_live, current_user.id)

        await db.commit()

        personal_area_updated = False
        # After native stop: analyze (idempotent) + refresh Area Personale, same as Plaud finalize
        try:
            from app.services.plaud_post_import import run_auto_analyze_and_enrich

            enrich_info = await run_auto_analyze_and_enrich(
                db,
                meeting=meeting,
                user_id=current_user.id,
                force=False,
            )
            personal_area_updated = bool(
                isinstance(enrich_info, dict) and enrich_info.get("personal_area_updated")
            )
        except Exception as exc:
            import logging as _logging

            _logging.getLogger(__name__).warning(
                "Post stop-recording personal area enrich failed for %s: %s",
                meeting_id,
                exc,
            )

        return {
            "meeting_id": str(meeting_id),
            "transcription": meeting.transcription,
            "transcription_diarized": meeting.transcription_diarized,
            "speaker_contact_map": meeting.speaker_contact_map or {},
            "status": "completed",
            "audio_file_path": meeting.audio_file_path,
            "audio_playback_url": audio_playback_url_from_stored(meeting.audio_file_path),
            "personal_area_updated": personal_area_updated,
        }
    finally:
        if tmp_path and os.path.isfile(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

@router.get("/{meeting_id}/analysis")
async def get_meeting_analysis(
    meeting_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get latest saved analysis dashboard."""
    await _require_meeting(db, meeting_id, current_user)
    latest = await _latest_meeting_analysis(db, meeting_id)
    if not latest:
        return {"analysis": None, "updated_at": None}
    return {
        "analysis": latest.data,
        "updated_at": latest.created_at.isoformat() if latest.created_at else None,
        "analysis_type": latest.analysis_type,
    }


@router.post("/{meeting_id}/analyze")
async def analyze_meeting(
    meeting_id: UUID,
    force: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Analyze meeting via OpenRouter (preferred), then Ollama, then deterministic baseline."""
    meeting = await _require_meeting(db, meeting_id, current_user)
    await enforce_ai_budget(db, current_user)
    set_usage_context(current_user.id, "meeting_analysis")

    if not (meeting.transcription or "").strip():
        raise HTTPException(
            status_code=400,
            detail="Trascrizione assente: completa la trascrizione prima di avviare l'analisi.",
        )

    latest = await _latest_meeting_analysis(db, meeting_id)
    if latest and not force:
        return {
            "status": "ok",
            "analysis": latest.data,
            "updated_at": latest.created_at.isoformat() if latest.created_at else None,
            "cached": True,
        }

    participants = await _load_meeting_participants(db, meeting_id)
    documents = await _load_meeting_documents(db, meeting_id)
    ctx: Dict[str, Any] = {
        "meeting_id": str(meeting_id),
        "title": meeting.title,
        "description": meeting.description,
        "transcription": meeting.transcription,
        "transcription_diarized": meeting.transcription_diarized,
        "speaker_contact_map": meeting.speaker_contact_map or {},
        "participants": participants,
        "documents": documents,
    }
    try:
        analysis = await generate_meeting_analysis(ctx)
    except Exception as e:
        logging.exception("Meeting analysis failed for %s", meeting_id)
        err = str(e).strip()
        detail = (
            f"Analisi meeting non riuscita: {err[:280]}"
            if err
            else "Analisi meeting non riuscita. Verifica OpenRouter o la configurazione AI."
        )
        raise HTTPException(status_code=502, detail=detail) from e

    new_row = MeetingAnalysis(
        meeting_id=meeting_id,
        contact_id=None,
        analysis_type=MEETING_ANALYSIS_TYPE,
        data=analysis,
    )
    db.add(new_row)
    if isinstance(analysis, dict):
        try:
            from app.services.plaud_post_import import strategic_report_to_markdown

            report_md = strategic_report_to_markdown(analysis)
        except Exception:
            report_md = None
        if report_md:
            meeting.ai_summary = report_md[:20000]
        else:
            meeting.ai_summary = (analysis.get("main_details") or {}).get("short_summary")
    await db.commit()
    await db.refresh(new_row)

    # Solo / self-only notes → Area Personale only (no external contact enrichment)
    is_solo = False
    try:
        from app.services.personal_area_service import ensure_self_contact, get_personal_area_from_settings
        from app.services.plaud_speaker_identity import is_solo_or_self_only_meeting

        result_u = await db.execute(select(User).where(User.id == current_user.id))
        user_row = result_u.scalar_one_or_none() or current_user
        _area = await ensure_self_contact(db, user_row)
        user_row = (await db.execute(select(User).where(User.id == current_user.id))).scalar_one_or_none() or user_row
        _area = get_personal_area_from_settings(user_row.settings)
        diar = meeting.transcription_diarized if isinstance(meeting.transcription_diarized, dict) else {}
        plaud_meta = diar.get("plaud") if isinstance(diar.get("plaud"), dict) else {}
        is_solo = bool(plaud_meta.get("solo_or_self_only")) or is_solo_or_self_only_meeting(
            diarized=diar,
            speaker_contact_map=meeting.speaker_contact_map
            if isinstance(meeting.speaker_contact_map, dict)
            else {},
            self_contact_id=_area.get("self_contact_id"),
            user_full_name=user_row.full_name,
        )[0]
    except Exception:
        is_solo = False

    cross_ref_info = None
    if not is_solo:
        try:
            from app.services.meeting_cross_ref_service import apply_cross_refs_after_analysis

            cross_ref_info = await apply_cross_refs_after_analysis(
                db,
                meeting_id=meeting_id,
                user_id=current_user.id,
                analysis=analysis if isinstance(analysis, dict) else None,
            )
            if isinstance(cross_ref_info, dict) and isinstance(cross_ref_info.get("cross_references"), list):
                # Return resolved cross-refs (with contact_ids) to the client
                if isinstance(analysis, dict):
                    analysis = {**analysis, "cross_references": cross_ref_info["cross_references"]}
        except Exception as exc:
            import logging as _logging
            _logging.getLogger(__name__).warning(
                "Cross-reference step failed for meeting %s: %s", meeting_id, exc
            )

    # Refresh intel for participants + contacts mentioned but absent (skip for solo)
    enrich_ids = set()
    if not is_solo:
        for p in participants:
            cid = p.get("contact_id")
            if cid:
                enrich_ids.add(str(cid))
        if isinstance(cross_ref_info, dict):
            for row in cross_ref_info.get("cross_references") or []:
                if isinstance(row, dict) and row.get("status") == "mentioned_absent" and row.get("contact_id"):
                    enrich_ids.add(str(row["contact_id"]))

        for cid in enrich_ids:
            try:
                await refresh_contact_intel(str(cid), db)
            except Exception as exc:
                import logging as _logging
                _logging.getLogger(__name__).warning(
                    "Intel refresh failed for contact %s: %s", cid, exc
                )

    personal_area_updated = False
    try:
        from app.services.personal_area_service import refresh_personal_area_after_meeting

        personal_area_updated = await refresh_personal_area_after_meeting(
            db,
            user_id=current_user.id,
            meeting_id=meeting_id,
            analysis=analysis if isinstance(analysis, dict) else None,
            meeting_title=meeting.title,
            speaker_contact_map=meeting.speaker_contact_map
            if isinstance(meeting.speaker_contact_map, dict)
            else {},
            solo_or_self_only=is_solo,
        )
    except Exception as exc:
        import logging as _logging
        _logging.getLogger(__name__).warning(
            "Personal area refresh failed for meeting %s: %s", meeting_id, exc
        )

    return {
        "status": "ok",
        "analysis": analysis,
        "cross_references": (cross_ref_info or {}).get("cross_references") if isinstance(cross_ref_info, dict) else None,
        "solo_or_self_only": is_solo,
        "personal_area_updated": personal_area_updated,
        "updated_at": new_row.created_at.isoformat() if new_row.created_at else None,
        "cached": False,
    }


class CrossRefAssignBody(BaseModel):
    mentioned_name: str
    contact_id: UUID


@router.post("/{meeting_id}/cross-references/assign")
async def assign_meeting_cross_reference(
    meeting_id: UUID,
    body: CrossRefAssignBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """
    Manually assign an unmatched mentioned person (discussed in the meeting but not
    auto-matched to the contact list) to a contact. Clears the calendar alert for that name.
    """
    meeting = await _require_meeting(db, meeting_id, current_user)
    try:
        from app.services.meeting_cross_ref_service import assign_cross_reference_manually

        result = await assign_cross_reference_manually(
            db,
            meeting=meeting,
            user_id=current_user.id,
            mentioned_name=body.mentioned_name.strip(),
            contact_id=body.contact_id,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logging.exception("Manual cross-ref assign failed for meeting %s", meeting_id)
        raise HTTPException(status_code=500, detail=str(e)) from e
    return result


@router.put("/{meeting_id}")
async def update_meeting(
    meeting_id: UUID,
    meeting_data: MeetingUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Update a meeting. Optionally replace participants; syncs linked political appointment + Google Calendar when applicable."""
    meeting = await _require_meeting(db, meeting_id, current_user)

    payload = meeting_data.dict(exclude_unset=True)
    if "participant_contact_ids" in payload:
        pids = payload["participant_contact_ids"] or []
        await db.execute(delete(MeetingParticipant).where(MeetingParticipant.meeting_id == meeting_id))
        for cid in pids:
            db.add(MeetingParticipant(meeting_id=meeting_id, contact_id=cid))
        await db.flush()

    if meeting_data.title is not None:
        meeting.title = meeting_data.title
    if meeting_data.description is not None:
        meeting.description = meeting_data.description
    if meeting_data.start_time is not None:
        meeting.start_time = meeting_data.start_time
    if meeting_data.scheduled_start is not None:
        meeting.scheduled_start = meeting_data.scheduled_start
    elif "scheduled_start" in payload and meeting_data.scheduled_start is None:
        meeting.scheduled_start = None
    if meeting_data.end_time is not None:
        meeting.end_time = meeting_data.end_time
    if meeting_data.main_topic is not None:
        meeting.main_topic = meeting_data.main_topic
    if meeting_data.transcription is not None:
        meeting.transcription = meeting_data.transcription
    if meeting_data.transcription_diarized is not None:
        meeting.transcription_diarized = meeting_data.transcription_diarized
    newly_linked_contact_ids = []
    if meeting_data.speaker_contact_map is not None:
        prev_map = dict(meeting.speaker_contact_map or {})
        meeting.speaker_contact_map = meeting_data.speaker_contact_map
        # Persist Plaud/voice embeddings onto contacts so future meetings auto-identify speakers
        try:
            from app.services.plaud_speaker_identity import persist_speaker_assignments

            await persist_speaker_assignments(
                db,
                meeting_id=meeting_id,
                speaker_contact_map=meeting.speaker_contact_map or {},
                diarized=meeting.transcription_diarized
                if isinstance(meeting.transcription_diarized, dict)
                else None,
            )
        except Exception:
            logging.exception("Failed to persist speaker voice profiles for meeting %s", meeting_id)
        try:
            from app.services.plaud_post_import import apply_unmatched_flags

            apply_unmatched_flags(meeting)
        except Exception:
            logging.exception("Failed to refresh unmatched-speaker flags for meeting %s", meeting_id)
        new_map = meeting.speaker_contact_map or {}
        for label, cid in new_map.items():
            if cid and str(prev_map.get(label) or "") != str(cid):
                try:
                    newly_linked_contact_ids.append(UUID(str(cid)))
                except (TypeError, ValueError):
                    pass

    appt = await _political_appointment_for_meeting(db, meeting_id)
    # Meeting.description is internal (recording context); do not copy to appointment.notes / Google Calendar.
    sync_cal = appt is not None and (
        meeting_data.title is not None
        or meeting_data.start_time is not None
        or meeting_data.end_time is not None
        or "participant_contact_ids" in payload
    )
    if appt and sync_cal:
        if meeting_data.title is not None:
            appt.title = meeting.title
        if meeting_data.start_time is not None:
            appt.start_time = meeting.start_time
        if meeting_data.end_time is not None:
            appt.end_time = meeting.end_time
        if "participant_contact_ids" in payload:
            pids2 = payload["participant_contact_ids"] or []
            appt.contact_id = pids2[0] if pids2 else None
        await _push_google_update_for_political_appointment(db, appt, current_user.id)

    await db.commit()
    await db.refresh(meeting)

    enrich_result = None
    if newly_linked_contact_ids and meeting.transcription:
        try:
            from app.services.plaud_post_import import run_auto_analyze_and_enrich

            enrich_result = await run_auto_analyze_and_enrich(
                db,
                meeting=meeting,
                user_id=current_user.id,
                force=False,
                enrich_contact_ids=newly_linked_contact_ids,
            )
        except Exception:
            logging.exception("Post-link enrichment failed for meeting %s", meeting_id)

    return {
        "id": str(meeting.id),
        "title": meeting.title,
        "transcription": meeting.transcription,
        "transcription_diarized": meeting.transcription_diarized,
        "speaker_contact_map": meeting.speaker_contact_map or {},
        "status": "updated",
        "enrichment": enrich_result,
    }

@router.delete("/{meeting_id}")
async def delete_meeting(
    meeting_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete a meeting and its associated files.

    If a political appointment is linked to this meeting, also remove its Google Calendar
    event (when present) and delete the appointment row.
    """
    await _require_meeting(db, meeting_id, current_user)

    linked_appointment = await _political_appointment_for_meeting(db, meeting_id)
    if linked_appointment and linked_appointment.google_event_id:
        conn = await _google_oauth_conn(db, current_user.id)
        if sa_configured() or conn:
            try:
                delete_event(conn=conn, google_event_id=linked_appointment.google_event_id)
            except Exception as e:
                logging.error(f"Error deleting linked Google Calendar event: {e}")
    
    if linked_appointment:
        await db.delete(linked_appointment)
    purged = await purge_meeting_record(db, meeting_id)
    if not purged:
        raise HTTPException(status_code=404, detail="Meeting not found")
    await db.commit()

    return {"status": "deleted", "id": str(meeting_id)}

@router.post("/{meeting_id}/participants")
async def add_meeting_participant(
    meeting_id: UUID,
    contact_id: UUID = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Add a participant to a meeting"""
    await _require_meeting(db, meeting_id, current_user)
    
    # Check if participant already exists
    existing_result = await db.execute(
        select(MeetingParticipant).where(
            MeetingParticipant.meeting_id == meeting_id,
            MeetingParticipant.contact_id == contact_id
        )
    )
    existing = existing_result.scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=400, detail="Participant already added")
    
    # Add participant
    participant = MeetingParticipant(
        meeting_id=meeting_id,
        contact_id=contact_id
    )
    db.add(participant)
    await db.commit()
    
    return {"status": "added", "contact_id": str(contact_id)}

@router.delete("/{meeting_id}/participants/{contact_id}")
async def remove_meeting_participant(
    meeting_id: UUID,
    contact_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Remove a participant from a meeting"""
    await _require_meeting(db, meeting_id, current_user)
    
    # Find and delete participant
    participant_result = await db.execute(
        select(MeetingParticipant).where(
            MeetingParticipant.meeting_id == meeting_id,
            MeetingParticipant.contact_id == contact_id
        )
    )
    participant = participant_result.scalar_one_or_none()
    if not participant:
        raise HTTPException(status_code=404, detail="Participant not found")
    
    await db.delete(participant)
    await db.commit()
    
    return {"status": "removed", "contact_id": str(contact_id)}

@router.post("/{meeting_id}/documents")
async def upload_meeting_document(
    meeting_id: UUID,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Upload a document to a meeting"""
    await _require_meeting(db, meeting_id, current_user)
    
    # Validate file
    if not file.filename:
        raise HTTPException(status_code=400, detail="Filename is required")

    suffix = Path(file.filename).suffix.lower()
    if suffix in _MEETING_UPLOAD_BLOCKED_SUFFIXES:
        raise HTTPException(
            status_code=400,
            detail="Tipo di file non consentito: non sono ammessi eseguibili o file di programmazione/script.",
        )
    
    # Read file content
    try:
        file_content = await file.read()
        file_size = len(file_content)
        
        if file_size == 0:
            raise HTTPException(status_code=400, detail="File is empty")
    except Exception as e:
        import logging
        logging.error(f"Failed to read file: {str(e)}", exc_info=True)
        raise HTTPException(status_code=400, detail=f"Failed to read file: {str(e)}")

    from app.services.ai_usage import enforce_storage_budget
    await enforce_storage_budget(db, current_user, extra_bytes=file_size)

    # Upload to Backblaze B2
    # Run in executor to avoid blocking the event loop
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    
    try:
        loop = asyncio.get_event_loop()
        with ThreadPoolExecutor() as executor:
            file_url = await loop.run_in_executor(
                executor,
                upload_document_to_backblaze,
                file_content,
                file.filename or "document",
                str(meeting_id),
                file.content_type or "application/octet-stream"
            )
        
        if not file_url:
            raise HTTPException(status_code=500, detail="Upload succeeded but no URL returned")
    except ValueError as e:
        import logging
        error_msg = str(e)
        if "B2_APPLICATION_KEY" in error_msg or "B2_POLITICAL" in error_msg:
            error_msg = (
                "Backblaze B2 (bucket politico) non configurato. "
                "Impostare B2_POLITICAL_BUCKET_NAME e B2_POLITICAL_APPLICATION_KEY_ID / B2_POLITICAL_APPLICATION_KEY."
            )
        logging.error(f"Configuration error: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=error_msg)
    except HTTPException:
        raise
    except Exception as e:
        import logging
        # Log the full traceback for debugging
        import traceback
        logging.error(f"Failed to upload document to Backblaze: {str(e)}")
        logging.error(f"Traceback: {traceback.format_exc()}")
        error_detail = str(e)
        # Provide more helpful error messages
        if (
            "B2_APPLICATION_KEY" in error_detail
            or "B2_POLITICAL" in error_detail
            or "B2_BUCKET_NAME" in error_detail
        ):
            error_detail = (
                "Backblaze B2 (bucket politico) non configurato. "
                "Impostare B2_POLITICAL_BUCKET_NAME e le chiavi B2_POLITICAL_APPLICATION_*."
            )
        raise HTTPException(status_code=500, detail=error_detail)
    
    # Save document record to database
    new_document = MeetingDocument(
        meeting_id=meeting_id,
        file_path=file_url,
        file_name=file.filename,
        file_size=file_size,
        mime_type=file.content_type or "application/octet-stream"
    )
    
    db.add(new_document)
    await db.commit()
    await db.refresh(new_document)
    
    return {
        "id": str(new_document.id),
        "file_name": new_document.file_name,
        "file_path": new_document.file_path,
        "file_size": new_document.file_size,
        "mime_type": new_document.mime_type,
        "created_at": new_document.created_at.isoformat() if new_document.created_at else None
    }

@router.delete("/{meeting_id}/documents/{document_id}")
async def delete_meeting_document(
    meeting_id: UUID,
    document_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete a meeting document"""
    await _require_meeting(db, meeting_id, current_user)
    
    # Get document
    doc_result = await db.execute(
        select(MeetingDocument).where(
            MeetingDocument.id == document_id,
            MeetingDocument.meeting_id == meeting_id
        )
    )
    document = doc_result.scalar_one_or_none()
    
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    
    # Delete from Backblaze B2
    try:
        delete_document_from_backblaze(document.file_path)
    except Exception as e:
        import logging
        logging.error(f"Error deleting document from Backblaze: {e}")
        # Continue with database deletion even if B2 deletion fails
    
    # Delete from database
    await db.delete(document)
    await db.commit()
    
    return {"status": "deleted", "id": str(document_id)}

