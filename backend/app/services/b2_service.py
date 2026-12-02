# Service for Backblaze B2 uploads
import os
import b2sdk.v1 as b2
from fastapi import UploadFile
from uuid import uuid4


B2_KEY_ID = os.getenv("B2_APPLICATION_KEY_ID")
B2_APP_KEY = os.getenv("B2_APPLICATION_KEY")
B2_BUCKET = os.getenv("B2_BUCKET_NAME")

b2_api = b2.B2Api()
b2_api.authorize_account("production", B2_KEY_ID, B2_APP_KEY)
bucket = b2_api.get_bucket_by_name(B2_BUCKET)

def upload_file_to_b2(file: UploadFile, prefix: str = "") -> str:
    ext = os.path.splitext(file.filename)[1]
    file_id = f"{prefix}{uuid4()}{ext}"
    file_content = file.file.read()
    bucket.upload_bytes(file_content, file_id)
    return bucket.get_download_url(file_id)
