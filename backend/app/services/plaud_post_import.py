"""
Post-import pipeline for Plaud recordings:
- link/create calendar Appointment
- flag unmatched speakers
- auto meeting analysis + contact intel (mapped contacts only)
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models.contact import Contact
from app.models.meeting import Meeting, MeetingAnalysis, MeetingParticipant
from app.models.property import Appointment
from app.services.appointment_access import appointment_accessible_filter
from app.services.contact_intel_service import refresh_contact_intel
from app.services.meeting_analysis_service import MEETING_ANALYSIS_TYPE, generate_meeting_analysis

logger = logging.getLogger(__name__)

_MATCH_WINDOW = timedelta(minutes=45)


def _norm_title(s: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def collect_unmatched_speakers(
    diarized: Optional[Dict[str, Any]],
    speaker_contact_map: Optional[Dict[str, Any]],
) -> List[Dict[str, str]]:
    """Return speaker labels that appear in the transcript but are not mapped to a contact."""
    mapped = {
        str(k).strip()
        for k, v in (speaker_contact_map or {}).items()
        if v and str(v).strip()
    }
    labels: Set[str] = set()
    if isinstance(diarized, dict):
        for u in diarized.get("utterances") or []:
            if not isinstance(u, dict):
                continue
            label = str(u.get("speaker_label") or u.get("speaker") or "").strip()
            if label:
                labels.add(label)
        for sp in diarized.get("speakers") or []:
            if isinstance(sp, dict):
                label = str(sp.get("label") or sp.get("speaker_label") or sp.get("name") or "").strip()
            else:
                label = str(sp or "").strip()
            if label:
                labels.add(label)
    unmatched: List[Dict[str, str]] = []
    for label in sorted(labels):
        if label not in mapped:
            display = label
            if isinstance(diarized, dict):
                rename = (diarized.get("speaker_names") or diarized.get("renamed_speakers") or {})
                if isinstance(rename, dict) and rename.get(label):
                    display = str(rename[label])
            unmatched.append({"speaker_label": label, "display_name": display})
    return unmatched


def apply_unmatched_flags(meeting: Meeting) -> List[Dict[str, str]]:
    """
    Record unmapped generic speakers for diagnostics, but do NOT raise calendar
    alerts — named Plaud speakers are auto-created as contacts on import.
    """
    diar = meeting.transcription_diarized if isinstance(meeting.transcription_diarized, dict) else {}
    unmatched = collect_unmatched_speakers(diar, meeting.speaker_contact_map)
    plaud = diar.get("plaud") if isinstance(diar.get("plaud"), dict) else {}
    plaud = dict(plaud)
    plaud["unmatched_speakers"] = unmatched
    # Business rule: never block agenda with manual-link prompts after Plaud sync
    plaud["needs_contact_link"] = False
    plaud["needs_mention_link"] = False
    diar = dict(diar)
    diar["plaud"] = plaud
    meeting.transcription_diarized = diar
    flag_modified(meeting, "transcription_diarized")
    return unmatched


def meeting_needs_contact_link(meeting: Optional[Meeting]) -> bool:
    """Always False for calendar UX — contacts are auto-created from Plaud names."""
    return False


async def link_or_create_appointment_for_meeting(
    db: AsyncSession,
    *,
    meeting: Meeting,
    user_id: UUID,
) -> Tuple[Optional[Appointment], str]:
    """
    Match an existing calendar appointment by time overlap (±45m) + optional title,
    otherwise create a local Appointment with source='plaud'.
    """
    if not meeting.start_time:
        return None, "skipped_no_start"

    # Already linked?
    existing_link = (
        await db.execute(
            select(Appointment).where(
                Appointment.meeting_id == meeting.id,
                Appointment.property_id.is_(None),
                Appointment.client_id.is_(None),
                appointment_accessible_filter(user_id),
            )
        )
    ).scalar_one_or_none()
    if existing_link:
        return existing_link, "already_linked"

    start = meeting.start_time
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    window_start = start - _MATCH_WINDOW
    window_end = start + _MATCH_WINDOW
    end = meeting.end_time or (start + timedelta(minutes=30))

    candidates = (
        await db.execute(
            select(Appointment).where(
                Appointment.property_id.is_(None),
                Appointment.client_id.is_(None),
                appointment_accessible_filter(user_id),
                Appointment.start_time >= window_start,
                Appointment.start_time <= window_end,
            )
        )
    ).scalars().all()

    meeting_title = _norm_title(meeting.title)
    best: Optional[Appointment] = None
    best_score = -1
    for apt in candidates:
        if apt.meeting_id and apt.meeting_id != meeting.id:
            continue
        score = 1
        apt_title = _norm_title(apt.title)
        if meeting_title and apt_title:
            if meeting_title == apt_title:
                score += 3
            elif meeting_title in apt_title or apt_title in meeting_title:
                score += 2
        # Prefer closer start times
        delta = abs((apt.start_time - start).total_seconds()) if apt.start_time else 99999
        score += max(0, 2 - int(delta // 900))
        if score > best_score:
            best_score = score
            best = apt

    if best is not None:
        best.meeting_id = meeting.id
        if not best.contact_id:
            # Prefer first mapped participant
            smap = meeting.speaker_contact_map if isinstance(meeting.speaker_contact_map, dict) else {}
            for cid in smap.values():
                try:
                    best.contact_id = UUID(str(cid))
                    break
                except (TypeError, ValueError):
                    continue
        return best, "matched"

    # Create calendar row so Plaud meetings appear next to Google Meet entries
    contact_id = None
    smap = meeting.speaker_contact_map if isinstance(meeting.speaker_contact_map, dict) else {}
    for cid in smap.values():
        try:
            contact_id = UUID(str(cid))
            break
        except (TypeError, ValueError):
            continue

    apt = Appointment(
        title=(meeting.title or "Plaud recording")[:255],
        start_time=start,
        end_time=end,
        meeting_id=meeting.id,
        contact_id=contact_id,
        status="completed",
        created_by=user_id,
        source="plaud",
        notes="Imported from Plaud",
    )
    db.add(apt)
    await db.flush()
    return apt, "created"


async def _load_participants_ctx(db: AsyncSession, meeting_id: UUID) -> List[Dict[str, Any]]:
    rows = await db.execute(
        select(MeetingParticipant, Contact)
        .join(Contact, MeetingParticipant.contact_id == Contact.id)
        .where(MeetingParticipant.meeting_id == meeting_id)
    )
    out: List[Dict[str, Any]] = []
    for p, c in rows.all():
        out.append(
            {
                "contact_id": str(p.contact_id),
                "contact": {
                    "id": str(c.id),
                    "first_name": c.first_name,
                    "last_name": c.last_name,
                },
            }
        )
    return out


def strategic_report_to_markdown(analysis: Dict[str, Any]) -> Optional[str]:
    sr = analysis.get("strategic_report") if isinstance(analysis, dict) else None
    if not isinstance(sr, dict):
        return None
    parts: List[str] = ["# Strategic report", ""]
    reading = sr.get("reading_note")
    if reading:
        parts.extend([f"**Reading note.** {reading}", ""])
    overview = sr.get("general_overview")
    if overview:
        parts.extend(["## 1. General overview of the situation", str(overview), ""])
    people = sr.get("people_mapping")
    if isinstance(people, list) and people:
        parts.append("## 2. People mapping")
        for row in people:
            if not isinstance(row, dict):
                continue
            person = row.get("person_role") or row.get("person") or ""
            weight = row.get("decision_weight") or ""
            who = row.get("who_motivation") or row.get("conversation") or ""
            rep = row.get("reputation_relations") or row.get("open_source") or ""
            parts.append(f"- **{person}** ({weight}): {who}")
            if rep:
                parts.append(f"  - Open source: {rep}")
        parts.append("")
    lever = sr.get("strategic_lever")
    if lever:
        parts.extend(["## 3. The strategic lever", str(lever), ""])
    sections = sr.get("thematic_sections")
    if isinstance(sections, list):
        for i, sec in enumerate(sections, start=4):
            if not isinstance(sec, dict):
                continue
            title = sec.get("title") or f"Section {i}"
            body = sec.get("body") or ""
            parts.extend([f"## {i}. {title}", str(body), ""])
    actions = sr.get("output_actions")
    if isinstance(actions, list) and actions:
        parts.append("## OUTPUT — Actions / next steps")
        for a in actions:
            if not isinstance(a, dict):
                continue
            horizon = a.get("horizon") or ""
            theme = a.get("theme") or ""
            text = a.get("action") or a.get("text") or ""
            parts.append(f"- [{horizon} / {theme}] {text}")
        parts.append("")
    app_a = sr.get("appendix_a_names")
    if isinstance(app_a, list) and app_a:
        parts.append("## Appendix A — Names: verifications and corrections")
        for row in app_a:
            if not isinstance(row, dict):
                continue
            status = row.get("status") or ""
            as_t = row.get("as_transcribed") or ""
            corr = row.get("corrected") or ""
            basis = row.get("basis") or ""
            parts.append(f"- ({status}) {as_t} → {corr} — {basis}")
        parts.append("")
    app_b = sr.get("appendix_b_findings")
    if isinstance(app_b, list) and app_b:
        parts.append("## Appendix B — New open-source findings")
        for item in app_b:
            parts.append(f"- {item}")
        parts.append("")
    figures = sr.get("figures_note")
    if figures:
        parts.extend([str(figures), ""])
    parts.append("— End of report — Definitive version —")
    return "\n".join(parts).strip()


def _meeting_marked_solo(meeting: Meeting) -> bool:
    diar = meeting.transcription_diarized if isinstance(meeting.transcription_diarized, dict) else {}
    plaud = diar.get("plaud") if isinstance(diar.get("plaud"), dict) else {}
    return bool(plaud.get("solo_or_self_only"))


async def _resolve_solo_flag(
    db: AsyncSession,
    *,
    meeting: Meeting,
    user_id: UUID,
    solo_or_self_only: Optional[bool] = None,
) -> bool:
    if solo_or_self_only is not None:
        return bool(solo_or_self_only)
    if _meeting_marked_solo(meeting):
        return True
    try:
        from app.models.user import User
        from app.services.personal_area_service import ensure_self_contact, get_personal_area_from_settings
        from app.services.plaud_speaker_identity import is_solo_or_self_only_meeting

        user = await db.get(User, user_id)
        if user:
            area = await ensure_self_contact(db, user)
            user = await db.get(User, user_id) or user
            area = get_personal_area_from_settings(user.settings)
        else:
            area = get_personal_area_from_settings(None)
        solo, _reason = is_solo_or_self_only_meeting(
            diarized=meeting.transcription_diarized
            if isinstance(meeting.transcription_diarized, dict)
            else {},
            speaker_contact_map=meeting.speaker_contact_map
            if isinstance(meeting.speaker_contact_map, dict)
            else {},
            self_contact_id=area.get("self_contact_id"),
            user_full_name=user.full_name if user else None,
        )
        return solo
    except Exception:
        logger.debug("solo detection failed for meeting %s", meeting.id, exc_info=True)
        return False


async def run_auto_analyze_and_enrich(
    db: AsyncSession,
    *,
    meeting: Meeting,
    user_id: UUID,
    force: bool = False,
    enrich_contact_ids: Optional[List[UUID]] = None,
    solo_or_self_only: Optional[bool] = None,
) -> Dict[str, Any]:
    """Run meeting analysis (idempotent) and refresh intel for mapped contacts only.

    Solo/self-only meetings: still analyze + update Area Personale; skip external
    contact intel / cross-ref contact creation.
    """
    if not (meeting.transcription or "").strip():
        # Empty memo still counts as imported; try personal-area if self is known.
        is_solo = await _resolve_solo_flag(
            db, meeting=meeting, user_id=user_id, solo_or_self_only=solo_or_self_only
        )
        personal_ok = False
        if is_solo:
            try:
                from app.services.personal_area_service import refresh_personal_area_after_meeting

                personal_ok = await refresh_personal_area_after_meeting(
                    db,
                    user_id=user_id,
                    meeting_id=meeting.id,
                    analysis={"per_person": []},
                    meeting_title=meeting.title,
                    speaker_contact_map=meeting.speaker_contact_map
                    if isinstance(meeting.speaker_contact_map, dict)
                    else {},
                    solo_or_self_only=True,
                )
            except Exception:
                logger.exception(
                    "refresh_personal_area_after_meeting failed for empty solo meeting %s",
                    meeting.id,
                )
        return {
            "status": "skipped",
            "reason": "no_transcription",
            "solo_or_self_only": is_solo,
            "enriched_contacts": [],
            "personal_area_updated": personal_ok,
        }

    is_solo = await _resolve_solo_flag(
        db, meeting=meeting, user_id=user_id, solo_or_self_only=solo_or_self_only
    )

    latest = (
        await db.execute(
            select(MeetingAnalysis)
            .where(
                MeetingAnalysis.meeting_id == meeting.id,
                MeetingAnalysis.analysis_type == MEETING_ANALYSIS_TYPE,
            )
            .order_by(MeetingAnalysis.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    analysis: Optional[Dict[str, Any]] = None
    if latest and isinstance(latest.data, dict) and not force:
        analysis = latest.data
        cached = True
    else:
        from app.services.ai_usage import set_usage_context

        set_usage_context(user_id, "meeting_analysis")
        participants = await _load_participants_ctx(db, meeting.id)
        ctx = {
            "meeting_id": str(meeting.id),
            "title": meeting.title,
            "description": meeting.description,
            "transcription": meeting.transcription,
            "transcription_diarized": meeting.transcription_diarized,
            "speaker_contact_map": meeting.speaker_contact_map or {},
            "participants": participants,
            "documents": [],
            "solo_or_self_only": is_solo,
        }
        analysis = await generate_meeting_analysis(ctx)
        db.add(
            MeetingAnalysis(
                meeting_id=meeting.id,
                contact_id=None,
                analysis_type=MEETING_ANALYSIS_TYPE,
                data=analysis,
            )
        )
        md_summary = None
        if isinstance(analysis, dict):
            md_summary = (analysis.get("main_details") or {}).get("short_summary")
            report_md = strategic_report_to_markdown(analysis)
            if report_md:
                meeting.ai_summary = report_md[:20000]
            elif md_summary:
                meeting.ai_summary = str(md_summary)[:20000]
        await db.commit()
        cached = False

    cross_ref_info: Dict[str, Any] = {"status": "skipped"}
    if not is_solo:
        try:
            from app.services.meeting_cross_ref_service import apply_cross_refs_after_analysis

            cross_ref_info = await apply_cross_refs_after_analysis(
                db,
                meeting_id=meeting.id,
                user_id=user_id,
                analysis=analysis if isinstance(analysis, dict) else None,
            )
        except Exception:
            logger.exception("Cross-reference step failed for meeting %s", meeting.id)
            cross_ref_info = {"status": "error"}
    else:
        cross_ref_info = {"status": "skipped", "reason": "solo_or_self_only"}

    # Enrich mapped participants + any contacts newly linked via cross-refs.
    # Solo notes: do not refresh external contact intel dashboards.
    ids: Set[UUID] = set()
    if is_solo:
        ids = set()
    elif enrich_contact_ids:
        ids.update(enrich_contact_ids)
    else:
        smap = meeting.speaker_contact_map if isinstance(meeting.speaker_contact_map, dict) else {}
        for cid in smap.values():
            try:
                ids.add(UUID(str(cid)))
            except (TypeError, ValueError):
                pass
        pr = await db.execute(
            select(MeetingParticipant.contact_id).where(MeetingParticipant.meeting_id == meeting.id)
        )
        for (cid,) in pr.all():
            if cid:
                ids.add(cid)

    if not is_solo and isinstance(cross_ref_info, dict):
        for row in cross_ref_info.get("cross_references") or []:
            if not isinstance(row, dict):
                continue
            if row.get("status") == "mentioned_absent" and row.get("contact_id"):
                try:
                    ids.add(UUID(str(row["contact_id"])))
                except (TypeError, ValueError):
                    pass

    enriched: List[str] = []
    for cid in ids:
        try:
            await refresh_contact_intel(str(cid), db)
            enriched.append(str(cid))
        except Exception:
            logger.exception("refresh_contact_intel failed for %s", cid)

    personal_ok = False
    try:
        from app.services.personal_area_service import refresh_personal_area_after_meeting

        personal_ok = await refresh_personal_area_after_meeting(
            db,
            user_id=user_id,
            meeting_id=meeting.id,
            analysis=analysis if isinstance(analysis, dict) else None,
            meeting_title=meeting.title,
            speaker_contact_map=meeting.speaker_contact_map
            if isinstance(meeting.speaker_contact_map, dict)
            else {},
            solo_or_self_only=is_solo,
        )
    except Exception:
        logger.exception("refresh_personal_area_after_meeting failed for meeting %s", meeting.id)

    return {
        "status": "ok",
        "cached": cached,
        "enriched_contacts": enriched,
        "personal_area_updated": personal_ok,
        "solo_or_self_only": is_solo,
        "cross_references": cross_ref_info,
        "has_strategic_report": bool(
            isinstance(analysis, dict) and isinstance(analysis.get("strategic_report"), dict)
        ),
    }


async def finalize_plaud_meeting_import(
    db: AsyncSession,
    *,
    meeting: Meeting,
    user_id: UUID,
    auto_analyze: bool = True,
    solo_or_self_only: Optional[bool] = None,
) -> Dict[str, Any]:
    unmatched = apply_unmatched_flags(meeting)
    if solo_or_self_only or _meeting_marked_solo(meeting):
        unmatched = []
    apt, apt_action = await link_or_create_appointment_for_meeting(
        db, meeting=meeting, user_id=user_id
    )
    await db.commit()
    await db.refresh(meeting)

    analyze_info: Dict[str, Any] = {"status": "skipped"}
    if auto_analyze:
        try:
            analyze_info = await run_auto_analyze_and_enrich(
                db,
                meeting=meeting,
                user_id=user_id,
                force=False,
                solo_or_self_only=solo_or_self_only,
            )
        except Exception as e:
            logger.exception("Auto analyze after Plaud import failed for %s", meeting.id)
            analyze_info = {"status": "error", "error": str(e)}

    return {
        "appointment_id": str(apt.id) if apt else None,
        "appointment_action": apt_action,
        "unmatched_speakers": unmatched,
        "needs_contact_link": False,
        "solo_or_self_only": bool(
            solo_or_self_only
            or _meeting_marked_solo(meeting)
            or (isinstance(analyze_info, dict) and analyze_info.get("solo_or_self_only"))
        ),
        "analyze": analyze_info,
    }
