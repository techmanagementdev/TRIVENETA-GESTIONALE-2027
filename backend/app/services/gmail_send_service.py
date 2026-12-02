"""
Send email via Gmail API using the user's OAuth tokens (same connection as Google Calendar).
"""

from __future__ import annotations

import asyncio
import base64
import logging
from email import policy
from email.header import Header
from email.message import EmailMessage
from typing import Any

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.google_calendar import GoogleCalendarConnection
from app.services.google_oauth_service import (
    build_credentials,
    scopes_from_granted_string,
    refresh_credentials,
    utc_aware_expiry_for_db,
)
logger = logging.getLogger(__name__)


def _gmail_service_from_creds(creds):
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _encode_raw_mime(msg: EmailMessage) -> dict:
    raw = base64.urlsafe_b64encode(msg.as_bytes(policy=policy.SMTP)).decode()
    return {"raw": raw}


def _send_raw_sync(service, raw_body: dict) -> dict:
    return service.users().messages().send(userId="me", body=raw_body).execute()


async def ensure_user_gmail_credentials(
    db: AsyncSession,
    user_id,
    conn: GoogleCalendarConnection,
):
    """
    Refresh OAuth token if needed and persist. Returns Credentials for Gmail API.
    """
    creds = build_credentials(
        conn.access_token,
        conn.refresh_token,
        conn.token_expiry,
        settings.GOOGLE_CLIENT_ID,
        settings.GOOGLE_CLIENT_SECRET,
        scopes=scopes_from_granted_string(getattr(conn, "granted_scopes", None)),
    )
    if creds.expired and creds.refresh_token:
        await asyncio.to_thread(refresh_credentials, creds)
        conn.access_token = creds.token
        conn.token_expiry = utc_aware_expiry_for_db(creds.expiry)
        await db.commit()
    return creds


async def user_has_gmail_oauth(db: AsyncSession, user_id) -> GoogleCalendarConnection | None:
    """User OAuth row for Gmail/Calendar. May coexist with Calendar service account."""
    r = await db.execute(
        select(GoogleCalendarConnection).where(GoogleCalendarConnection.user_id == user_id)
    )
    return r.scalar_one_or_none()


def build_multipart_email(
    *,
    sender_email: str | None,
    to_addrs: list[str],
    bcc_addrs: list[str],
    subject: str,
    body_text: str,
    body_html: str | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    if sender_email:
        msg["From"] = sender_email
    if to_addrs:
        msg["To"] = ", ".join(to_addrs)
    if bcc_addrs:
        msg["Bcc"] = ", ".join(bcc_addrs)
    subj = subject or ""
    try:
        subj.encode("ascii")
        msg["Subject"] = subj
    except UnicodeEncodeError:
        msg["Subject"] = Header(subj, "utf-8")
    # UTF-8 plain text so emoji and all Unicode bodies/subjects round-trip (RFC 2047 subject, charset=utf-8 body).
    msg.set_content(body_text or "", subtype="plain", charset="utf-8")
    if body_html:
        # multipart/alternative: clients render HTML, fall back to the plain part above.
        msg.add_alternative(body_html, subtype="html", charset="utf-8")
    return msg


async def send_one_raw(
    creds,
    msg: EmailMessage,
) -> dict[str, Any]:
    service = await asyncio.to_thread(_gmail_service_from_creds, creds)
    raw_body = await asyncio.to_thread(lambda: _encode_raw_mime(msg))
    try:
        return await asyncio.to_thread(_send_raw_sync, service, raw_body)
    except HttpError as e:
        logger.warning("Gmail send HttpError: %s", e)
        raise


async def send_gmail_individual(
    creds,
    *,
    sender_email: str | None,
    deliveries: list[tuple[str, str, str, str | None]],
    delay_seconds: float = 0.35,
) -> list[dict[str, Any]]:
    """
    One Gmail message per recipient (To: only that address). Preserves privacy and allows per-recipient templates.

    deliveries: list of (email, subject, body_text, body_html_or_None)
    """
    results: list[dict[str, Any]] = []
    for i, (addr, subj, body, body_html) in enumerate(deliveries):
        if i > 0 and delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        msg = build_multipart_email(
            sender_email=sender_email,
            to_addrs=[addr],
            bcc_addrs=[],
            subject=subj,
            body_text=body,
            body_html=body_html,
        )
        try:
            sent = await send_one_raw(creds, msg)
            results.append({"email": addr, "ok": True, "id": sent.get("id")})
        except HttpError as e:
            results.append({"email": addr, "ok": False, "error": str(e)})
        except Exception as e:
            results.append({"email": addr, "ok": False, "error": str(e)})
    return results


async def send_gmail_bcc_batches(
    creds,
    *,
    sender_email: str | None,
    bcc_addresses: list[str],
    subject: str,
    body_text: str,
    body_html: str | None = None,
    batch_size: int = 45,
    delay_seconds: float = 0.5,
) -> list[dict[str, Any]]:
    """
    Fewer API calls: each message has many Bcc recipients (same body for all).
    Gmail still enforces daily sending limits per account (~500/day consumer typical).
    """
    if batch_size < 1:
        batch_size = 45
    batch_size = min(batch_size, 90)

    chunks: list[list[str]] = []
    for i in range(0, len(bcc_addresses), batch_size):
        chunks.append(bcc_addresses[i : i + batch_size])

    results: list[dict[str, Any]] = []
    for i, chunk in enumerate(chunks):
        if i > 0 and delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        msg = build_multipart_email(
            sender_email=sender_email,
            to_addrs=[],
            bcc_addrs=chunk,
            subject=subject,
            body_text=body_text,
            body_html=body_html,
        )
        try:
            sent = await send_one_raw(creds, msg)
            results.append({"ok": True, "bcc_count": len(chunk), "id": sent.get("id")})
        except HttpError as e:
            results.append({"ok": False, "bcc_count": len(chunk), "error": str(e)})
        except Exception as e:
            results.append({"ok": False, "bcc_count": len(chunk), "error": str(e)})
    return results
