"""
Per-contact Telegram deep link: https://t.me/<bot>?start=c_<contact_uuid>
Used in API payloads and email templates ({{telegram_invite_link}}).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_lock = asyncio.Lock()
_cached_username: str | None = None  # None = not fetched yet; "" = fetch failed / no username


async def get_telegram_bot_username_for_links() -> str | None:
    """
    Bot username (no @) for t.me deep links.
    Prefer TELEGRAM_BOT_USERNAME in env; otherwise one cached getMe call.
    """
    global _cached_username
    env_un = (settings.TELEGRAM_BOT_USERNAME or "").strip().lstrip("@")
    if env_un:
        return env_un
    if not (settings.TELEGRAM_BOT_TOKEN or "").strip():
        return None
    if _cached_username is not None:
        return _cached_username if _cached_username else None

    async with _lock:
        if _cached_username is not None:
            return _cached_username if _cached_username else None
        token = settings.TELEGRAM_BOT_TOKEN.strip()
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.get(f"https://api.telegram.org/bot{token}/getMe")
                data = r.json()
        except Exception as e:
            logger.warning("telegram getMe for invite links failed: %s", e)
            _cached_username = ""
            return None
        if not data.get("ok"):
            _cached_username = ""
            return None
        un = (data.get("result") or {}).get("username")
        if not un:
            _cached_username = ""
            return None
        _cached_username = str(un).strip().lstrip("@")
        return _cached_username


def telegram_invite_url(contact_id: UUID | str, bot_username: str) -> str:
    cid = str(contact_id)
    u = (bot_username or "").strip().lstrip("@")
    return f"https://t.me/{u}?start=c_{cid}"


async def attach_telegram_invite_links(rows: list[dict[str, Any]]) -> None:
    """Set telegram_invite_link on each row (must have 'id' string)."""
    un = await get_telegram_bot_username_for_links()
    if not un:
        for item in rows:
            item["telegram_invite_link"] = None
        return
    for item in rows:
        item["telegram_invite_link"] = telegram_invite_url(item["id"], un)
