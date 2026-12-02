"""
Google Calendar via Service Account.
No OAuth, no user consent - uses a shared calendar.
"""

import json
import os
from pathlib import Path
from google.oauth2 import service_account
from googleapiclient.discovery import build
from app.core.config import settings

_SCOPES = ["https://www.googleapis.com/auth/calendar", "https://www.googleapis.com/auth/calendar.events"]
_cached_credentials = None
_cached_service = None


def _read_raw_service_account_json_from_env_file() -> str:
    """
    Fallback reader for malformed .env quoting.
    Some .env parsers fail when JSON is embedded with unescaped quotes.
    """
    env_path = Path(".env")
    if not env_path.exists():
        return ""
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("GOOGLE_SERVICE_ACCOUNT_JSON_STRING="):
                _, value = line.split("=", 1)
                value = value.strip()
                if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
                    value = value[1:-1]
                return value
    except Exception:
        return ""
    return ""


def _get_credentials():
    """Load service account credentials from file or env."""
    global _cached_credentials
    if _cached_credentials is not None:
        return _cached_credentials

    raw_json = (
        settings.GOOGLE_SERVICE_ACCOUNT_JSON_STRING
        or os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON_STRING", "")
        or _read_raw_service_account_json_from_env_file()
    )

    if raw_json:
        try:
            info = json.loads(raw_json)
            creds = service_account.Credentials.from_service_account_info(info, scopes=_SCOPES)
            _cached_credentials = creds
            return creds
        except (json.JSONDecodeError, ValueError):
            return None

    path = settings.GOOGLE_SERVICE_ACCOUNT_JSON
    if path and Path(path).exists():
        try:
            creds = service_account.Credentials.from_service_account_file(path, scopes=_SCOPES)
            _cached_credentials = creds
            return creds
        except Exception:
            return None

    return None


def is_configured() -> bool:
    """True if service account is configured and calendar ID is set (respects GOOGLE_CALENDAR_MODE)."""
    mode = (settings.GOOGLE_CALENDAR_MODE or "auto").strip().lower()
    if mode == "oauth":
        return False
    has_sa = bool(_get_credentials() and settings.GOOGLE_CALENDAR_ID)
    if mode == "service_account":
        return has_sa
    return has_sa


def get_calendar_service():
    """Build Calendar API v3 service using service account."""
    creds = _get_credentials()
    if not creds:
        return None
    return build("calendar", "v3", credentials=creds)


def get_calendar_id() -> str:
    """Return the calendar ID to use."""
    return settings.GOOGLE_CALENDAR_ID or "primary"
