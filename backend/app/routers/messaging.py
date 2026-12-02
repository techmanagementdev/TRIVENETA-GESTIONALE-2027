"""
Bulk messaging: Gmail (OAuth + Gmail API), Telegram Bot API, WhatsApp client-side (wa.me) helpers.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Literal, Optional
from uuid import UUID

import httpx
from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.database import get_db
from app.models.contact import Contact
from app.core.security import verify_token
from app.services.contact_access import contact_accessible_filter
from app.services.gmail_send_service import (
    ensure_user_gmail_credentials,
    send_gmail_bcc_batches,
    send_gmail_individual,
    user_has_gmail_oauth,
)
from app.services.google_service_account import is_configured as sa_configured
from app.services.google_oauth_service import get_authorization_url
from app.services.telegram_send_service import send_telegram_text
from app.services.telegram_invite_link import get_telegram_bot_username_for_links, telegram_invite_url
from app.services.telegram_webhook_handler import process_telegram_update
from app.utils.message_template import (
    html_to_plain_text,
    render_message_template,
    render_message_template_html,
)

logger = logging.getLogger(__name__)

router = APIRouter()


class GmailSendRequest(BaseModel):
    contact_ids: list[UUID] = Field(..., min_items=1)
    subject_template: str = Field(..., min_length=1, max_length=998)
    body_template: str = Field(..., min_length=1, max_length=1_000_000)
    # "html": body_template is rich HTML with {{placeholders}}; sent as multipart/alternative
    # (plain-text fallback derived automatically). "plain": legacy text-only behavior.
    body_format: Literal["plain", "html"] = "plain"
    mode: Literal["individual", "bcc_batch"] = "individual"
    bcc_batch_size: int = Field(default=45, ge=5, le=90)
    delay_seconds: float = Field(default=0.35, ge=0, le=5.0)
    # Send this many duplicate copies of the same email to each recipient
    # (deliberate redundancy, e.g. for an important notice). 1 = normal single send.
    repeat_count: int = Field(default=1, ge=1, le=10)


class TelegramSendRequest(BaseModel):
    contact_ids: list[UUID] = Field(..., min_items=1)
    message_template: str = Field(..., min_length=1, max_length=4096)
    delay_seconds: float = Field(default=0.35, ge=0, le=5.0)


def _normalize_email(raw: str | None) -> str | None:
    if not raw or not str(raw).strip():
        return None
    try:
        return validate_email(str(raw).strip(), check_deliverability=False).normalized
    except EmailNotValidError:
        return None


@router.get("/gmail/connect")
async def connect_gmail_oauth(current_user=Depends(verify_token)):
    """Return Gmail-only OAuth URL. Uses same callback endpoint with state prefix."""
    if not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_CLIENT_SECRET:
        raise HTTPException(status_code=503, detail="Google OAuth is not configured")
    auth_url = get_authorization_url(
        state=f"gmail:{current_user.id}",
        scope_mode="gmail",
        prompt="select_account consent",
    )
    return {"authorization_url": auth_url}


@router.get("/status")
async def messaging_status(
    db: AsyncSession = Depends(get_db),
    current_user=Depends(verify_token),
):
    """Whether Gmail (OAuth) and Telegram (server bot token) can be used."""
    gmail = False
    gmail_email: str | None = None
    if settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET:
        conn = await user_has_gmail_oauth(db, current_user.id)
        if conn:
            gmail = True
            gmail_email = conn.google_account_email
    telegram = bool((settings.TELEGRAM_BOT_TOKEN or "").strip())
    webhook = bool((settings.TELEGRAM_WEBHOOK_SECRET or "").strip())
    return {
        "gmail_oauth_configured": bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET),
        "gmail_connected": gmail,
        "gmail_account_email": gmail_email,
        "telegram_bot_configured": telegram,
        "telegram_webhook_configured": webhook,
        "google_calendar_service_account": sa_configured(),
    }


@router.post("/gmail/send")
async def send_gmail_bulk(
    body: GmailSendRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(verify_token),
):
    conn = await user_has_gmail_oauth(db, current_user.id)
    if not conn:
        raise HTTPException(
            status_code=400,
            detail="Collega Google per Gmail dalle impostazioni Messaggistica (scope Gmail).",
        )

    creds = await ensure_user_gmail_credentials(db, current_user.id, conn)

    r = await db.execute(
        select(Contact).where(
            Contact.id.in_(body.contact_ids),
            contact_accessible_filter(current_user.id),
        )
    )
    contacts = r.scalars().all()
    by_id = {c.id: c for c in contacts}

    tg_bot_un = await get_telegram_bot_username_for_links()

    skipped: list[dict] = []
    deliveries: list[tuple[str, str, str, str | None]] = []
    for cid in body.contact_ids:
        c = by_id.get(cid)
        if not c:
            skipped.append({"contact_id": str(cid), "reason": "not_found"})
            continue
        em = _normalize_email(c.email)
        if not em:
            skipped.append({"contact_id": str(c.id), "reason": "no_valid_email"})
            continue
        tlink = telegram_invite_url(c.id, tg_bot_un) if tg_bot_un else ""
        subj = render_message_template(
            body.subject_template,
            first_name=c.first_name,
            last_name=c.last_name,
            email=em,
            phone=c.phone,
            telegram_invite_link=tlink,
        )
        if body.body_format == "html":
            bhtml = render_message_template_html(
                body.body_template,
                first_name=c.first_name,
                last_name=c.last_name,
                email=em,
                phone=c.phone,
                telegram_invite_link=tlink,
            )
            btxt = html_to_plain_text(bhtml)
        else:
            bhtml = None
            btxt = render_message_template(
                body.body_template,
                first_name=c.first_name,
                last_name=c.last_name,
                email=em,
                phone=c.phone,
                telegram_invite_link=tlink,
            )
        deliveries.append((em, subj, btxt, bhtml))

    sender = conn.google_account_email

    if body.mode == "individual":
        # Repeat the whole recipient list rather than sending each contact its N
        # copies back-to-back: spreads duplicate sends to the same address out
        # over the run instead of bursting them, which looks less spam-like.
        repeated_deliveries = deliveries * body.repeat_count
        batch_results = await send_gmail_individual(
            creds,
            sender_email=sender,
            deliveries=repeated_deliveries,
            delay_seconds=body.delay_seconds,
        )
    else:
        # Bcc batches must use one identical subject/body (placeholders resolved with empty values).
        if not deliveries:
            batch_results = []
        else:
            static_subj = render_message_template(
                body.subject_template,
                first_name="",
                last_name="",
                email="",
                phone="",
                telegram_invite_link="",
            )
            if body.body_format == "html":
                static_html = render_message_template_html(
                    body.body_template,
                    first_name="",
                    last_name="",
                    email="",
                    phone="",
                    telegram_invite_link="",
                )
                static_body = html_to_plain_text(static_html)
            else:
                static_html = None
                static_body = render_message_template(
                    body.body_template,
                    first_name="",
                    last_name="",
                    email="",
                    phone="",
                    telegram_invite_link="",
                )
            addrs = [d[0] for d in deliveries]
            batch_results = []
            for _ in range(body.repeat_count):
                batch_results.extend(
                    await send_gmail_bcc_batches(
                        creds,
                        sender_email=sender,
                        bcc_addresses=addrs,
                        subject=static_subj,
                        body_text=static_body,
                        body_html=static_html,
                        batch_size=body.bcc_batch_size,
                        delay_seconds=max(body.delay_seconds, 0.5),
                    )
                )

    ok = sum(1 for x in batch_results if x.get("ok"))
    fail = len(batch_results) - ok
    return {
        "mode": body.mode,
        "attempted": len(batch_results),
        "succeeded": ok,
        "failed": fail,
        "skipped": skipped,
        "details": batch_results,
        "note": "Gmail applica limiti giornalieri (~500 messaggi/giorno tipici per account personali). "
        "La modalità individual invia un messaggio per contatto (personalizzabile con {{first_name}}, {{telegram_invite_link}}, …). "
        "bcc_batch raggruppa i destinatari in Bcc fino a bcc_batch_size per messaggio (stesso testo; placeholder personali e {{telegram_invite_link}} vuoti).",
    }


@router.get("/telegram/bot-info")
async def telegram_bot_info(current_user=Depends(verify_token)):
    """Resolve @username for deep links (getMe)."""
    token = (settings.TELEGRAM_BOT_TOKEN or "").strip()
    if not token:
        raise HTTPException(status_code=503, detail="TELEGRAM_BOT_TOKEN not configured")
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"https://api.telegram.org/bot{token}/getMe")
            data = r.json()
    except Exception as e:
        logger.warning("telegram getMe failed: %s", e)
        raise HTTPException(status_code=502, detail="Telegram getMe failed") from e
    if not data.get("ok"):
        raise HTTPException(status_code=502, detail=data.get("description") or "getMe not ok")
    res = data.get("result") or {}
    uname = res.get("username")
    return {
        "username": uname,
        "bot_id": res.get("id"),
        "first_name": res.get("first_name"),
        "deep_link_prefix": f"https://t.me/{uname}?start=" if uname else None,
    }


@router.post("/telegram/webhook/{secret}")
async def telegram_webhook(
    secret: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Telegram Bot webhook (same role as a Flask POST /webhook).

    Logs each update, extracts message.chat.id and text, links contacts on /start c_<contact_uuid>.

    Set webhook URL (HTTPS) to:
    https://<your-api-host>/api/messaging/telegram/webhook/<TELEGRAM_WEBHOOK_SECRET>
    """
    expected = (settings.TELEGRAM_WEBHOOK_SECRET or "").strip()
    if not expected or secret != expected:
        raise HTTPException(status_code=404, detail="Not found")

    try:
        data = await request.json()
    except Exception as e:
        logger.warning("Telegram webhook: invalid JSON body: %s", e)
        return {"ok": True}

    return await process_telegram_update(data if isinstance(data, dict) else {}, db)


@router.post("/telegram/send")
async def send_telegram_bulk(
    body: TelegramSendRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(verify_token),
):
    if not (settings.TELEGRAM_BOT_TOKEN or "").strip():
        raise HTTPException(status_code=503, detail="Telegram bot token not configured (TELEGRAM_BOT_TOKEN)")

    r = await db.execute(
        select(Contact).where(
            Contact.id.in_(body.contact_ids),
            contact_accessible_filter(current_user.id),
        )
    )
    contacts = r.scalars().all()
    by_id = {c.id: c for c in contacts}

    tg_bot_un = await get_telegram_bot_username_for_links()

    skipped: list[dict] = []
    results: list[dict] = []

    for i, cid in enumerate(body.contact_ids):
        if i > 0 and body.delay_seconds > 0:
            await asyncio.sleep(body.delay_seconds)
        c = by_id.get(cid)
        if not c:
            skipped.append({"contact_id": str(cid), "reason": "not_found"})
            continue
        chat_id = (c.telegram_chat_id or "").strip()
        if not chat_id:
            skipped.append({"contact_id": str(c.id), "reason": "no_telegram_chat_id"})
            continue
        tlink = telegram_invite_url(c.id, tg_bot_un) if tg_bot_un else ""
        text = render_message_template(
            body.message_template,
            first_name=c.first_name,
            last_name=c.last_name,
            email=c.email,
            phone=c.phone,
            telegram_invite_link=tlink,
        )
        ok, err = await send_telegram_text(chat_id, text)
        results.append(
            {
                "contact_id": str(c.id),
                "ok": ok,
                "error": err,
            }
        )

    return {
        "attempted": len(results),
        "succeeded": sum(1 for x in results if x.get("ok")),
        "failed": sum(1 for x in results if not x.get("ok")),
        "skipped": skipped,
        "details": results,
        "note": "Il Bot API non supporta la ricerca per numero di telefono. "
        "Usa link t.me/bot?start=c_<id> + webhook, oppure telegram_chat_id manuale.",
    }


class ResolveGoogleEmailResponse(BaseModel):
    email: Optional[str] = None


@router.get("/google/resolve-email", response_model=ResolveGoogleEmailResponse)
async def resolve_google_account_email_probe(
    db: AsyncSession = Depends(get_db),
    current_user=Depends(verify_token),
):
    """
    Optional: fill google_account_email on the connection using userinfo (helps From display).
    """
    conn = await user_has_gmail_oauth(db, current_user.id)
    if not conn:
        return ResolveGoogleEmailResponse(email=None)
    if conn.google_account_email:
        return ResolveGoogleEmailResponse(email=conn.google_account_email)
    creds = await ensure_user_gmail_credentials(db, current_user.id, conn)
    token = creds.token
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {token}"},
            )
            if r.status_code != 200:
                return ResolveGoogleEmailResponse(email=None)
            email = r.json().get("email")
            if email:
                conn.google_account_email = email
                await db.commit()
            return ResolveGoogleEmailResponse(email=email)
    except Exception as e:
        logger.debug("userinfo probe failed: %s", e)
        return ResolveGoogleEmailResponse(email=None)
