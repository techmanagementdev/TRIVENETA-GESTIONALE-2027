"""
Google Calendar OAuth and connection management.
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from urllib.parse import quote_plus
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.database import get_db
from app.models.user import User
from app.models.google_calendar import GoogleCalendarConnection
from app.core.security import verify_token
from app.core.config import settings
from app.services.google_oauth_service import (
    exchange_code_for_tokens,
    get_authorization_url,
    merge_granted_scopes,
    utc_aware_expiry_for_db,
)

router = APIRouter()


def _frontend_origin() -> str:
    """Frontend origin for OAuth redirects (avoids accidental localhost redirects in production)."""
    from urllib.parse import urlparse

    for candidate in (
        settings.GOOGLE_FRONTEND_SUCCESS_URL,
        settings.POLITICAL_FRONTEND_ORIGIN,
    ):
        raw = (candidate or "").strip()
        if not raw:
            continue
        parsed = urlparse(raw)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
    return "http://localhost:3001"


def _safe_return_path(raw: str | None) -> str | None:
    """Only allow same-site absolute paths (no scheme/host) to prevent open redirects."""
    path = (raw or "").strip()
    if path.startswith("/") and not path.startswith("//") and ":" not in path.split("?", 1)[0]:
        return path
    return None


def _frontend_success_redirect(return_to: str | None) -> str:
    path = _safe_return_path(return_to)
    if path:
        sep = "&" if "?" in path else "?"
        return f"{_frontend_origin()}{path}{sep}google_calendar=connected"
    configured = (settings.GOOGLE_FRONTEND_SUCCESS_URL or "").strip()
    return configured or f"{_frontend_origin()}?google_calendar=connected"


def _frontend_error_redirect(message: str, return_to: str | None = None) -> str:
    path = _safe_return_path(return_to)
    if path:
        sep = "&" if "?" in path else "?"
        return f"{_frontend_origin()}{path}{sep}google_calendar=error&message={quote_plus(message)}"

    base = (settings.GOOGLE_FRONTEND_ERROR_URL or "").strip()
    if not base:
        base = f"{_frontend_origin()}?google_calendar=error"
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}message={quote_plus(message)}"


@router.get("/connect")
async def connect_google_calendar(
    return_to: str | None = Query(None, description="Frontend path to return to after OAuth"),
    current_user: User = Depends(verify_token),
):
    """Return Google OAuth URL. Frontend redirects user there. State = mode:user_id[:return_path]."""
    if not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_CLIENT_SECRET:
        raise HTTPException(status_code=503, detail="Google Calendar integration is not configured")
    state = f"calendar:{current_user.id}"
    safe_path = _safe_return_path(return_to)
    if safe_path:
        state = f"{state}:{safe_path}"
    auth_url = get_authorization_url(
        state=state,
        scope_mode="calendar",
    )
    return {"authorization_url": auth_url}


@router.get("/callback")
async def oauth_callback(
    code: str = Query(..., description="Authorization code from Google"),
    state: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """
    OAuth callback - exchanges code for tokens and stores connection.
    Redirects to frontend. Does not require auth (user comes from Google redirect).
    """
    if not code:
        raise HTTPException(status_code=400, detail="Missing authorization code")
    if not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_CLIENT_SECRET:
        raise HTTPException(status_code=503, detail="Google Calendar integration is not configured")

    scope_mode = "gmail"
    state_user_id = state
    return_to: str | None = None
    if state and ":" in state:
        prefix, rest = state.split(":", 1)
        p = prefix.strip().lower()
        if p in ("gmail", "calendar"):
            scope_mode = p
            # rest = user_id, optionally followed by :/return/path
            if ":" in rest:
                state_user_id, return_to = rest.split(":", 1)
            else:
                state_user_id = rest

    try:
        tokens = exchange_code_for_tokens(code, state=state, scope_mode=scope_mode)
    except Exception as e:
        import logging
        logging.getLogger(__name__).exception("Google OAuth token exchange failed")
        redirect = _frontend_error_redirect(str(e), return_to)
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url=redirect)

    user_id = state_user_id  # We pass user_id as state (possibly namespaced with mode)
    if not user_id:
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url=_frontend_error_redirect("missing_state", return_to))

    from uuid import UUID
    try:
        user_uuid = UUID(user_id)
    except ValueError:
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url=_frontend_error_redirect("invalid_state", return_to))

    # Upsert connection
    result = await db.execute(
        select(GoogleCalendarConnection).where(GoogleCalendarConnection.user_id == user_uuid)
    )
    conn = result.scalar_one_or_none()
    merged_scopes = merge_granted_scopes(
        conn.granted_scopes if conn else None,
        tokens.get("scopes"),
    )
    if conn:
        conn.access_token = tokens["access_token"]
        if tokens.get("refresh_token"):
            conn.refresh_token = tokens["refresh_token"]
        conn.token_expiry = utc_aware_expiry_for_db(tokens["token_expiry"])
        conn.granted_scopes = merged_scopes
    else:
        conn = GoogleCalendarConnection(
            user_id=user_uuid,
            access_token=tokens["access_token"],
            refresh_token=tokens["refresh_token"],
            token_expiry=utc_aware_expiry_for_db(tokens["token_expiry"]),
            calendar_id="primary",
            granted_scopes=merged_scopes,
        )
        db.add(conn)

    try:
        import httpx

        async with httpx.AsyncClient(timeout=15.0) as client:
            ui = await client.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {tokens['access_token']}"},
            )
            if ui.status_code == 200:
                email = ui.json().get("email")
                if email:
                    conn.google_account_email = email
    except Exception:
        pass

    await db.commit()

    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=_frontend_success_redirect(return_to))


@router.get("/events")
async def get_google_events(
    time_min: str | None = None,
    time_max: str | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Fetch events from Google Calendar. Uses service account if configured, else user's OAuth connection."""
    from datetime import datetime, timezone, timedelta
    from app.services.google_calendar_service import list_events, extract_meet_link_from_event
    from app.services.google_service_account import is_configured as sa_configured

    conn = None
    if not sa_configured():
        result = await db.execute(
            select(GoogleCalendarConnection).where(GoogleCalendarConnection.user_id == current_user.id)
        )
        conn = result.scalar_one_or_none()
    if not sa_configured() and not conn:
        return {"events": []}

    now = datetime.now(timezone.utc)
    t_min = time_min or (now - timedelta(days=30)).isoformat()
    t_max = time_max or (now + timedelta(days=60)).isoformat()
    items = list_events(conn, t_min, t_max)
    out = []
    for e in items:
        if e.get("status") == "cancelled":
            continue
        start = e.get("start", {})
        end = e.get("end", {})
        start_dt = start.get("dateTime") or start.get("date")
        end_dt = end.get("dateTime") or end.get("date")
        if not start_dt:
            continue
        if "T" not in start_dt:
            start_dt = f"{start_dt}T00:00:00Z"
        if end_dt and "T" not in end_dt:
            end_dt = f"{end_dt}T23:59:59Z"
        attendees = e.get("attendees") or []
        participant_emails = [
            a.get("email")
            for a in attendees
            if isinstance(a, dict) and a.get("email")
        ]
        meet_link = extract_meet_link_from_event(e)
        out.append({
            "id": f"google_{e.get('id', '')}",
            "title": e.get("summary") or "Evento Google",
            "start_time": start_dt,
            "end_time": end_dt,
            "notes": e.get("description"),
            "location": e.get("location"),
            "participants_emails": participant_emails,
            "meet_link": meet_link,
            "source": "google",
        })
    return {"events": out}


@router.get("/status")
async def connection_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Check if Google Calendar is available - via service account or user's OAuth connection."""
    from app.services.google_service_account import is_configured as sa_configured, get_calendar_id as sa_get_calendar_id

    if sa_configured():
        return {
            "connected": True,
            "mode": "service_account",
            "calendar_id": sa_get_calendar_id(),
            "oauth_required": False,
        }

    result = await db.execute(
        select(GoogleCalendarConnection).where(GoogleCalendarConnection.user_id == current_user.id)
    )
    conn = result.scalar_one_or_none()
    from app.services.google_oauth_service import has_calendar_oauth_scope

    if not conn:
        from app.core.config import settings as app_settings
        mode = (app_settings.GOOGLE_CALENDAR_MODE or "auto").strip().lower()
        return {
            "connected": False,
            "mode": "oauth",
            "oauth_required": mode in ("oauth", "auto"),
            "calendar_authorized": False,
            "needs_calendar_reconnect": False,
        }

    calendar_authorized = has_calendar_oauth_scope(conn.granted_scopes)
    return {
        "connected": calendar_authorized,
        "mode": "oauth",
        "google_account_email": conn.google_account_email,
        "calendar_id": conn.calendar_id or "primary",
        "oauth_required": not calendar_authorized,
        "calendar_authorized": calendar_authorized,
        "needs_calendar_reconnect": bool(conn.refresh_token) and not calendar_authorized,
    }


@router.delete("/disconnect")
async def disconnect(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Remove Google Calendar connection."""
    result = await db.execute(
        select(GoogleCalendarConnection).where(GoogleCalendarConnection.user_id == current_user.id)
    )
    conn = result.scalar_one_or_none()
    if conn:
        await db.delete(conn)
        await db.commit()
    return {"status": "disconnected"}
