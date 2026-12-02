"""Manage many-to-many links between political appointments and tasks; log changes on task activity."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence, Set
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.appointment_task_link import AppointmentTaskLink
from app.models.contact import Contact
from app.models.meeting import Meeting, MeetingParticipant
from app.models.project import Phase, Project, Task, TaskActivity
from app.models.property import Appointment
from app.utils.datetime_api import datetime_to_api_iso


async def appointment_log_label(db: AsyncSession, appointment_id: UUID) -> str:
    a = await db.get(Appointment, appointment_id)
    if not a:
        return str(appointment_id)
    t = (a.title or "Appuntamento").strip() or "Appuntamento"
    st = a.start_time.isoformat() if a.start_time else ""
    return f"{t} ({st})"


async def _appointment_link_blob(db: AsyncSession, appointment_id: UUID) -> Dict[str, Any]:
    a = await db.get(Appointment, appointment_id)
    if not a:
        return {
            "appointment_id": str(appointment_id),
            "meeting_id": None,
            "contact_id": None,
            "date": None,
        }
    date_s = None
    if a.start_time:
        date_s = a.start_time.date().isoformat()
    return {
        "appointment_id": str(appointment_id),
        "meeting_id": str(a.meeting_id) if a.meeting_id else None,
        "contact_id": str(a.contact_id) if a.contact_id else None,
        "date": date_s,
    }


async def log_task_link_activity(
    db: AsyncSession,
    task_id: UUID,
    user_id: UUID,
    old_label: Optional[str],
    new_label: Optional[str],
    *,
    old_appointment_id: Optional[UUID] = None,
    new_appointment_id: Optional[UUID] = None,
):
    meta: Dict[str, Any] = {}
    if old_appointment_id:
        meta["old"] = await _appointment_link_blob(db, old_appointment_id)
    if new_appointment_id:
        meta["new"] = await _appointment_link_blob(db, new_appointment_id)
    content = json.dumps(meta) if meta else None
    act = TaskActivity(
        task_id=task_id,
        user_id=user_id,
        activity_type="updated",
        field_name="appointment_link",
        old_value=old_label,
        new_value=new_label,
        content=content,
    )
    db.add(act)


async def get_task_ids_for_appointment(db: AsyncSession, appointment_id: UUID) -> Set[UUID]:
    r = await db.execute(
        select(AppointmentTaskLink.task_id).where(AppointmentTaskLink.appointment_id == appointment_id)
    )
    return {row[0] for row in r.fetchall()}


async def get_appointment_ids_for_task(db: AsyncSession, task_id: UUID) -> Set[UUID]:
    r = await db.execute(
        select(AppointmentTaskLink.appointment_id).where(AppointmentTaskLink.task_id == task_id)
    )
    return {row[0] for row in r.fetchall()}


async def verify_political_appointment(db: AsyncSession, appointment_id: UUID) -> Optional[Appointment]:
    r = await db.execute(
        select(Appointment).where(
            Appointment.id == appointment_id,
            Appointment.property_id.is_(None),
            Appointment.client_id.is_(None),
        )
    )
    return r.scalar_one_or_none()


async def set_appointment_task_links(
    db: AsyncSession,
    appointment_id: UUID,
    new_task_ids: Sequence[UUID],
    user_id: UUID,
) -> None:
    appt = await verify_political_appointment(db, appointment_id)
    if not appt:
        return
    new_set: Set[UUID] = set(new_task_ids)
    for tid in new_set:
        t = await db.get(Task, tid)
        if not t:
            from fastapi import HTTPException

            raise HTTPException(status_code=400, detail=f"Task not found: {tid}")

    old = await get_task_ids_for_appointment(db, appointment_id)
    removed = old - new_set
    added = new_set - old

    await db.execute(delete(AppointmentTaskLink).where(AppointmentTaskLink.appointment_id == appointment_id))
    for tid in new_set:
        db.add(
            AppointmentTaskLink(
                appointment_id=appointment_id,
                task_id=tid,
                created_by=user_id,
            )
        )

    label = await appointment_log_label(db, appointment_id)
    for tid in removed:
        await log_task_link_activity(
            db, tid, user_id, label, None, old_appointment_id=appointment_id
        )
    for tid in added:
        await log_task_link_activity(
            db, tid, user_id, None, label, new_appointment_id=appointment_id
        )


async def set_task_appointment_links(
    db: AsyncSession,
    task_id: UUID,
    new_appointment_ids: Sequence[UUID],
    user_id: UUID,
) -> None:
    t = await db.get(Task, task_id)
    if not t:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="Task not found")

    new_set: Set[UUID] = set(new_appointment_ids)
    for aid in new_set:
        ap = await verify_political_appointment(db, aid)
        if not ap:
            from fastapi import HTTPException

            raise HTTPException(status_code=400, detail=f"Appointment not found or not a political appointment: {aid}")

    old = await get_appointment_ids_for_task(db, task_id)
    removed = old - new_set
    added = new_set - old

    await db.execute(delete(AppointmentTaskLink).where(AppointmentTaskLink.task_id == task_id))
    for aid in new_set:
        db.add(
            AppointmentTaskLink(
                appointment_id=aid,
                task_id=task_id,
                created_by=user_id,
            )
        )

    for aid in removed:
        lbl = await appointment_log_label(db, aid)
        await log_task_link_activity(db, task_id, user_id, lbl, None, old_appointment_id=aid)
    for aid in added:
        lbl = await appointment_log_label(db, aid)
        await log_task_link_activity(db, task_id, user_id, None, lbl, new_appointment_id=aid)


async def linked_tasks_payload(db: AsyncSession, appointment_id: UUID) -> List[dict]:
    stmt = (
        select(Task, Phase.name, Project.name)
        .join(AppointmentTaskLink, AppointmentTaskLink.task_id == Task.id)
        .join(Phase, Task.phase_id == Phase.id)
        .join(Project, Phase.project_id == Project.id)
        .where(AppointmentTaskLink.appointment_id == appointment_id)
        .order_by(Project.name, Phase.name, Task.task_order, Task.name)
    )
    r = await db.execute(stmt)
    out = []
    for task, phase_name, project_name in r.all():
        out.append(
            {
                "id": str(task.id),
                "name": task.name,
                "phase_id": str(task.phase_id),
                "phase_name": phase_name,
                "project_name": project_name,
            }
        )
    return out


async def political_appointment_link_counts_for_tasks(db: AsyncSession, task_ids: Sequence[UUID]) -> Dict[UUID, int]:
    """How many linked political (non-property) appointments per task — any link, with or without meeting_id."""
    if not task_ids:
        return {}
    stmt = (
        select(AppointmentTaskLink.task_id, func.count())
        .join(Appointment, AppointmentTaskLink.appointment_id == Appointment.id)
        .where(
            AppointmentTaskLink.task_id.in_(task_ids),
            Appointment.property_id.is_(None),
            Appointment.client_id.is_(None),
        )
        .group_by(AppointmentTaskLink.task_id)
    )
    r = await db.execute(stmt)
    return {row[0]: int(row[1]) for row in r.all()}


async def meeting_counts_for_tasks(db: AsyncSession, task_ids: Sequence[UUID]) -> Dict[UUID, int]:
    """How many linked political appointments per task have a meeting_id (one-shot for list views)."""
    if not task_ids:
        return {}
    stmt = (
        select(AppointmentTaskLink.task_id, func.count())
        .join(Appointment, AppointmentTaskLink.appointment_id == Appointment.id)
        .where(
            AppointmentTaskLink.task_id.in_(task_ids),
            Appointment.property_id.is_(None),
            Appointment.client_id.is_(None),
            Appointment.meeting_id.isnot(None),
        )
        .group_by(AppointmentTaskLink.task_id)
    )
    r = await db.execute(stmt)
    return {row[0]: int(row[1]) for row in r.all()}


async def count_political_appointment_links_for_task(db: AsyncSession, task_id: UUID) -> int:
    stmt = (
        select(func.count())
        .select_from(AppointmentTaskLink)
        .join(Appointment, AppointmentTaskLink.appointment_id == Appointment.id)
        .where(
            AppointmentTaskLink.task_id == task_id,
            Appointment.property_id.is_(None),
            Appointment.client_id.is_(None),
        )
    )
    r = await db.execute(stmt)
    return int(r.scalar() or 0)


async def count_task_linked_meetings(db: AsyncSession, task_id: UUID) -> int:
    stmt = (
        select(func.count())
        .select_from(AppointmentTaskLink)
        .join(Appointment, AppointmentTaskLink.appointment_id == Appointment.id)
        .where(
            AppointmentTaskLink.task_id == task_id,
            Appointment.property_id.is_(None),
            Appointment.client_id.is_(None),
            Appointment.meeting_id.isnot(None),
        )
    )
    r = await db.execute(stmt)
    return int(r.scalar() or 0)


async def _contact_as_participant_dict(db: AsyncSession, contact_id: Optional[UUID]) -> Optional[dict]:
    """Primary contact on political appointment (often the only named attendee before MeetingParticipant rows exist)."""
    if not contact_id:
        return None
    c = await db.get(Contact, contact_id)
    if not c:
        return None
    nm = " ".join(p for p in [c.first_name or "", c.last_name or ""] if p).strip()
    return {
        "id": str(c.id),
        "first_name": c.first_name,
        "last_name": c.last_name,
        "display_name": nm or "—",
    }


def _merge_primary_into_participants(participants: List[dict], primary: Optional[dict]) -> List[dict]:
    if not primary:
        return participants
    pid = str(primary.get("id"))
    if any(str(p.get("id")) == pid for p in participants):
        return participants
    return list(participants) + [primary]


async def _meeting_payload_with_participants(db: AsyncSession, meeting_id: UUID) -> Optional[dict]:
    meeting = await db.get(Meeting, meeting_id)
    if not meeting:
        return None
    part_result = await db.execute(
        select(MeetingParticipant, Contact)
        .outerjoin(Contact, MeetingParticipant.contact_id == Contact.id)
        .where(MeetingParticipant.meeting_id == meeting.id)
    )
    participants = []
    for _mp, c in part_result.all():
        if c:
            nm = " ".join(p for p in [c.first_name or "", c.last_name or ""] if p).strip()
            display_name = nm or "—"
            cid = str(c.id)
            first_name, last_name = c.first_name, c.last_name
        else:
            display_name = "Contatto non disponibile"
            cid = str(_mp.contact_id)
            first_name, last_name = None, None
        participants.append(
            {
                "id": cid,
                "first_name": first_name,
                "last_name": last_name,
                "display_name": display_name,
            }
        )
    dur_min = None
    if meeting.start_time and meeting.end_time:
        dur_min = int((meeting.end_time - meeting.start_time).total_seconds() / 60)
    return {
        "id": str(meeting.id),
        "title": meeting.title,
        "start_time": datetime_to_api_iso(meeting.start_time),
        "end_time": datetime_to_api_iso(meeting.end_time),
        "status": meeting.status,
        "duration_minutes": dur_min,
        "participants": participants,
    }


def _synthetic_meeting_from_appointment(a: Appointment, meeting_id: UUID) -> dict:
    """When appointment.meeting_id is set but the Meeting row is missing (orphan FK), still return a usable payload."""
    dur_min = None
    if a.start_time and a.end_time:
        dur_min = int((a.end_time - a.start_time).total_seconds() / 60)
    return {
        "id": str(meeting_id),
        "title": a.title,
        "start_time": datetime_to_api_iso(a.start_time),
        "end_time": datetime_to_api_iso(a.end_time),
        "status": a.status,
        "duration_minutes": dur_min,
        "participants": [],
    }


async def linked_appointments_payload(db: AsyncSession, task_id: UUID) -> List[dict]:
    stmt = (
        select(Appointment)
        .join(AppointmentTaskLink, AppointmentTaskLink.appointment_id == Appointment.id)
        .where(
            AppointmentTaskLink.task_id == task_id,
            Appointment.property_id.is_(None),
            Appointment.client_id.is_(None),
        )
        .order_by(Appointment.start_time.desc())
    )
    r = await db.execute(stmt)
    out = []
    for a in r.scalars().all():
        primary_contact = await _contact_as_participant_dict(db, a.contact_id)
        contact_display_name = primary_contact["display_name"] if primary_contact else None

        row = {
            "id": str(a.id),
            "title": a.title,
            "start_time": datetime_to_api_iso(a.start_time),
            "end_time": datetime_to_api_iso(a.end_time),
            "status": a.status,
            "meeting_id": str(a.meeting_id) if a.meeting_id else None,
            "contact_id": str(a.contact_id) if a.contact_id else None,
            "contact_display_name": contact_display_name,
        }
        if a.meeting_id:
            mp = await _meeting_payload_with_participants(db, a.meeting_id)
            if mp:
                merged = _merge_primary_into_participants(mp.get("participants") or [], primary_contact)
                row["meeting"] = {**mp, "participants": merged}
            else:
                syn = _synthetic_meeting_from_appointment(a, a.meeting_id)
                syn["participants"] = _merge_primary_into_participants([], primary_contact)
                row["meeting"] = syn
        out.append(row)
    return out
