"""
Detect contacts discussed in a meeting who were NOT participants, link them
into relationship maps, and keep durable cross-reference history on profiles.

Runs after meeting analysis is saved, before/around contact intel refresh.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models.contact import Contact
from app.models.meeting import Meeting, MeetingAnalysis, MeetingParticipant
from app.services.meeting_analysis_service import MEETING_ANALYSIS_TYPE
from app.services.plaud_speaker_identity import build_name_index

logger = logging.getLogger(__name__)

_MAX_MENTIONS_PER_CONTACT = 80
_MAX_REL_NODES = 12


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _display_name(c: Contact) -> str:
    return f"{(c.first_name or '').strip()} {(c.last_name or '').strip()}".strip() or "Contatto"


def _participant_ids(db_rows: List[Any]) -> Set[str]:
    return {str(r) for r in db_rows if r}


def _extract_candidate_names(analysis: Dict[str, Any]) -> List[Dict[str, str]]:
    """Pull person-like names from AI analysis (cross_references + strategic report)."""
    out: List[Dict[str, str]] = []
    seen: Set[str] = set()

    def add(name: str, *, context: str = "", quote: str = "", relation_hint: str = "") -> None:
        n = (name or "").strip()
        if len(n) < 2:
            return
        key = _norm(n)
        if key in seen or key.startswith("speaker"):
            return
        # Skip obvious non-person orgs-only short tokens
        if key in {"team", "azienda", "company", "meeting", "riunione"}:
            return
        seen.add(key)
        out.append(
            {
                "mentioned_name": n,
                "context": (context or "").strip()[:800],
                "quote": (quote or "").strip()[:500],
                "relation_hint": (relation_hint or "").strip()[:120],
            }
        )

    xref = analysis.get("cross_references")
    if isinstance(xref, list):
        for row in xref:
            if not isinstance(row, dict):
                continue
            add(
                str(row.get("mentioned_name") or row.get("name") or ""),
                context=str(row.get("context") or row.get("summary") or ""),
                quote=str(row.get("quote") or ""),
                relation_hint=str(row.get("relation_hint") or row.get("relation") or ""),
            )

    sr = analysis.get("strategic_report") if isinstance(analysis.get("strategic_report"), dict) else {}
    for row in sr.get("people_mapping") or []:
        if not isinstance(row, dict):
            continue
        person = str(row.get("person_role") or row.get("person") or "")
        # person_role often "Name — role"; take left side
        name = person.split("—")[0].split("-")[0].split(",")[0].strip()
        add(
            name,
            context=str(row.get("who_motivation") or "")[:800],
            relation_hint=str(row.get("decision_weight") or ""),
        )
    for row in sr.get("appendix_a_names") or []:
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "").upper()
        name = str(row.get("corrected") or row.get("as_transcribed") or "").strip()
        if status == "NOT_CONFIRMED" and not row.get("corrected"):
            continue
        add(name, context=str(row.get("basis") or ""), relation_hint=status)

    return out


def _resolve_name_to_contact(
    name: str,
    name_index: Dict[str, str],
    contacts_by_id: Dict[str, Contact],
) -> Optional[Contact]:
    key = _norm(name)
    if not key:
        return None
    if key in name_index:
        return contacts_by_id.get(name_index[key])
    # Partial: full name contained / contains
    best: Optional[Contact] = None
    best_len = 0
    for idx_key, cid in name_index.items():
        if len(idx_key) < 3:
            continue
        if idx_key in key or key in idx_key:
            if len(idx_key) > best_len:
                best_len = len(idx_key)
                best = contacts_by_id.get(cid)
    if best:
        return best
    # Token overlap (first+last)
    tokens = [t for t in key.split() if len(t) > 1]
    if len(tokens) >= 2:
        for c in contacts_by_id.values():
            full = _norm(_display_name(c))
            if all(t in full for t in tokens):
                return c
    return None


def _merge_mention_entry(existing: List[Any], entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    mid = str(entry.get("meeting_id") or "")
    out: List[Dict[str, Any]] = []
    replaced = False
    for item in existing:
        if not isinstance(item, dict):
            continue
        if mid and str(item.get("meeting_id") or "") == mid:
            out.append(entry)
            replaced = True
        else:
            out.append(item)
    if not replaced:
        out.insert(0, entry)
    return out[:_MAX_MENTIONS_PER_CONTACT]


def _upsert_rel_node(nodes: List[Dict[str, Any]], node: Dict[str, Any]) -> List[Dict[str, Any]]:
    cid = str(node.get("contact_id") or "")
    label = _norm(str(node.get("label") or ""))
    out: List[Dict[str, Any]] = []
    found = False
    for n in nodes:
        if not isinstance(n, dict):
            continue
        same = (cid and str(n.get("contact_id") or "") == cid) or (
            label and _norm(str(n.get("label") or "")) == label
        )
        if same:
            merged = {**n, **node}
            out.append(merged)
            found = True
        else:
            out.append(n)
    if not found:
        out.append(node)
    return out[:_MAX_REL_NODES]


def apply_unmatched_mention_flags(
    meeting: Meeting,
    resolved: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Persist unresolved mentioned people on the meeting (same alert path as Plaud speakers).
    Flags live under transcription_diarized.plaud so calendar `needs_contact_link` can see them.
    """
    unmatched = [
        {
            "mentioned_name": str(r.get("mentioned_name") or ""),
            "display_name": str(r.get("display_name") or r.get("mentioned_name") or ""),
            "context": str(r.get("context") or ""),
            "quote": str(r.get("quote") or ""),
            "relation_hint": str(r.get("relation_hint") or ""),
        }
        for r in resolved
        if isinstance(r, dict)
        and not r.get("matched")
        and r.get("status") in ("unknown", None, "")
        and str(r.get("mentioned_name") or "").strip()
    ]
    diar = meeting.transcription_diarized if isinstance(meeting.transcription_diarized, dict) else {}
    diar = dict(diar)
    plaud = diar.get("plaud") if isinstance(diar.get("plaud"), dict) else {}
    plaud = dict(plaud)
    plaud["unmatched_mentions"] = unmatched
    # Keep diagnostics only — do not raise calendar manual-link alerts
    plaud["needs_mention_link"] = False
    plaud["needs_contact_link"] = False
    diar["plaud"] = plaud
    meeting.transcription_diarized = diar
    flag_modified(meeting, "transcription_diarized")
    return unmatched


def _link_absent_mention_to_contact(
    *,
    meeting: Meeting,
    contact: Contact,
    contacts_by_id: Dict[str, Contact],
    participants_info: List[Dict[str, str]],
    cand: Dict[str, str],
    meeting_date: Optional[str],
) -> None:
    """Write meeting_mentions / discussed_contacts / relationship_map for one resolved mention."""
    cid = str(contact.id)
    pd = dict(contact.profile_data) if isinstance(contact.profile_data, dict) else {}
    mention_entry = {
        "meeting_id": str(meeting.id),
        "meeting_title": meeting.title,
        "meeting_date": meeting_date,
        "context": cand.get("context") or "",
        "quote": cand.get("quote") or "",
        "relation_hint": cand.get("relation_hint") or "discussed",
        "mentioned_by": participants_info,
        "source": "meeting_cross_ref",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    hist = pd.get("meeting_mentions")
    if not isinstance(hist, list):
        hist = []
    pd["meeting_mentions"] = _merge_mention_entry(hist, mention_entry)

    rel_nodes = pd.get("relationship_map")
    if not isinstance(rel_nodes, list):
        rel_nodes = []
    for p in participants_info:
        rel_nodes = _upsert_rel_node(
            rel_nodes,
            {
                "label": p["display_name"],
                "contact_id": p["contact_id"],
                "rel": "Ne ha parlato in riunione",
                "source": "cross_ref",
                "color": "#e3a13e",
                "x": 20 + (len(rel_nodes) % 5) * 14,
                "y": 18 + (len(rel_nodes) % 3) * 28,
            },
        )
    pd["relationship_map"] = rel_nodes
    contact.profile_data = pd
    flag_modified(contact, "profile_data")

    for p in participants_info:
        speaker = contacts_by_id.get(p["contact_id"])
        if not speaker:
            continue
        spd = dict(speaker.profile_data) if isinstance(speaker.profile_data, dict) else {}
        discussed = spd.get("discussed_contacts")
        if not isinstance(discussed, list):
            discussed = []
        disc_entry = {
            "contact_id": cid,
            "display_name": _display_name(contact),
            "meeting_id": str(meeting.id),
            "meeting_title": meeting.title,
            "meeting_date": meeting_date,
            "context": cand.get("context") or "",
            "relation_hint": cand.get("relation_hint") or "discussed",
            "source": "meeting_cross_ref",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        discussed = _merge_mention_entry(discussed, disc_entry)
        spd["discussed_contacts"] = discussed[:_MAX_MENTIONS_PER_CONTACT]

        s_rel = spd.get("relationship_map")
        if not isinstance(s_rel, list):
            s_rel = []
        s_rel = _upsert_rel_node(
            s_rel,
            {
                "label": _display_name(contact),
                "contact_id": cid,
                "rel": "Citato in riunione",
                "source": "cross_ref",
                "color": "#8b6fd6",
                "x": 78 - (len(s_rel) % 5) * 12,
                "y": 22 + (len(s_rel) % 3) * 26,
            },
        )
        spd["relationship_map"] = s_rel
        speaker.profile_data = spd
        flag_modified(speaker, "profile_data")


async def _meeting_participants_context(
    db: AsyncSession,
    meeting: Meeting,
    user_id: UUID,
) -> Tuple[Set[str], Dict[str, Contact], List[Dict[str, str]]]:
    participant_rows = (
        await db.execute(
            select(MeetingParticipant.contact_id).where(MeetingParticipant.meeting_id == meeting.id)
        )
    ).all()
    participant_ids = {str(r[0]) for r in participant_rows if r and r[0]}
    smap = meeting.speaker_contact_map if isinstance(meeting.speaker_contact_map, dict) else {}
    for cid in smap.values():
        if cid:
            participant_ids.add(str(cid))

    contacts = list(
        (await db.execute(select(Contact).where(Contact.created_by == user_id))).scalars().all()
    )
    contacts_by_id = {str(c.id): c for c in contacts}
    participants_info: List[Dict[str, str]] = []
    for pid in participant_ids:
        c = contacts_by_id.get(pid)
        if c:
            participants_info.append({"contact_id": pid, "display_name": _display_name(c)})
    return participant_ids, contacts_by_id, participants_info


async def persist_meeting_cross_references(
    db: AsyncSession,
    *,
    meeting: Meeting,
    analysis: Dict[str, Any],
    user_id: UUID,
) -> Dict[str, Any]:
    """
    Resolve people mentioned in the analysis who are in the user's contact list
    but not meeting participants. Persist:
    - resolved list onto MeetingAnalysis.data.cross_references
    - unmatched mentions on meeting for calendar alert / manual assign
    - meeting_mentions on mentioned contacts
    - relationship_map edges (with contact_id) on participants + mentioned contacts
    """
    if not isinstance(analysis, dict):
        return {"status": "skipped", "reason": "no_analysis"}

    participant_ids, contacts_by_id, participants_info = await _meeting_participants_context(
        db, meeting, user_id
    )
    name_index = build_name_index(list(contacts_by_id.values()))

    candidates = _extract_candidate_names(analysis)
    resolved: List[Dict[str, Any]] = []
    linked_count = 0

    meeting_date = None
    if meeting.start_time:
        meeting_date = (
            meeting.start_time.isoformat()
            if hasattr(meeting.start_time, "isoformat")
            else str(meeting.start_time)
        )

    for cand in candidates:
        contact = _resolve_name_to_contact(cand["mentioned_name"], name_index, contacts_by_id)
        if not contact:
            resolved.append(
                {
                    **cand,
                    "contact_id": None,
                    "matched": False,
                    "status": "unknown",
                    "in_meeting": False,
                    "needs_manual_assign": True,
                }
            )
            continue

        cid = str(contact.id)
        in_meeting = cid in participant_ids
        row = {
            **cand,
            "contact_id": cid,
            "matched": True,
            "status": "participant" if in_meeting else "mentioned_absent",
            "in_meeting": in_meeting,
            "display_name": _display_name(contact),
            "mentioned_by": participants_info,
            "needs_manual_assign": False,
        }
        resolved.append(row)

        if in_meeting:
            continue

        linked_count += 1
        _link_absent_mention_to_contact(
            meeting=meeting,
            contact=contact,
            contacts_by_id=contacts_by_id,
            participants_info=participants_info,
            cand=cand,
            meeting_date=meeting_date,
        )

    unmatched = apply_unmatched_mention_flags(meeting, resolved)

    # Persist resolved list onto latest meeting analysis row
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
    if latest and isinstance(latest.data, dict):
        data = dict(latest.data)
        data["cross_references"] = resolved
        latest.data = data
        flag_modified(latest, "data")

    await db.commit()
    return {
        "status": "ok",
        "candidates": len(candidates),
        "resolved_total": len(resolved),
        "linked_absent": linked_count,
        "unmatched_mentions": unmatched,
        "needs_mention_link": bool(unmatched),
        "cross_references": resolved,
    }


async def assign_cross_reference_manually(
    db: AsyncSession,
    *,
    meeting: Meeting,
    user_id: UUID,
    mentioned_name: str,
    contact_id: UUID,
) -> Dict[str, Any]:
    """
    Manually link an unmatched mentioned person to a contact, then clear the alert
    for that name and enrich the contact.
    """
    name = (mentioned_name or "").strip()
    if not name:
        raise ValueError("mentioned_name is required")

    contact = await db.get(Contact, contact_id)
    if not contact or str(contact.created_by) != str(user_id):
        raise ValueError("Contact not found")

    participant_ids, contacts_by_id, participants_info = await _meeting_participants_context(
        db, meeting, user_id
    )
    contacts_by_id[str(contact.id)] = contact

    meeting_date = None
    if meeting.start_time:
        meeting_date = (
            meeting.start_time.isoformat()
            if hasattr(meeting.start_time, "isoformat")
            else str(meeting.start_time)
        )

    # Pull context from analysis / unmatched flags if available
    context = quote = relation_hint = ""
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
    resolved: List[Dict[str, Any]] = []
    if latest and isinstance(latest.data, dict):
        raw = latest.data.get("cross_references")
        if isinstance(raw, list):
            resolved = [dict(r) for r in raw if isinstance(r, dict)]

    if not resolved:
        diar = meeting.transcription_diarized if isinstance(meeting.transcription_diarized, dict) else {}
        plaud = diar.get("plaud") if isinstance(diar.get("plaud"), dict) else {}
        for u in plaud.get("unmatched_mentions") or []:
            if isinstance(u, dict):
                resolved.append({**u, "matched": False, "status": "unknown", "needs_manual_assign": True})

    name_key = _norm(name)
    updated_row: Optional[Dict[str, Any]] = None
    new_resolved: List[Dict[str, Any]] = []
    found = False
    for row in resolved:
        row_name = str(row.get("mentioned_name") or row.get("display_name") or "")
        if _norm(row_name) == name_key:
            found = True
            in_meeting = str(contact.id) in participant_ids
            updated_row = {
                **row,
                "mentioned_name": row.get("mentioned_name") or name,
                "contact_id": str(contact.id),
                "matched": True,
                "status": "participant" if in_meeting else "mentioned_absent",
                "in_meeting": in_meeting,
                "display_name": _display_name(contact),
                "mentioned_by": participants_info,
                "needs_manual_assign": False,
                "assigned_manually": True,
            }
            context = str(updated_row.get("context") or "")
            quote = str(updated_row.get("quote") or "")
            relation_hint = str(updated_row.get("relation_hint") or "")
            new_resolved.append(updated_row)
        else:
            new_resolved.append(row)

    if not found:
        updated_row = {
            "mentioned_name": name,
            "contact_id": str(contact.id),
            "matched": True,
            "status": "mentioned_absent" if str(contact.id) not in participant_ids else "participant",
            "in_meeting": str(contact.id) in participant_ids,
            "display_name": _display_name(contact),
            "mentioned_by": participants_info,
            "context": "",
            "quote": "",
            "relation_hint": "manual_assign",
            "needs_manual_assign": False,
            "assigned_manually": True,
        }
        new_resolved.append(updated_row)

    if updated_row and not updated_row.get("in_meeting"):
        _link_absent_mention_to_contact(
            meeting=meeting,
            contact=contact,
            contacts_by_id=contacts_by_id,
            participants_info=participants_info,
            cand={
                "mentioned_name": name,
                "context": context,
                "quote": quote,
                "relation_hint": relation_hint or "manual_assign",
            },
            meeting_date=meeting_date,
        )

    unmatched = apply_unmatched_mention_flags(meeting, new_resolved)

    if latest:
        data = dict(latest.data) if isinstance(latest.data, dict) else {}
        data["cross_references"] = new_resolved
        latest.data = data
        flag_modified(latest, "data")

    await db.commit()

    try:
        from app.services.contact_intel_service import refresh_contact_intel

        await refresh_contact_intel(str(contact.id), db)
        for p in participants_info:
            await refresh_contact_intel(p["contact_id"], db)
    except Exception:
        logger.exception("Intel refresh after manual cross-ref assign failed")

    return {
        "status": "ok",
        "assigned": updated_row,
        "cross_references": new_resolved,
        "unmatched_mentions": unmatched,
        "needs_mention_link": bool(unmatched),
        "needs_contact_link": bool(
            (meeting.transcription_diarized or {}).get("plaud", {}).get("needs_contact_link")
            if isinstance(meeting.transcription_diarized, dict)
            else False
        ),
    }


async def apply_cross_refs_after_analysis(
    db: AsyncSession,
    *,
    meeting_id: UUID,
    user_id: UUID,
    analysis: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    meeting = await db.get(Meeting, meeting_id)
    if not meeting:
        return {"status": "skipped", "reason": "meeting_not_found"}
    data = analysis
    if data is None:
        latest = (
            await db.execute(
                select(MeetingAnalysis)
                .where(
                    MeetingAnalysis.meeting_id == meeting_id,
                    MeetingAnalysis.analysis_type == MEETING_ANALYSIS_TYPE,
                )
                .order_by(MeetingAnalysis.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        data = latest.data if latest and isinstance(latest.data, dict) else None
    if not data:
        return {"status": "skipped", "reason": "no_analysis"}
    try:
        return await persist_meeting_cross_references(
            db, meeting=meeting, analysis=data, user_id=user_id
        )
    except Exception:
        logger.exception("Cross-reference persistence failed for meeting %s", meeting_id)
        return {"status": "error"}
