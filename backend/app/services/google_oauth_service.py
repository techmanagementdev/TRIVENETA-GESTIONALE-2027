"""
Google OAuth service for Calendar API (server-side).
Handles auth flow and token refresh.
"""

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from google.auth.transport.requests import Request
from datetime import datetime, timezone, timedelta
import base64
import hashlib
import hmac
import os
from app.core.config import settings

# Google may return a different scope set than requested (granular consent checkboxes,
# include_granted_scopes=true merging previously granted scopes). Without this flag oauthlib
# raises "Scope has changed" and the whole token exchange fails. We validate granted scopes
# ourselves (merge_granted_scopes / has_calendar_oauth_scope), so relaxing is safe.
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")


CALENDAR_SCOPES = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/userinfo.email",
    "openid",
]

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/userinfo.email",
    "openid",
]

UNIFIED_SCOPES = list(
    dict.fromkeys(CALENDAR_SCOPES + GMAIL_SCOPES)
)

def _pkce_verifier_for_state(state: str) -> str:
    """
    Deterministic PKCE code_verifier derived from the OAuth state + SECRET_KEY.

    The connect request and the callback may hit different workers (or the server may
    restart in between), so an in-memory verifier cache silently loses the verifier and
    Google rejects the exchange with invalid_grant. Deriving it from the state string
    (echoed back verbatim by Google) makes the flow stateless and always consistent.
    Result is 43 chars of the RFC 7636 unreserved charset (valid range 43-128).
    """
    digest = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        f"google-oauth-pkce:{state}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _effective_redirect_uri() -> str:
    explicit = (settings.GOOGLE_REDIRECT_URI or "").strip()
    if explicit:
        return explicit

    public_base = (settings.RAILWAY_PUBLIC_URL or "").strip().rstrip("/")
    if public_base:
        return f"{public_base}/api/google-calendar/callback"

    return "http://localhost:8000/api/google-calendar/callback"


def _scopes_for_mode(scope_mode: str | None) -> list[str]:
    mode = (scope_mode or "gmail").strip().lower()
    if mode in ("calendar", "gmail", "unified"):
        return UNIFIED_SCOPES
    return UNIFIED_SCOPES


def oauth_scopes_for_refresh(granted_scopes: str | None) -> list[str]:
    """
    Scopes to pass when building/refreshing Credentials.
    Must match what Google actually granted — never invent calendar scopes on a Gmail-only token.
    """
    if not granted_scopes:
        return list(GMAIL_SCOPES)
    parsed = [s.strip() for s in granted_scopes.split(",") if s.strip()]
    return parsed or list(GMAIL_SCOPES)


def has_calendar_oauth_scope(granted_scopes: str | None) -> bool:
    if not granted_scopes:
        return False
    return any(
        s.startswith("https://www.googleapis.com/auth/calendar")
        for s in oauth_scopes_for_refresh(granted_scopes)
    )


def scopes_from_granted_string(raw: str | None) -> list[str]:
    """Backward-compatible alias."""
    return oauth_scopes_for_refresh(raw)


def merge_granted_scopes(existing: str | None, new_scopes: list[str] | None) -> str:
    merged: set[str] = set()
    if existing:
        merged.update(s.strip() for s in existing.split(",") if s.strip())
    for scope in new_scopes or []:
        if scope:
            merged.add(scope.strip())
    return ",".join(sorted(merged))


def get_authorization_url(
    state: str | None = None,
    scope_mode: str | None = None,
    *,
    prompt: str = "consent",
) -> str:
    """
    Generate OAuth authorization URL for user to consent.
    Use prompt=\"select_account consent\" for Gmail so each send can pick a different Google account.
    """
    if not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_CLIENT_SECRET:
        raise ValueError("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be set")
    redirect_uri = _effective_redirect_uri()
    scopes = _scopes_for_mode(scope_mode)
    state_value = state or ""
    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": settings.GOOGLE_CLIENT_SECRET,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": [redirect_uri],
            }
        },
        scopes=scopes,
        redirect_uri=redirect_uri,
        # CRITICAL: by default Flow.authorization_url() regenerates code_verifier
        # (autogenerate_code_verifier=True), which would silently overwrite ours and
        # make every callback token exchange fail with invalid_grant.
        autogenerate_code_verifier=False,
    )
    if state_value:
        flow.code_verifier = _pkce_verifier_for_state(state_value)

    auth_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt=prompt,
        state=state_value,
    )
    return auth_url


def exchange_code_for_tokens(code: str, state: str | None = None, scope_mode: str | None = None) -> dict:
    """Exchange authorization code for access and refresh tokens."""
    if not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_CLIENT_SECRET:
        raise ValueError("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be set")
    redirect_uri = _effective_redirect_uri()
    scopes = _scopes_for_mode(scope_mode)
    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": settings.GOOGLE_CLIENT_SECRET,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": [redirect_uri],
            }
        },
        scopes=scopes,
        redirect_uri=redirect_uri,
        autogenerate_code_verifier=False,
    )
    if state:
        # Recompute the same deterministic verifier used when the auth URL was built.
        flow.code_verifier = _pkce_verifier_for_state(state)

    flow.fetch_token(code=code)
    credentials = flow.credentials
    return {
        "access_token": credentials.token,
        "refresh_token": credentials.refresh_token,
        "token_expiry": credentials.expiry if credentials.expiry else None,
        "scopes": list(credentials.scopes or []),
    }


def _naive_utc_expiry_for_google_auth(expiry: datetime | None) -> datetime | None:
    """
    google.auth.credentials.expired compares self.expiry with datetime.utcnow() (naive).
    PostgreSQL/asyncpg often returns timezone-aware expiries; mixing naive and aware raises
    TypeError. Always pass naive UTC to Credentials.expiry.
    """
    if expiry is None:
        return None
    if expiry.tzinfo is not None:
        return expiry.astimezone(timezone.utc).replace(tzinfo=None)
    return expiry


def utc_aware_expiry_for_db(expiry: datetime | None) -> datetime | None:
    """Persist token expiry in TIMESTAMP WITH TIME ZONE (always UTC-aware)."""
    if expiry is None:
        return None
    if expiry.tzinfo is None:
        return expiry.replace(tzinfo=timezone.utc)
    return expiry.astimezone(timezone.utc)


def build_credentials(
    access_token: str,
    refresh_token: str,
    token_expiry: datetime | None,
    client_id: str,
    client_secret: str,
    scopes: list[str] | None = None,
) -> Credentials:
    """Build Credentials object for API calls."""
    expiry = _naive_utc_expiry_for_google_auth(token_expiry)
    return Credentials(
        token=access_token,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=scopes or list(GMAIL_SCOPES),
        expiry=expiry,
    )


def refresh_credentials(creds: Credentials) -> Credentials:
    """Refresh expired token. Raises google.auth.exceptions.RefreshError on failure."""
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if creds.expiry is not None:
        creds.expiry = _naive_utc_expiry_for_google_auth(creds.expiry)
    return creds
