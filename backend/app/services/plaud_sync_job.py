"""
Background Plaud account sync jobs.

Manual "Sincronizza ora" enqueues work on the server so the HTTP request returns
immediately and the user can leave Meetings. Job state is persisted on
plaud_connections.sync_job (JSONB) so status survives navigation; in-memory
asyncio tasks still die on process restart (multi-worker durability would need
a real queue — noted in API responses).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from app.database import AsyncSessionLocal
from app.models.plaud_connection import PlaudConnection
from app.services.plaud_account_sync import (
    resolve_sync_credentials,
    sync_recent_account_files,
)

logger = logging.getLogger(__name__)

# user_id → running asyncio.Task (single-worker best-effort)
_RUNNING: Dict[str, asyncio.Task] = {}
_LOCK = asyncio.Lock()

# A worker restart (redeploy) mid-job leaves sync_job.status="running" forever —
# the in-memory task that would flip it to completed/failed died with the old
# process, and no new job is ever accepted for this user again. Treat a "running"
# job with no recent write as abandoned rather than trusting it indefinitely.
_STALE_RUNNING_MINUTES = 15

# Repeated failures (e.g. Plaud OAuth/MCP auth broken for this connection) must
# not be retried on every page-load mount forever — each attempt burns several
# refresh_token exchanges against Plaud's OAuth server, and hammering it on every
# mount risks tripping Plaud's own rate-limiting / rotating-refresh-token reuse
# detection, which looks from the outside exactly like "a freshly refreshed token
# is immediately invalid".
_BACKOFF_BASE_SEC = 15.0
_BACKOFF_CAP_SEC = 1800.0  # 30 minutes


def _failure_backoff_remaining(job: Dict[str, Any]) -> float:
    failures = int(job.get("consecutive_failures") or 0)
    if failures <= 0:
        return 0.0
    finished_at = job.get("finished_at")
    if not finished_at:
        return 0.0
    try:
        finished = datetime.fromisoformat(finished_at)
    except (TypeError, ValueError):
        return 0.0
    if finished.tzinfo is None:
        finished = finished.replace(tzinfo=timezone.utc)
    backoff = min(_BACKOFF_CAP_SEC, _BACKOFF_BASE_SEC * (2 ** min(failures, 10)))
    elapsed = (datetime.now(timezone.utc) - finished).total_seconds()
    return max(0.0, backoff - elapsed)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _empty_progress() -> Dict[str, Any]:
    return {
        "listed": 0,
        "processed": 0,
        "imported": 0,
        "skipped": 0,
        "errors": 0,
        "current_file_id": None,
        "current_title": None,
    }


async def get_sync_job(user_id: UUID) -> Optional[Dict[str, Any]]:
    async with AsyncSessionLocal() as db:
        conn = (
            await db.execute(select(PlaudConnection).where(PlaudConnection.user_id == user_id))
        ).scalar_one_or_none()
        if not conn:
            return None
        job = conn.sync_job if isinstance(conn.sync_job, dict) else None
        return dict(job) if job else None


async def _write_job(user_id: UUID, job: Dict[str, Any]) -> None:
    async with AsyncSessionLocal() as db:
        conn = (
            await db.execute(select(PlaudConnection).where(PlaudConnection.user_id == user_id))
        ).scalar_one_or_none()
        if not conn:
            return
        conn.sync_job = job
        flag_modified(conn, "sync_job")
        await db.commit()


async def start_sync_job(
    user_id: UUID,
    *,
    limit: int = 500,
    download_audio: bool = True,
    skip_existing: bool = True,
) -> Dict[str, Any]:
    """
    Enqueue a background sync. If a job is already running for this user, return it.
    """
    async with _LOCK:
        async with AsyncSessionLocal() as db:
            conn_row = (
                await db.execute(select(PlaudConnection).where(PlaudConnection.user_id == user_id))
            ).scalar_one_or_none()
        existing = (
            dict(conn_row.sync_job) if conn_row and isinstance(conn_row.sync_job, dict) else None
        )

        if existing and existing.get("status") in ("queued", "running"):
            stale = False
            if conn_row and conn_row.updated_at:
                ts = conn_row.updated_at
                ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
                stale = (datetime.now(timezone.utc) - ts) > timedelta(minutes=_STALE_RUNNING_MINUTES)
            if not stale:
                # Re-attach task bookkeeping if process still has it
                return {"accepted": False, "already_running": True, "job": existing}
            logger.warning(
                "Plaud sync job for user %s stuck at status=%r since %s with no update "
                "for >%s min — likely orphaned by a worker restart; starting a fresh job",
                user_id,
                existing.get("status"),
                existing.get("started_at"),
                _STALE_RUNNING_MINUTES,
            )

        # Covers both a raised exception (status="failed") and a soft-completed
        # sync that still couldn't authenticate (status="completed" with
        # consecutive_failures > 0 — see _run_sync_job's connection_failed check).
        if existing and existing.get("status") in ("failed", "completed"):
            remaining = _failure_backoff_remaining(existing)
            if remaining > 0:
                return {
                    "accepted": False,
                    "already_running": False,
                    "backoff_remaining_sec": remaining,
                    "job": existing,
                }

        token, source = None, "none"
        async with AsyncSessionLocal() as db:
            token, source = await resolve_sync_credentials(db, user_id)
        if source == "none" or not token:
            raise RuntimeError(
                "Sync Plaud non disponibile: ricollega Plaud (OAuth) oppure aggiungi "
                "il token personale da web.plaud.ai in Impostazioni."
            )

        job_id = str(uuid4())
        job: Dict[str, Any] = {
            "job_id": job_id,
            "status": "queued",
            "started_at": _utc_now_iso(),
            "finished_at": None,
            "limit": limit,
            "download_audio": download_audio,
            "skip_existing": skip_existing,
            "sync_source": source,
            "progress": _empty_progress(),
            "result": None,
            "error": None,
            "consecutive_failures": int((existing or {}).get("consecutive_failures") or 0),
            "durable_note": (
                "Job state is saved in DB; work runs as an in-process asyncio task "
                "(survives client navigation, not multi-worker process restarts)."
            ),
        }
        await _write_job(user_id, job)

        task = asyncio.create_task(
            _run_sync_job(
                user_id=user_id,
                job_id=job_id,
                account_token=token,
                sync_source=source,
                limit=limit,
                download_audio=download_audio,
                skip_existing=skip_existing,
            ),
            name=f"plaud-sync-{user_id}-{job_id[:8]}",
        )
        _RUNNING[str(user_id)] = task

        def _cleanup(t: asyncio.Task, uid: str = str(user_id)) -> None:
            cur = _RUNNING.get(uid)
            if cur is t:
                _RUNNING.pop(uid, None)

        task.add_done_callback(_cleanup)
        return {"accepted": True, "already_running": False, "job": job}


async def _run_sync_job(
    *,
    user_id: UUID,
    job_id: str,
    account_token: str,
    sync_source: str,
    limit: int,
    download_audio: bool,
    skip_existing: bool,
) -> None:
    job = await get_sync_job(user_id) or {}
    if job.get("job_id") != job_id:
        return
    job["status"] = "running"
    job["progress"] = _empty_progress()
    await _write_job(user_id, job)

    try:
        async with AsyncSessionLocal() as db:
            # Refresh credentials in case token was rotated
            token, source = await resolve_sync_credentials(db, user_id)
            if source == "none" or not token:
                raise RuntimeError("Credenziali Plaud non più disponibili durante il sync")

            async def on_progress(update: Dict[str, Any]) -> None:
                cur = await get_sync_job(user_id) or job
                if cur.get("job_id") != job_id:
                    return
                prog = dict(cur.get("progress") or _empty_progress())
                prog.update(update)
                cur["progress"] = prog
                cur["status"] = "running"
                await _write_job(user_id, cur)

            result = await sync_recent_account_files(
                db,
                user_id=user_id,
                account_token=token,
                limit=limit,
                download_audio=download_audio,
                skip_existing=skip_existing,
                sync_source=source,
                progress_cb=on_progress,
            )

        final = await get_sync_job(user_id) or job
        if final.get("job_id") != job_id:
            return
        # sync_recent_account_files does NOT raise when auth fails even after its
        # own force-refresh retry — it soft-returns a "completed" result with a
        # sentinel error entry (file_id=="") instead. Without this check, that
        # path never increments consecutive_failures/backoff, which is exactly
        # why "completed" jobs were being re-enqueued every ~15s indefinitely.
        errors = result.get("errors") or []
        connection_failed = any(isinstance(e, dict) and not e.get("file_id") for e in errors)
        final["status"] = "completed"
        final["finished_at"] = _utc_now_iso()
        final["result"] = {
            "imported": result.get("imported") or [],
            "skipped": result.get("skipped") or [],
            "errors": errors,
            "listed": result.get("listed") or 0,
            "sync_source": result.get("sync_source") or source,
            "message": result.get("message"),
        }
        prog = dict(final.get("progress") or _empty_progress())
        prog["listed"] = result.get("listed") or 0
        prog["imported"] = len(result.get("imported") or [])
        prog["skipped"] = len(result.get("skipped") or [])
        prog["errors"] = len(errors)
        prog["processed"] = prog["imported"] + prog["skipped"] + prog["errors"]
        prog["current_file_id"] = None
        prog["current_title"] = None
        final["progress"] = prog
        final["error"] = None
        if connection_failed:
            failures = int(final.get("consecutive_failures") or 0) + 1
            final["consecutive_failures"] = failures
            await _write_job(user_id, final)
            logger.warning(
                "Plaud sync completed but Plaud OAuth/MCP auth is still broken for user %s "
                "(failure #%s) — next auto-retry in ~%.0fs",
                user_id,
                failures,
                _failure_backoff_remaining(final),
            )
        else:
            final["consecutive_failures"] = 0
            await _write_job(user_id, final)
            logger.info(
                "Plaud background sync completed user=%s job=%s imported=%s",
                user_id,
                job_id,
                prog["imported"],
            )
    except Exception as e:
        logger.exception("Plaud background sync failed user=%s job=%s", user_id, job_id)
        final = await get_sync_job(user_id) or job
        if final.get("job_id") != job_id:
            return
        failures = int(final.get("consecutive_failures") or 0) + 1
        final["status"] = "failed"
        final["finished_at"] = _utc_now_iso()
        final["error"] = str(e)
        final["consecutive_failures"] = failures
        await _write_job(user_id, final)
        backoff = _failure_backoff_remaining(final)
        logger.warning(
            "Plaud background sync failure #%s for user %s — next auto-retry in ~%.0fs",
            failures,
            user_id,
            backoff,
        )
