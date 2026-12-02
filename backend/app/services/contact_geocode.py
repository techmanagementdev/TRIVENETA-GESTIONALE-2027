"""
Contact address geocoding: status tracking, enqueue on address change, batch worker.

Statuses on Contact.geocode_status:
  NULL            — no address / nothing to geocode
  pending         — address set/changed; waiting for worker
  success         — lat/lng set from geocoder (or client Photon pick)
  retryable_fail  — legacy status from older rows; no longer produced (kept for compat)
  permanent_fail  — geocode failed (any reason); only retried if the address changes

The worker is event-driven only (see geocode_worker_loop): it runs on contact
import / address change, and a single failure is terminal — no automatic retry.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.contact import Contact
from app.services.geocoding_service import geocoding_service

logger = logging.getLogger(__name__)

GEOCODE_STATUS_PENDING = "pending"
GEOCODE_STATUS_SUCCESS = "success"
GEOCODE_STATUS_RETRYABLE = "retryable_fail"
GEOCODE_STATUS_PERMANENT = "permanent_fail"

BATCH_LIMIT_DEFAULT = 25

# Serialize background runs so list-fetch kicks don't pile up on Nominatim.
_worker_lock = asyncio.Lock()
_kick_requested = asyncio.Event()


def address_fingerprint(address: Optional[str], province: Optional[str] = None) -> Optional[str]:
    addr = (address or "").strip()
    if not addr:
        return None
    prov = (province or "").strip()
    raw = f"{addr.lower()}|{prov.lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def full_address_for_geocode(address: Optional[str], province: Optional[str] = None) -> Optional[str]:
    addr = (address or "").strip()
    if not addr:
        return None
    prov = (province or "").strip()
    if prov and prov != addr:
        return f"{addr}, {prov}"
    return addr


def clear_geocode(contact: Contact) -> None:
    """No usable address — clear coords and status."""
    contact.latitude = None
    contact.longitude = None
    contact.geocode_status = None
    contact.geocode_error = None
    contact.geocode_attempts = 0
    contact.geocoded_at = None
    contact.geocode_address_hash = None


def mark_geocode_pending(contact: Contact, *, clear_coords: bool = True) -> None:
    """Address present/changed — queue for background geocode."""
    if clear_coords:
        contact.latitude = None
        contact.longitude = None
    contact.geocode_status = GEOCODE_STATUS_PENDING
    contact.geocode_error = None
    contact.geocode_address_hash = address_fingerprint(contact.address, contact.province)
    # Keep attempts if same address is being retried; reset on new hash is done by apply_address_change.


def mark_geocode_success(
    contact: Contact,
    lat: float,
    lng: float,
    *,
    source: str = "geocoder",
) -> None:
    contact.latitude = lat
    contact.longitude = lng
    contact.geocode_status = GEOCODE_STATUS_SUCCESS
    contact.geocode_error = None
    contact.geocoded_at = datetime.now(timezone.utc)
    contact.geocode_address_hash = address_fingerprint(contact.address, contact.province)
    if not getattr(contact, "geocode_attempts", None):
        contact.geocode_attempts = contact.geocode_attempts or 0


def mark_geocode_failure(
    contact: Contact,
    *,
    error: str,
) -> None:
    """Any failure is terminal — re-queued only when the address actually changes
    (see apply_address_change). No automatic retry loop."""
    contact.geocode_status = GEOCODE_STATUS_PERMANENT
    contact.geocode_error = (error or "geocode_failed")[:500]
    contact.geocode_attempts = int(contact.geocode_attempts or 0) + 1
    contact.geocode_address_hash = address_fingerprint(contact.address, contact.province)


def apply_address_change(
    contact: Contact,
    *,
    new_address: Optional[str],
    new_province: Optional[str] = None,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
) -> bool:
    """
    Apply address/province (and optional client-provided coords) and update geocode queue state.

    Returns True if geocoding was enqueued (pending) and a background kick is useful.
    """
    addr = (new_address or "").strip() or None
    prov = (new_province if new_province is not None else contact.province)
    if isinstance(prov, str):
        prov = prov.strip() or None

    contact.address = addr
    if new_province is not None:
        contact.province = prov

    if not addr:
        clear_geocode(contact)
        return False

    # Client Photon pick (or known coords) — trust and skip queue.
    if latitude is not None and longitude is not None:
        try:
            lat_f = float(latitude)
            lng_f = float(longitude)
        except (TypeError, ValueError):
            lat_f = lng_f = None  # type: ignore[assignment]
        if lat_f is not None and lng_f is not None:
            contact.geocode_attempts = 0
            mark_geocode_success(contact, lat_f, lng_f, source="client")
            return False

    new_hash = address_fingerprint(addr, prov)
    old_hash = getattr(contact, "geocode_address_hash", None)
    has_coords = contact.latitude is not None and contact.longitude is not None
    status = getattr(contact, "geocode_status", None)

    # Same address fingerprint → do not re-queue (avoids autosave wiping in-flight geocode).
    if new_hash and new_hash == old_hash:
        if status == GEOCODE_STATUS_SUCCESS and has_coords:
            return False
        if status in (
            GEOCODE_STATUS_PENDING,
            GEOCODE_STATUS_RETRYABLE,
            GEOCODE_STATUS_PERMANENT,
            GEOCODE_STATUS_SUCCESS,
        ):
            return False

    contact.geocode_attempts = 0
    mark_geocode_pending(contact, clear_coords=True)
    return True


async def geocode_one_contact(contact: Contact) -> dict[str, Any]:
    """Run provider geocode and update contact fields (no commit)."""
    full = full_address_for_geocode(contact.address, contact.province)
    if not full:
        clear_geocode(contact)
        return {"id": str(contact.id), "success": False, "status": None, "message": "no_address"}

    try:
        result = await geocoding_service.geocode_address(full, return_full_response=True)
        coords = None
        if result and isinstance(result, dict) and result.get("coords"):
            coords = result["coords"]
        elif result and isinstance(result, (tuple, list)) and len(result) >= 2:
            coords = (result[0], result[1])

        if coords:
            lat, lng = float(coords[0]), float(coords[1])
            contact.geocode_attempts = int(contact.geocode_attempts or 0) + 1
            mark_geocode_success(contact, lat, lng)
            return {
                "id": str(contact.id),
                "success": True,
                "status": GEOCODE_STATUS_SUCCESS,
                "latitude": lat,
                "longitude": lng,
                "address": full,
            }

        mark_geocode_failure(
            contact,
            error=f"Indirizzo non trovato: {full}",
        )
        return {
            "id": str(contact.id),
            "success": False,
            "status": contact.geocode_status,
            "message": contact.geocode_error,
            "address": full,
        }
    except Exception as e:
        err = str(e) or type(e).__name__
        mark_geocode_failure(contact, error=err[:500])
        logger.warning("Geocode failed for contact %s: %s", contact.id, err)
        return {
            "id": str(contact.id),
            "success": False,
            "status": contact.geocode_status,
            "message": contact.geocode_error,
            "address": full,
        }


async def process_geocode_batch(
    db: AsyncSession,
    *,
    limit: int = BATCH_LIMIT_DEFAULT,
    contact_ids: Optional[list[UUID]] = None,
    only_statuses: Optional[tuple[str, ...]] = None,
) -> dict[str, Any]:
    """
    Process up to `limit` contacts needing geocode. Commits at the end.
    """
    statuses = only_statuses or (GEOCODE_STATUS_PENDING,)
    q = select(Contact).where(Contact.geocode_status.in_(statuses))
    if contact_ids:
        q = q.where(Contact.id.in_(contact_ids))
    else:
        # Prefer never-tried / fewer attempts first
        q = q.order_by(Contact.geocode_attempts.asc().nullsfirst(), Contact.updated_at.asc())
    q = q.limit(max(1, min(limit, 100)))

    result = await db.execute(q)
    contacts = list(result.scalars().all())
    results: list[dict[str, Any]] = []

    for idx, contact in enumerate(contacts):
        if idx > 0:
            await asyncio.sleep(random.uniform(0.15, 0.45))
        results.append(await geocode_one_contact(contact))

    await db.commit()
    ok = sum(1 for r in results if r.get("success"))
    return {
        "processed": len(results),
        "geocoded": ok,
        "failed": len(results) - ok,
        "results": results,
    }


async def backfill_pending_missing_coords(db: AsyncSession, *, limit: int = 500) -> int:
    """
    Mark contacts that have an address but no coordinates and no status as pending.
    Used once at startup / migration follow-up.
    """
    q = (
        select(Contact)
        .where(
            Contact.address.isnot(None),
            Contact.address != "",
            or_(Contact.latitude.is_(None), Contact.longitude.is_(None)),
            Contact.geocode_status.is_(None),
        )
        .limit(limit)
    )
    rows = (await db.execute(q)).scalars().all()
    for c in rows:
        mark_geocode_pending(c, clear_coords=True)
    if rows:
        await db.commit()
    return len(rows)


def request_geocode_kick() -> None:
    """Wake the background worker early (e.g. after import or list fetch)."""
    _kick_requested.set()


async def run_geocode_worker_once(*, limit: int = BATCH_LIMIT_DEFAULT) -> dict[str, Any]:
    """Single locked worker pass with its own DB session."""
    from app.database import AsyncSessionLocal

    if _worker_lock.locked():
        return {"skipped": True, "reason": "busy"}

    async with _worker_lock:
        async with AsyncSessionLocal() as db:
            try:
                return await process_geocode_batch(db, limit=limit)
            except Exception:
                await db.rollback()
                logger.exception("Geocode worker batch failed")
                return {"processed": 0, "geocoded": 0, "failed": 0, "error": True}


async def geocode_worker_loop(batch_size: int = 20) -> None:
    """Lifespan background loop: event-driven only.

    Runs on contact import / address change (request_geocode_kick), then sleeps
    indefinitely until the next kick — no timer, so it never polls the DB and
    never blocks Neon compute autosuspend between real activity.
    """
    from app.database import AsyncSessionLocal

    # One-shot backfill of legacy rows (address, no coords, no status) — runs once at startup.
    try:
        async with AsyncSessionLocal() as db:
            n = await backfill_pending_missing_coords(db, limit=2000)
            if n:
                logger.info("Geocode backfill: marked %s contacts as pending", n)
                _kick_requested.set()
    except Exception:
        logger.exception("Geocode backfill failed")

    while True:
        await _kick_requested.wait()
        _kick_requested.clear()
        try:
            summary = await run_geocode_worker_once(limit=batch_size)
            processed = int(summary.get("processed") or 0)
            if processed >= batch_size:
                # More work pending — go again immediately instead of waiting for the next kick.
                _kick_requested.set()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Geocode worker loop iteration failed")
