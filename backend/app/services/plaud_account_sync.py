"""
Optional sync of recordings from a personal Plaud Note account.

Two credential surfaces (do not mix them up):

1. **OAuth via mcp.plaud.ai** — official tools `list_files` / `get_file` /
   `get_transcript` / `get_note` (see https://docs.plaud.ai/plaud-mcp-cli/mcp).
   This is what "Connetti Plaud" uses. Sync MUST go through MCP for these tokens.

2. **Personal / session token** from web.plaud.ai DevTools → consumer API
   (`api.plaud.ai` or regional `api-euc1.plaud.ai` / `api-apac1.plaud.ai`).
   Separate from Plaud Embedded partner credentials.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import settings
from app.models.contact import Contact
from app.models.meeting import Meeting, MeetingParticipant
from app.models.plaud_connection import PlaudConnection
from app.services.plaud_mcp_client import (
    McpAuthError,
    mcp_get_file,
    mcp_list_all_files,
    mcp_list_files,
    mcp_probe,
    token_fingerprint,
)
from app.services.plaud_speaker_identity import (
    ensure_speakers_mapped_to_contacts,
    persist_speaker_assignments,
)
from app.services.plaud_transcription_service import normalize_plaud_transcription_payload
from app.utils.political_b2_storage import upload_political_meeting_recording

logger = logging.getLogger(__name__)

# Consumer account API hosts (US default + common regional shards).
_ACCOUNT_API_CANDIDATES = (
    "https://api.plaud.ai",
    "https://api-euc1.plaud.ai",
    "https://api-apac1.plaud.ai",
)


def plaud_account_configured() -> bool:
    """Whether the legacy global (env-var, org-wide) account token is set."""
    return bool((settings.PLAUD_ACCOUNT_TOKEN or "").strip())


async def resolve_account_token(db: AsyncSession, user_id: UUID) -> Tuple[Optional[str], str]:
    """
    Resolve the Plaud account token to use for this user.
    A personal token saved via /account/connect always takes priority over the
    legacy global env var (back-compat for deployments that haven't onboarded yet).
    Returns (token_or_none, source) where source is "personal" | "global" | "none".
    """
    result = await db.execute(select(PlaudConnection).where(PlaudConnection.user_id == user_id))
    conn = result.scalar_one_or_none()
    if conn and (conn.account_token or "").strip():
        return conn.account_token.strip(), "personal"
    global_token = (settings.PLAUD_ACCOUNT_TOKEN or "").strip()
    if global_token:
        return global_token, "global"
    return None, "none"


def _oauth_needs_reconnect(conn: Optional[PlaudConnection]) -> bool:
    return bool(conn is not None and getattr(conn, "oauth_needs_reconnect", False))


async def _mark_oauth_needs_reconnect(
    db: AsyncSession, conn: PlaudConnection, *, reason: str
) -> None:
    """Clear dead OAuth credentials and flag the UI to reconnect (no /token thrash)."""
    user_ref = conn.user_id
    logger.warning(
        "Plaud OAuth marked needs_reconnect for user %s (%s)",
        user_ref,
        reason,
    )
    conn.oauth_access_token = None
    conn.oauth_refresh_token = None
    conn.oauth_token_expiry = None
    conn.oauth_needs_reconnect = True
    try:
        await db.commit()
    except Exception:
        logger.exception("Failed to persist Plaud oauth_needs_reconnect for user %s", user_ref)
        try:
            await db.rollback()
        except Exception:
            pass


async def _ensure_fresh_oauth_access(
    db: AsyncSession, conn: PlaudConnection, *, force: bool = False
) -> Optional[str]:
    """Return a usable OAuth access token, refreshing if needed (or force=True).

    Proactive: refresh when expiry is missing or within 60s.
    Reactive: callers pass force=True after MCP auth failures.

    On force=True, a failed refresh returns None (do not keep serving a known-stale
    access token — that caused 178× invalid_token storms). Soft refresh keeps the
    prior access token so near-expiry probes can still succeed briefly.

    Fatal invalid_grant clears tokens and sets oauth_needs_reconnect. Rate limits
    set a process-local soft backoff so we do not hammer /token into 429.
    """
    # Ensure FK target metadata is registered (standalone scripts may not import User).
    from app.models.user import User  # noqa: F401
    from datetime import timedelta

    from app.services.plaud_oauth_service import (
        PlaudOAuthInvalidGrantError,
        PlaudOAuthRateLimitError,
        refresh_backoff_remaining,
        refresh_tokens,
    )

    if _oauth_needs_reconnect(conn):
        return None

    access = (conn.oauth_access_token or "").strip()
    refresh_tok = (conn.oauth_refresh_token or "").strip()
    if not access and not refresh_tok:
        return None

    expiry = conn.oauth_token_expiry
    now = datetime.now(timezone.utc)
    # Missing expiry → treat as near-expiry and refresh proactively (common after
    # partial writes / older rows).
    expired = True
    if expiry is not None:
        exp = expiry if expiry.tzinfo else expiry.replace(tzinfo=timezone.utc)
        expired = now >= exp - timedelta(seconds=60)

    if not (force or expired):
        return access or None
    if not refresh_tok:
        if force:
            return None
        return access or None

    # Soft refresh respects /token 429 backoff. force=True always bypasses —
    # MCP invalid_token means the access token is already dead; waiting ~70s
    # while sync retries with the stale token only produces auth storms.
    remaining = refresh_backoff_remaining()
    if remaining > 0 and not force:
        logger.warning(
            "Plaud OAuth refresh skipped (backoff %.0fs) user=%s",
            remaining,
            conn.user_id,
        )
        return access or None
    if remaining > 0 and force:
        logger.info(
            "Plaud OAuth force refresh bypassing backoff (%.0fs) user=%s",
            remaining,
            conn.user_id,
        )

    # Snapshot before refresh — rollback expires ORM attrs and can re-raise.
    prior_access = access
    stored_client_id = (getattr(conn, "oauth_client_id", None) or "").strip() or None
    user_ref = conn.user_id
    try:
        tokens = await refresh_tokens(
            refresh_tok, client_id=stored_client_id, bypass_backoff=force
        )
        new_access = (tokens.get("access_token") or "").strip()
        if not new_access:
            if force:
                return None
            return prior_access or None
        conn.oauth_access_token = new_access
        # Persist rotated refresh tokens — skipping this is a common OAuth 400 cause.
        new_refresh = (tokens.get("refresh_token") or "").strip()
        if new_refresh:
            conn.oauth_refresh_token = new_refresh
        conn.oauth_token_expiry = now + timedelta(seconds=int(tokens.get("expires_in") or 3600))
        new_client = (tokens.get("client_id") or stored_client_id or "").strip()
        if new_client:
            conn.oauth_client_id = new_client
        conn.oauth_needs_reconnect = False
        await db.commit()
        # Correlate against "Plaud MCP 401" log lines from plaud_mcp_client: same
        # token_fp rejected within seconds of this line = Plaud-side MCP/OAuth
        # inconsistency (their /token and resource server disagree on validity).
        # A DIFFERENT/older token_fp in the failure log instead means our own code
        # used a stale token somewhere — that's on us, not Plaud.
        logger.info(
            "Plaud OAuth refresh minted new token for user %s token_fp=%s expires_in=%s force=%s",
            user_ref,
            token_fingerprint(new_access),
            tokens.get("expires_in"),
            force,
        )
        return new_access
    except PlaudOAuthRateLimitError:
        logger.warning(
            "Plaud OAuth refresh rate-limited for user %s (force=%s)",
            user_ref,
            force,
        )
        try:
            await db.rollback()
        except Exception:
            pass
        if force:
            return None
        return prior_access or None
    except PlaudOAuthInvalidGrantError as e:
        logger.warning(
            "Plaud OAuth refresh invalid_grant for user %s: %s",
            user_ref,
            e,
        )
        try:
            await db.rollback()
        except Exception:
            pass
        # Re-load connection after rollback so we can mark reconnect cleanly.
        try:
            reloaded = (
                await db.execute(
                    select(PlaudConnection).where(PlaudConnection.user_id == user_ref)
                )
            ).scalar_one_or_none()
            if reloaded:
                await _mark_oauth_needs_reconnect(db, reloaded, reason=str(e)[:200])
        except Exception:
            logger.exception("Could not mark Plaud reconnect after invalid_grant")
        return None
    except Exception:
        logger.exception("Plaud OAuth token refresh failed for user %s", user_ref)
        try:
            await db.rollback()
        except Exception:
            pass
        if force:
            return None
        return prior_access or None


async def _probe_account_api(token: str) -> bool:
    try:
        await list_account_files(token, skip=0, limit=1)
        return True
    except Exception as e:
        logger.debug("Plaud account API probe failed: %s", e)
        return False


async def resolve_sync_credentials(
    db: AsyncSession, user_id: UUID
) -> Tuple[Optional[str], str]:
    """
    Resolve credentials that can list/import Plaud Note files.
    Returns (token, source) where source is:
      personal | global | oauth_mcp | oauth_api | none

    Prefer personal/global session tokens for the consumer API, then OAuth via
    MCP (official path), then OAuth against api.plaud.ai as a last resort.
    """
    result = await db.execute(select(PlaudConnection).where(PlaudConnection.user_id == user_id))
    conn = result.scalar_one_or_none()

    if conn and (conn.account_token or "").strip():
        return conn.account_token.strip(), "personal"

    global_token = (settings.PLAUD_ACCOUNT_TOKEN or "").strip()
    if global_token:
        return global_token, "global"

    has_oauth = bool(
        conn
        and (
            (conn.oauth_access_token or "").strip()
            or (conn.oauth_refresh_token or "").strip()
        )
    )
    if has_oauth:
        if _oauth_needs_reconnect(conn):
            return None, "none"
        access = await _ensure_fresh_oauth_access(db, conn)
        if access:
            # MCP OAuth tokens are for mcp.plaud.ai tools only (list_files / get_file).
            # Do not treat a silent empty 200 from api.plaud.ai as sync-ready — that
            # produced "Importate 0" with no errors after users clicked Connetti Plaud.
            if await mcp_probe(access):
                return access, "oauth_mcp"
            # Probe failed — access token is likely dead. Force-refresh immediately
            # (bypass soft backoff) and retry once; never hand the proven-stale
            # token into sync (that caused invalid_token storms).
            logger.warning(
                "Plaud OAuth connected for user %s but MCP probe failed — "
                "forcing token refresh",
                user_id,
            )
            refreshed = await _ensure_fresh_oauth_access(db, conn, force=True)
            # invalid_grant marks reconnect on a reloaded row; re-read flag.
            reloaded = (
                await db.execute(select(PlaudConnection).where(PlaudConnection.user_id == user_id))
            ).scalar_one_or_none()
            if _oauth_needs_reconnect(reloaded):
                return None, "none"
            if refreshed:
                if await mcp_probe(refreshed):
                    return refreshed, "oauth_mcp"
                # Fresh token but probe still flaky (MCP rate limit) — return for
                # sync retry; this is a new access token, not the dead one.
                logger.warning(
                    "Plaud OAuth refreshed for user %s but MCP probe still failing — "
                    "returning refreshed token for sync retry",
                    user_id,
                )
                return refreshed, "oauth_mcp"
            logger.warning(
                "Plaud OAuth MCP probe failed and force refresh unavailable for user %s",
                user_id,
            )

    return None, "none"


async def get_plaud_connection_status(db: AsyncSession, user_id: UUID) -> Dict[str, Any]:
    """Unified connection/sync readiness for UI + auto-sync."""
    result = await db.execute(select(PlaudConnection).where(PlaudConnection.user_id == user_id))
    conn = result.scalar_one_or_none()
    personal = bool(conn and (conn.account_token or "").strip())
    oauth_needs_reconnect = _oauth_needs_reconnect(conn)
    oauth_connected = bool(
        conn
        and not oauth_needs_reconnect
        and (
            (conn.oauth_access_token or "").strip()
            or (conn.oauth_refresh_token or "").strip()
        )
    )
    token, sync_source = await resolve_sync_credentials(db, user_id)
    sync_ready = sync_source != "none" and bool(token)
    account_source = "none"
    if personal:
        account_source = "personal"
    elif sync_source == "global":
        account_source = "global"
    return {
        "connected": oauth_connected or personal or sync_ready,
        "oauth_connected": oauth_connected,
        "account_configured": personal or sync_source == "global",
        "account_source": account_source,
        "sync_ready": sync_ready,
        "sync_source": sync_source,
        # OAuth alone is enough when MCP works; only prompt for personal token if MCP failed
        "needs_personal_token": oauth_connected and not sync_ready,
        # Fatal refresh failure — user must complete online OAuth again
        "oauth_needs_reconnect": oauth_needs_reconnect,
        "token": token,
    }


def account_api_base() -> str:
    return (settings.PLAUD_ACCOUNT_API_BASE or "https://api.plaud.ai").strip().rstrip("/")


def _account_api_bases() -> List[str]:
    """Configured base first, then regional shards (EU accounts often use api-euc1)."""
    ordered: List[str] = []
    for base in (account_api_base(), *_ACCOUNT_API_CANDIDATES):
        b = (base or "").strip().rstrip("/")
        if b and b not in ordered:
            ordered.append(b)
    return ordered


def _account_headers(account_token: str) -> Dict[str, str]:
    token = account_token.strip()
    # Accept raw JWT or already-prefixed bearer
    if token.lower().startswith("bearer "):
        auth = token
    else:
        # Plaud web uses lowercase "bearer "; keep that for session tokens
        auth = f"bearer {token}"
    return {
        "Authorization": auth,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "OSINT-Political/1.0 (Plaud sync)",
    }


def _parse_file_list_payload(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, list):
        return [f for f in data if isinstance(f, dict)]
    if not isinstance(data, dict):
        return []
    # Consumer API often returns HTTP 200 with status:-3900 for bad OAuth tokens
    status = data.get("status")
    if isinstance(status, int) and status < 0:
        raise RuntimeError(
            f"Plaud account API auth/error status={status} msg={data.get('msg') or data.get('message')}"
        )
    files = data.get("data_file_list") or data.get("data") or data.get("files") or data
    if isinstance(files, dict):
        files = files.get("file_list") or files.get("files") or files.get("items") or []
    if not isinstance(files, list):
        return []
    return [f for f in files if isinstance(f, dict)]


async def _list_account_files_on_base(
    client: httpx.AsyncClient,
    base: str,
    account_token: str,
    *,
    skip: int,
    limit: int,
) -> List[Dict[str, Any]]:
    params = {
        "skip": max(0, skip),
        "limit": max(1, min(limit, 200)),
        "is_trash": 0,
    }
    r = await client.get(
        f"{base}/file/simple/web",
        headers=_account_headers(account_token),
        params=params,
    )
    if r.status_code == 404:
        r = await client.get(
            f"{base}/file/simple",
            headers=_account_headers(account_token),
            params=params,
        )
    r.raise_for_status()
    return _parse_file_list_payload(r.json())


async def list_account_files(
    account_token: str,
    *,
    skip: int = 0,
    limit: int = 50,
    sync_source: str = "personal",
) -> List[Dict[str, Any]]:
    if not (account_token or "").strip():
        raise RuntimeError("Plaud account token is not configured")

    if sync_source == "oauth_mcp":
        # Full library sync: paginate all pages when asking for a large window.
        # Do not truncate to `limit` here — catch-up sync must see every file id;
        # callers that want a page use skip/limit with smaller windows.
        if skip == 0 and limit >= 40:
            return await mcp_list_all_files(account_token, page_size=50)
        page_size = max(10, min(limit, 100))
        page = (max(0, skip) // page_size) + 1
        return await mcp_list_files(account_token, page=page, page_size=page_size)

    last_err: Optional[Exception] = None
    empty_ok: Optional[List[Dict[str, Any]]] = None
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(45.0, connect=15.0),
        follow_redirects=True,
    ) as client:
        for base in _account_api_bases():
            try:
                files = await _list_account_files_on_base(
                    client, base, account_token, skip=skip, limit=limit
                )
                logger.info(
                    "Plaud account list via %s → %s file(s) (source=%s)",
                    base,
                    len(files),
                    sync_source,
                )
                if files:
                    return files
                empty_ok = files
            except Exception as e:
                last_err = e
                logger.debug("Plaud list on %s failed: %s", base, e)
    if empty_ok is not None:
        return empty_ok
    if last_err:
        raise last_err
    return []


def _unwrap_mcp_transcript_segments(source_list: Any) -> List[Dict[str, Any]]:
    """
    MCP get_file returns source_list as artifact rows whose data_content is a
    JSON string of real segments ({content,start_time,end_time,speaker}, …).
    """
    if not isinstance(source_list, list):
        return []
    # Already flat segments?
    if source_list and isinstance(source_list[0], dict):
        first = source_list[0]
        if ("content" in first or "text" in first) and "data_content" not in first:
            return [s for s in source_list if isinstance(s, dict)]

    segments: List[Dict[str, Any]] = []
    for item in source_list:
        if not isinstance(item, dict):
            continue
        raw = item.get("data_content")
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                segments.extend(s for s in parsed if isinstance(s, dict))
                continue
            if isinstance(parsed, dict):
                nested = (
                    parsed.get("segments")
                    or parsed.get("results")
                    or parsed.get("source_list")
                    or []
                )
                if isinstance(nested, list):
                    segments.extend(s for s in nested if isinstance(s, dict))
                    continue
        if item.get("content") or item.get("text"):
            segments.append(item)
    return segments


def _normalize_mcp_file_detail(detail: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten MCP get_file payload into the shape _detail_to_diarized expects."""
    out = dict(detail)
    if isinstance(detail.get("source_list"), list):
        out["source_list"] = _unwrap_mcp_transcript_segments(detail["source_list"])

    note_list = detail.get("note_list")
    if isinstance(note_list, list) and note_list:
        parts: List[str] = []
        for n in note_list:
            if isinstance(n, str) and n.strip():
                parts.append(n.strip())
                continue
            if not isinstance(n, dict):
                continue
            raw = n.get("data_content") or n.get("content") or n.get("markdown") or n.get("text")
            if not isinstance(raw, str) or not raw.strip():
                continue
            text = raw.strip()
            if text.startswith("{") or text.startswith("["):
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, str):
                        text = parsed
                    elif isinstance(parsed, dict):
                        text = str(
                            parsed.get("content")
                            or parsed.get("markdown")
                            or parsed.get("text")
                            or text
                        )
                    elif isinstance(parsed, list):
                        text = "\n\n".join(
                            str(p.get("content") or p.get("text") or p)
                            if isinstance(p, dict)
                            else str(p)
                            for p in parsed
                        )
                except json.JSONDecodeError:
                    pass
            if text.strip():
                parts.append(text.strip())
        if parts and not (out.get("ai_content") or out.get("summary")):
            out["ai_content"] = "\n\n".join(parts)
    return out


async def get_account_file_detail(
    account_token: str,
    file_id: str,
    *,
    sync_source: str = "personal",
) -> Dict[str, Any]:
    if sync_source == "oauth_mcp":
        detail = await mcp_get_file(account_token, file_id)
        # Align with consumer detail shape used by _detail_to_diarized
        if isinstance(detail.get("data"), dict) and not detail.get("source_list"):
            detail = detail["data"]
        if isinstance(detail, dict):
            return _normalize_mcp_file_detail(detail)
        return detail

    last_err: Optional[Exception] = None
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(60.0, connect=15.0),
        follow_redirects=True,
    ) as client:
        for base in _account_api_bases():
            try:
                r = await client.get(
                    f"{base}/file/detail/{file_id}",
                    headers=_account_headers(account_token),
                )
                r.raise_for_status()
                payload = r.json()
                if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
                    return payload["data"]
                return payload if isinstance(payload, dict) else {"raw": payload}
            except Exception as e:
                last_err = e
                logger.debug("Plaud detail on %s failed: %s", base, e)
    if last_err:
        raise last_err
    raise RuntimeError(f"Plaud file detail not found for {file_id}")


async def get_account_audio_url(
    account_token: str,
    file_id: str,
    *,
    sync_source: str = "personal",
    detail: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    if detail:
        for key in ("presigned_url", "mp3_url", "audio_url", "url", "tmp_url", "download_url"):
            if detail.get(key):
                return str(detail[key])

    if sync_source == "oauth_mcp":
        try:
            d = detail or await mcp_get_file(account_token, file_id)
            for key in ("presigned_url", "mp3_url", "audio_url", "url", "tmp_url", "download_url"):
                if isinstance(d, dict) and d.get(key):
                    return str(d[key])
        except Exception as e:
            logger.debug("Plaud MCP audio url failed: %s", e)
        return None

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(45.0, connect=15.0),
        follow_redirects=True,
    ) as client:
        for base in _account_api_bases():
            for path in (f"/file/mp3/{file_id}", f"/file/download/{file_id}"):
                try:
                    r = await client.get(
                        f"{base}{path}",
                        headers=_account_headers(account_token),
                    )
                    if r.status_code >= 400:
                        continue
                    data = r.json()
                    if isinstance(data, dict):
                        nested = data.get("data") if isinstance(data.get("data"), dict) else {}
                        url = (
                            data.get("data_mp3_url")
                            or data.get("url")
                            or data.get("download_url")
                            or nested.get("url")
                            or nested.get("mp3_url")
                        )
                        if url:
                            return str(url)
                except Exception as e:
                    logger.debug("Plaud audio url via %s%s failed: %s", base, path, e)
    try:
        d = detail or await get_account_file_detail(
            account_token, file_id, sync_source=sync_source
        )
        for key in ("mp3_url", "audio_url", "presigned_url", "url", "tmp_url"):
            if d.get(key):
                return str(d[key])
    except Exception:
        pass
    return None


def _extract_summary_markdown(detail: Dict[str, Any]) -> Optional[str]:
    for key in ("ai_content", "summary", "note", "notes"):
        val = detail.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            for k2 in ("content", "markdown", "text", "summary"):
                if isinstance(val.get(k2), str) and val[k2].strip():
                    return val[k2].strip()
        if isinstance(val, list):
            parts = []
            for item in val:
                if isinstance(item, str) and item.strip():
                    parts.append(item.strip())
                elif isinstance(item, dict):
                    t = item.get("content") or item.get("text") or item.get("markdown")
                    if isinstance(t, str) and t.strip():
                        parts.append(t.strip())
            if parts:
                return "\n\n".join(parts)
    note_list = detail.get("note_list")
    if isinstance(note_list, list) and note_list:
        parts = []
        for n in note_list:
            if isinstance(n, str):
                parts.append(n)
            elif isinstance(n, dict):
                parts.append(str(n.get("content") or n.get("markdown") or n.get("text") or ""))
        joined = "\n\n".join(p for p in parts if p.strip())
        return joined or None
    return None


def _detail_to_diarized(detail: Dict[str, Any]) -> Dict[str, Any]:
    # Prefer structured transcript segments
    trans = detail.get("trans_result") or detail.get("transcript") or detail
    if isinstance(trans, dict) and (
        isinstance(trans.get("segments"), list)
        or isinstance(trans.get("results"), list)
        or isinstance(trans.get("source_list"), list)
    ):
        payload = {"data": trans, "transcription_id": detail.get("id") or detail.get("file_id")}
        diarized = normalize_plaud_transcription_payload(payload)
    elif isinstance(detail.get("source_list"), list):
        payload = {"data": {"source_list": detail["source_list"]}, "transcription_id": detail.get("id")}
        diarized = normalize_plaud_transcription_payload(payload)
    else:
        # Build from top-level segments if present
        payload = {"data": detail, "transcription_id": detail.get("id")}
        diarized = normalize_plaud_transcription_payload(payload)

    diarized["diarization_backend"] = "plaud-account"
    meta = diarized.setdefault("plaud", {})
    if isinstance(meta, dict):
        meta["account_file_id"] = detail.get("id") or detail.get("file_id") or detail.get("key")
        meta["serial_number"] = detail.get("serial_number") or detail.get("sn")
    return diarized


_ROME_TZ = ZoneInfo("Europe/Rome")


def _parse_start_time(detail: Dict[str, Any], listing: Optional[Dict[str, Any]] = None) -> datetime:
    """Parse Plaud start times to UTC.

    - Numeric epoch → UTC.
    - ISO with Z/offset → convert to UTC as-is.
    - Naive ISO (no offset) → interpret as Europe/Rome wall time, then UTC.
    """
    for src in (detail, listing or {}):
        for key in ("start_time", "start_at", "begin_time", "created_at", "ctime"):
            raw = src.get(key)
            if raw is None:
                continue
            if isinstance(raw, (int, float)):
                # ms vs s
                ts = float(raw)
                if ts > 1e12:
                    ts = ts / 1000.0
                elif ts > 1e10:
                    ts = ts / 1000.0
                return datetime.fromtimestamp(ts, tz=timezone.utc)
            if isinstance(raw, str) and raw.strip():
                try:
                    dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
                except ValueError:
                    continue
                if dt.tzinfo is None:
                    # Plaud often emits local Italy wall times without offset.
                    dt = dt.replace(tzinfo=_ROME_TZ)
                return dt.astimezone(timezone.utc)
    return datetime.now(timezone.utc)


async def _find_existing_by_plaud_id(db: AsyncSession, plaud_file_id: str, user_id: UUID) -> Optional[Meeting]:
    """Dedup by plaud.account_file_id (JSONB) — avoids duplicate imports under race/partial scans."""
    from sqlalchemy import text

    fid = str(plaud_file_id)
    # Prefer JSONB path query on Postgres (avoids missing duplicates beyond scan window)
    try:
        row = (
            await db.execute(
                text(
                    """
                    SELECT id FROM meetings
                    WHERE created_by = :uid
                      AND transcription_diarized IS NOT NULL
                      AND (
                        transcription_diarized->'plaud'->>'account_file_id' = :fid
                        OR transcription_diarized->'plaud'->>'file_id' = :fid
                      )
                    LIMIT 1
                    """
                ),
                {"uid": user_id, "fid": fid},
            )
        ).first()
        if row:
            return await db.get(Meeting, row[0])
    except Exception:
        logger.debug("JSON path plaud dedupe failed; falling back to scan", exc_info=True)

    result = await db.execute(
        select(Meeting)
        .where(Meeting.transcription_diarized.isnot(None), Meeting.created_by == user_id)
        .order_by(Meeting.start_time.desc())
        .limit(2000)
    )
    for m in result.scalars().all():
        diar = m.transcription_diarized if isinstance(m.transcription_diarized, dict) else {}
        plaud = diar.get("plaud") if isinstance(diar.get("plaud"), dict) else {}
        if str(plaud.get("account_file_id") or "") == fid:
            return m
        if str(plaud.get("file_id") or "") == fid:
            return m
    return None


async def import_account_file_as_meeting(
    db: AsyncSession,
    *,
    file_id: str,
    user_id: UUID,
    account_token: str,
    download_audio: bool = True,
    auto_analyze: bool = True,
    participant_contact_ids: Optional[List[UUID]] = None,
    sync_source: str = "personal",
) -> Tuple[Meeting, Dict[str, Any]]:
    detail = await get_account_file_detail(
        account_token, file_id, sync_source=sync_source
    )
    existing = await _find_existing_by_plaud_id(db, str(file_id), user_id)
    diarized = _detail_to_diarized(detail)
    if sync_source == "oauth_mcp":
        diarized["diarization_backend"] = "plaud-mcp"
        meta = diarized.setdefault("plaud", {})
        if isinstance(meta, dict):
            meta["sync_source"] = "oauth_mcp"
    plain = (diarized.get("plain_text") or "").strip()
    summary_md = _extract_summary_markdown(detail)
    title = (
        detail.get("filename")
        or detail.get("name")
        or detail.get("title")
        or f"Plaud {file_id}"
    )
    start = _parse_start_time(detail)
    duration_ms = detail.get("duration") or detail.get("duration_ms") or 0
    try:
        duration_ms = int(duration_ms)
    except (TypeError, ValueError):
        duration_ms = 0
    if duration_ms and duration_ms < 1000:
        # seconds
        duration_ms = duration_ms * 1000
    end = start
    if duration_ms > 0:
        from datetime import timedelta

        end = start + timedelta(milliseconds=duration_ms)

    meeting = existing or Meeting(
        title=str(title)[:255],
        start_time=start,
        end_time=end,
        status="completed",
        created_by=user_id,
    )
    if existing is None:
        db.add(meeting)
        await db.flush()

    meeting.title = str(title)[:255]
    meeting.start_time = start
    meeting.end_time = end
    meeting.status = "completed"
    meeting.transcription = plain
    meeting.transcription_diarized = diarized
    meeting.transcription_summary = (
        f"Imported from Plaud account file_id={file_id}"
        + ("; AI summary included" if summary_md else "")
    )
    if summary_md:
        meeting.ai_summary = summary_md[:20000]

    # Speaker → contact: fuzzy name + voice + auto-create; generic Speaker N from transcript mentions.
    # Solo/self-only notes map to Personal Area self twin only (no external contact creation).
    from app.models.user import User
    from app.services.personal_area_service import ensure_self_contact, get_personal_area_from_settings
    from app.services.plaud_speaker_identity import is_solo_or_self_only_meeting

    user_row = await db.get(User, user_id)
    if user_row:
        personal_area = await ensure_self_contact(db, user_row)
        user_row = await db.get(User, user_id) or user_row
        personal_area = get_personal_area_from_settings(user_row.settings)
    else:
        personal_area = get_personal_area_from_settings(None)
    self_contact_id = personal_area.get("self_contact_id")
    user_full_name = (user_row.full_name if user_row else None) or None
    prelim_solo, _prelim_reason = is_solo_or_self_only_meeting(
        diarized=diarized,
        speaker_contact_map=meeting.speaker_contact_map
        if isinstance(meeting.speaker_contact_map, dict)
        else None,
        self_contact_id=str(self_contact_id) if self_contact_id else None,
        user_full_name=user_full_name,
    )

    mention_text_parts = [p for p in (plain, summary_md) if (p or "").strip()]
    mention_extra = "\n\n".join(mention_text_parts) if mention_text_parts else None
    speaker_map, speaker_stats = await ensure_speakers_mapped_to_contacts(
        db,
        diarized=diarized,
        user_id=user_id,
        existing_map=meeting.speaker_contact_map if isinstance(meeting.speaker_contact_map, dict) else None,
        candidate_contact_ids=participant_contact_ids,
        auto_create=not prelim_solo,
        extra_text=None if prelim_solo else mention_extra,
        meeting_title=str(title) if title else None,
        solo_or_self_only=prelim_solo,
        self_contact_id=str(self_contact_id) if self_contact_id else None,
        user_full_name=user_full_name,
    )
    is_solo = bool(speaker_stats.get("solo_or_self_only") or prelim_solo)
    meeting.speaker_contact_map = speaker_map
    if isinstance(diarized, dict):
        plaud_meta = diarized.setdefault("plaud", {})
        if isinstance(plaud_meta, dict):
            plaud_meta["speaker_resolve"] = speaker_stats
            plaud_meta["solo_or_self_only"] = is_solo
            if is_solo:
                plaud_meta["solo_reason"] = speaker_stats.get("solo_reason") or _prelim_reason or "solo"
            # Business flow: never block calendar on unmatched generic speakers
            plaud_meta["needs_contact_link"] = False
            plaud_meta["unmatched_speakers"] = (
                []
                if is_solo
                else [
                    {"speaker_label": l, "display_name": l}
                    for l in (speaker_stats.get("unmapped_generic") or [])
                ]
            )
        meeting.transcription_diarized = diarized

    # Participants from map + explicit ids.
    # persist_speaker_assignments inserts/updates rows for speaker_map — do NOT
    # pre-insert those same contact_ids here (pending duplicates → UniqueViolation).
    # Solo notes: only self (plus any explicit participant_contact_ids if provided).
    participant_ids = set(participant_contact_ids or [])
    if is_solo:
        participant_ids = set()
        if self_contact_id:
            try:
                participant_ids.add(UUID(str(self_contact_id)))
            except (TypeError, ValueError):
                pass
    speaker_contact_uuids: Set[UUID] = set()
    for cid in speaker_map.values():
        try:
            uid = UUID(str(cid))
        except (TypeError, ValueError):
            continue
        participant_ids.add(uid)
        speaker_contact_uuids.add(uid)
    for cid in participant_ids - speaker_contact_uuids:
        existing_p = await db.execute(
            select(MeetingParticipant).where(
                MeetingParticipant.meeting_id == meeting.id,
                MeetingParticipant.contact_id == cid,
            )
        )
        if existing_p.scalar_one_or_none() is None:
            db.add(MeetingParticipant(meeting_id=meeting.id, contact_id=cid))

    await persist_speaker_assignments(
        db,
        meeting_id=meeting.id,
        speaker_contact_map=speaker_map,
        diarized=diarized,
    )

    if download_audio:
        try:
            url = await get_account_audio_url(
                account_token,
                str(file_id),
                sync_source=sync_source,
                detail=detail,
            )
            if url:
                # Long meetings: generous read timeout (download can be large)
                async with httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=30.0)) as client:
                    audio_r = await client.get(url)
                    audio_r.raise_for_status()
                    content = audio_r.content
                if content:
                    meeting.audio_file_path = upload_political_meeting_recording(
                        content, str(meeting.id), f"plaud-{file_id}.mp3"
                    )
                    meeting.audio_file_size = len(content)
        except Exception as e:
            logger.warning("Plaud audio download/store failed for %s: %s", file_id, e)

    # Enrichment marker on contacts (solo → self twin only)
    history_ids = set(participant_ids)
    if is_solo and self_contact_id:
        try:
            history_ids = {UUID(str(self_contact_id))}
        except (TypeError, ValueError):
            history_ids = set()
    for cid in history_ids:
        contact = await db.get(Contact, cid)
        if not contact:
            continue
        pd = dict(contact.profile_data) if isinstance(contact.profile_data, dict) else {}
        hist = pd.get("plaud_meeting_history")
        if not isinstance(hist, list):
            hist = []
        entry = {
            "meeting_id": str(meeting.id),
            "plaud_file_id": str(file_id),
            "title": meeting.title,
            "start_time": meeting.start_time.isoformat() if meeting.start_time else None,
            "solo_or_self_only": is_solo,
        }
        hist = [h for h in hist if isinstance(h, dict) and h.get("meeting_id") != entry["meeting_id"]]
        hist.insert(0, entry)
        pd["plaud_meeting_history"] = hist[:100]
        contact.profile_data = pd
        flag_modified(contact, "profile_data")

    await db.commit()
    await db.refresh(meeting)

    # Usage accounting: one event per newly-synced Plaud hardware recording.
    # Guarded on `existing is None` so re-syncing an already-imported file
    # (skip_existing prefetch miss, manual retry) never double-counts.
    if existing is None and duration_ms > 0:
        try:
            from app.services.ai_usage import plaud_cost_per_audio_minute_usd, record_ai_usage

            _dur = duration_ms / 1000.0
            _cost = (_dur / 60.0) * plaud_cost_per_audio_minute_usd()
            await record_ai_usage(
                provider="plaud",
                model=settings.PLAUD_TRANSCRIBE_MODEL,
                module="plaud_sync",
                user_id=user_id,
                audio_seconds=_dur,
                cost_usd=_cost,
                cost_source="pricing_table" if _cost > 0 else "free",
                extra={"meeting_id": str(meeting.id), "plaud_file_id": str(file_id), "sync_source": sync_source},
            )
        except Exception:
            logger.exception("Plaud sync usage recording failed (ignored)")

    from app.services.plaud_post_import import finalize_plaud_meeting_import

    post = await finalize_plaud_meeting_import(
        db,
        meeting=meeting,
        user_id=user_id,
        auto_analyze=auto_analyze,
        solo_or_self_only=is_solo,
    )
    await db.refresh(meeting)

    info = {
        "meeting_id": str(meeting.id),
        "plaud_file_id": str(file_id),
        "title": meeting.title,
        "utterances": len(diarized.get("utterances") or []),
        "speakers_mapped": len(speaker_map),
        "contacts_created": len(speaker_stats.get("created_contact_ids") or []),
        "has_summary": bool(summary_md),
        "has_audio": bool(meeting.audio_file_path),
        "auto_analyze": auto_analyze,
        "solo_or_self_only": is_solo,
        "speaker_resolve": speaker_stats,
        **post,
    }
    return meeting, info


async def sync_recent_account_files(
    db: AsyncSession,
    *,
    user_id: UUID,
    account_token: str,
    limit: int = 20,
    download_audio: bool = True,
    skip_existing: bool = True,
    sync_source: str = "personal",
    auto_analyze: bool = True,
    progress_cb: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
) -> Dict[str, Any]:
    logger.info(
        "Plaud sync start user=%s source=%s limit=%s",
        user_id,
        sync_source,
        limit,
    )
    # account_token was just resolved (probed + refreshed as needed) by the caller
    # via resolve_sync_credentials — do not repeat that probe/refresh dance here.
    # Every failure path below already force-refreshes once and retries; doing
    # another full probe→refresh→probe→refresh cascade before even trying burns
    # 2-3 extra refresh_token exchanges per attempt for nothing, which is exactly
    # what was hammering Plaud's OAuth endpoint into repeated invalid_token storms.
    token = account_token
    files: List[Dict[str, Any]] = []
    try:
        import asyncio as _asyncio

        last_list_err: Optional[Exception] = None
        for attempt in range(3):
            try:
                files = await list_account_files(
                    token, skip=0, limit=limit, sync_source=sync_source
                )
                last_list_err = None
                break
            except McpAuthError as e:
                last_list_err = e
                # Rate-limit / brief invalid_token flakes — wait before refresh.
                await _asyncio.sleep(1.5 * (attempt + 1))
                if attempt < 2 and await mcp_probe(token):
                    continue
                raise
        if last_list_err and not files:
            raise last_list_err
    except McpAuthError as e:
        # Force refresh once, then retry listing
        conn = (
            await db.execute(select(PlaudConnection).where(PlaudConnection.user_id == user_id))
        ).scalar_one_or_none()
        refreshed = None
        src = sync_source
        if conn and sync_source.startswith("oauth"):
            refreshed = await _ensure_fresh_oauth_access(db, conn, force=True)
            if refreshed:
                # Keep the new access token even if mcp_probe flakes (rate limits).
                # Discarding it forced sync back onto the dead token.
                src = "oauth_mcp"
            elif _oauth_needs_reconnect(conn):
                refreshed = None
        if not refreshed:
            refreshed, src = await resolve_sync_credentials(db, user_id)
            if refreshed and not await mcp_probe(refreshed):
                # Prefer a still-working original token over a probe-flaky refreshed one
                # only when the original still probes OK (rare).
                if token and await mcp_probe(token):
                    refreshed, src = token, sync_source
        if refreshed:
            token, sync_source = refreshed, src or sync_source
            try:
                files = await list_account_files(
                    token, skip=0, limit=limit, sync_source=sync_source
                )
            except McpAuthError as e2:
                logger.exception("Plaud MCP auth failed during sync for user %s", user_id)
                reconnect = False
                try:
                    conn_f = (
                        await db.execute(
                            select(PlaudConnection).where(PlaudConnection.user_id == user_id)
                        )
                    ).scalar_one_or_none()
                    reconnect = _oauth_needs_reconnect(conn_f)
                except Exception:
                    pass
                msg = (
                    "Token OAuth revocato — ricollega Plaud."
                    if reconnect
                    else "Token OAuth non valido dopo refresh automatico — riprova o ricollega Plaud."
                )
                return {
                    "imported": [],
                    "skipped": [],
                    "errors": [{"file_id": "", "error": f"Token Plaud OAuth non valido: {e2}"}],
                    "listed": 0,
                    "sync_source": sync_source,
                    "message": msg,
                }
        else:
            logger.exception("Plaud MCP auth failed during sync for user %s", user_id)
            reconnect = False
            try:
                conn_f = (
                    await db.execute(
                        select(PlaudConnection).where(PlaudConnection.user_id == user_id)
                    )
                ).scalar_one_or_none()
                reconnect = _oauth_needs_reconnect(conn_f)
            except Exception:
                pass
            msg = (
                "Token OAuth revocato — ricollega Plaud."
                if reconnect
                else "Refresh OAuth automatico non riuscito — riprova tra poco."
            )
            return {
                "imported": [],
                "skipped": [],
                "errors": [{"file_id": "", "error": f"Token Plaud OAuth non valido: {e}"}],
                "listed": 0,
                "sync_source": sync_source,
                "message": msg,
            }

    if progress_cb:
        await progress_cb({"listed": len(files), "processed": 0})

    imported: List[Dict[str, Any]] = []
    skipped: List[str] = []
    errors: List[Dict[str, str]] = []
    auth_failures = 0
    processed_since_refresh = 0

    # Prefetch existing Plaud ids once — avoids burning OAuth TTL on N JSON lookups.
    existing_ids: Set[str] = set()
    if skip_existing:
        try:
            from sqlalchemy import text as sa_text

            rows = await db.execute(
                sa_text(
                    """
                    SELECT DISTINCT COALESCE(
                        transcription_diarized->'plaud'->>'account_file_id',
                        transcription_diarized->'plaud'->>'file_id'
                    ) AS fid
                    FROM meetings
                    WHERE created_by = :uid
                      AND (
                        transcription_diarized->'plaud'->>'account_file_id' IS NOT NULL
                        OR transcription_diarized->'plaud'->>'file_id' IS NOT NULL
                      )
                    """
                ),
                {"uid": user_id},
            )
            existing_ids = {str(r[0]) for r in rows.all() if r and r[0]}
        except Exception:
            logger.debug("Prefetch existing Plaud ids failed; falling back per-file", exc_info=True)

    # Process missing files first so catch-up does not expire the token while skipping.
    def _file_id(item: Dict[str, Any]) -> str:
        return str(item.get("id") or item.get("file_id") or item.get("key") or "").strip()

    if existing_ids:
        missing_files = [f for f in files if _file_id(f) and _file_id(f) not in existing_ids]
        already = [f for f in files if _file_id(f) in existing_ids]
        for f in already:
            fid = _file_id(f)
            if fid:
                skipped.append(fid)
        files = missing_files
        if progress_cb:
            await progress_cb(
                {
                    "listed": len(files) + len(skipped),
                    "processed": len(skipped),
                    "imported": 0,
                    "skipped": len(skipped),
                    "errors": 0,
                    "current_title": f"skip_existing prefetch ({len(skipped)})",
                }
            )

    for f in files:
        fid = _file_id(f)
        if not fid:
            continue
        # Soft refresh near expiry only (avoid /token 429 from force-refresh storms)
        processed_since_refresh += 1
        if sync_source.startswith("oauth") and processed_since_refresh >= 50:
            try:
                conn_r = (
                    await db.execute(select(PlaudConnection).where(PlaudConnection.user_id == user_id))
                ).scalar_one_or_none()
                if conn_r:
                    fresh = await _ensure_fresh_oauth_access(db, conn_r, force=False)
                    if fresh:
                        token = fresh
            except Exception:
                logger.debug("Periodic OAuth soft-refresh failed", exc_info=True)
                try:
                    await db.rollback()
                except Exception:
                    pass
            processed_since_refresh = 0
        title = str(f.get("filename") or f.get("name") or f.get("title") or fid)
        if progress_cb:
            await progress_cb(
                {
                    "listed": len(files) + len(skipped),
                    "processed": len(imported) + len(skipped) + len(errors),
                    "imported": len(imported),
                    "skipped": len(skipped),
                    "errors": len(errors),
                    "current_file_id": fid,
                    "current_title": title[:120],
                }
            )
        if skip_existing and fid in existing_ids:
            skipped.append(fid)
            continue
        if skip_existing and not existing_ids:
            # Prefetch failed — fall back to per-file dedupe.
            existing = await _find_existing_by_plaud_id(db, fid, user_id)
            if existing:
                skipped.append(fid)
                continue
        try:
            # One quick retry for transient MCP invalid_token after long list/skip.
            try:
                _meeting, info = await import_account_file_as_meeting(
                    db,
                    file_id=fid,
                    user_id=user_id,
                    account_token=token,
                    download_audio=download_audio,
                    auto_analyze=auto_analyze,
                    sync_source=sync_source,
                )
            except McpAuthError:
                import asyncio as _asyncio

                await _asyncio.sleep(1.5)
                _meeting, info = await import_account_file_as_meeting(
                    db,
                    file_id=fid,
                    user_id=user_id,
                    account_token=token,
                    download_audio=download_audio,
                    auto_analyze=auto_analyze,
                    sync_source=sync_source,
                )
            imported.append(info)
            existing_ids.add(fid)
            auth_failures = 0
        except McpAuthError as e:
            auth_failures += 1
            logger.warning("Plaud MCP auth error on file %s — forcing token refresh", fid)
            try:
                await db.rollback()
            except Exception:
                pass
            new_token = None
            try:
                conn = (
                    await db.execute(select(PlaudConnection).where(PlaudConnection.user_id == user_id))
                ).scalar_one_or_none()
                if conn:
                    new_token = await _ensure_fresh_oauth_access(db, conn, force=True)
            except Exception:
                logger.exception("Token refresh after McpAuthError failed for user %s", user_id)
                try:
                    await db.rollback()
                except Exception:
                    pass
                new_token = None
            if new_token and new_token != token:
                token = new_token
                try:
                    _meeting, info = await import_account_file_as_meeting(
                        db,
                        file_id=fid,
                        user_id=user_id,
                        account_token=token,
                        download_audio=download_audio,
                        auto_analyze=auto_analyze,
                        sync_source=sync_source,
                    )
                    imported.append(info)
                    existing_ids.add(fid)
                    auth_failures = 0
                    continue
                except Exception as e2:
                    logger.exception("Retry after refresh failed for %s", fid)
                    errors.append({"file_id": fid, "error": str(e2)})
                    try:
                        await db.rollback()
                    except Exception:
                        pass
            else:
                errors.append({"file_id": fid, "error": f"Token Plaud OAuth non valido: {e}"})
            if auth_failures >= 2:
                msg = "Token OAuth scaduto durante sync — ricollega Plaud e riprova."
                logger.error(msg)
                return {
                    "imported": imported,
                    "skipped": skipped,
                    "errors": errors,
                    "listed": len(files) + len(skipped),
                    "sync_source": sync_source,
                    "message": msg,
                }
        except Exception as e:
            # Per-file failure must not abort the batch (long audio / B2 timeouts, etc.)
            logger.exception("Failed to import Plaud file %s (source=%s)", fid, sync_source)
            errors.append({"file_id": fid, "error": str(e)})
            try:
                await db.rollback()
            except Exception:
                logger.debug("Plaud sync rollback after file error failed", exc_info=True)

    message = None
    if not files:
        message = (
            "Nessuna registrazione trovata sull'account Plaud. "
            "Verifica che i file siano sincronizzati nell'app Plaud Note."
        )
    elif not imported and skipped and not errors:
        message = f"Nessuna nuova registrazione: {len(skipped)} già importate."

    logger.info(
        "Plaud sync done user=%s source=%s listed=%s imported=%s skipped=%s errors=%s",
        user_id,
        sync_source,
        len(files),
        len(imported),
        len(skipped),
        len(errors),
    )
    return {
        "imported": imported,
        "skipped": skipped,
        "errors": errors,
        "listed": len(files),
        "sync_source": sync_source,
        "message": message,
    }


def import_payload_to_diarized(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str], Optional[str]]:
    """
    Accept MCP/CLI-style export JSON:
    { name, transcript/segments/source_list, note/summary, start_at, ... }
    Returns (diarized, title, summary_md).
    """
    title = payload.get("name") or payload.get("title") or payload.get("filename")
    summary = _extract_summary_markdown(payload)
    if "data" in payload and isinstance(payload["data"], dict):
        diarized = normalize_plaud_transcription_payload(payload)
    else:
        diarized = normalize_plaud_transcription_payload({"data": payload})
    diarized["diarization_backend"] = diarized.get("diarization_backend") or "plaud-import"
    return diarized, (str(title) if title else None), summary
