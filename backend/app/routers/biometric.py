"""
Biometric/WebAuthn authentication router
Simplified implementation for anonymous biometric authentication
"""

from fastapi import APIRouter, Depends, HTTPException, status, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete, func
from sqlalchemy.exc import IntegrityError
from pydantic import BaseModel
from typing import Optional
from uuid import UUID, uuid4
from datetime import datetime, timedelta, timezone
import secrets
import base64
import json
import logging

from app.database import get_db
from app.models.user import User
from app.models.webauthn import WebAuthnCredential, WebAuthnChallenge
from app.core.security import create_access_token
from app.core.config import settings
import os
from urllib.parse import urlparse

from app.core.security import verify_token

router = APIRouter()

_logger = logging.getLogger(__name__)

# WebAuthn configuration - configurable via environment/settings for production
# RP NAME is static; RP ID will be derived dynamically from request/credential origin.
RP_NAME = settings.WEBAUTHN_RP_NAME

def extract_hostname_from_origin(origin: str) -> str:
    """Extract hostname (RP ID) from an origin URL string."""
    try:
        parsed = urlparse(origin)
        host = parsed.netloc or parsed.path
        # Strip port if present
        host = host.split(":")[0]
        return host
    except Exception:
        # Fallback: strip scheme and path crudely
        cleaned = origin.replace("https://", "").replace("http://", "")
        cleaned = cleaned.split("/")[0]
        cleaned = cleaned.split(":")[0]
        return cleaned

def get_origin_from_credential(credential: dict) -> Optional[str]:
    """Extract origin from credential's clientDataJSON"""
    try:
        if 'response' in credential and 'clientDataJSON' in credential['response']:
            # clientDataJSON is base64url encoded string
            client_data_json_str = credential['response']['clientDataJSON']
            # Python's urlsafe_b64decode can handle missing padding, but add it to be safe
            # Calculate padding needed
            missing_padding = len(client_data_json_str) % 4
            if missing_padding:
                client_data_json_str += '=' * (4 - missing_padding)
            # Decode base64url to bytes
            client_data_json_bytes = base64.urlsafe_b64decode(client_data_json_str)
            # Parse JSON
            client_data = json.loads(client_data_json_bytes.decode('utf-8'))
            return client_data.get('origin')
    except Exception as e:
        # Log error for debugging but don't fail yet
        import traceback
        print(f"Error extracting origin: {e}\n{traceback.format_exc()}")
    return None

def validate_origin(origin: Optional[str]) -> str:
    """Validate origin against allowed origins and return it"""
    if not origin:
        raise HTTPException(status_code=400, detail="Missing origin in credential")
    
    allowed_origins = settings.webauthn_origins
    if origin not in allowed_origins:
        raise HTTPException(
            status_code=400,
            detail=f"Unexpected origin '{origin}'. Allowed origins: {', '.join(allowed_origins)}"
        )
    
    return origin


def request_origin_for_webauthn(request: Request) -> Optional[str]:
    """Prefer Origin; fall back to Referer base URL (some proxies/clients omit Origin on same-site POST)."""
    raw = request.headers.get("origin")
    if raw:
        return raw
    ref = request.headers.get("referer") or request.headers.get("Referer")
    if not ref:
        return None
    try:
        p = urlparse(ref)
        if p.scheme and p.netloc:
            return f"{p.scheme}://{p.netloc}"
    except Exception:
        pass
    return None


def _norm_b64url_cred_id(value: Optional[str]) -> Optional[str]:
    if value is None or value == "":
        return None
    return str(value).strip().rstrip("=")


def _credential_id_candidates_from_client_payload(credential: dict) -> set[str]:
    """id / rawId as sent by browsers (base64url), normalized for DB comparison."""
    out: set[str] = set()
    for key in ("id", "rawId"):
        n = _norm_b64url_cred_id(credential.get(key))
        if n:
            out.add(n)
    return out


async def find_webauthn_credential_for_user(
    db: AsyncSession,
    user_id: UUID,
    credential_payload: dict,
) -> Optional[WebAuthnCredential]:
    """Resolve the stored row for this assertion (users may have multiple passkeys)."""
    want = _credential_id_candidates_from_client_payload(credential_payload)
    if not want:
        return None
    result = await db.execute(select(WebAuthnCredential).where(WebAuthnCredential.user_id == user_id))
    for row in result.scalars().all():
        nid = _norm_b64url_cred_id(row.credential_id)
        if nid and nid in want:
            return row
    return None


async def delete_stale_unused_webauthn_credentials(db: AsyncSession, user_id: UUID) -> None:
    """
    Remove passkeys that were never successfully used (last_used_at IS NULL) and are older than
    WEBAUTHN_STALE_UNUSED_CREDENTIAL_DAYS — typical fallout from abandoned registration attempts.
    """
    days = settings.WEBAUTHN_STALE_UNUSED_CREDENTIAL_DAYS
    if days <= 0:
        return
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    try:
        await db.execute(
            delete(WebAuthnCredential).where(
                WebAuthnCredential.user_id == user_id,
                WebAuthnCredential.last_used_at.is_(None),
                WebAuthnCredential.created_at < cutoff,
            )
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise


async def prune_excess_webauthn_credentials(
    db: AsyncSession,
    user_id: UUID,
    *,
    protect_credential_id: Optional[str] = None,
) -> None:
    """Keep at most WEBAUTHN_MAX_CREDENTIALS_PER_USER rows; drop oldest by activity (coalesce last_used, created)."""
    max_n = settings.WEBAUTHN_MAX_CREDENTIALS_PER_USER
    if max_n <= 0:
        return
    protect = _norm_b64url_cred_id(protect_credential_id)
    result = await db.execute(
        select(WebAuthnCredential)
        .where(WebAuthnCredential.user_id == user_id)
        .order_by(
            func.coalesce(WebAuthnCredential.last_used_at, WebAuthnCredential.created_at).desc(),
        )
    )
    rows = list(result.scalars().all())
    if len(rows) <= max_n:
        return
    excess = rows[max_n:]
    ids_to_delete: list[UUID] = []
    for row in excess:
        nid = _norm_b64url_cred_id(row.credential_id)
        if protect and nid == protect:
            continue
        ids_to_delete.append(row.id)
    if not ids_to_delete:
        return
    try:
        await db.execute(delete(WebAuthnCredential).where(WebAuthnCredential.id.in_(ids_to_delete)))
        await db.commit()
    except Exception:
        await db.rollback()
        raise


def _generate_webauthn_authentication_options(*, rp_id: str, credential_rows: list) -> object:
    """
    Prefer discoverable login (no allowCredentials) so phones can use passkeys synced for this rpId.
    Set WEBAUTHN_DISCOVERABLE_LOGIN=false to send explicit credential IDs (legacy non-resident keys).
    """
    from webauthn import generate_authentication_options
    from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement

    allow_cred = None
    if not settings.WEBAUTHN_DISCOVERABLE_LOGIN:
        allow_cred = [
            PublicKeyCredentialDescriptor(id=base64.urlsafe_b64decode(cred.credential_id + "=="))
            for cred in credential_rows
        ]
    return generate_authentication_options(
        rp_id=rp_id,
        allow_credentials=allow_cred,
        user_verification=UserVerificationRequirement.PREFERRED,
    )


class BiometricRegisterStart(BaseModel):
    device_name: Optional[str] = "Device"

class BiometricRegisterComplete(BaseModel):
    challenge: str
    credential: dict
    device_id: str
    temp_user_id: str
    device_name: Optional[str] = "Device"

class BiometricLoginStart(BaseModel):
    device_id: str

class BiometricLoginComplete(BaseModel):
    challenge: str
    credential: dict
    device_id: str

def generate_device_id() -> str:
    """Generate a unique device ID for anonymous users"""
    return base64.urlsafe_b64encode(secrets.token_bytes(16)).decode('utf-8').rstrip('=')

@router.post("/register/start")
async def biometric_register_start(
    data: BiometricRegisterStart,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    """Start biometric registration (anonymous)"""
    try:
        from webauthn import generate_registration_options, options_to_json
        from webauthn.helpers.structs import (
            AuthenticatorSelectionCriteria,
            ResidentKeyRequirement,
            UserVerificationRequirement,
        )
        
        # Derive RP ID from request Origin header and validate
        request_origin = request_origin_for_webauthn(request)
        validated_origin = validate_origin(request_origin)
        dynamic_rp_id = extract_hostname_from_origin(validated_origin)

        # Generate device ID and temp user ID
        device_id = generate_device_id()
        temp_user_id = uuid4()
        
        # Generate registration options
        registration_options = generate_registration_options(
            rp_id=dynamic_rp_id,
            rp_name=RP_NAME,
            user_id=temp_user_id.bytes,
            user_name=device_id,
            user_display_name=f"Anonymous ({data.device_name})",
            authenticator_selection=AuthenticatorSelectionCriteria(
                user_verification=UserVerificationRequirement.PREFERRED,
                resident_key=ResidentKeyRequirement.PREFERRED,
            ),
        )
        
        # Store challenge (base64url encode the bytes)
        challenge_str = base64.urlsafe_b64encode(registration_options.challenge).decode('utf-8').rstrip('=')
        
        # For registration, user_id is NULL since user doesn't exist yet
        challenge_record = WebAuthnChallenge(
            challenge=challenge_str,
            user_id=None,  # NULL for registration - user will be created in /register/complete
            type='registration',
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10)
        )
        
        try:
            # Check if table exists by trying a simple query first
            try:
                await db.execute(select(WebAuthnChallenge).limit(1))
            except Exception as table_check_error:
                await db.rollback()
                raise HTTPException(
                    status_code=500,
                    detail=f"WebAuthn tables not found. Please run the biometric schema:\n"
                           f"psql -U <user> -d <database> -f database/biometric_schema.sql\n\n"
                           f"Error: {str(table_check_error)}"
                )
            
            db.add(challenge_record)
            await db.commit()
            await db.refresh(challenge_record)
        except HTTPException:
            raise
        except Exception as db_error:
            await db.rollback()
            import traceback
            error_msg = str(db_error)
            # Check for common database errors
            if "does not exist" in error_msg.lower() or "relation" in error_msg.lower():
                raise HTTPException(
                    status_code=500, 
                    detail=f"Database table 'webauthn_challenges' does not exist.\n\n"
                           f"Please run the biometric schema SQL file:\n"
                           f"psql -U <user> -d <database> -f database/biometric_schema.sql\n\n"
                           f"Or if using Neon/Supabase, run the SQL in their SQL editor.\n\n"
                           f"Original error: {error_msg}"
                )
            raise HTTPException(
                status_code=500, 
                detail=f"Database error: {error_msg}\n\n"
                       f"Full traceback:\n{traceback.format_exc()}\n\n"
                       f"If tables don't exist, run: database/biometric_schema.sql"
            )
        
        # Convert options to JSON using library function
        # The library automatically encodes the challenge as base64url
        options_json = json.loads(options_to_json(registration_options))
        
        return {
            "challenge": challenge_str,
            "options": options_json,
            "device_id": device_id,
            "temp_user_id": str(temp_user_id)
        }
    except HTTPException:
        # Re-raise HTTP exceptions as-is
        raise
    except ImportError:
        raise HTTPException(
            status_code=501,
            detail="WebAuthn library not installed. Run: pip install webauthn"
        )
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=f"Registration start failed: {str(e)}\n{traceback.format_exc()}")

@router.post("/register/complete")
async def biometric_register_complete(
    data: BiometricRegisterComplete,
    db: AsyncSession = Depends(get_db)
):
    """Complete biometric registration"""
    try:
        from webauthn import verify_registration_response
        
        # Get challenge
        challenge_result = await db.execute(
            select(WebAuthnChallenge).where(
                WebAuthnChallenge.challenge == data.challenge,
                WebAuthnChallenge.type == 'registration',
                WebAuthnChallenge.expires_at > datetime.now(timezone.utc)
            )
        )
        challenge_record = challenge_result.scalar_one_or_none()
        
        if not challenge_record:
            raise HTTPException(status_code=400, detail="Invalid or expired challenge")
        
        # Verify registration response
        try:
            # Extract and validate origin from credential
            origin = get_origin_from_credential(data.credential)
            validated_origin = validate_origin(origin)
            expected_rp_id = extract_hostname_from_origin(validated_origin)
            
            # The webauthn library expects the credential as JSON with base64url strings
            # It will parse and convert to bytes internally
            # Decode challenge from base64url to bytes
            challenge_bytes = base64.urlsafe_b64decode(data.challenge + '==')
            
            verification = verify_registration_response(
                credential=data.credential,  # Pass credential as-is (JSON with base64url strings)
                expected_challenge=challenge_bytes,
                expected_rp_id=expected_rp_id,
                expected_origin=validated_origin,
            )
        except Exception as e:
            import traceback
            raise HTTPException(status_code=400, detail=f"Verification failed: {str(e)}\n{traceback.format_exc()}")
        
        # Create anonymous user
        new_user = User(
            id=UUID(data.temp_user_id),
            email=None,
            password_hash=None,
            is_anonymous=True,
            device_id=data.device_id,
            biometric_enabled=True,
            is_active=True
        )
        
        db.add(new_user)
        
        # Save credential
        credential_id = base64.urlsafe_b64encode(verification.credential_id).decode('utf-8').rstrip('=')
        public_key = base64.urlsafe_b64encode(verification.credential_public_key).decode('utf-8').rstrip('=')
        
        credential = WebAuthnCredential(
            user_id=UUID(data.temp_user_id),
            credential_id=credential_id,
            public_key=public_key,
            device_name=data.device_name or "Device"
        )
        
        db.add(credential)
        
        # Delete challenge
        await db.execute(delete(WebAuthnChallenge).where(WebAuthnChallenge.id == challenge_record.id))
        await db.commit()
        
        # Generate access token
        access_token = create_access_token(
            data={"sub": data.temp_user_id},
            expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        )
        
        return {
            "access_token": access_token,
            "token_type": "bearer",
            "user_id": data.temp_user_id,
            "device_id": data.device_id,
            "is_anonymous": True
        }
    except HTTPException:
        # Re-raise HTTP exceptions (like 400, 404) as-is
        raise
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=f"Registration failed: {str(e)}\n{traceback.format_exc()}")

@router.post("/login/start")
async def biometric_login_start(
    data: BiometricLoginStart,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    """Start biometric authentication"""
    try:
        from webauthn import options_to_json
        
        # Derive RP ID from request Origin header and validate
        request_origin = request_origin_for_webauthn(request)
        validated_origin = validate_origin(request_origin)
        dynamic_rp_id = extract_hostname_from_origin(validated_origin)

        # Find user by device_id
        user_result = await db.execute(
            select(User).where(
                User.device_id == data.device_id,
                User.is_anonymous == True,
                User.biometric_enabled == True
            )
        )
        user = user_result.scalar_one_or_none()
        
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Get user's credentials
        credentials_result = await db.execute(
            select(WebAuthnCredential).where(WebAuthnCredential.user_id == user.id)
        )
        credentials = credentials_result.scalars().all()
        
        if not credentials:
            raise HTTPException(status_code=404, detail="No credentials found")
        
        auth_options = _generate_webauthn_authentication_options(
            rp_id=dynamic_rp_id,
            credential_rows=list(credentials),
        )
        
        # Store challenge
        challenge_str = base64.urlsafe_b64encode(auth_options.challenge).decode('utf-8').rstrip('=')
        
        challenge_record = WebAuthnChallenge(
            challenge=challenge_str,
            user_id=user.id,
            type='authentication',
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10)
        )
        
        db.add(challenge_record)
        await db.commit()
        
        # Convert options to JSON using library function
        options_json = json.loads(options_to_json(auth_options))
        
        return {
            "challenge": challenge_str,
            "options": options_json
        }
    except HTTPException:
        # Re-raise HTTP exceptions (like 404) as-is
        raise
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=f"Login start failed: {str(e)}\n{traceback.format_exc()}")

@router.post("/login/complete")
async def biometric_login_complete(
    data: BiometricLoginComplete,
    db: AsyncSession = Depends(get_db)
):
    """Complete biometric authentication"""
    try:
        from webauthn import verify_authentication_response
        
        # Get challenge
        challenge_result = await db.execute(
            select(WebAuthnChallenge).where(
                WebAuthnChallenge.challenge == data.challenge,
                WebAuthnChallenge.type == 'authentication',
                WebAuthnChallenge.expires_at > datetime.now(timezone.utc)
            )
        )
        challenge_record = challenge_result.scalar_one_or_none()
        
        if not challenge_record:
            raise HTTPException(status_code=400, detail="Invalid or expired challenge")
        
        # Get user
        user_result = await db.execute(
            select(User).where(User.id == challenge_record.user_id)
        )
        user = user_result.scalar_one_or_none()
        
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        credential = await find_webauthn_credential_for_user(db, user.id, data.credential)
        if not credential:
            raise HTTPException(status_code=404, detail="Credential not found")
        
        # Verify authentication response
        try:
            # Extract and validate origin from credential
            origin = get_origin_from_credential(data.credential)
            validated_origin = validate_origin(origin)
            
            # The webauthn library expects the credential as JSON with base64url strings
            # It will parse and convert to bytes internally
            # Only the public_key needs to be converted from base64url to bytes
            challenge_bytes = base64.urlsafe_b64decode(data.challenge + '==')
            public_key_bytes = base64.urlsafe_b64decode(credential.public_key + '==')
            
            expected_rp_id = extract_hostname_from_origin(validated_origin)
            verification = verify_authentication_response(
                credential=data.credential,  # Pass credential as-is (JSON with base64url strings)
                expected_challenge=challenge_bytes,
                expected_rp_id=expected_rp_id,
                expected_origin=validated_origin,
                credential_public_key=public_key_bytes,
                # Pass 0 to skip counter enforcement: synced passkeys (iCloud, Google PM) always
                # return sign_count=0, which would fail the > check if stored counter is non-zero.
                # Challenge freshness + signature verification already prevent replay attacks.
                credential_current_sign_count=0,
            )
        except Exception as e:
            import traceback
            raise HTTPException(status_code=400, detail=f"Verification failed: {str(e)}\n{traceback.format_exc()}")

        # Update credential counter
        credential.counter = verification.new_sign_count
        credential.last_used_at = datetime.now(timezone.utc)

        # Delete challenge
        await db.execute(delete(WebAuthnChallenge).where(WebAuthnChallenge.id == challenge_record.id))
        await db.commit()

        return {"status": "ok"}
    except HTTPException:
        # Re-raise HTTP exceptions (like 400, 404) as-is
        raise
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=f"Login failed: {str(e)}\n{traceback.format_exc()}")


# 2FA endpoints: bind WebAuthn credentials to authenticated users (must be module-level so routes register)


class TwoFARegisterStart(BaseModel):
    device_name: Optional[str] = "Device"


class TwoFARegisterComplete(BaseModel):
    challenge: str
    credential: dict
    device_name: Optional[str] = "Device"


class TwoFALoginComplete(BaseModel):
    challenge: str
    credential: dict


@router.post("/2fa/register/start")
async def twofa_register_start(request: Request, current_user: User = Depends(verify_token), db: AsyncSession = Depends(get_db)):
    try:
        from webauthn import generate_registration_options, options_to_json
        from webauthn.helpers.structs import (
            AuthenticatorSelectionCriteria,
            ResidentKeyRequirement,
            UserVerificationRequirement,
        )

        request_origin = request_origin_for_webauthn(request)
        validated_origin = validate_origin(request_origin)
        dynamic_rp_id = extract_hostname_from_origin(validated_origin)

        registration_options = generate_registration_options(
            rp_id=dynamic_rp_id,
            rp_name=RP_NAME,
            user_id=str(current_user.id).encode(),
            user_name=current_user.email or str(current_user.id),
            user_display_name=current_user.full_name or "User",
            authenticator_selection=AuthenticatorSelectionCriteria(
                user_verification=UserVerificationRequirement.PREFERRED,
                resident_key=ResidentKeyRequirement.PREFERRED,
            ),
        )

        challenge_str = base64.urlsafe_b64encode(registration_options.challenge).decode('utf-8').rstrip('=')

        challenge_record = WebAuthnChallenge(
            challenge=challenge_str,
            user_id=current_user.id,
            type='registration',
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10)
        )
        db.add(challenge_record)
        await db.commit()

        options_json = json.loads(options_to_json(registration_options))
        return {"challenge": challenge_str, "options": options_json}
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=f"2FA registration start failed: {str(e)}\n{traceback.format_exc()}")


@router.post("/2fa/register/complete")
async def twofa_register_complete(data: TwoFARegisterComplete, current_user: User = Depends(verify_token), db: AsyncSession = Depends(get_db)):
    try:
        from webauthn import verify_registration_response
        challenge_result = await db.execute(
            select(WebAuthnChallenge).where(
                WebAuthnChallenge.challenge == data.challenge,
                WebAuthnChallenge.type == 'registration',
                WebAuthnChallenge.user_id == current_user.id,
                WebAuthnChallenge.expires_at > datetime.now(timezone.utc)
            )
        )
        challenge_record = challenge_result.scalar_one_or_none()
        if not challenge_record:
            raise HTTPException(status_code=400, detail="Invalid or expired challenge")

        origin = get_origin_from_credential(data.credential)
        validated_origin = validate_origin(origin)
        expected_rp_id = extract_hostname_from_origin(validated_origin)
        challenge_bytes = base64.urlsafe_b64decode(data.challenge + '==')

        verification = verify_registration_response(
            credential=data.credential,
            expected_challenge=challenge_bytes,
            expected_rp_id=expected_rp_id,
            expected_origin=validated_origin,
        )

        credential_id = base64.urlsafe_b64encode(verification.credential_id).decode('utf-8').rstrip('=')
        public_key = base64.urlsafe_b64encode(verification.credential_public_key).decode('utf-8').rstrip('=')

        cred = WebAuthnCredential(
            user_id=current_user.id,
            credential_id=credential_id,
            public_key=public_key,
            device_name=data.device_name or "Device",
            last_used_at=datetime.now(timezone.utc),
        )
        db.add(cred)
        try:
            await db.execute(delete(WebAuthnChallenge).where(WebAuthnChallenge.id == challenge_record.id))
            await db.commit()
        except IntegrityError:
            await db.rollback()
            existing_q = await db.execute(
                select(WebAuthnCredential).where(WebAuthnCredential.credential_id == credential_id)
            )
            existing = existing_q.scalar_one_or_none()
            if existing and existing.user_id == current_user.id:
                await db.execute(delete(WebAuthnChallenge).where(WebAuthnChallenge.id == challenge_record.id))
                await db.commit()
                try:
                    await prune_excess_webauthn_credentials(
                        db, current_user.id, protect_credential_id=credential_id
                    )
                except Exception:
                    _logger.exception("prune_excess_webauthn_credentials after 2FA register (duplicate id)")
                return {"status": "ok"}
            raise HTTPException(
                status_code=409,
                detail="This passkey is already registered to another account",
            ) from None
        try:
            await prune_excess_webauthn_credentials(db, current_user.id, protect_credential_id=credential_id)
        except Exception:
            _logger.exception("prune_excess_webauthn_credentials after 2FA register")
        return {"status": "ok"}
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=f"2FA registration failed: {str(e)}\n{traceback.format_exc()}")


@router.post("/2fa/login/start")
async def twofa_login_start(request: Request, current_user: User = Depends(verify_token), db: AsyncSession = Depends(get_db)):
    try:
        from webauthn import options_to_json
        request_origin = request_origin_for_webauthn(request)
        validated_origin = validate_origin(request_origin)
        dynamic_rp_id = extract_hostname_from_origin(validated_origin)

        credentials_result = await db.execute(select(WebAuthnCredential).where(WebAuthnCredential.user_id == current_user.id))
        credentials = credentials_result.scalars().all()
        if not credentials:
            raise HTTPException(status_code=404, detail="No credentials found")

        auth_options = _generate_webauthn_authentication_options(
            rp_id=dynamic_rp_id,
            credential_rows=list(credentials),
        )
        challenge_str = base64.urlsafe_b64encode(auth_options.challenge).decode('utf-8').rstrip('=')
        challenge_record = WebAuthnChallenge(
            challenge=challenge_str,
            user_id=current_user.id,
            type='authentication',
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10)
        )
        db.add(challenge_record)
        await db.commit()
        options_json = json.loads(options_to_json(auth_options))
        return {"challenge": challenge_str, "options": options_json}
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=f"2FA login start failed: {str(e)}\n{traceback.format_exc()}")


@router.post("/2fa/login/complete")
async def twofa_login_complete(data: TwoFALoginComplete, current_user: User = Depends(verify_token), db: AsyncSession = Depends(get_db)):
    try:
        from webauthn import verify_authentication_response
        challenge_result = await db.execute(
            select(WebAuthnChallenge).where(
                WebAuthnChallenge.challenge == data.challenge,
                WebAuthnChallenge.type == 'authentication',
                WebAuthnChallenge.user_id == current_user.id,
                WebAuthnChallenge.expires_at > datetime.now(timezone.utc)
            )
        )
        challenge_record = challenge_result.scalar_one_or_none()
        if not challenge_record:
            raise HTTPException(status_code=400, detail="Invalid or expired challenge")

        credential = await find_webauthn_credential_for_user(db, current_user.id, data.credential)
        if not credential:
            raise HTTPException(status_code=404, detail="Credential not found")

        origin = get_origin_from_credential(data.credential)
        validated_origin = validate_origin(origin)
        expected_rp_id = extract_hostname_from_origin(validated_origin)
        challenge_bytes = base64.urlsafe_b64decode(data.challenge + '==')
        public_key_bytes = base64.urlsafe_b64decode(credential.public_key + '==')

        verification = verify_authentication_response(
            credential=data.credential,
            expected_challenge=challenge_bytes,
            expected_rp_id=expected_rp_id,
            expected_origin=validated_origin,
            credential_public_key=public_key_bytes,
            # Pass 0 to skip counter enforcement: synced passkeys (iCloud, Google PM) always
            # return sign_count=0, which would fail the > check if stored counter is non-zero.
            # Challenge freshness + signature verification already prevent replay attacks.
            credential_current_sign_count=0,
        )
        credential.counter = verification.new_sign_count
        credential.last_used_at = datetime.now(timezone.utc)
        await db.execute(delete(WebAuthnChallenge).where(WebAuthnChallenge.id == challenge_record.id))
        await db.commit()
        try:
            await prune_excess_webauthn_credentials(
                db, current_user.id, protect_credential_id=credential.credential_id
            )
        except Exception:
            _logger.exception("prune_excess_webauthn_credentials after 2FA login")
        return {"status": "ok"}
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=f"2FA login failed: {str(e)}\n{traceback.format_exc()}")


@router.delete("/2fa/credentials")
async def twofa_delete_all_credentials(
    current_user: User = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
):
    """
    Remove all WebAuthn passkeys bound to this account.

    Use when the database still lists passkeys but this device/browser no longer has them
    (new device, cleared keychain, different profile), which otherwise triggers a passkey
    prompt that cannot succeed.
    """
    try:
        await db.execute(delete(WebAuthnCredential).where(WebAuthnCredential.user_id == current_user.id))
        await db.execute(delete(WebAuthnChallenge).where(WebAuthnChallenge.user_id == current_user.id))
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    return {"status": "ok"}