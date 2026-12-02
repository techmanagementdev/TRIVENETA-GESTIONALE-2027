"""
Backblaze B2 for political app: optional dedicated bucket and application key.

If B2_POLITICAL_BUCKET_NAME is set, meeting audio and political uploads use that bucket.
Otherwise the main app bucket (B2_BUCKET_NAME, same default as photo_upload) is used so
a single-bucket setup still works.

Set B2_POLITICAL_APPLICATION_KEY_ID + B2_POLITICAL_APPLICATION_KEY for a key scoped to
the political bucket. If unset, B2_APPLICATION_KEY_ID / B2_APPLICATION_KEY are used.
"""
import os
from pathlib import Path
from typing import Optional, Tuple

import boto3
from botocore.config import Config

# Standalone sync scripts import this module without going through main.py —
# ensure backend/.env is loaded so os.getenv sees B2_* keys.
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
except Exception:
    pass

from app.utils.photo_upload import (
    upload_to_backblaze,
    PRESIGN_EXPIRES_SECONDS,
    B2_ENDPOINT_URL,
    B2_BUCKET_NAME,
    B2_PUBLIC_URL,
    B2_USE_SIGNED_URLS,
)


def political_bucket_name() -> Optional[str]:
    """Dedicated political bucket from env only (unset = use main app bucket via effective_meeting_b2_bucket)."""
    b = (os.getenv("B2_POLITICAL_BUCKET_NAME") or "").strip()
    return b or None


def effective_meeting_b2_bucket() -> str:
    """
    Bucket for meeting audio and political uploads: B2_POLITICAL_BUCKET_NAME if set,
    otherwise the same bucket as the rest of the app (B2_BUCKET_NAME, with photo_upload default).
    """
    pb = political_bucket_name()
    if pb:
        return pb
    main = (os.getenv("B2_BUCKET_NAME") or "").strip()
    if main:
        return main
    return B2_BUCKET_NAME


def political_b2_endpoint() -> str:
    return os.getenv("B2_POLITICAL_ENDPOINT_URL") or os.getenv("B2_ENDPOINT_URL", B2_ENDPOINT_URL)


def political_b2_credentials() -> Tuple[str, str]:
    """
    Prefer dedicated political application key; otherwise use main B2 key (legacy / single-key setups).
    """
    pid = (os.getenv("B2_POLITICAL_APPLICATION_KEY_ID") or "").strip()
    pkey = (os.getenv("B2_POLITICAL_APPLICATION_KEY") or "").strip()
    if pid and pkey:
        return pid, pkey
    mid = (os.getenv("B2_APPLICATION_KEY_ID") or "").strip()
    mk = (os.getenv("B2_APPLICATION_KEY") or "").strip()
    if mid and mk:
        return mid, mk
    raise ValueError(
        "Configure B2_POLITICAL_APPLICATION_KEY_ID and B2_POLITICAL_APPLICATION_KEY for the political bucket, "
        "or set B2_APPLICATION_KEY_ID and B2_APPLICATION_KEY as fallback."
    )


def political_upload_kwargs() -> dict:
    """Keyword args for upload_to_backblaze() for political meeting documents."""
    kid, secret = political_b2_credentials()
    return {
        "bucket_name": effective_meeting_b2_bucket(),
        "public_url": _effective_meeting_public_url(),
        "use_signed_urls": _effective_meeting_use_signed_urls(),
        "aws_access_key_id": kid,
        "aws_secret_access_key": secret,
        "endpoint_url": political_b2_endpoint(),
    }


def _effective_meeting_public_url() -> str:
    return (os.getenv("B2_POLITICAL_PUBLIC_URL") or B2_PUBLIC_URL or "").strip()


def _effective_meeting_use_signed_urls() -> bool:
    if "B2_POLITICAL_USE_SIGNED_URLS" in os.environ:
        return os.getenv("B2_POLITICAL_USE_SIGNED_URLS", "true").lower() == "true"
    return B2_USE_SIGNED_URLS


def _political_public_url() -> str:
    return _effective_meeting_public_url()


def _political_use_signed() -> bool:
    return _effective_meeting_use_signed_urls()


def upload_political_meeting_recording(
    file_data: bytes, meeting_id: str, filename: str = "recording.webm"
) -> str:
    """
    Upload audio to B2 (political bucket if configured, else main B2_BUCKET_NAME).
    Returns DB value: b2:<object_key>
    """
    bucket = effective_meeting_b2_bucket()
    kid, secret = political_b2_credentials()
    key = upload_to_backblaze(
        file_data,
        filename,
        f"meetings/{meeting_id}",
        "audio/webm",
        bucket_name=bucket,
        public_url=_effective_meeting_public_url(),
        use_signed_urls=_effective_meeting_use_signed_urls(),
        return_key_only=True,
        aws_access_key_id=kid,
        aws_secret_access_key=secret,
        endpoint_url=political_b2_endpoint(),
    )
    if not key:
        raise RuntimeError("Political B2 upload returned no key")
    return f"b2:{key}"


def get_political_s3_client():
    key_id, key = political_b2_credentials()
    endpoint = political_b2_endpoint()
    region_match = None
    if "backblazeb2.com" in endpoint:
        parts = endpoint.replace("https://", "").replace("http://", "").split(".")
        if len(parts) >= 2 and parts[0] == "s3":
            region_match = parts[1]
    s3_config = Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
    kw = {
        "service_name": "s3",
        "endpoint_url": endpoint,
        "aws_access_key_id": key_id,
        "aws_secret_access_key": key,
        "config": s3_config,
    }
    if region_match:
        kw["region_name"] = region_match
    return boto3.client(**kw)


def presigned_get_political_object(object_key: str) -> str:
    bucket = effective_meeting_b2_bucket()
    client = get_political_s3_client()
    return client.generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket, "Key": object_key},
        ExpiresIn=int(PRESIGN_EXPIRES_SECONDS),
    )


def delete_political_object_key(object_key: str) -> None:
    bucket = effective_meeting_b2_bucket()
    client = get_political_s3_client()
    client.delete_object(Bucket=bucket, Key=object_key)


def audio_playback_url_from_stored(audio_file_path: Optional[str]) -> Optional[str]:
    """
    Build a fresh presigned GET URL for HTML5 audio (seeking works when B2 allows Range on the URL).
    """
    if not audio_file_path:
        return None
    if audio_file_path.startswith("b2:"):
        key = audio_file_path[3:].lstrip("/")
        if not key:
            return None
        try:
            return presigned_get_political_object(key)
        except Exception:
            return None
    if audio_file_path.startswith("http"):
        return audio_file_path
    return None
