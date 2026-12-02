"""
Google Calendar API service - create, update, delete events.
Supports both OAuth (per-user) and Service Account (shared calendar).
"""

from datetime import datetime, timezone
import json
import logging
import re
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from app.core.config import settings
from google.auth.exceptions import RefreshError
from app.services.google_oauth_service import (
    build_credentials,
    refresh_credentials,
    oauth_scopes_for_refresh,
    has_calendar_oauth_scope,
)
from app.services.google_service_account import is_configured as sa_configured, get_calendar_service as sa_get_service, get_calendar_id as sa_get_calendar_id
from google.oauth2.credentials import Credentials

logger = logging.getLogger(__name__)


def _get_service_for_conn(conn) -> "Resource | None":
    """Build Calendar API service from connection tokens."""
    granted = getattr(conn, "granted_scopes", None)
    if not has_calendar_oauth_scope(granted):
        logger.warning(
            "Google Calendar OAuth: token lacks calendar scope — user must reconnect via Calendar"
        )
        return None
    creds = build_credentials(
        access_token=conn.access_token or "",
        refresh_token=conn.refresh_token,
        token_expiry=conn.token_expiry,
        client_id=settings.GOOGLE_CLIENT_ID,
        client_secret=settings.GOOGLE_CLIENT_SECRET,
        scopes=oauth_scopes_for_refresh(granted),
    )
    try:
        creds = refresh_credentials(creds)
    except RefreshError as e:
        logger.warning("Google Calendar OAuth refresh failed: %s", e)
        return None
    return build("calendar", "v3", credentials=creds)


def _get_calendar_service(conn=None):
    """Get Calendar API service - from SA if configured, else from OAuth conn."""
    if sa_configured():
        return sa_get_service(), sa_get_calendar_id()
    if conn:
        service = _get_service_for_conn(conn)
        if not service:
            return None, None
        return service, (conn.calendar_id or "primary")
    return None, None


def _to_iso(dt: datetime) -> str:
    """Ensure datetime is timezone-aware and return ISO string."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _merge_description_with_participant_names(
    description: str | None, participant_names: list[str] | None
) -> str:
    """Append a readable participant list so organizers can add them in Google Calendar UI."""
    chunks: list[str] = []
    if description and description.strip():
        chunks.append(description.strip())
    if participant_names:
        lines = [n.strip() for n in participant_names if n and str(n).strip()]
        if lines:
            block = "--- Partecipanti (aggiungere in Google Calendar) ---\n" + "\n".join(
                f"• {line}" for line in lines
            )
            chunks.append(block)
    return "\n\n".join(chunks)


def create_event(
    conn=None,
    title: str = "",
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    description: str | None = None,
    location: str | None = None,
    participant_emails: list[str] | None = None,
    participant_names: list[str] | None = None,
    is_online_meeting: bool = False,
) -> dict | None:
    """Create event in Google Calendar. Uses SA if configured, else OAuth conn. Returns {id, etag} or None."""
    if not start_time:
        return None
    try:
        service, calendar_id = _get_calendar_service(conn)
        if not service:
            logger.warning("Google create_event skipped: calendar service unavailable")
            return None
        end = end_time or start_time
        full_description = _merge_description_with_participant_names(description, participant_names)
        base_body = {
            "summary": title or "Appuntamento",
            "description": full_description,
            "location": location or "",
            "start": {"dateTime": _to_iso(start_time), "timeZone": "UTC"},
            "end": {"dateTime": _to_iso(end), "timeZone": "UTC"},
        }
        body = dict(base_body)
        if participant_emails:
            body["attendees"] = [{"email": email} for email in participant_emails if email]
        if is_online_meeting:
            body["conferenceData"] = {
                "createRequest": {
                    "requestId": f"osint-{int(datetime.now(tz=timezone.utc).timestamp() * 1000)}",
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            }
        event = (
            service.events()
            .insert(
                calendarId=calendar_id,
                body=body,
                conferenceDataVersion=1 if is_online_meeting else 0,
                sendUpdates="all" if participant_emails else "none",
            )
            .execute()
        )
        return {"id": event.get("id"), "etag": event.get("etag")}
    except HttpError as e:
        # Meet/conferenceData often fails for service accounts (Workspace policy) while plain events work.
        # Retry without Meet but keep attendees + sendUpdates so invites still go out.
        logger.warning("Google create_event failed (full payload): %s", e)
        try:
            service, calendar_id = _get_calendar_service(conn)
            if not service:
                return None
            if participant_emails and is_online_meeting:
                body_no_meet = dict(base_body)
                body_no_meet["attendees"] = [{"email": email} for email in participant_emails if email]
                event = (
                    service.events()
                    .insert(
                        calendarId=calendar_id,
                        body=body_no_meet,
                        conferenceDataVersion=0,
                        sendUpdates="all",
                    )
                    .execute()
                )
                logger.warning(
                    "Google create_event: created without Meet link (API/policy); attendees kept"
                )
                return {"id": event.get("id"), "etag": event.get("etag")}
            event = (
                service.events()
                .insert(
                    calendarId=calendar_id,
                    body=base_body,
                    sendUpdates="none",
                )
                .execute()
            )
            logger.info("Google create_event succeeded with minimal payload fallback")
            return {"id": event.get("id"), "etag": event.get("etag")}
        except HttpError as e2:
            logger.error("Google create_event fallback failed: %s", e2)
            return None
    except Exception as e:
        logger.warning("Google create_event failed: %s", e)
        return None


def update_event(
    conn=None,
    google_event_id: str = "",
    title: str = "",
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    description: str | None = None,
    location: str | None = None,
    participant_emails: list[str] | None = None,
    participant_names: list[str] | None = None,
    is_online_meeting: bool = False,
) -> dict | None:
    """Update existing Google Calendar event. Uses SA if configured, else OAuth conn."""
    service, calendar_id = _get_calendar_service(conn)
    if not service:
        logger.warning("Google update_event skipped: calendar service unavailable")
        return None
    if not google_event_id:
        return None

    end = end_time or start_time
    full_description = _merge_description_with_participant_names(description, participant_names)
    base_body = {
        "summary": title or "Appuntamento",
        "description": full_description,
        "location": location or "",
        "start": {"dateTime": _to_iso(start_time), "timeZone": "UTC"},
        "end": {"dateTime": _to_iso(end), "timeZone": "UTC"},
    }

    emails = [e for e in (participant_emails or []) if e]
    send_updates = "all" if emails else "none"

    def _with_attendees(b: dict) -> dict:
        out = dict(b)
        if emails:
            out["attendees"] = [{"email": email} for email in emails]
        return out

    meet_block = {
        "createRequest": {
            "requestId": f"osint-{int(datetime.now(tz=timezone.utc).timestamp() * 1000)}",
            "conferenceSolutionKey": {"type": "hangoutsMeet"},
        }
    }

    # Try richest patch first; each step must run if previous raised HttpError (old code skipped base_body
    # when the "no Meet" retry also failed).
    attempts: list[tuple[dict, int, str]] = []
    if is_online_meeting:
        bm = _with_attendees(dict(base_body))
        bm["conferenceData"] = meet_block
        attempts.append((bm, 1, send_updates))
    attempts.append((_with_attendees(dict(base_body)), 0, send_updates))
    attempts.append((dict(base_body), 0, "none"))

    seen: set[tuple] = set()
    last_err: HttpError | None = None
    for body, conf_ver, send_u in attempts:
        key = (json.dumps(body, sort_keys=True, default=str), conf_ver, send_u)
        if key in seen:
            continue
        seen.add(key)
        try:
            event = (
                service.events()
                .patch(
                    calendarId=calendar_id,
                    eventId=google_event_id,
                    body=body,
                    conferenceDataVersion=conf_ver,
                    sendUpdates=send_u,
                )
                .execute()
            )
            logger.info("Google update_event succeeded (conferenceDataVersion=%s)", conf_ver)
            return {"id": event.get("id"), "etag": event.get("etag")}
        except HttpError as e:
            last_err = e
            logger.warning(
                "Google update_event patch failed (will retry if possible): %s | %s",
                e.resp.status if e.resp else "?",
                e,
            )

    logger.error("Google update_event: all patch attempts failed for event %s: %s", google_event_id, last_err)
    return None


# Google sometimes omits hangoutLink on list responses; conference entryPoints use varying types.
_MEET_URL_IN_TEXT = re.compile(
    r"https?://meet\.google\.com/[a-z0-9\-]+(?:\?[a-zA-Z0-9=&._-]*)?",
    re.IGNORECASE,
)


def extract_meet_link_from_event(event: dict) -> str | None:
    """
    Best-effort Meet / video conference URL from a Calendar API Event dict.
    Prefer structured fields; fall back to meet.google.com in description/location.
    """
    if not isinstance(event, dict):
        return None
    link = event.get("hangoutLink")
    if isinstance(link, str) and link.strip():
        return link.strip()

    cd = event.get("conferenceData") or {}
    entry_points = cd.get("entryPoints") or []
    meet_candidates: list[str] = []
    video_candidates: list[str] = []
    other_https: list[str] = []

    for ep in entry_points:
        if not isinstance(ep, dict):
            continue
        uri = ep.get("uri")
        if not isinstance(uri, str) or not uri.strip():
            continue
        uri = uri.strip()
        if "meet.google.com" in uri.lower():
            meet_candidates.append(uri)
            continue
        et = (ep.get("entryPointType") or "").lower()
        if et == "video":
            video_candidates.append(uri)
        elif uri.startswith("http"):
            other_https.append(uri)

    if meet_candidates:
        return meet_candidates[0]
    if video_candidates:
        return video_candidates[0]
    if other_https:
        return other_https[0]

    for text in (event.get("description"), event.get("location")):
        if isinstance(text, str):
            m = _MEET_URL_IN_TEXT.search(text)
            if m:
                return m.group(0).rstrip(").,;]}\"'")

    return None


def list_events(conn=None, time_min: str = "", time_max: str = "") -> list:
    """List events from Google Calendar. Uses SA if configured, else OAuth conn."""
    try:
        service, calendar_id = _get_calendar_service(conn)
        if not service:
            return []
        result = (
            service.events()
            .list(
                calendarId=calendar_id,
                timeMin=time_min,
                timeMax=time_max,
                singleEvents=True,
                orderBy="startTime",
                maxResults=250,
            )
            .execute()
        )
        return result.get("items", [])
    except Exception:
        return []


def delete_event(conn=None, google_event_id: str = "") -> bool:
    """Delete event from Google Calendar. Uses SA if configured, else OAuth conn."""
    try:
        service, calendar_id = _get_calendar_service(conn)
        if not service:
            return False
        service.events().delete(calendarId=calendar_id, eventId=google_event_id).execute()
        return True
    except HttpError:
        return False
