"""
Plaud OAuth 2.1 client (authorization_code + PKCE + refresh_token).

Plaud's dedicated "partner OAuth API" is private-beta/waitlist-only. The only
live, self-service OAuth flow today is the one backing their MCP server
(https://mcp.plaud.ai) — confirmed empirically: it publishes standard OAuth
discovery metadata and supports RFC 7591 Dynamic Client Registration with no
manual approval. We reuse it here purely for the OAuth handshake; talking to
the MCP server itself afterward is handled by plaud_mcp_client.py.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

MCP_ISSUER = "https://mcp.plaud.ai"
AUTHORIZE_ENDPOINT = f"{MCP_ISSUER}/authorize"
TOKEN_ENDPOINT = f"{MCP_ISSUER}/token"
REGISTER_ENDPOINT = f"{MCP_ISSUER}/register"

_STATE_TTL_SECONDS = 15 * 60
_client_cache: Dict[str, str] = {}
# Persist dynamically registered client_id across process restarts so refresh_token
# keeps working (Plaud binds refresh grants to the issuing client_id).
_CLIENT_ID_CACHE_PATH = Path(__file__).resolve().parents[2] / ".plaud_mcp_oauth_client_id"

# Soft backoff after /token 429 (Plaud: ~60 req/hour). Process-local is enough to
# stop thrashing a single worker; DB reconnect flag covers fatal invalid_grant.
_REFRESH_BACKOFF_UNTIL = 0.0
_DEFAULT_RATE_LIMIT_BACKOFF_SECONDS = 5 * 60


class PlaudOAuthRateLimitError(RuntimeError):
    """Plaud MCP /token rate limit (60 req/hour)."""


class PlaudOAuthInvalidGrantError(RuntimeError):
    """Refresh/authorization grant is dead (invalid_grant / revoked).

    Routine access-token expiry must be handled by refresh_token automatically.
    This error is the rare hard failure that surfaces oauth_needs_reconnect.
    """


# ---------------------------------------------------------------------------
# Stateless OAuth state + PKCE.
# The connect request and the callback can hit different workers, or the server
# can restart in between — an in-memory state cache then loses the verifier and
# the callback fails ("state scaduto"). Instead we sign the state with SECRET_KEY
# (user_id + issued-at, tamper-proof) and derive the PKCE verifier from it.
# ---------------------------------------------------------------------------

def _sign_state(payload: str) -> str:
    digest = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        f"plaud-oauth-state:{payload}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")[:22]


def _make_state(user_id: str) -> str:
    payload = f"{user_id}.{int(time.time())}.{secrets.token_urlsafe(8)}"
    return f"{payload}.{_sign_state(payload)}"


def _verify_state(state: str) -> Optional[str]:
    """Validate signature + TTL; return user_id or None."""
    payload, _, sig = (state or "").rpartition(".")
    if not payload or not hmac.compare_digest(sig, _sign_state(payload)):
        return None
    parts = payload.split(".")
    if len(parts) < 3:
        return None
    user_id, issued_at = parts[0], parts[1]
    try:
        if time.time() - int(issued_at) > _STATE_TTL_SECONDS:
            return None
    except ValueError:
        return None
    return user_id


def _verifier_for_state(state: str) -> str:
    digest = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        f"plaud-oauth-pkce:{state}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _effective_redirect_uri() -> str:
    explicit = (settings.PLAUD_OAUTH_REDIRECT_URI or "").strip()
    if explicit:
        return explicit
    public_base = (settings.RAILWAY_PUBLIC_URL or "").strip().rstrip("/")
    if public_base:
        return f"{public_base}/api/plaud/oauth/callback"
    return "http://localhost:8000/api/plaud/oauth/callback"


def _read_persisted_client_id() -> Optional[str]:
    try:
        if _CLIENT_ID_CACHE_PATH.is_file():
            raw = _CLIENT_ID_CACHE_PATH.read_text(encoding="utf-8").strip()
            return raw or None
    except OSError:
        logger.debug("Could not read persisted Plaud OAuth client_id", exc_info=True)
    return None


def _persist_client_id(client_id: str) -> None:
    try:
        _CLIENT_ID_CACHE_PATH.write_text(client_id.strip() + "\n", encoding="utf-8")
    except OSError:
        logger.debug("Could not persist Plaud OAuth client_id", exc_info=True)


def refresh_backoff_remaining() -> float:
    """Seconds until /token refresh may be attempted again (0 = clear)."""
    return max(0.0, _REFRESH_BACKOFF_UNTIL - time.time())


def set_refresh_backoff(seconds: float = _DEFAULT_RATE_LIMIT_BACKOFF_SECONDS) -> None:
    global _REFRESH_BACKOFF_UNTIL
    until = time.time() + max(1.0, float(seconds))
    _REFRESH_BACKOFF_UNTIL = max(_REFRESH_BACKOFF_UNTIL, until)


def clear_refresh_backoff() -> None:
    global _REFRESH_BACKOFF_UNTIL
    _REFRESH_BACKOFF_UNTIL = 0.0


def _parse_oauth_error(response: httpx.Response) -> Tuple[str, str]:
    """Return (error_code, description) from a /token error body."""
    code = ""
    desc = ""
    try:
        data = response.json()
        if isinstance(data, dict):
            code = str(data.get("error") or "").strip()
            desc = str(data.get("error_description") or data.get("message") or "").strip()
    except Exception:
        pass
    text = (response.text or "")[:500]
    if not code:
        lowered = text.lower()
        if "invalid_grant" in lowered:
            code = "invalid_grant"
        elif "invalid_client" in lowered:
            code = "invalid_client"
        elif "invalid_token" in lowered:
            code = "invalid_token"
        elif "rate limit" in lowered:
            code = "rate_limit"
    if not desc:
        desc = text
    return code, desc


def _raise_for_token_response(response: httpx.Response, *, action: str) -> None:
    if response.is_success:
        return
    code, desc = _parse_oauth_error(response)
    snippet = f"{response.status_code} {code or ''} {desc}".strip()
    # Plaud sometimes returns rate-limit as HTTP 400 with "Rate limit" in body.
    if response.status_code == 429 or code == "rate_limit" or "rate limit" in (desc or "").lower():
        set_refresh_backoff()
        raise PlaudOAuthRateLimitError(f"Plaud OAuth {action} rate-limited: {snippet[:300]}")
    if code in ("invalid_grant", "invalid_token", "invalid_client"):
        raise PlaudOAuthInvalidGrantError(f"Plaud OAuth {action} rejected ({code}): {snippet[:300]}")
    if response.status_code == 400 and code:
        # Other OAuth 400s (e.g. unsupported_grant_type) are not recoverable by retry.
        raise PlaudOAuthInvalidGrantError(f"Plaud OAuth {action} rejected ({code}): {snippet[:300]}")
    response.raise_for_status()


async def _get_client_id(*, preferred: Optional[str] = None) -> str:
    """
    Resolve the OAuth client_id used for authorize/token/refresh.

    Prefer (in order): explicit preferred (stored on the connection), env pin,
    in-memory/file cache, then dynamic registration.
    """
    preferred_id = (preferred or "").strip()
    if preferred_id:
        _client_cache["client_id"] = preferred_id
        _persist_client_id(preferred_id)
        return preferred_id
    # Optional pin via env so authorize and callback always use the same registered
    # client, even across restarts / multiple workers.
    pinned = (getattr(settings, "PLAUD_OAUTH_CLIENT_ID", "") or "").strip()
    if pinned:
        _client_cache["client_id"] = pinned
        _persist_client_id(pinned)
        return pinned
    cached = _client_cache.get("client_id")
    if cached:
        return cached
    persisted = _read_persisted_client_id()
    if persisted:
        _client_cache["client_id"] = persisted
        return persisted
    redirect_uri = _effective_redirect_uri()
    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0)) as client:
        r = await client.post(
            REGISTER_ENDPOINT,
            json={
                "redirect_uris": [redirect_uri],
                "client_name": "OSINT Political Plaud Integration",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
        )
        r.raise_for_status()
        data = r.json()
    client_id = str(data["client_id"])
    _client_cache["client_id"] = client_id
    _persist_client_id(client_id)
    logger.info("Registered Plaud MCP OAuth client_id=%s redirect_uri=%s", client_id, redirect_uri)
    return client_id


async def get_authorization_url(user_id: str) -> str:
    client_id = await _get_client_id()
    redirect_uri = _effective_redirect_uri()
    state = _make_state(user_id)
    verifier = _verifier_for_state(state)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{AUTHORIZE_ENDPOINT}?{urlencode(params)}"


async def exchange_code_for_tokens(code: str, state: str) -> Tuple[str, Dict[str, Any]]:
    """Returns (user_id, tokens) where tokens has access_token/refresh_token/expires_in/client_id."""
    user_id = _verify_state(state)
    if not user_id:
        raise ValueError("OAuth state scaduto o non valido — riprova il collegamento")
    verifier = _verifier_for_state(state)
    client_id = await _get_client_id()
    redirect_uri = _effective_redirect_uri()
    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0)) as client:
        r = await client.post(
            TOKEN_ENDPOINT,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "code_verifier": verifier,
            },
        )
        _raise_for_token_response(r, action="code exchange")
        tokens = r.json()
    if not isinstance(tokens, dict):
        raise RuntimeError("Plaud OAuth token exchange returned non-object JSON")
    tokens["client_id"] = client_id
    clear_refresh_backoff()
    return user_id, tokens


async def refresh_tokens(
    refresh_token: str,
    *,
    client_id: Optional[str] = None,
    bypass_backoff: bool = False,
) -> Dict[str, Any]:
    """
    Exchange a refresh_token for a new access_token (and often a rotated refresh_token).

    Always pass the client_id that originally issued the grant when known — Plaud
    binds refresh tokens to that client; re-registering a new client_id after
    restart is a common cause of HTTP 400 invalid_grant.

    bypass_backoff=True skips the soft 429 backoff (used when MCP already proved
    the access token invalid — force refresh must not wait ~70s+).
    """
    remaining = refresh_backoff_remaining()
    if remaining > 0 and not bypass_backoff:
        raise PlaudOAuthRateLimitError(
            f"Plaud OAuth token refresh soft-backoff active ({remaining:.0f}s remaining)"
        )
    refresh = (refresh_token or "").strip()
    if not refresh:
        raise PlaudOAuthInvalidGrantError("Plaud OAuth refresh_token missing")
    cid = await _get_client_id(preferred=client_id)
    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0)) as client:
        r = await client.post(
            TOKEN_ENDPOINT,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": cid,
            },
        )
        _raise_for_token_response(r, action="token refresh")
        tokens = r.json()
    if not isinstance(tokens, dict):
        raise RuntimeError("Plaud OAuth token refresh returned non-object JSON")
    tokens["client_id"] = cid
    clear_refresh_backoff()
    return tokens
