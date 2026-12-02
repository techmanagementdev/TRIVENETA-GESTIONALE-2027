"""
Official Plaud Embedded API client (auth, file upload, transcription).

Docs: https://docs.plaud.ai/
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import socket
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_PARTNER_TOKEN_CACHE: Dict[str, Any] = {
    "access_token": None,
    "refresh_token": None,
    "expires_at": 0.0,
}


def plaud_embedded_configured() -> bool:
    return bool(
        (settings.PLAUD_CLIENT_ID or "").strip()
        and (settings.PLAUD_SECRET_KEY or "").strip()
        and (settings.PLAUD_API_KEY or "").strip()
    )


def plaud_transcription_preferred() -> bool:
    """Use Plaud as primary ASR when enabled and credentials are present."""
    if not plaud_embedded_configured():
        return False
    if not bool(settings.PLAUD_ENABLED):
        return False
    mode = (settings.PLAUD_TRANSCRIPTION_MODE or "auto").strip().lower()
    if mode in ("off", "disabled", "false", "0", "whisper"):
        return False
    # auto / on / plaud → prefer Plaud when credentials exist
    return True


def region_api_base() -> str:
    """
    Only US and JP are documented Plaud Embedded API regions
    (https://docs.plaud.ai/plaud-embedded/how-plaud-embedded-works) — there is
    no EU host. Default to US; use PLAUD_API_BASE to override explicitly.
    """
    explicit = (settings.PLAUD_API_BASE or "").strip().rstrip("/")
    if explicit:
        return explicit
    region = (settings.PLAUD_REGION or "us").strip().lower()
    if region in ("jp", "japan"):
        return "https://platform-jp.plaud.ai/developer/api"
    # us / usa (default) — "eu"/"europe" is not a real Plaud region; falls back to US
    return "https://platform-us.plaud.ai/developer/api"


async def check_api_host_reachable(timeout_sec: float = 3.0) -> Tuple[bool, Optional[str]]:
    """
    Resolve the configured Plaud API host's DNS so misconfigured regions/hosts
    (e.g. a stale PLAUD_REGION or typo'd PLAUD_API_BASE) surface immediately
    instead of failing deep inside a transcription request.
    Returns (reachable, error_message).
    """
    base = region_api_base()
    host = urlparse(base).hostname
    if not host:
        return False, f"Could not parse hostname from Plaud API base: {base}"
    try:
        loop = asyncio.get_running_loop()
        await asyncio.wait_for(loop.getaddrinfo(host, 443), timeout=timeout_sec)
        return True, None
    except asyncio.TimeoutError:
        return False, f"DNS resolution for {host} timed out after {timeout_sec}s"
    except socket.gaierror as e:
        return False, f"DNS resolution failed for {host}: {e}"


def _basic_auth_header() -> str:
    raw = f"{settings.PLAUD_CLIENT_ID.strip()}:{settings.PLAUD_SECRET_KEY.strip()}"
    return "Basic " + base64.b64encode(raw.encode("utf-8")).decode("ascii")


def _client_headers() -> Dict[str, str]:
    return {
        "X-Client-Id": settings.PLAUD_CLIENT_ID.strip(),
        "X-Client-Api-Key": settings.PLAUD_API_KEY.strip(),
        "Content-Type": "application/json",
    }


async def get_partner_access_token(force: bool = False) -> str:
    now = time.time()
    cached = _PARTNER_TOKEN_CACHE.get("access_token")
    expires_at = float(_PARTNER_TOKEN_CACHE.get("expires_at") or 0)
    if not force and cached and now < expires_at - 60:
        return str(cached)

    refresh = _PARTNER_TOKEN_CACHE.get("refresh_token")
    base = region_api_base()
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=15.0)) as client:
        if refresh and not force:
            try:
                r = await client.post(
                    f"{base}/oauth/partner/access-token/refresh",
                    headers={
                        "Authorization": _basic_auth_header(),
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    data={"refresh_token": refresh},
                )
                if r.status_code < 400:
                    data = r.json()
                    _store_partner_token(data)
                    return str(data["access_token"])
            except Exception as e:
                logger.warning("Plaud partner token refresh failed: %s", e)

        r = await client.post(
            f"{base}/oauth/partner/access-token",
            headers={
                "Authorization": _basic_auth_header(),
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        r.raise_for_status()
        data = r.json()
        _store_partner_token(data)
        return str(data["access_token"])


def _store_partner_token(data: Dict[str, Any]) -> None:
    _PARTNER_TOKEN_CACHE["access_token"] = data.get("access_token")
    if data.get("refresh_token"):
        _PARTNER_TOKEN_CACHE["refresh_token"] = data.get("refresh_token")
    expires_in = int(data.get("expires_in") or 3600)
    _PARTNER_TOKEN_CACHE["expires_at"] = time.time() + max(60, expires_in)


async def get_user_access_token(user_id: str, expires_in: int = 86400) -> str:
    partner = await get_partner_access_token()
    base = region_api_base()
    uid = (user_id or "osint-default-user").strip()
    if len(uid) < 6:
        uid = f"osint-{uid}".ljust(6, "0")
    if len(uid) > 120:
        uid = uid[:120]
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=15.0)) as client:
        r = await client.post(
            f"{base}/open/partner/users/access-token",
            headers={
                "Authorization": f"Bearer {partner}",
                "Content-Type": "application/json",
            },
            json={"user_id": uid, "expires_in": expires_in},
        )
        r.raise_for_status()
        data = r.json()
        return str(data["access_token"])


def _file_md5_hex(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_filetype(path: Path) -> str:
    ext = (path.suffix or "").lstrip(".").lower()
    if ext in ("mp3", "opus", "m4a", "wav"):
        # File upload API documents mp3/opus; complete-upload accepts filetype string.
        if ext == "wav":
            return "mp3"  # still upload bytes; Plaud accepts WAV via file_url when hosted
        return ext
    return "mp3"


async def upload_audio_file(local_path: Path, user_id: str) -> Tuple[str, str]:
    """
    Multipart upload to Plaud storage.
    Returns (download_url, file_id).
    """
    path = Path(local_path)
    if not path.is_file():
        raise FileNotFoundError(f"Audio file not found: {path}")

    filesize = path.stat().st_size
    filetype = _normalize_filetype(path)
    user_token = await get_user_access_token(user_id)
    base = region_api_base()

    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=20.0)) as client:
        gen = await client.post(
            f"{base}/open/partner/files/upload/generate-presigned-urls",
            headers={
                "Authorization": f"Bearer {user_token}",
                "Content-Type": "application/json",
            },
            json={"filesize": filesize, "filetype": filetype},
        )
        gen.raise_for_status()
        gen_data = gen.json()
        file_id = gen_data.get("FileId") or gen_data.get("file_id")
        upload_id = gen_data.get("UploadId") or gen_data.get("upload_id")
        chunk_size = int(gen_data.get("ChunkSize") or gen_data.get("chunk_size") or 5_242_880)
        parts = gen_data.get("Parts") or gen_data.get("parts") or []
        if not file_id or not upload_id or not parts:
            raise RuntimeError(f"Plaud generate-presigned-urls incomplete: {gen_data}")

        part_list: List[Dict[str, Any]] = []
        with path.open("rb") as f:
            for part in parts:
                part_number = int(part.get("PartNumber") or part.get("part_number") or 0)
                url = part.get("PresignedUrl") or part.get("presigned_url")
                if not url or part_number < 1:
                    raise RuntimeError(f"Invalid Plaud upload part: {part}")
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                put = await client.put(url, content=chunk)
                put.raise_for_status()
                etag = put.headers.get("ETag") or put.headers.get("etag")
                if not etag:
                    raise RuntimeError(f"Missing ETag for Plaud upload part {part_number}")
                part_list.append({"PartNumber": part_number, "ETag": etag})

        complete_body = {
            "file_id": file_id,
            "upload_id": upload_id,
            "part_list": part_list,
            "filetype": filetype,
            "file_md5": _file_md5_hex(path),
        }
        done = await client.post(
            f"{base}/open/partner/files/upload/complete-upload",
            headers={
                "Authorization": f"Bearer {user_token}",
                "Content-Type": "application/json",
            },
            json=complete_body,
        )
        done.raise_for_status()
        done_data = done.json()
        download_url = done_data.get("DownloadUrl") or done_data.get("download_url")
        if not download_url:
            raise RuntimeError(f"Plaud complete-upload missing DownloadUrl: {done_data}")
        return str(download_url), str(file_id)


async def submit_transcription(
    file_url: str,
    *,
    language: Optional[str] = None,
    diarization: bool = True,
    return_embedding: bool = True,
    model: Optional[str] = None,
) -> str:
    base = region_api_base()
    lang = (language or settings.PLAUD_TRANSCRIBE_LANGUAGE or "auto").strip() or "auto"
    body = {
        "file_url": file_url,
        "params": {
            "transcribe": {
                "language": lang,
                "model": (model or settings.PLAUD_TRANSCRIBE_MODEL or "plaud-fast-whisper").strip(),
            },
            "vad": {"decode_silence": bool(settings.PLAUD_DECODE_SILENCE)},
            "diarization": {
                "enabled": bool(diarization),
                "return_embedding": bool(return_embedding and diarization),
            },
        },
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0)) as client:
        r = await client.post(
            f"{base}/open/partner/ai/transcriptions/",
            headers=_client_headers(),
            json=body,
        )
        r.raise_for_status()
        data = r.json()
        tid = data.get("transcription_id")
        if not tid:
            raise RuntimeError(f"Plaud submit transcription missing id: {data}")
        return str(tid)


async def get_transcription(transcription_id: str) -> Dict[str, Any]:
    base = region_api_base()
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0)) as client:
        r = await client.get(
            f"{base}/open/partner/ai/transcriptions/{transcription_id}",
            headers=_client_headers(),
        )
        r.raise_for_status()
        return r.json()


async def poll_transcription(
    transcription_id: str,
    *,
    timeout_sec: Optional[int] = None,
    interval_sec: Optional[float] = None,
) -> Dict[str, Any]:
    timeout = int(timeout_sec if timeout_sec is not None else settings.PLAUD_POLL_TIMEOUT_SEC)
    interval = float(interval_sec if interval_sec is not None else settings.PLAUD_POLL_INTERVAL_SEC)
    deadline = time.time() + max(30, timeout)
    pending = {"PENDING", "RECEIVED", "STARTED", "PROGRESS"}
    last: Dict[str, Any] = {}
    while time.time() < deadline:
        last = await get_transcription(transcription_id)
        status = str(last.get("status") or "").upper()
        if status == "SUCCESS":
            return last
        if status in ("FAILURE", "REVOKED"):
            raise PlaudTranscriptionError(status=status, body=last)
        if status and status not in pending:
            logger.warning("Unexpected Plaud transcription status %s: %s", status, last)
        await _async_sleep(interval)
    raise TimeoutError(f"Plaud transcription timed out after {timeout}s: {transcription_id}")


class PlaudTranscriptionError(RuntimeError):
    """Plaud job ended in FAILURE/REVOKED — carries structured body for retries / UI."""

    def __init__(self, *, status: str, body: Dict[str, Any]) -> None:
        self.status = status
        self.body = body if isinstance(body, dict) else {}
        super().__init__(self.user_message())

    def _nested_error(self) -> str:
        data = self.body.get("data")
        if isinstance(data, dict):
            err = data.get("error") or data.get("message") or data.get("detail")
            if err:
                return str(err).strip()
        for key in ("error", "message", "detail"):
            if self.body.get(key):
                return str(self.body.get(key)).strip()
        return ""

    def user_message(self, *, italian: bool = True) -> str:
        err = self._nested_error()
        low = err.lower()
        if italian:
            if "diarization" in low:
                return (
                    "Trascrizione Plaud non riuscita: separazione parlanti "
                    "(diarizzazione) fallita."
                )
            if err:
                return f"Trascrizione Plaud non riuscita: {err}"
            return f"Trascrizione Plaud non riuscita (stato {self.status})."
        if err:
            return f"Plaud transcription failed: {err}"
        return f"Plaud transcription failed: status={self.status}"


def is_plaud_diarization_failure(exc: BaseException) -> bool:
    """True when Plaud failed specifically on speaker diarization (retryable without diarization)."""
    if isinstance(exc, PlaudTranscriptionError):
        blob = json.dumps(exc.body, ensure_ascii=False).lower()
        return "diarization" in blob or "speaker diarization" in blob
    msg = str(exc).lower()
    return "speaker diarization failed" in msg or (
        "diarization" in msg and "fail" in msg
    )


async def _async_sleep(seconds: float) -> None:
    import asyncio

    await asyncio.sleep(max(0.2, seconds))
