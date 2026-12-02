"""
Process Telegram Bot API webhook updates (FastAPI equivalent of a small Flask /webhook handler).

Set Telegram webhook to: POST https://<host>/api/messaging/telegram/webhook/<TELEGRAM_WEBHOOK_SECRET>
"""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.contact import Contact
from app.services.telegram_send_service import fetch_public_username_for_chat, send_telegram_text

logger = logging.getLogger(__name__)

LINK_CONFIRM_IT = (
    "Contatto collegato. Da questo bot riceverai messaggi inviati dal gestionale quando ti selezionano."
)


def _username_from_message(msg: dict, chat: dict) -> str | None:
    """Best-effort @username from webhook (no @ prefix). Telegram omits from.username in many cases."""
    from_user = msg.get("from") if isinstance(msg.get("from"), dict) else {}
    for raw in (from_user.get("username"), chat.get("username")):
        if raw and str(raw).strip():
            s = str(raw).strip().lstrip("@")
            if s:
                return s
    active = chat.get("active_usernames")
    if isinstance(active, list):
        for item in active:
            if item and str(item).strip():
                s = str(item).strip().lstrip("@")
                if s:
                    return s
    return None


async def process_telegram_update(data: dict, db: AsyncSession) -> dict:
    """
    Parse webhook JSON, log like a typical Flask example, link contacts on /start c_<uuid>,
    and return {"ok": True} for Telegram (always 200).
    """
    if not isinstance(data, dict):
        logger.warning("telegram webhook: body is not a JSON object")
        return {"ok": True}

    update_id = data.get("update_id")
    logger.info(
        "Telegram update received: update_id=%s top_level_keys=%s",
        update_id,
        list(data.keys()),
    )

    msg = data.get("message") or data.get("edited_message")
    if not isinstance(msg, dict):
        logger.info("Telegram update_id=%s: no message field (e.g. callback_query, channel_post)", update_id)
        return {"ok": True}

    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    text = (msg.get("text") or "").strip()
    logger.info("Telegram message from chat_id=%s text=%r", chat_id, text[:500] if text else "")

    if chat_id is None:
        return {"ok": True}

    if text.startswith("/start"):
        parts = text.split(maxsplit=1)
        payload = parts[1].strip() if len(parts) > 1 else ""
        if payload.startswith("c_"):
            raw_id = payload[2:].strip()
            try:
                contact_uuid = UUID(raw_id)
            except ValueError:
                logger.info("Telegram /start payload is not a valid UUID: %r", raw_id[:80])
                return {"ok": True}

            result = await db.execute(select(Contact).where(Contact.id == contact_uuid))
            contact = result.scalar_one_or_none()
            if not contact:
                logger.info("Telegram link: no contact for id %s", contact_uuid)
                return {"ok": True}

            tg_username = _username_from_message(msg, chat if isinstance(chat, dict) else {})
            new_chat = str(chat_id)
            if not tg_username:
                tg_username = await fetch_public_username_for_chat(new_chat)
            existing = (contact.telegram_chat_id or "").strip()
            if existing and existing != new_chat:
                logger.warning(
                    "Telegram link: contact %s already linked to chat %s; ignoring chat %s",
                    contact_uuid,
                    existing,
                    new_chat,
                )
                return {"ok": True}

            contact.telegram_chat_id = new_chat
            if tg_username:
                contact.telegram_username = tg_username
            await db.commit()
            logger.info(
                "Telegram linked chat_id=%s username=%s to contact %s",
                new_chat,
                tg_username or "(none)",
                contact_uuid,
            )

            ok, err = await send_telegram_text(str(chat_id), LINK_CONFIRM_IT)
            if not ok:
                logger.warning("Telegram link confirmation sendMessage failed: %s", err)
        else:
            logger.info("Telegram /start from chat_id=%s without c_<uuid> payload", chat_id)

        return {"ok": True}

    # Extend here: handle normal user messages, commands, etc.
    logger.debug("Telegram: no handler for non-/start message chat_id=%s", chat_id)
    return {"ok": True}
