"""Send Telegram messages via Bot API (requires contact.telegram_chat_id)."""

from __future__ import annotations

import logging

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


def _norm_username(raw: object | None) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip().lstrip("@")
    return s or None


async def fetch_public_username_for_chat(chat_id: str | int) -> str | None:
    """
    Resolve @username for a private chat via getChat. Webhook messages often omit from.username
    (privacy / client); getChat usually still returns username or active_usernames when public.
    """
    token = (settings.TELEGRAM_BOT_TOKEN or "").strip()
    if not token:
        return None
    cid = str(chat_id).strip() if chat_id is not None else ""
    if not cid:
        return None
    url = f"https://api.telegram.org/bot{token}/getChat"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(url, json={"chat_id": cid})
            data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if not data.get("ok"):
                logger.debug("Telegram getChat failed: %s", data.get("description") or r.text)
                return None
            result = data.get("result") if isinstance(data.get("result"), dict) else {}
            u = _norm_username(result.get("username"))
            if u:
                return u
            active = result.get("active_usernames")
            if isinstance(active, list):
                for item in active:
                    u = _norm_username(item)
                    if u:
                        return u
            return None
    except Exception as e:
        logger.warning("Telegram getChat request failed: %s", e)
        return None


async def send_telegram_text(chat_id: str, text: str) -> tuple[bool, str | None]:
    token = (settings.TELEGRAM_BOT_TOKEN or "").strip()
    if not token:
        return False, "TELEGRAM_BOT_TOKEN is not configured on the server"
    cid = (chat_id or "").strip()
    if not cid:
        return False, "Missing chat_id"

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            r = await client.post(url, json={"chat_id": cid, "text": text})
            data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if not data.get("ok"):
                err = data.get("description") or r.text or f"HTTP {r.status_code}"
                return False, err
            return True, None
    except Exception as e:
        logger.warning("Telegram send failed: %s", e)
        return False, str(e)
