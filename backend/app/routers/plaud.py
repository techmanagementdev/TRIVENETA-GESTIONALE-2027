"""
Plaud integration routes: status, re-transcribe via Embedded API, account sync, JSON import.
"""

from __future__ import annotations

import logging
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import verify_token
from app.database import get_db
from app.models.contact import Contact
from app.models.meeting import Meeting, MeetingParticipant
from app.models.plaud_connection import PlaudConnection
from app.models.user import User
from app.services.meeting_access import fetch_accessible_meeting
from app.services.plaud_account_sync import (
    get_plaud_connection_status,
    import_account_file_as_meeting,
    import_payload_to_diarized,
    list_account_files,
    resolve_sync_credentials,
)
from app.services.plaud_post_import import finalize_plaud_meeting_import
from app.services.plaud_client import (
    PlaudTranscriptionError,
    check_api_host_reachable,
    plaud_embedded_configured,
    plaud_transcription_preferred,
    region_api_base,
)
from app.services.plaud_mcp_client import McpAuthError, list_tools
from app.services.plaud_oauth_service import (
    exchange_code_for_tokens,
    get_authorization_url,
)
from app.services.plaud_speaker_identity import (
    ensure_speakers_mapped_to_contacts,
    persist_speaker_assignments,
)
from app.services.plaud_transcription_service import transcribe_with_plaud
from app.utils.datetime_api import datetime_to_api_iso
from app.utils.political_b2_storage import audio_playback_url_from_stored

router = APIRouter()
logger = logging.getLogger(__name__)


def _plaud_frontend_redirect(*, error: Optional[str] = None) -> str:
    base = (settings.POLITICAL_FRONTEND_ORIGIN or "http://localhost:3001").strip().rstrip("/")
    if error:
        return f"{base}/meetings?plaud_oauth=error&message={quote_plus(error)}"
    return f"{base}/meetings?plaud_oauth=connected"


class PlaudImportBody(BaseModel):
    title: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    payload: Dict[str, Any] = Field(
        ...,
        description="Plaud MCP/CLI/export JSON containing transcript segments and optional note/summary.",
    )
    participant_contact_ids: Optional[List[UUID]] = None
    speaker_names: Optional[Dict[str, str]] = Field(
        default=None,
        description="Optional map of speaker_label → contact display name for matching.",
    )
    meeting_id: Optional[UUID] = Field(
        default=None,
        description="If set, update this meeting instead of creating a new one.",
    )
    run_analyze: bool = True
    enrich_contacts: bool = True


class PlaudAccountImportBody(BaseModel):
    file_id: str
    download_audio: bool = True
    participant_contact_ids: Optional[List[UUID]] = None


class PlaudAccountSyncBody(BaseModel):
    # High ceiling so full-library catch-up can run (MCP list is not truncated).
    limit: int = Field(default=500, ge=1, le=2000)
    download_audio: bool = True
    skip_existing: bool = True


class PlaudRetranscribeBody(BaseModel):
    language: Optional[str] = None
    file_url: Optional[str] = Field(
        default=None,
        description="Optional publicly accessible audio URL; otherwise uses stored meeting audio.",
    )


@router.get("/status")
async def plaud_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    api_host_reachable, api_host_error = await check_api_host_reachable()
    conn_status = await get_plaud_connection_status(db, current_user.id)
    from app.services.plaud_sync_job import get_sync_job

    sync_job = await get_sync_job(current_user.id)

    return {
        "embedded_configured": plaud_embedded_configured(),
        "transcription_preferred": plaud_transcription_preferred(),
        "connected": conn_status["connected"],
        "account_configured": conn_status["account_configured"],
        "account_source": conn_status["account_source"],
        "oauth_connected": conn_status["oauth_connected"],
        "sync_ready": conn_status["sync_ready"],
        "sync_source": conn_status["sync_source"],
        "needs_personal_token": conn_status["needs_personal_token"],
        "oauth_needs_reconnect": bool(conn_status.get("oauth_needs_reconnect")),
        "sync_job": sync_job,
        "region": settings.PLAUD_REGION,
        "api_base": region_api_base(),
        "api_host_reachable": api_host_reachable,
        "api_host_error": api_host_error,
        "model": settings.PLAUD_TRANSCRIBE_MODEL,
        "diarization_enabled": settings.PLAUD_DIARIZATION_ENABLED,
        "return_embedding": settings.PLAUD_RETURN_EMBEDDING,
        "speaker_match_threshold": settings.PLAUD_SPEAKER_MATCH_THRESHOLD,
        "features": {
            "meeting_asr": plaud_embedded_configured(),
            "speaker_embeddings": bool(settings.PLAUD_RETURN_EMBEDDING),
            "account_history_sync": conn_status["sync_ready"],
            "background_sync": True,
            "json_import": True,
            "contact_voice_profiles": True,
            "contact_auto_create": True,
        },
        "user_id": str(current_user.id),
    }


@router.get("/oauth/connect")
async def plaud_oauth_connect(current_user: User = Depends(verify_token)):
    """Return the Plaud OAuth authorization URL (mcp.plaud.ai). Frontend redirects the browser there."""
    url = await get_authorization_url(str(current_user.id))
    return {"authorization_url": url}


@router.get("/oauth/callback")
async def plaud_oauth_callback(
    code: str = Query(...),
    state: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """OAuth callback — no auth dependency, the user arrives here via browser redirect from Plaud."""
    try:
        user_id_str, tokens = await exchange_code_for_tokens(code, state)
    except Exception as e:
        logger.exception("Plaud OAuth token exchange failed")
        return RedirectResponse(url=_plaud_frontend_redirect(error=str(e)))

    try:
        user_uuid = UUID(user_id_str)
    except ValueError:
        return RedirectResponse(url=_plaud_frontend_redirect(error="invalid_state"))

    expiry = datetime.now(timezone.utc) + timedelta(seconds=int(tokens.get("expires_in") or 3600))
    access = (tokens.get("access_token") or "").strip() or None
    refresh = (tokens.get("refresh_token") or "").strip() or None
    client_id = (tokens.get("client_id") or "").strip() or None
    result = await db.execute(select(PlaudConnection).where(PlaudConnection.user_id == user_uuid))
    conn = result.scalar_one_or_none()
    if conn:
        # Clean overwrite after online auth — clears expired/invalid grants so
        # automatic refresh can resume without thrashing a dead refresh_token.
        conn.connection_mode = "oauth"
        conn.oauth_access_token = access
        if refresh:
            conn.oauth_refresh_token = refresh
        conn.oauth_token_expiry = expiry
        if client_id:
            conn.oauth_client_id = client_id
        conn.oauth_needs_reconnect = False
    else:
        conn = PlaudConnection(
            user_id=user_uuid,
            connection_mode="oauth",
            oauth_access_token=access,
            oauth_refresh_token=refresh,
            oauth_token_expiry=expiry,
            oauth_client_id=client_id,
            oauth_needs_reconnect=False,
        )
        db.add(conn)
    await db.commit()

    # Probe whether OAuth token can sync via api.plaud.ai (best-effort).
    try:
        from app.services.plaud_account_sync import get_plaud_connection_status

        await get_plaud_connection_status(db, user_uuid)
    except Exception:
        logger.debug("Plaud post-OAuth sync probe skipped", exc_info=True)

    return RedirectResponse(url=_plaud_frontend_redirect())


@router.get("/oauth/tools")
async def plaud_oauth_tools(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """
    Diagnostic/discovery endpoint: calls initialize + tools/list on Plaud's MCP
    server with this user's OAuth token and returns the raw tool manifest.
    """
    result = await db.execute(
        select(PlaudConnection).where(PlaudConnection.user_id == current_user.id)
    )
    conn = result.scalar_one_or_none()
    if not conn or (
        not (conn.oauth_access_token or "").strip()
        and not (conn.oauth_refresh_token or "").strip()
    ):
        raise HTTPException(status_code=503, detail="Nessuna connessione OAuth Plaud trovata")
    if getattr(conn, "oauth_needs_reconnect", False):
        raise HTTPException(
            status_code=401,
            detail="Plaud OAuth scaduto — ricollega Plaud dalle impostazioni",
        )

    from app.services.plaud_account_sync import _ensure_fresh_oauth_access

    access_token = await _ensure_fresh_oauth_access(db, conn, force=False)
    if not access_token:
        raise HTTPException(
            status_code=401,
            detail="Plaud OAuth non valido — ricollega Plaud dalle impostazioni",
        )

    try:
        manifest = await list_tools(access_token)
    except McpAuthError as e:
        # One reactive refresh+retry (same pattern as sync jobs)
        access_token = await _ensure_fresh_oauth_access(db, conn, force=True)
        if not access_token:
            raise HTTPException(
                status_code=401, detail=f"Token Plaud OAuth non valido: {e}"
            ) from e
        try:
            manifest = await list_tools(access_token)
        except McpAuthError as e2:
            raise HTTPException(
                status_code=401, detail=f"Token Plaud OAuth non valido: {e2}"
            ) from e2
    except Exception as e:
        logger.exception("Plaud MCP tools/list failed")
        raise HTTPException(status_code=502, detail=str(e)) from e

    # OAuth sync uses MCP tools (list_files / get_file); surface names for ops/debug.
    tools = []
    raw = manifest.get("result") if isinstance(manifest, dict) else None
    if isinstance(raw, dict) and isinstance(raw.get("tools"), list):
        tools = raw["tools"]
    elif isinstance(manifest, dict) and isinstance(manifest.get("tools"), list):
        tools = manifest["tools"]
    return {"manifest": manifest, "tool_names": [t.get("name") for t in tools if isinstance(t, dict)]}


class PlaudAccountConnectBody(BaseModel):
    account_token: str = Field(..., min_length=10)


@router.post("/account/connect")
async def plaud_connect_account(
    body: PlaudAccountConnectBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    token = body.account_token.strip()
    try:
        await list_account_files(token, skip=0, limit=1)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Token Plaud non valido: {e}") from e

    result = await db.execute(
        select(PlaudConnection).where(PlaudConnection.user_id == current_user.id)
    )
    conn = result.scalar_one_or_none()
    if conn:
        conn.account_token = token
        # Keep OAuth tokens if present; personal token unlocks api.plaud.ai sync.
        if conn.connection_mode != "oauth":
            conn.connection_mode = "personal_token"
    else:
        conn = PlaudConnection(
            user_id=current_user.id,
            account_token=token,
            connection_mode="personal_token",
        )
        db.add(conn)
    await db.commit()
    return {"status": "connected", "sync_ready": True, "sync_source": "personal"}


@router.delete("/account/disconnect")
async def plaud_disconnect_account(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    result = await db.execute(
        select(PlaudConnection).where(PlaudConnection.user_id == current_user.id)
    )
    conn = result.scalar_one_or_none()
    if conn:
        await db.delete(conn)
        await db.commit()
    return {"status": "disconnected"}


@router.get("/account/files")
async def plaud_list_account_files(
    limit: int = Query(30, ge=1, le=100),
    skip: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    account_token, account_source = await resolve_sync_credentials(db, current_user.id)
    if account_source == "none":
        raise HTTPException(
            status_code=503,
            detail="Collega Plaud (OAuth o token personale) in Impostazioni per sincronizzare lo storico Plaud Note.",
        )
    try:
        files = await list_account_files(
            account_token, skip=skip, limit=limit, sync_source=account_source
        )
    except Exception as e:
        logger.exception("Plaud account list failed (source=%s)", account_source)
        raise HTTPException(status_code=502, detail=f"Plaud account API error: {e}") from e
    out = []
    for f in files:
        out.append(
            {
                "id": f.get("id") or f.get("file_id") or f.get("key"),
                "name": f.get("filename") or f.get("name") or f.get("title"),
                "duration_ms": f.get("duration") or f.get("duration_ms"),
                "created_at": (
                    f.get("created_at")
                    or f.get("start_at")
                    or f.get("ctime")
                    or f.get("start_time")
                ),
                "has_transcript": bool(
                    f.get("has_transcript")
                    or f.get("trans_result")
                    or f.get("is_transcript")
                    or f.get("ori_transcript")
                    or f.get("source_list")
                    or f.get("is_trans")
                ),
                "serial_number": f.get("serial_number") or f.get("sn"),
            }
        )
    return {"files": out, "count": len(out), "sync_source": account_source}


@router.post("/account/import")
async def plaud_import_account_file(
    body: PlaudAccountImportBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    account_token, account_source = await resolve_sync_credentials(db, current_user.id)
    if account_source == "none":
        raise HTTPException(status_code=503, detail="Collega il tuo account Plaud in Impostazioni")
    try:
        meeting, info = await import_account_file_as_meeting(
            db,
            file_id=body.file_id.strip(),
            user_id=current_user.id,
            account_token=account_token,
            download_audio=body.download_audio,
            participant_contact_ids=body.participant_contact_ids,
            auto_analyze=True,
            sync_source=account_source,
        )
    except Exception as e:
        logger.exception("Plaud account import failed (source=%s)", account_source)
        raise HTTPException(status_code=502, detail=str(e)) from e

    return {
        **info,
        "meeting": {
            "id": str(meeting.id),
            "title": meeting.title,
            "start_time": datetime_to_api_iso(meeting.start_time),
            "ai_summary": meeting.ai_summary,
            "speaker_contact_map": meeting.speaker_contact_map or {},
            "audio_playback_url": audio_playback_url_from_stored(meeting.audio_file_path),
        },
    }


@router.post("/account/sync")
async def plaud_sync_account(
    body: PlaudAccountSyncBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """
    Start a background Plaud sync job and return immediately.
    Poll GET /plaud/account/sync/status for progress / result.
    """
    from app.services.plaud_sync_job import start_sync_job

    try:
        out = await start_sync_job(
            current_user.id,
            limit=body.limit,
            download_audio=body.download_audio,
            skip_existing=body.skip_existing,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except Exception as e:
        logger.exception("Plaud sync enqueue failed")
        raise HTTPException(status_code=502, detail=str(e)) from e

    job = out.get("job") or {}
    return {
        "async": True,
        "accepted": bool(out.get("accepted")),
        "already_running": bool(out.get("already_running")),
        "job_id": job.get("job_id"),
        "status": job.get("status"),
        "job": job,
        # Back-compat empty fields so older UI that expected immediate counts doesn't crash
        "imported": [],
        "skipped": [],
        "errors": [],
        "listed": 0,
        "message": (
            "Sincronizzazione avviata in background — puoi lasciare la pagina."
            if out.get("accepted")
            else "Sincronizzazione già in corso."
        ),
    }


@router.get("/account/sync/status")
async def plaud_sync_status(
    current_user: User = Depends(verify_token),
):
    from app.services.plaud_sync_job import get_sync_job

    job = await get_sync_job(current_user.id)
    if not job:
        return {"job": None, "status": "idle"}
    result = job.get("result") if isinstance(job.get("result"), dict) else None
    return {
        "job": job,
        "job_id": job.get("job_id"),
        "status": job.get("status") or "idle",
        "progress": job.get("progress"),
        "error": job.get("error"),
        "result": result,
        # Flatten last result for simple FE consumers
        "imported": (result or {}).get("imported") or [],
        "skipped": (result or {}).get("skipped") or [],
        "errors": (result or {}).get("errors") or [],
        "listed": (result or {}).get("listed") or 0,
        "message": (result or {}).get("message") or job.get("error"),
        "sync_source": (result or {}).get("sync_source") or job.get("sync_source"),
    }


@router.post("/import")
async def plaud_import_json(
    body: PlaudImportBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    diarized, title_from_payload, summary_md = import_payload_to_diarized(body.payload)
    plain = (diarized.get("plain_text") or "").strip()
    if not plain and not (diarized.get("utterances") or []):
        raise HTTPException(status_code=400, detail="Payload has no transcript segments")

    if body.meeting_id:
        meeting = await fetch_accessible_meeting(db, body.meeting_id, current_user)
    else:
        start = body.start_time or datetime.now(timezone.utc)
        meeting = Meeting(
            title=(body.title or title_from_payload or "Plaud import")[:255],
            start_time=start,
            end_time=body.end_time,
            status="completed",
            created_by=current_user.id,
        )
        db.add(meeting)
        await db.flush()

    if body.title:
        meeting.title = body.title[:255]
    elif title_from_payload and (not meeting.title or meeting.title == "Recording in progress"):
        meeting.title = title_from_payload[:255]
    if body.start_time:
        meeting.start_time = body.start_time
    if body.end_time:
        meeting.end_time = body.end_time
    meeting.status = "completed"
    meeting.transcription = plain
    meeting.transcription_diarized = diarized
    meeting.transcription_summary = "Imported Plaud transcript JSON"
    if summary_md:
        meeting.ai_summary = summary_md[:20000]

    # Optional explicit label→display name hints applied before auto-resolve
    existing_map: Dict[str, Any] = {}
    if body.speaker_names:
        from app.services.plaud_speaker_identity import build_name_index, match_speakers_by_name

        contacts = list(
            (
                await db.execute(select(Contact).where(Contact.created_by == current_user.id))
            ).scalars().all()
        )
        name_idx = build_name_index(contacts)
        for label, name in body.speaker_names.items():
            key = " ".join((name or "").strip().lower().split())
            if key in name_idx:
                existing_map[str(label)] = name_idx[key]
        # Also try matching renamed labels against index
        existing_map = {
            **match_speakers_by_name(diarized, name_idx),
            **existing_map,
        }

    mention_parts = [p for p in (plain, summary_md) if (p or "").strip()]
    speaker_map, _speaker_stats = await ensure_speakers_mapped_to_contacts(
        db,
        diarized=diarized,
        user_id=current_user.id,
        existing_map=existing_map or None,
        candidate_contact_ids=body.participant_contact_ids,
        auto_create=True,
        extra_text="\n\n".join(mention_parts) if mention_parts else None,
        meeting_title=meeting.title,
    )
    meeting.speaker_contact_map = speaker_map

    # persist_speaker_assignments owns speaker_map rows — avoid pending duplicates
    participant_ids = set(body.participant_contact_ids or [])
    speaker_uuids = set()
    for cid in speaker_map.values():
        try:
            uid = UUID(str(cid))
        except (TypeError, ValueError):
            continue
        participant_ids.add(uid)
        speaker_uuids.add(uid)
    for cid in participant_ids - speaker_uuids:
        exists = await db.execute(
            select(MeetingParticipant).where(
                MeetingParticipant.meeting_id == meeting.id,
                MeetingParticipant.contact_id == cid,
            )
        )
        if exists.scalar_one_or_none() is None:
            db.add(MeetingParticipant(meeting_id=meeting.id, contact_id=cid))

    await persist_speaker_assignments(
        db,
        meeting_id=meeting.id,
        speaker_contact_map=speaker_map,
        diarized=diarized,
    )

    if body.enrich_contacts:
        for cid in participant_ids:
            contact = await db.get(Contact, cid)
            if not contact:
                continue
            from sqlalchemy.orm.attributes import flag_modified

            pd = dict(contact.profile_data) if isinstance(contact.profile_data, dict) else {}
            hist = pd.get("plaud_meeting_history")
            if not isinstance(hist, list):
                hist = []
            entry = {
                "meeting_id": str(meeting.id),
                "title": meeting.title,
                "start_time": meeting.start_time.isoformat() if meeting.start_time else None,
                "source": "plaud-import",
            }
            hist = [h for h in hist if isinstance(h, dict) and h.get("meeting_id") != entry["meeting_id"]]
            hist.insert(0, entry)
            pd["plaud_meeting_history"] = hist[:100]
            contact.profile_data = pd
            flag_modified(contact, "profile_data")

    await db.commit()
    await db.refresh(meeting)

    post = await finalize_plaud_meeting_import(
        db,
        meeting=meeting,
        user_id=current_user.id,
        auto_analyze=bool(body.run_analyze and meeting.transcription),
    )
    await db.refresh(meeting)

    return {
        "meeting_id": str(meeting.id),
        "title": meeting.title,
        "transcription_diarized": meeting.transcription_diarized,
        "speaker_contact_map": meeting.speaker_contact_map or {},
        "ai_summary": meeting.ai_summary,
        "analyze": post.get("analyze"),
        "appointment_id": post.get("appointment_id"),
        "needs_contact_link": post.get("needs_contact_link"),
        "unmatched_speakers": post.get("unmatched_speakers"),
    }


@router.post("/meetings/{meeting_id}/retranscribe")
async def plaud_retranscribe_meeting(
    meeting_id: UUID,
    body: PlaudRetranscribeBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    if not plaud_embedded_configured():
        raise HTTPException(
            status_code=503,
            detail="Plaud Embedded credentials missing (PLAUD_CLIENT_ID, PLAUD_SECRET_KEY, PLAUD_API_KEY).",
        )
    meeting = await fetch_accessible_meeting(db, meeting_id, current_user)

    tmp_path: Optional[str] = None
    try:
        if body.file_url:
            plain, t_summary, diarized, _ = await transcribe_with_plaud(
                "",
                user_id=str(current_user.id),
                language=body.language,
                file_url=body.file_url,
            )
        else:
            # Download from B2 if needed — reuse playback URL
            url = audio_playback_url_from_stored(meeting.audio_file_path)
            if not url:
                raise HTTPException(status_code=404, detail="Meeting has no stored audio")
            import httpx

            async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=20.0)) as client:
                r = await client.get(url)
                r.raise_for_status()
                content = r.content
            suffix = Path(str(meeting.audio_file_path or "recording.webm")).suffix or ".webm"
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(content)
                tmp_path = tmp.name
            plain, t_summary, diarized, _ = await transcribe_with_plaud(
                tmp_path,
                user_id=str(current_user.id),
                language=body.language,
            )

        # Usage accounting: one event per Plaud retranscription
        try:
            from app.services.ai_usage import plaud_cost_per_audio_minute_usd, record_ai_usage

            _plaud_meta = diarized.get("plaud") if isinstance(diarized, dict) else {}
            _dur = None
            if isinstance(_plaud_meta, dict) and _plaud_meta.get("duration"):
                try:
                    _dur = float(_plaud_meta["duration"])
                except (TypeError, ValueError):
                    _dur = None
            if _dur is None and isinstance(diarized, dict):
                _end_ms = max(
                    (int(u.get("end_ms") or 0) for u in (diarized.get("utterances") or []) if isinstance(u, dict)),
                    default=0,
                )
                _dur = _end_ms / 1000.0 if _end_ms > 0 else None
            _cost = ((_dur or 0) / 60.0) * plaud_cost_per_audio_minute_usd()
            await record_ai_usage(
                provider="plaud",
                model=settings.PLAUD_TRANSCRIBE_MODEL,
                module="meeting_transcription",
                user_id=current_user.id,
                audio_seconds=_dur,
                cost_usd=_cost,
                cost_source="pricing_table" if _cost > 0 else "free",
                extra={"meeting_id": str(meeting.id), "backend": "plaud", "retranscribe": True},
            )
        except Exception:
            logger.exception("Plaud retranscribe usage recording failed (ignored)")

        mention_parts = [p for p in (plain, meeting.ai_summary if isinstance(meeting.ai_summary, str) else None) if (p or "").strip()]
        speaker_map, _ = await ensure_speakers_mapped_to_contacts(
            db,
            diarized=diarized,
            user_id=current_user.id,
            existing_map=meeting.speaker_contact_map
            if isinstance(meeting.speaker_contact_map, dict)
            else None,
            auto_create=True,
            extra_text="\n\n".join(mention_parts) if mention_parts else None,
            meeting_title=meeting.title,
        )
        meeting.transcription = plain
        meeting.transcription_summary = t_summary
        meeting.transcription_diarized = diarized
        meeting.speaker_contact_map = speaker_map
        await persist_speaker_assignments(
            db,
            meeting_id=meeting.id,
            speaker_contact_map=speaker_map,
            diarized=diarized,
        )
        await db.commit()
        return {
            "meeting_id": str(meeting.id),
            "transcription": meeting.transcription,
            "transcription_diarized": meeting.transcription_diarized,
            "speaker_contact_map": meeting.speaker_contact_map or {},
            "transcription_summary": meeting.transcription_summary,
        }
    except HTTPException:
        raise
    except PlaudTranscriptionError as e:
        logger.exception("Plaud retranscribe failed (Plaud job)")
        raise HTTPException(status_code=502, detail=e.user_message()) from e
    except Exception as e:
        logger.exception("Plaud retranscribe failed")
        msg = str(e).strip() or "Trascrizione Plaud non riuscita."
        if len(msg) > 400:
            msg = msg[:400] + "…"
        # Avoid leaking raw Python dict dumps in the UI
        if " body=" in msg and msg.startswith("Plaud transcription failed:"):
            msg = "Trascrizione Plaud non riuscita."
        raise HTTPException(status_code=502, detail=msg) from e
    finally:
        if tmp_path and os.path.isfile(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


@router.post("/meetings/{meeting_id}/persist-voice-profiles")
async def plaud_persist_voice_profiles(
    meeting_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Persist current speaker_contact_map embeddings onto contacts (call after manual assign)."""
    meeting = await fetch_accessible_meeting(db, meeting_id, current_user)
    n = await persist_speaker_assignments(
        db,
        meeting_id=meeting.id,
        speaker_contact_map=meeting.speaker_contact_map or {},
        diarized=meeting.transcription_diarized
        if isinstance(meeting.transcription_diarized, dict)
        else None,
    )
    await db.commit()
    return {"updated_contacts": n, "meeting_id": str(meeting.id)}
