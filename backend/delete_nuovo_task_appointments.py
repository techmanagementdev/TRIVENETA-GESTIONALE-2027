#!/usr/bin/env python3
"""
Delete appointments/meetings whose title contains a target phrase (default: "Nuovo task").

What it does (when --apply is used):
1) Finds political appointments with matching title.
2) Finds meetings with matching title.
3) Includes cross-linked rows so deletion is complete on both sides.
4) Deletes linked Google Calendar events for targeted appointments.
5) Deletes targeted appointment rows.
6) Deletes targeted meeting rows (and attempts to delete meeting docs/audio files first).

By default this runs in DRY-RUN mode and only prints what would be removed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
from dataclasses import dataclass
from typing import Dict, List, Optional
from uuid import UUID

from sqlalchemy import func, select

from app.database import AsyncSessionLocal
from app.models.contact import Contact  # noqa: F401 - ensure FK table is loaded in SQLAlchemy metadata
from app.models.google_calendar import GoogleCalendarConnection
from app.models.meeting import Meeting, MeetingDocument
from app.models.property import Appointment
from app.models.user import User  # noqa: F401 - ensure FK table is loaded in SQLAlchemy metadata
from app.services.google_calendar_service import delete_event
from app.services.google_service_account import is_configured as sa_configured
from app.utils.document_upload import delete_document_from_backblaze
from app.utils.political_b2_storage import delete_political_object_key


@dataclass
class CleanupPlan:
    appointments: List[Appointment]
    meetings: List[Meeting]


def _norm_phrase(v: str) -> str:
    return (v or "").strip().lower()


async def _build_cleanup_plan(phrase: str) -> CleanupPlan:
    needle = _norm_phrase(phrase)
    if not needle:
        return CleanupPlan(appointments=[], meetings=[])

    async with AsyncSessionLocal() as db:
        appt_by_title = (
            await db.execute(
                select(Appointment).where(
                    Appointment.title.isnot(None),
                    func.lower(Appointment.title).contains(needle),
                    Appointment.property_id.is_(None),
                    Appointment.client_id.is_(None),
                )
            )
        ).scalars().all()

        meeting_by_title = (
            await db.execute(
                select(Meeting).where(
                    Meeting.title.isnot(None),
                    func.lower(Meeting.title).contains(needle),
                )
            )
        ).scalars().all()

        appt_map: Dict[UUID, Appointment] = {a.id: a for a in appt_by_title}
        meeting_map: Dict[UUID, Meeting] = {m.id: m for m in meeting_by_title}

        # Ensure "both sides" are covered:
        # - appointments linked to matching-title meetings
        # - meetings linked to matching-title appointments
        if meeting_map:
            linked_appts = (
                await db.execute(
                    select(Appointment).where(
                        Appointment.meeting_id.in_(list(meeting_map.keys())),
                        Appointment.property_id.is_(None),
                        Appointment.client_id.is_(None),
                    )
                )
            ).scalars().all()
            for appt in linked_appts:
                appt_map[appt.id] = appt

        meeting_ids_from_appt = [a.meeting_id for a in appt_map.values() if a.meeting_id]
        if meeting_ids_from_appt:
            linked_meetings = (
                await db.execute(select(Meeting).where(Meeting.id.in_(meeting_ids_from_appt)))
            ).scalars().all()
            for meeting in linked_meetings:
                meeting_map[meeting.id] = meeting

        appointments = sorted(appt_map.values(), key=lambda a: (a.start_time or a.created_at or 0))
        meetings = sorted(meeting_map.values(), key=lambda m: (m.start_time or m.created_at or 0))
        return CleanupPlan(appointments=appointments, meetings=meetings)


async def _get_google_conn_cache() -> Dict[UUID, GoogleCalendarConnection]:
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(GoogleCalendarConnection))).scalars().all()
    return {row.user_id: row for row in rows if row.user_id}


def _cleanup_meeting_storage(meeting: Meeting, docs: List[MeetingDocument]) -> None:
    for doc in docs:
        try:
            delete_document_from_backblaze(doc.file_path)
        except Exception as exc:
            print(f"[warn] document delete failed ({doc.id}): {exc}")

    if meeting.audio_file_path:
        try:
            if meeting.audio_file_path.startswith("b2:"):
                delete_political_object_key(meeting.audio_file_path[3:].lstrip("/"))
            elif os.path.isfile(meeting.audio_file_path):
                meeting_dir = os.path.dirname(meeting.audio_file_path)
                if meeting_dir and os.path.exists(meeting_dir):
                    shutil.rmtree(meeting_dir)
        except Exception as exc:
            print(f"[warn] audio delete failed ({meeting.id}): {exc}")


async def _apply_cleanup(plan: CleanupPlan) -> None:
    conn_by_user = {} if sa_configured() else await _get_google_conn_cache()
    all_conns = list(conn_by_user.values())
    appt_ids = [a.id for a in plan.appointments]
    meeting_ids = [m.id for m in plan.meetings]

    async with AsyncSessionLocal() as db:
        if meeting_ids:
            docs_by_meeting: Dict[UUID, List[MeetingDocument]] = {}
            docs = (
                await db.execute(select(MeetingDocument).where(MeetingDocument.meeting_id.in_(meeting_ids)))
            ).scalars().all()
            for doc in docs:
                docs_by_meeting.setdefault(doc.meeting_id, []).append(doc)
        else:
            docs_by_meeting = {}

        # 1) Google Calendar event cleanup for targeted appointments
        for appt in plan.appointments:
            if not appt.google_event_id:
                continue
            deleted = False
            # Service-account mode ignores conn and uses the shared calendar.
            if sa_configured():
                deleted = delete_event(conn=None, google_event_id=appt.google_event_id)
            else:
                # First try the owner's OAuth connection, then any other known calendar
                # connection as fallback (event might have been created under another account).
                preferred_conn = conn_by_user.get(appt.created_by) if appt.created_by else None
                tried: set[UUID] = set()
                if preferred_conn and preferred_conn.id:
                    tried.add(preferred_conn.id)
                    deleted = delete_event(conn=preferred_conn, google_event_id=appt.google_event_id)
                if not deleted:
                    for conn in all_conns:
                        if conn.id in tried:
                            continue
                        if conn.id:
                            tried.add(conn.id)
                        if delete_event(conn=conn, google_event_id=appt.google_event_id):
                            deleted = True
                            break
            if not deleted:
                print(f"[warn] google event not deleted (appointment {appt.id}, event {appt.google_event_id})")

        # 2) External meeting storage cleanup
        for meeting in plan.meetings:
            _cleanup_meeting_storage(meeting, docs_by_meeting.get(meeting.id, []))

        # 3) Delete appointments
        if appt_ids:
            live_appts = (
                await db.execute(select(Appointment).where(Appointment.id.in_(appt_ids)))
            ).scalars().all()
            for appt in live_appts:
                await db.delete(appt)

        # 4) Delete meetings
        if meeting_ids:
            live_meetings = (
                await db.execute(select(Meeting).where(Meeting.id.in_(meeting_ids)))
            ).scalars().all()
            for meeting in live_meetings:
                await db.delete(meeting)

        await db.commit()


def _print_plan(plan: CleanupPlan, phrase: str) -> None:
    print("")
    print(f"Target phrase: {phrase!r}")
    print(f"Appointments matched: {len(plan.appointments)}")
    print(f"Meetings matched: {len(plan.meetings)}")
    print("")
    if plan.appointments:
        print("Appointments:")
        for appt in plan.appointments:
            title = (appt.title or "").strip() or "(no title)"
            print(f"  - {appt.id} | {title} | start={appt.start_time} | meeting_id={appt.meeting_id}")
    if plan.meetings:
        print("")
        print("Meetings:")
        for meeting in plan.meetings:
            title = (meeting.title or "").strip() or "(no title)"
            print(f"  - {meeting.id} | {title} | start={meeting.start_time}")
    print("")


async def _run(args: argparse.Namespace) -> None:
    plan = await _build_cleanup_plan(args.phrase)
    _print_plan(plan, args.phrase)

    if not args.apply:
        print("DRY-RUN only. Nothing deleted.")
        print("Run with --apply to execute deletion.")
        return

    if not plan.appointments and not plan.meetings:
        print("Nothing to delete.")
        return

    await _apply_cleanup(plan)
    print("Deletion completed.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Delete appointments/meetings by title phrase and remove linked Google events."
    )
    parser.add_argument(
        "--phrase",
        default="Nuovo task",
        help='Title phrase to match (case-insensitive). Default: "Nuovo task"',
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually perform deletion. Without this flag, script runs as dry-run.",
    )
    args = parser.parse_args()
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()

