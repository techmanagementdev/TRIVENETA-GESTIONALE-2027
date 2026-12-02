"""
Document upload utility for Backblaze B2 storage (political app bucket).
Meeting attachments use B2_POLITICAL_BUCKET_NAME, separate from real-estate B2_BUCKET_NAME.
"""
import os
from typing import Optional, List, Tuple
from urllib.parse import urlparse, unquote

from app.utils.photo_upload import upload_to_backblaze
from app.utils.photo_upload import (
    B2_BUCKET_NAME,
    B2_ENDPOINT_URL,
    B2_USE_SIGNED_URLS,
    B2_PUBLIC_URL,
    B2_APPLICATION_KEY_ID,
    B2_APPLICATION_KEY,
    PRESIGN_EXPIRES_SECONDS,
    inline_content_disposition_header,
)
from app.utils.political_b2_storage import (
    political_upload_kwargs,
    political_bucket_name,
    get_political_s3_client,
    political_b2_credentials,
    political_b2_endpoint,
)

import boto3
from botocore.config import Config


def extract_bucket_and_key_from_b2_url(file_path: str) -> Tuple[str, str]:
    """Parse virtual-hosted or path-style Backblaze B2 object URL into (bucket, key)."""
    p = urlparse(file_path)
    host = p.netloc
    raw_path = unquote(p.path.lstrip("/"))
    if ".s3." in host and "backblazeb2.com" in host:
        bucket = host.split(".s3.")[0]
        return bucket, raw_path
    if "backblazeb2.com" in host and "/" in raw_path:
        parts = raw_path.split("/", 1)
        return parts[0], parts[1]
    raise ValueError(f"Could not parse B2 URL for delete: {file_path[:120]}")


def fresh_presigned_meeting_document_url(stored_url: str, file_name: str) -> str:
    """
    Build a new presigned GET URL for in-browser preview (inline Content-Disposition).
    Stored URLs expire; parsing bucket/key from the host/path avoids relying on old query params.
    """
    if not stored_url or not stored_url.startswith("http"):
        return stored_url
    try:
        bucket, key = extract_bucket_and_key_from_b2_url(stored_url)
    except ValueError:
        return stored_url
    display_name = (file_name or "").strip() or os.path.basename(key)
    pb = political_bucket_name()
    if pb and bucket == pb:
        try:
            political_b2_credentials()
            s3_client = get_political_s3_client()
        except ValueError:
            return stored_url
    else:
        if not B2_APPLICATION_KEY_ID or not B2_APPLICATION_KEY:
            return stored_url
        region_match = None
        if "backblazeb2.com" in B2_ENDPOINT_URL:
            parts = B2_ENDPOINT_URL.replace("https://", "").replace("http://", "").split(".")
            if len(parts) >= 2 and parts[0] == "s3":
                region_match = parts[1]
        s3_config = Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
        client_kwargs = {
            "service_name": "s3",
            "endpoint_url": B2_ENDPOINT_URL,
            "aws_access_key_id": B2_APPLICATION_KEY_ID,
            "aws_secret_access_key": B2_APPLICATION_KEY,
            "config": s3_config,
        }
        if region_match:
            client_kwargs["region_name"] = region_match
        s3_client = boto3.client(**client_kwargs)
    try:
        return s3_client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": bucket,
                "Key": key,
                "ResponseContentDisposition": inline_content_disposition_header(display_name),
            },
            ExpiresIn=int(PRESIGN_EXPIRES_SECONDS),
        )
    except Exception:
        return stored_url


def upload_document_to_backblaze(file_data: bytes, filename: str, meeting_id: str, content_type: str = "application/octet-stream") -> Optional[str]:
    """
    Upload document to the political B2 bucket and return URL (public or signed).
    Documents are stored in: meetings/{meeting_id}/...
    """
    safe_filename = os.path.basename(filename).replace(" ", "_")
    kw = political_upload_kwargs()
    return upload_to_backblaze(
        file_data,
        safe_filename,
        f"meetings/{meeting_id}",
        content_type,
        prefer_inline_content_disposition=True,
        **kw,
    )

def list_documents_from_backblaze(meeting_id: str) -> List[dict]:
    """
    List all documents from Backblaze B2 for a given meeting ID (political bucket if configured).
    """
    bucket_name = political_bucket_name() or B2_BUCKET_NAME
    if political_bucket_name():
        political_b2_credentials()
        s3_client = get_political_s3_client()
        use_signed = os.getenv("B2_POLITICAL_USE_SIGNED_URLS", "true").lower() == "true"
        public_base = os.getenv("B2_POLITICAL_PUBLIC_URL", B2_PUBLIC_URL)
        endpoint_for_urls = political_b2_endpoint()
    else:
        if not B2_APPLICATION_KEY_ID or not B2_APPLICATION_KEY:
            raise ValueError("B2_APPLICATION_KEY_ID and B2_APPLICATION_KEY must be set")
        use_signed = bool(B2_USE_SIGNED_URLS)
        public_base = B2_PUBLIC_URL
        endpoint_for_urls = B2_ENDPOINT_URL
        region_match = None
        if "backblazeb2.com" in B2_ENDPOINT_URL:
            parts = B2_ENDPOINT_URL.replace("https://", "").replace("http://", "").split(".")
            if len(parts) >= 2 and parts[0] == "s3":
                region_match = parts[1]
        s3_config = Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
        client_kwargs = {
            "service_name": "s3",
            "endpoint_url": B2_ENDPOINT_URL,
            "aws_access_key_id": B2_APPLICATION_KEY_ID,
            "aws_secret_access_key": B2_APPLICATION_KEY,
            "config": s3_config,
        }
        if region_match:
            client_kwargs["region_name"] = region_match
        s3_client = boto3.client(**client_kwargs)

    folder_prefix = f"meetings/{meeting_id}/"
    documents = []

    try:

        # List objects with prefix
        response = s3_client.list_objects_v2(
            Bucket=bucket_name,
            Prefix=folder_prefix
        )
        
        if 'Contents' in response:
            for obj in response['Contents']:
                key = obj['Key']
                # Generate URL
                if use_signed:
                    signed_url = s3_client.generate_presigned_url(
                        'get_object',
                        Params={
                            'Bucket': bucket_name,
                            'Key': key,
                            'ResponseContentDisposition': inline_content_disposition_header(
                                os.path.basename(key)
                            ),
                        },
                        ExpiresIn=31536000  # 1 year
                    )
                    url = signed_url
                else:
                    if public_base:
                        url = f"{public_base.rstrip('/')}/{key}"
                    else:
                        url = f"{endpoint_for_urls}/{bucket_name}/{key}"
                
                documents.append({
                    "url": url,
                    "filename": os.path.basename(key),
                    "size": obj['Size'],
                    "upload_timestamp": int(obj['LastModified'].timestamp())
                })
        
        # Sort by upload timestamp (newest first)
        documents.sort(key=lambda x: x.get("upload_timestamp", 0), reverse=True)
        return documents
    except Exception as e:
        print(f"Error listing documents from Backblaze: {str(e)}")
        raise

def delete_document_from_backblaze(file_path: str) -> bool:
    """
    Delete a document from Backblaze B2 (bucket derived from URL host/path).
    Uses political application key when the URL targets B2_POLITICAL_BUCKET_NAME.
    """
    if not file_path.startswith("http"):
        return False

    try:
        bucket, key = extract_bucket_and_key_from_b2_url(file_path)
        pb = political_bucket_name()
        if pb and bucket == pb:
            political_b2_credentials()
            s3_client = get_political_s3_client()
        else:
            if not B2_APPLICATION_KEY_ID or not B2_APPLICATION_KEY:
                raise ValueError("B2_APPLICATION_KEY_ID and B2_APPLICATION_KEY must be set")
            region_match = None
            if "backblazeb2.com" in B2_ENDPOINT_URL:
                parts = B2_ENDPOINT_URL.replace("https://", "").replace("http://", "").split(".")
                if len(parts) >= 2 and parts[0] == "s3":
                    region_match = parts[1]
            s3_config = Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
            client_kwargs = {
                "service_name": "s3",
                "endpoint_url": B2_ENDPOINT_URL,
                "aws_access_key_id": B2_APPLICATION_KEY_ID,
                "aws_secret_access_key": B2_APPLICATION_KEY,
                "config": s3_config,
            }
            if region_match:
                client_kwargs["region_name"] = region_match
            s3_client = boto3.client(**client_kwargs)

        s3_client.delete_object(Bucket=bucket, Key=key)
        return True
    except Exception as e:
        print(f"Error deleting document from Backblaze: {str(e)}")
        raise