"""
Photo upload utility for Backblaze B2 storage with compression
Based on billquantai feedback server implementation
"""
import os
import io
import uuid
from typing import Optional, List, Tuple
from urllib.parse import urlparse, urlunparse
from datetime import datetime, timedelta
from PIL import Image
import boto3
from botocore.exceptions import ClientError
from botocore.config import Config
from app.core.config import settings

# Try to import b2sdk for native B2 uploads (more reliable than boto3)
try:
    from b2sdk.v2 import InMemoryAccountInfo, B2Api
    B2SDK_AVAILABLE = True
except ImportError:
    B2SDK_AVAILABLE = False
    print("Warning: b2sdk not available, using boto3. Install with: pip install b2sdk")

# Backblaze B2 configuration from environment
B2_APPLICATION_KEY_ID = os.getenv("B2_APPLICATION_KEY_ID")
B2_APPLICATION_KEY = os.getenv("B2_APPLICATION_KEY")
B2_BUCKET_NAME = os.getenv("B2_BUCKET_NAME", "edilmanager-properties")
B2_ENDPOINT_URL = os.getenv("B2_ENDPOINT_URL", "https://s3.eu-central-003.backblazeb2.com")
B2_USE_SIGNED_URLS = os.getenv("B2_USE_SIGNED_URLS", "true").lower() == "true"
B2_PUBLIC_URL = os.getenv("B2_PUBLIC_URL", "")

# Presigned URL expiry (Backblaze and AWS S3 V4 signatures typically allow up to 7 days)
try:
    _presign_env = int(os.getenv("B2_PRESIGN_EXPIRES_SECONDS", "604800"))  # 7 days default
except ValueError:
    _presign_env = 604800
MAX_PRESIGN_SECONDS = 604800
PRESIGN_EXPIRES_SECONDS = max(60, min(_presign_env, MAX_PRESIGN_SECONDS))


def inline_content_disposition_header(original_filename: str) -> str:
    """RFC 6266-style header value so browsers open PDF/images in-tab instead of forcing download."""
    base = os.path.basename(original_filename or "").strip() or "document"
    safe = "".join(
        c if 32 <= ord(c) < 127 and c not in '\\"' else "_"
        for c in base
    )
    if not safe:
        safe = "document"
    return f'inline; filename="{safe}"'


# Image compression settings
MAX_WIDTH = 1920
MAX_HEIGHT = 1920
QUALITY = 85
MAX_FILE_SIZE_MB = 2

def resize_and_compress_image(image_data: bytes, max_width: int = MAX_WIDTH, max_height: int = MAX_HEIGHT, quality: int = QUALITY) -> bytes:
    """
    Resize and compress an image to reduce bandwidth.
    Supports JPEG, PNG, WEBP, and other common formats.
    """
    try:
        # Open image from bytes
        img = Image.open(io.BytesIO(image_data))
        
        # Convert RGBA to RGB if necessary (for JPEG)
        if img.mode in ('RGBA', 'LA', 'P'):
            # Create a white background
            background = Image.new('RGB', img.size, (255, 255, 255))
            if img.mode == 'P':
                img = img.convert('RGBA')
            background.paste(img, mask=img.split()[-1] if img.mode in ('RGBA', 'LA') else None)
            img = background
        elif img.mode != 'RGB':
            img = img.convert('RGB')
        
        # Calculate new dimensions while maintaining aspect ratio
        original_width, original_height = img.size
        ratio = min(max_width / original_width, max_height / original_height)
        
        if ratio < 1:
            # Only resize if image is larger than max dimensions
            new_width = int(original_width * ratio)
            new_height = int(original_height * ratio)
            img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)
        
        # Compress and save to bytes
        output = io.BytesIO()
        img.save(output, format='JPEG', quality=quality, optimize=True)
        output.seek(0)
        
        return output.read()
    except Exception as e:
        print(f"Error processing image: {str(e)}")
        # Return original if processing fails
        return image_data

def upload_to_backblaze(
    file_data: bytes,
    filename: str,
    folder_path: str = "properties",
    content_type: str = "image/jpeg",
    *,
    bucket_name: Optional[str] = None,
    public_url: Optional[str] = None,
    use_signed_urls: Optional[bool] = None,
    return_key_only: bool = False,
    aws_access_key_id: Optional[str] = None,
    aws_secret_access_key: Optional[str] = None,
    endpoint_url: Optional[str] = None,
    prefer_inline_content_disposition: bool = False,
) -> Optional[str]:
    """
    Upload file to Backblaze B2 storage and return URL (public or signed), or object key if return_key_only=True.
    Supports both public and private buckets.
    Optional bucket_name / public_url / use_signed_urls override env (for political vs real-estate buckets).
    Optional aws_access_key_id / aws_secret_access_key / endpoint_url for a separate B2 application key.
    """
    # Read environment variables dynamically to ensure they're loaded from .env
    # This handles cases where the module was imported before load_dotenv() was called
    if aws_access_key_id is not None and aws_secret_access_key is not None:
        b2_key_id = aws_access_key_id
        b2_key = aws_secret_access_key
    else:
        b2_key_id = os.getenv("B2_APPLICATION_KEY_ID") or B2_APPLICATION_KEY_ID
        b2_key = os.getenv("B2_APPLICATION_KEY") or B2_APPLICATION_KEY
    b2_bucket = bucket_name or os.getenv("B2_BUCKET_NAME", B2_BUCKET_NAME) or "edilmanager-properties"
    b2_endpoint = (
        endpoint_url
        or os.getenv("B2_ENDPOINT_URL", B2_ENDPOINT_URL)
        or "https://s3.eu-central-003.backblazeb2.com"
    )
    if use_signed_urls is not None:
        b2_use_signed = use_signed_urls
    else:
        b2_use_signed = os.getenv("B2_USE_SIGNED_URLS", str(B2_USE_SIGNED_URLS)).lower() == "true"
    if public_url is not None:
        b2_public_url = public_url
    else:
        b2_public_url = os.getenv("B2_PUBLIC_URL", B2_PUBLIC_URL) or ""
    
    if not b2_key_id or not b2_key:
        raise ValueError("B2_APPLICATION_KEY_ID and B2_APPLICATION_KEY must be set")
    
    if not b2_bucket:
        raise ValueError("B2_BUCKET_NAME must be set")
    
    if not b2_endpoint:
        raise ValueError("B2_ENDPOINT_URL must be set")
    
    # Generate unique filename with timestamp
    timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    unique_filename = f"{folder_path}/{timestamp}_{uuid.uuid4().hex[:8]}_{filename}"
    
    # For signed URLs, always use boto3 (S3-compatible presigned URLs work in browsers)
    # B2 SDK's native URLs require auth headers and don't work in browsers
    # Only use B2 SDK for uploads if we don't need signed URLs (public bucket)
    if B2SDK_AVAILABLE and not b2_use_signed:
        try:
            info = InMemoryAccountInfo()
            b2_api = B2Api(info)
            b2_api.authorize_account("production", b2_key_id, b2_key)
            
            bucket = b2_api.get_bucket_by_name(b2_bucket)
            
            # Upload file using native B2 SDK (only for public buckets)
            bucket.upload_bytes(
                file_data,
                unique_filename,
                content_type=content_type,
                file_info={"original_filename": filename}
            )
            
            if return_key_only:
                return unique_filename
            # Public bucket - construct public URL
            if b2_public_url:
                return f"{b2_public_url.rstrip('/')}/{unique_filename}"
            else:
                return f"{b2_endpoint}/{b2_bucket}/{unique_filename}"
        except Exception as e:
            print(f"B2 SDK upload failed: {str(e)}, falling back to boto3...")
    
    # Fallback to boto3 (S3-compatible API)
    try:
        # Extract region from endpoint URL
        region_match = None
        if 'backblazeb2.com' in b2_endpoint:
            parts = b2_endpoint.replace('https://', '').replace('http://', '').split('.')
            if len(parts) >= 2 and parts[0] == 's3':
                region_match = parts[1]
        
        # Configure boto3 for Backblaze B2
        # Use virtual-hosted-style for consistency (bucket.s3.region.backblazeb2.com)
        # This matches the format used for presigned URLs
        s3_config = Config(
            signature_version='s3v4',
            s3={'addressing_style': 'virtual'}
        )
        
        client_kwargs = {
            'service_name': 's3',
            'endpoint_url': b2_endpoint,
            'aws_access_key_id': b2_key_id,
            'aws_secret_access_key': b2_key,
            'config': s3_config
        }
        
        if region_match:
            client_kwargs['region_name'] = region_match
        
        s3_client = boto3.client(**client_kwargs)
        
        # Upload to B2
        # Note: For Backblaze B2, we don't set ACL here
        # Bucket-level ACL (private/public-read) is set in Backblaze dashboard
        # Presigned URLs work with private buckets when Application Key has proper permissions
        put_kw = {
            "Bucket": b2_bucket,
            "Key": unique_filename,
            "Body": file_data,
            "ContentType": content_type,
            "CacheControl": "max-age=31536000",
        }
        if prefer_inline_content_disposition:
            put_kw["ContentDisposition"] = inline_content_disposition_header(filename)
        s3_client.put_object(**put_kw)
        
        if return_key_only:
            return unique_filename
        
        if b2_use_signed:
            # Generate presigned URL for private bucket access
            # Keep it simple - Backblaze B2 works better without ResponseContentType
            expiration = PRESIGN_EXPIRES_SECONDS
            presign_params = {
                "Bucket": b2_bucket,
                "Key": unique_filename,
            }
            if prefer_inline_content_disposition:
                presign_params["ResponseContentDisposition"] = inline_content_disposition_header(filename)
            signed_url = s3_client.generate_presigned_url(
                'get_object',
                Params=presign_params,
                ExpiresIn=int(expiration)
            )
            
            # With virtual-hosted-style addressing, boto3 generates URLs in format:
            # bucket.s3.region.backblazeb2.com/key
            # No conversion needed - return as-is
            return signed_url
        else:
            # Use public URL
            if b2_public_url:
                return f"{b2_public_url.rstrip('/')}/{unique_filename}"
            else:
                return f"{b2_endpoint}/{b2_bucket}/{unique_filename}"
    except ClientError as e:
        error_code = e.response.get('Error', {}).get('Code', 'Unknown')
        error_message = e.response.get('Error', {}).get('Message', str(e))
        print(f"Error uploading to Backblaze ({error_code}): {error_message}")
        raise
    except Exception as e:
        print(f"Unexpected error uploading to Backblaze: {str(e)}")
        raise
    
    raise Exception("Failed to upload file to Backblaze B2")

def process_and_upload_photo(file_data: bytes, original_filename: str, property_id: str) -> Optional[str]:
    """
    Process (resize/compress) and upload a photo to Backblaze B2.
    Returns the public URL of the uploaded photo.
    Photos are stored in: properties/{property_id}/...
    """
    try:
        # Check file size
        file_size_mb = len(file_data) / (1024 * 1024)
        if file_size_mb > MAX_FILE_SIZE_MB:
            print(f"Warning: File size {file_size_mb:.2f}MB exceeds {MAX_FILE_SIZE_MB}MB, compressing...")
        
        # Resize and compress
        processed_data = resize_and_compress_image(file_data)
        
        # Extract file extension
        ext = os.path.splitext(original_filename)[1].lower() or '.jpg'
        filename = f"photo{ext}" if not original_filename else original_filename
        
        # Upload to Backblaze in property-specific folder
        folder_path = f"properties/{property_id}"
        url = upload_to_backblaze(processed_data, filename, folder_path, "image/jpeg")
        
        return url
    except Exception as e:
        print(f"Error processing and uploading photo: {str(e)}")
        raise

def list_photos_from_backblaze(property_id: str) -> List[dict]:
    """
    List all photos from Backblaze B2 for a given property ID.
    Returns a list of photo objects with URL and metadata.
    Used by billquantai site planner to prefetch photos.
    """
    if not B2_APPLICATION_KEY_ID or not B2_APPLICATION_KEY:
        raise ValueError("B2_APPLICATION_KEY_ID and B2_APPLICATION_KEY must be set")
    
    if not B2_BUCKET_NAME:
        raise ValueError("B2_BUCKET_NAME must be set")
    
    folder_prefix = f"properties/{property_id}/"
    photos = []
    
    # Try using native B2 SDK first
    if B2SDK_AVAILABLE:
        try:
            info = InMemoryAccountInfo()
            b2_api = B2Api(info)
            b2_api.authorize_account("production", B2_APPLICATION_KEY_ID, B2_APPLICATION_KEY)
            
            bucket = b2_api.get_bucket_by_name(B2_BUCKET_NAME)
            
            # Collect file info first
            file_keys = []
            for file_info, _ in bucket.ls(folder_prefix, latest_only=True):
                if file_info.file_name.endswith(('.jpg', '.jpeg', '.png', '.webp')):
                    file_keys.append({
                        "key": file_info.file_name,
                        "filename": os.path.basename(file_info.file_name),
                        "size": file_info.size,
                        "upload_timestamp": file_info.upload_timestamp
                    })
            
            # Generate URLs using boto3 (S3-compatible presigned URLs work in browsers)
            # B2 SDK's native URLs require auth headers and don't work in browsers
            if file_keys:
                region_match = None
                if 'backblazeb2.com' in B2_ENDPOINT_URL:
                    parts = B2_ENDPOINT_URL.replace('https://', '').replace('http://', '').split('.')
                    if len(parts) >= 2 and parts[0] == 's3':
                        region_match = parts[1]
                
                s3_config = Config(
                    signature_version='s3v4',
                    s3={'addressing_style': 'virtual'}
                )
                
                client_kwargs = {
                    'service_name': 's3',
                    'endpoint_url': B2_ENDPOINT_URL,
                    'aws_access_key_id': B2_APPLICATION_KEY_ID,
                    'aws_secret_access_key': B2_APPLICATION_KEY,
                    'config': s3_config
                }
                
                if region_match:
                    client_kwargs['region_name'] = region_match
                
                s3_client = boto3.client(**client_kwargs)
                
                # Generate presigned URLs for each file
                for file_data in file_keys:
                    if B2_USE_SIGNED_URLS:
                        signed_url = s3_client.generate_presigned_url(
                            'get_object',
                            Params={'Bucket': B2_BUCKET_NAME, 'Key': file_data['key']},
                            ExpiresIn=PRESIGN_EXPIRES_SECONDS
                        )
                        url = signed_url
                    else:
                        if B2_PUBLIC_URL:
                            url = f"{B2_PUBLIC_URL.rstrip('/')}/{file_data['key']}"
                        else:
                            url = f"{B2_ENDPOINT_URL}/{B2_BUCKET_NAME}/{file_data['key']}"
                    
                    photos.append({
                        "url": url,
                        "filename": file_data['filename'],
                        "size": file_data['size'],
                        "upload_timestamp": file_data['upload_timestamp']
                    })
            
            # Sort by upload timestamp (newest first)
            photos.sort(key=lambda x: x.get("upload_timestamp", 0), reverse=True)
            return photos
        except Exception as e:
            print(f"B2 SDK list failed: {str(e)}, falling back to boto3...")
    
    # Fallback to boto3
    try:
        region_match = None
        if 'backblazeb2.com' in B2_ENDPOINT_URL:
            parts = B2_ENDPOINT_URL.replace('https://', '').replace('http://', '').split('.')
            if len(parts) >= 2 and parts[0] == 's3':
                region_match = parts[1]
        
                s3_config = Config(
                    signature_version='s3v4',
                    s3={'addressing_style': 'virtual'}  # Use virtual-hosted-style for consistency
                )
        
        client_kwargs = {
            'service_name': 's3',
            'endpoint_url': B2_ENDPOINT_URL,
            'aws_access_key_id': B2_APPLICATION_KEY_ID,
            'aws_secret_access_key': B2_APPLICATION_KEY,
            'config': s3_config
        }
        
        if region_match:
            client_kwargs['region_name'] = region_match
        
        s3_client = boto3.client(**client_kwargs)
        
        # List objects with prefix
        response = s3_client.list_objects_v2(
            Bucket=B2_BUCKET_NAME,
            Prefix=folder_prefix
        )
        
        if 'Contents' in response:
            for obj in response['Contents']:
                key = obj['Key']
                if key.lower().endswith(('.jpg', '.jpeg', '.png', '.webp')):
                    # Generate URL
                    if B2_USE_SIGNED_URLS:
                        signed_url = s3_client.generate_presigned_url(
                            'get_object',
                            Params={
                                'Bucket': B2_BUCKET_NAME, 
                                'Key': key
                            },
                            ExpiresIn=PRESIGN_EXPIRES_SECONDS
                        )
                        # With virtual-hosted-style addressing, boto3 generates URLs in correct format
                        # No conversion needed - return as-is
                        url = signed_url
                    else:
                        if B2_PUBLIC_URL:
                            url = f"{B2_PUBLIC_URL.rstrip('/')}/{key}"
                        else:
                            url = f"{B2_ENDPOINT_URL}/{B2_BUCKET_NAME}/{key}"
                    
                    photos.append({
                        "url": url,
                        "filename": os.path.basename(key),
                        "size": obj['Size'],
                        "upload_timestamp": int(obj['LastModified'].timestamp())
                    })
        
        # Sort by upload timestamp (newest first)
        photos.sort(key=lambda x: x.get("upload_timestamp", 0), reverse=True)
        return photos
    except Exception as e:
        print(f"Error listing photos from Backblaze: {str(e)}")
        raise

def generate_signed_url_for_photo(backblaze_url: str) -> Optional[str]:
    """
    Generate a fresh signed URL for an existing Backblaze photo.
    Extracts the key from the stored URL and generates a new signed URL.
    This is useful when stored URLs expire or have CORS issues.
    """
    if not backblaze_url or not backblaze_url.strip():
        return None
    
    # Extract the key from the URL
    # URLs can be in formats:
    # - https://bucket.s3.region.backblazeb2.com/key (S3-compatible virtual-hosted)
    # - https://s3.region.backblazeb2.com/bucket/key (S3-compatible path-style)
    # - https://f003.backblazeb2.com/file/bucket-name/key (Native B2 format)
    # - https://public-url.com/key (Public URL)
    key = None
    
    try:
        from urllib.parse import urlparse, unquote
        parsed = urlparse(backblaze_url)
        
        # Extract key from path
        path = parsed.path.lstrip('/')
        
        # Handle native B2 URL format: f003.backblazeb2.com/file/bucket-name/key
        # Check for native B2 download URLs (f###.backblazeb2.com/file/...)
        import re
        if re.match(r'^f\d+\.backblazeb2\.com$', parsed.netloc) and path.startswith('file/'):
            # Native B2 format: /file/bucket-name/key
            path_parts = path.split('/', 2)  # ['file', 'bucket-name', 'key']
            if len(path_parts) >= 3 and path_parts[0] == 'file':
                # Extract key (everything after /file/bucket-name/)
                key = '/'.join(path_parts[2:])  # Join remaining parts in case key has slashes
        # If it's a bucket-in-subdomain format: bucket.s3.region.backblazeb2.com/key
        elif parsed.netloc.startswith(f"{B2_BUCKET_NAME}."):
            key = path
        # If it's a path-style format: s3.region.backblazeb2.com/bucket/key
        elif path.startswith(f"{B2_BUCKET_NAME}/"):
            key = path[len(f"{B2_BUCKET_NAME}/"):]
        # If it's a public URL format: public-url.com/key
        elif B2_PUBLIC_URL and backblaze_url.startswith(B2_PUBLIC_URL):
            key = path
        else:
            # Try to extract key from path (fallback)
            key = path.split('/', 1)[-1] if '/' in path else path
        
        if not key:
            return backblaze_url  # Return original if we can't extract key
        
        # Decode any percent-encoding in the key (e.g., %20 for spaces)
        # Presigned URLs are generated for raw keys, not URL-encoded keys
        key = unquote(key)
        
        # Generate fresh signed URL
        if B2_USE_SIGNED_URLS:
            # Use boto3 to generate presigned URL
            try:
                region_match = None
                if 'backblazeb2.com' in B2_ENDPOINT_URL:
                    parts = B2_ENDPOINT_URL.replace('https://', '').replace('http://', '').split('.')
                    if len(parts) >= 2 and parts[0] == 's3':
                        region_match = parts[1]
                
                s3_config = Config(
                    signature_version='s3v4',
                    s3={'addressing_style': 'virtual'}  # Use virtual-hosted-style for presigned URLs
                )
                
                client_kwargs = {
                    'service_name': 's3',
                    'endpoint_url': B2_ENDPOINT_URL,
                    'aws_access_key_id': B2_APPLICATION_KEY_ID,
                    'aws_secret_access_key': B2_APPLICATION_KEY,
                    'config': s3_config
                }
                
                if region_match:
                    client_kwargs['region_name'] = region_match
                
                s3_client = boto3.client(**client_kwargs)
                
                # Generate presigned URL
                # Backblaze B2 doesn't always handle ResponseContentType well in presigned URLs
                # Keep it simple - just bucket and key
                expiration = PRESIGN_EXPIRES_SECONDS
                signed_url = s3_client.generate_presigned_url(
                    'get_object',
                    Params={
                        'Bucket': B2_BUCKET_NAME, 
                        'Key': key
                    },
                    ExpiresIn=int(expiration)
                )
                
                # With virtual-hosted-style addressing, boto3 should generate the correct URL format
                # Just return it as-is - no conversion needed
                # The URL should already be in format: bucket.s3.region.backblazeb2.com/key
                return signed_url
            except Exception as e:
                print(f"Error generating signed URL: {str(e)}")
                return backblaze_url  # Return original on error
        else:
            # Public bucket - return public URL
            if B2_PUBLIC_URL:
                return f"{B2_PUBLIC_URL.rstrip('/')}/{key}"
            else:
                return f"{B2_ENDPOINT_URL}/{B2_BUCKET_NAME}/{key}"
    except Exception as e:
        print(f"Error processing URL for signed URL generation: {str(e)}")
        return backblaze_url  # Return original on error
    
    return backblaze_url
