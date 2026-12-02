"""Plaud OAuth refresh helpers — no live network.

Auto-recovery: expired/invalid access tokens are refreshed via refresh_token.
Reconnect UI (oauth_needs_reconnect) only after fatal invalid_grant.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.services.plaud_account_sync import (
    _ensure_fresh_oauth_access,
    _oauth_needs_reconnect,
    resolve_sync_credentials,
)
from app.services import plaud_oauth_service as oauth_mod
from app.services.plaud_oauth_service import PlaudOAuthInvalidGrantError


def test_oauth_needs_reconnect_flag():
    assert _oauth_needs_reconnect(None) is False
    assert _oauth_needs_reconnect(SimpleNamespace(oauth_needs_reconnect=False)) is False
    assert _oauth_needs_reconnect(SimpleNamespace(oauth_needs_reconnect=True)) is True


@pytest.mark.asyncio
async def test_ensure_fresh_skips_when_needs_reconnect():
    conn = SimpleNamespace(
        user_id="u1",
        oauth_needs_reconnect=True,
        oauth_access_token="stale",
        oauth_refresh_token="r1",
        oauth_token_expiry=datetime.now(timezone.utc) + timedelta(hours=1),
        oauth_client_id="cid",
    )
    db = AsyncMock()
    assert await _ensure_fresh_oauth_access(db, conn) is None


@pytest.mark.asyncio
async def test_ensure_fresh_persists_rotated_refresh_token():
    now = datetime.now(timezone.utc)
    conn = SimpleNamespace(
        user_id="u1",
        oauth_needs_reconnect=False,
        oauth_access_token="old-access",
        oauth_refresh_token="old-refresh",
        oauth_token_expiry=now - timedelta(minutes=1),
        oauth_client_id="cid-1",
    )
    db = AsyncMock()
    db.commit = AsyncMock()

    mock_refresh = AsyncMock(
        return_value={
            "access_token": "new-access",
            "refresh_token": "rotated-refresh",
            "expires_in": 3600,
            "client_id": "cid-1",
        }
    )
    with patch.object(oauth_mod, "refresh_tokens", mock_refresh), patch.object(
        oauth_mod, "refresh_backoff_remaining", return_value=0.0
    ):
        out = await _ensure_fresh_oauth_access(db, conn, force=True)

    assert out == "new-access"
    assert conn.oauth_access_token == "new-access"
    assert conn.oauth_refresh_token == "rotated-refresh"
    assert conn.oauth_needs_reconnect is False
    db.commit.assert_awaited()
    mock_refresh.assert_awaited()
    assert mock_refresh.await_args.kwargs.get("bypass_backoff") is True


@pytest.mark.asyncio
async def test_force_bypasses_refresh_backoff():
    """force=True must refresh even when soft /token backoff is active."""
    now = datetime.now(timezone.utc)
    conn = SimpleNamespace(
        user_id="u1",
        oauth_needs_reconnect=False,
        oauth_access_token="dead-access",
        oauth_refresh_token="good-refresh",
        oauth_token_expiry=now + timedelta(hours=1),  # clock says valid
        oauth_client_id="cid-1",
    )
    db = AsyncMock()
    db.commit = AsyncMock()
    mock_refresh = AsyncMock(
        return_value={
            "access_token": "fresh-access",
            "refresh_token": "good-refresh",
            "expires_in": 3600,
            "client_id": "cid-1",
        }
    )
    with patch.object(oauth_mod, "refresh_tokens", mock_refresh), patch.object(
        oauth_mod, "refresh_backoff_remaining", return_value=74.0
    ):
        out = await _ensure_fresh_oauth_access(db, conn, force=True)

    assert out == "fresh-access"
    assert conn.oauth_access_token == "fresh-access"
    mock_refresh.assert_awaited_once()
    assert mock_refresh.await_args.kwargs.get("bypass_backoff") is True


@pytest.mark.asyncio
async def test_soft_refresh_still_respects_backoff():
    """Non-force soft refresh must not hammer /token during backoff."""
    now = datetime.now(timezone.utc)
    conn = SimpleNamespace(
        user_id="u1",
        oauth_needs_reconnect=False,
        oauth_access_token="still-usable",
        oauth_refresh_token="good-refresh",
        oauth_token_expiry=now - timedelta(seconds=1),
        oauth_client_id="cid-1",
    )
    db = AsyncMock()
    mock_refresh = AsyncMock()
    with patch.object(oauth_mod, "refresh_tokens", mock_refresh), patch.object(
        oauth_mod, "refresh_backoff_remaining", return_value=71.0
    ):
        out = await _ensure_fresh_oauth_access(db, conn, force=False)

    assert out == "still-usable"
    mock_refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_ensure_fresh_marks_reconnect_on_invalid_grant():
    now = datetime.now(timezone.utc)
    conn = SimpleNamespace(
        user_id="u1",
        oauth_needs_reconnect=False,
        oauth_access_token="old-access",
        oauth_refresh_token="dead-refresh",
        oauth_token_expiry=now - timedelta(minutes=1),
        oauth_client_id="cid-1",
    )
    reloaded = SimpleNamespace(
        user_id="u1",
        oauth_needs_reconnect=False,
        oauth_access_token="old-access",
        oauth_refresh_token="dead-refresh",
        oauth_token_expiry=now - timedelta(minutes=1),
        oauth_client_id="cid-1",
    )
    db = AsyncMock()
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = reloaded
    db.execute = AsyncMock(return_value=result)

    with patch.object(
        oauth_mod,
        "refresh_tokens",
        AsyncMock(side_effect=PlaudOAuthInvalidGrantError("invalid_grant")),
    ), patch.object(oauth_mod, "refresh_backoff_remaining", return_value=0.0):
        out = await _ensure_fresh_oauth_access(db, conn, force=True)

    assert out is None
    assert reloaded.oauth_needs_reconnect is True
    assert reloaded.oauth_access_token is None
    assert reloaded.oauth_refresh_token is None


@pytest.mark.asyncio
async def test_resolve_force_refreshes_on_mcp_probe_fail():
    """MCP invalid_token / failed probe → automatic force refresh + retry, no stale token."""
    user_id = uuid4()
    now = datetime.now(timezone.utc)
    conn = SimpleNamespace(
        user_id=user_id,
        account_token=None,
        oauth_needs_reconnect=False,
        oauth_access_token="stale-access",
        oauth_refresh_token="good-refresh",
        oauth_token_expiry=now + timedelta(hours=1),
        oauth_client_id="cid-1",
    )
    db = AsyncMock()
    db.commit = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = conn
    db.execute = AsyncMock(return_value=result)

    async def fake_ensure(db_, conn_, *, force=False):
        if force:
            conn_.oauth_access_token = "new-access"
            return "new-access"
        return "stale-access"

    with patch(
        "app.services.plaud_account_sync.settings"
    ) as settings_mock, patch(
        "app.services.plaud_account_sync._ensure_fresh_oauth_access",
        side_effect=fake_ensure,
    ), patch(
        "app.services.plaud_account_sync.mcp_probe",
        new_callable=AsyncMock,
        side_effect=[False, True],  # stale fails, refreshed succeeds
    ):
        settings_mock.PLAUD_ACCOUNT_TOKEN = ""
        token, source = await resolve_sync_credentials(db, user_id)

    assert token == "new-access"
    assert source == "oauth_mcp"


@pytest.mark.asyncio
async def test_resolve_sets_none_when_refresh_invalid_grant():
    """Only hard refresh failure surfaces reconnect — no dead access token handed to sync."""
    user_id = uuid4()
    now = datetime.now(timezone.utc)
    conn = SimpleNamespace(
        user_id=user_id,
        account_token=None,
        oauth_needs_reconnect=False,
        oauth_access_token="stale-access",
        oauth_refresh_token="dead-refresh",
        oauth_token_expiry=now + timedelta(hours=1),
        oauth_client_id="cid-1",
    )
    reloaded = SimpleNamespace(
        user_id=user_id,
        oauth_needs_reconnect=True,
        oauth_access_token=None,
        oauth_refresh_token=None,
        oauth_token_expiry=None,
        account_token=None,
    )
    db = AsyncMock()
    db.commit = AsyncMock()

    call_n = {"n": 0}

    async def fake_execute(*_a, **_k):
        call_n["n"] += 1
        result = MagicMock()
        # First lookup: live conn; after force refresh: reconnect-flagged row
        result.scalar_one_or_none.return_value = conn if call_n["n"] == 1 else reloaded
        return result

    db.execute = AsyncMock(side_effect=fake_execute)

    async def fake_ensure(db_, conn_, *, force=False):
        if force:
            return None
        return "stale-access"

    with patch(
        "app.services.plaud_account_sync.settings"
    ) as settings_mock, patch(
        "app.services.plaud_account_sync._ensure_fresh_oauth_access",
        side_effect=fake_ensure,
    ), patch(
        "app.services.plaud_account_sync.mcp_probe",
        new_callable=AsyncMock,
        return_value=False,
    ):
        settings_mock.PLAUD_ACCOUNT_TOKEN = ""
        token, source = await resolve_sync_credentials(db, user_id)

    assert token is None
    assert source == "none"


@pytest.mark.asyncio
async def test_refresh_tokens_bypass_backoff_param():
    """refresh_tokens(bypass_backoff=True) must not raise soft backoff error."""
    oauth_mod.set_refresh_backoff(120.0)
    try:
        with patch.object(
            oauth_mod, "_get_client_id", new_callable=AsyncMock, return_value="cid"
        ), patch("httpx.AsyncClient") as client_cls:
            resp = MagicMock()
            resp.is_success = True
            resp.json.return_value = {
                "access_token": "a",
                "refresh_token": "r",
                "expires_in": 3600,
            }
            client = AsyncMock()
            client.__aenter__ = AsyncMock(return_value=client)
            client.__aexit__ = AsyncMock(return_value=None)
            client.post = AsyncMock(return_value=resp)
            client_cls.return_value = client

            tokens = await oauth_mod.refresh_tokens("rt", client_id="cid", bypass_backoff=True)
            assert tokens["access_token"] == "a"
    finally:
        oauth_mod.clear_refresh_backoff()
