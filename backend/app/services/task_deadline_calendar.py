"""Political calendar rows + optional Google sync for task Scadenza (due_datetime).

Supports optional start_datetime for multi-day ranges: one appointment per calendar day
(Europe/Rome). Per day: explicit start/end times when set on boundary days; otherwise 09:00–18:00.
Midnight local on a boundary means \"date only\" for that boundary (use default 09:00 or 18:00).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import List, Tuple
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.contact import Contact
from app.models.google_calendar import GoogleCalendarConnection
from app.models.project import Task
from app.models.property import Appointment
from app.services.appointment_task_links import get_appointment_ids_for_task, set_task_appointment_links
from app.services.google_calendar_service import create_event, delete_event, update_event
from app.services.google_service_account import get_calendar_id as sa_get_calendar_id, is_configured as sa_configured

_DEADLINE_TZ = ZoneInfo("Europe/Rome")
_SLOT_START = time(9, 0)
_SLOT_END = time(18, 0)


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _rome(dt: datetime) -> datetime:
    return _aware(dt).astimezone(_DEADLINE_TZ)


def _is_midnight_local(dt: datetime) -> bool:
    loc = _rome(dt)
    return loc.hour == 0 and loc.minute == 0 and loc.second == 0 and loc.microsecond == 0


def _calendar_slots(task: Task) -> List[Tuple[datetime, datetime]]:
    """(start, end) in Europe/Rome, timezone-aware, one pair per calendar day in range."""
    if not task.due_datetime:
        return []
    due_loc = _rome(task.due_datetime)
    d_end = due_loc.date()

    if task.start_datetime:
        st_loc = _rome(task.start_datetime)
        d_start = st_loc.date()
    else:
        st_loc = None
        d_start = d_end

    if d_end < d_start:
        d_start, d_end = d_end, d_start

    out: List[Tuple[datetime, datetime]] = []
    cur: date = d_start
    while cur <= d_end:
        is_first = cur == d_start
        is_last = cur == d_end

        if is_first and st_loc is not None and cur == st_loc.date():
            if task.start_datetime and not _is_midnight_local(task.start_datetime):
                st_t = datetime.combine(cur, st_loc.time(), tzinfo=_DEADLINE_TZ)
            else:
                st_t = datetime.combine(cur, _SLOT_START, tzinfo=_DEADLINE_TZ)
        else:
            st_t = datetime.combine(cur, _SLOT_START, tzinfo=_DEADLINE_TZ)

        if is_last and cur == due_loc.date():
            if not _is_midnight_local(task.due_datetime):
                en_t = datetime.combine(cur, due_loc.time(), tzinfo=_DEADLINE_TZ)
            else:
                en_t = datetime.combine(cur, _SLOT_END, tzinfo=_DEADLINE_TZ)
        else:
            en_t = datetime.combine(cur, _SLOT_END, tzinfo=_DEADLINE_TZ)

        if en_t <= st_t:
            en_t = st_t + timedelta(hours=1)
        out.append((st_t, en_t))
        cur = cur + timedelta(days=1)
    return out


async def _google_oauth_conn(db: AsyncSession, user_id: UUID):
    if sa_configured():
        return None
    r = await db.execute(select(GoogleCalendarConnection).where(GoogleCalendarConnection.user_id == user_id))
    return r.scalar_one_or_none()


async def _participant_emails_names(db: AsyncSession, contact_id: UUID | None) -> tuple[list[str], list[str]]:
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


async def _google_push_appointment(db: AsyncSession, appt: Appointment, user_id: UUID) -> None:
    if appt.source == "google":
        return
    conn = await _google_oauth_conn(db, user_id)
    if not sa_configured() and conn is None:
        return
    emails, names = await _participant_emails_names(db, appt.contact_id)
    end = appt.end_time or appt.start_time
    if appt.google_event_id:
        res = update_event(
            conn,
            google_event_id=appt.google_event_id,
            title=appt.title or "Scadenza",
            start_time=appt.start_time,
            end_time=end,
            description=appt.notes,
            location=appt.location,
            participant_emails=emails or None,
            participant_names=names or None,
            is_online_meeting=bool(appt.is_online_meeting),
        )
        if res:
            appt.google_etag = res.get("etag")
            appt.last_synced_at = datetime.now(timezone.utc)
            appt.needs_google_sync = False
        else:
            appt.needs_google_sync = True
        return
    result = create_event(
        conn=conn,
        title=appt.title or "Scadenza",
        start_time=appt.start_time,
        end_time=end,
        description=appt.notes,
        location=appt.location,
        participant_emails=emails or None,
        participant_names=names or None,
        is_online_meeting=bool(appt.is_online_meeting),
    )
    if result:
        appt.google_event_id = result["id"]
        appt.google_etag = result.get("etag")
        appt.google_calendar_id = sa_get_calendar_id() if sa_configured() else (conn.calendar_id or "primary")
        appt.last_synced_at = datetime.now(timezone.utc)
        appt.needs_google_sync = False
    else:
        appt.needs_google_sync = True


async def _google_delete_appointment(db: AsyncSession, appt: Appointment, user_id: UUID) -> None:
    if not appt.google_event_id:
        return
    conn = await _google_oauth_conn(db, user_id)
    if sa_configured() or conn:
        delete_event(conn=conn, google_event_id=appt.google_event_id)


async def _clear_managed_deadline_appointments(db: AsyncSession, task: Task, user_id: UUID) -> None:
    managed = list(task.deadline_calendar_appointment_ids or [])
    if not managed:
        return
    manual = (await get_appointment_ids_for_task(db, task.id)) - set(managed)
    for aid in managed:
        appt = await db.get(Appointment, aid)
        if appt:
            await _google_delete_appointment(db, appt, user_id)
            await db.delete(appt)
    task.deadline_calendar_appointment_ids = []
    await db.flush()
    await set_task_appointment_links(db, task.id, list(manual), user_id)
    await db.flush()


async def sync_task_deadline_calendar(db: AsyncSession, task: Task, user_id: UUID) -> None:
    if not task.due_datetime:
        await _clear_managed_deadline_appointments(db, task, user_id)
        await db.flush()
        return

    managed = list(task.deadline_calendar_appointment_ids or [])
    manual = (await get_appointment_ids_for_task(db, task.id)) - set(managed)

    for aid in managed:
        appt = await db.get(Appointment, aid)
        if appt:
            await _google_delete_appointment(db, appt, user_id)
            await db.delete(appt)
    task.deadline_calendar_appointment_ids = []
    await db.flush()
    await set_task_appointment_links(db, task.id, list(manual), user_id)
    await db.flush()

    slots = _calendar_slots(task)
    base_title = (task.name or "").strip() or "Scadenza"
    new_ids: List[UUID] = []

    for idx, (slot_start, slot_end) in enumerate(slots):
        day_label = slot_start.strftime("%d/%m/%Y")
        title = base_title if len(slots) == 1 else f"{base_title} ({day_label})"
        notes = (
            f"Scadenza attività (task).\nTask ID: {task.id}\nGiorno: {slot_start.date().isoformat()}\n"
            f"Slot {idx + 1}/{len(slots)}"
        )
        appt = Appointment(
            property_id=None,
            client_id=None,
            contact_id=task.assigned_to,
            meeting_id=None,
            title=title,
            start_time=slot_start,
            end_time=slot_end,
            notes=notes,
            location=None,
            is_online_meeting=False,
            status="scheduled",
            created_by=user_id,
            source="local",
            needs_google_sync=False,
        )
        db.add(appt)
        await db.flush()
        new_ids.append(appt.id)
        await _google_push_appointment(db, appt, user_id)

    task.deadline_calendar_appointment_ids = new_ids
    await db.flush()
    await set_task_appointment_links(db, task.id, list(manual | set(new_ids)), user_id)
    await db.flush()


async def delete_task_deadline_calendar_if_any(db: AsyncSession, task: Task, user_id: UUID) -> None:
    await _clear_managed_deadline_appointments(db, task, user_id)
    await db.flush()
