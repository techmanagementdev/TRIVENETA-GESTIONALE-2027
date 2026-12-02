"""
Authentication router
"""

import logging
import uuid as uuid_lib
from uuid import UUID
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, delete as sa_delete, update as sa_update, or_
from pydantic import BaseModel, EmailStr
from datetime import timedelta

from app.database import get_db
from app.models.user import User
from app.core.security import (
    verify_password,
    get_password_hash,
    create_access_token,
    verify_token
)
from app.core.config import settings
from app.models.contact import Contact
from app.models.meeting import Meeting, MeetingParticipant, MeetingDocument, MeetingAnalysis, MeetingModelType
from app.models.project import Project, Task
from app.models.property import Property, RealEstateClient, Appointment

router = APIRouter()
_auth_log = logging.getLogger(__name__)


async def _webauthn_cleanup_after_password_login(db: AsyncSession, user_id: UUID) -> None:
    """Drop abandoned passkey rows so users are not stuck with dozens of never-used credentials."""
    try:
        from app.routers.biometric import delete_stale_unused_webauthn_credentials

        await delete_stale_unused_webauthn_credentials(db, user_id)
    except Exception as exc:
        _auth_log.warning("WebAuthn stale credential cleanup failed (login continues): %s", exc, exc_info=True)
        try:
            await db.rollback()
        except Exception:
            pass
security = HTTPBearer()

class UserRegister(BaseModel):
    email: EmailStr
    password: str
    full_name: str

class UserLogin(BaseModel):
    email: EmailStr
    password: str

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    email: str
    mode: str | None = None


def _issue_access_token_for_user(user: User, mode: str | None = None, app: str | None = None, minutes: int | None = None) -> str:
    token_payload: dict[str, str] = {"sub": str(user.id)}
    if mode:
        token_payload["mode"] = mode
    if app:
        token_payload["app"] = app
    token_minutes = minutes if minutes is not None else settings.ACCESS_TOKEN_EXPIRE_MINUTES
    return create_access_token(
        data=token_payload,
        expires_delta=timedelta(minutes=token_minutes),
    )

class UserRegisterMulti(BaseModel):
    email: EmailStr
    full_name: str
    real_password: str
    mock_password: str
    purge_password: str

class UserLoginMulti(BaseModel):
    email: EmailStr
    password: str
    confirm_phrase: str | None = None

class AppRegister(BaseModel):
    email: EmailStr
    full_name: str
    mock_password: str

class AppLogin(BaseModel):
    email: EmailStr
    password: str
    confirm_phrase: str | None = None

class CompleteAppPasswords(BaseModel):
    real_password: str
    purge_password: str

class UserMeUpdate(BaseModel):
    full_name: str | None = None
    email: EmailStr | None = None
    new_password: str | None = None  # real / primary login hash for the app
    new_mock_password: str | None = None  # po_mock or re_mock
    new_purge_password: str | None = None  # po_purge or re_purge (content wipe login)
    app: str | None = None  # political | real-estate — which app hashes to update

class UserMeDelete(BaseModel):
    password: str

VALID_CHATBOT_AVATARS = frozenset({"zak", "luca", "sintija"})

class UserSettingsUpdate(BaseModel):
    chatbot_avatar: str | None = None
    # Category values shown on the contacts tag filter panel (account-scoped).
    visible_tag_panel_categories: list[str] | None = None


class UserProfilePersonal(BaseModel):
    phone: str = ""
    address: str = ""
    province: str = ""
    role_in_org: str = ""


class ProductContext(BaseModel):
    id: str
    name: str = ""
    description: str = ""
    value_proposition: str = ""
    target_segment: str = ""


class CompanyContext(BaseModel):
    id: str
    name: str = ""
    industry_sector: str = ""
    company_size: str = ""
    business_model: str = ""
    years_in_operation: str = ""
    annual_revenue: str = ""
    company_website: str = ""
    company_linkedin: str = ""
    main_products_services: str = ""
    products: list[ProductContext] = []
    value_proposition: str = ""
    target_customer_segment: str = ""
    geographic_markets: list[str] = []
    market_position: str = ""
    growth_stage: str = ""
    main_competitors: list[str] = []
    differentiation_factors: list[str] = []
    pricing_strategy: str = ""
    distribution_channels: list[str] = []
    team_size: str = ""
    typical_budget: str = ""
    project_methodology: str = ""
    project_types: list[str] = []
    success_metrics: list[str] = []


class UserProfileStore(BaseModel):
    version: int = 2
    personal: UserProfilePersonal = UserProfilePersonal()
    companies: list[CompanyContext] = []
    active_company_id: str | None = None
    project_company_links: dict[str, str] = {}


def _model_to_dict(model: BaseModel) -> dict:
    if hasattr(model, "model_dump"):
        return model.model_dump()
    return model.dict()


def _new_company_id() -> str:
    return str(uuid_lib.uuid4())


def _empty_company(name: str = "") -> CompanyContext:
    return CompanyContext(id=_new_company_id(), name=name)


def _normalize_profile_store(data: Any) -> dict:
    """Ensure a valid v2 business profile shape for users.settings.business_profile."""
    if not isinstance(data, dict):
        data = {}
    personal_raw = data.get("personal") if isinstance(data.get("personal"), dict) else {}
    personal = UserProfilePersonal(
        phone=str(personal_raw.get("phone") or ""),
        address=str(personal_raw.get("address") or ""),
        province=str(personal_raw.get("province") or ""),
        role_in_org=str(personal_raw.get("role_in_org") or ""),
    )

    companies: list[CompanyContext] = []
    for item in data.get("companies") or []:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or _new_company_id())
        products = []
        for pr in item.get("products") or []:
            if not isinstance(pr, dict):
                continue
            products.append(
                ProductContext(
                    id=str(pr.get("id") or _new_company_id()),
                    name=str(pr.get("name") or ""),
                    description=str(pr.get("description") or ""),
                    value_proposition=str(pr.get("value_proposition") or ""),
                    target_segment=str(pr.get("target_segment") or ""),
                )
            )
        companies.append(
            CompanyContext(
                id=cid,
                name=str(item.get("name") or ""),
                industry_sector=str(item.get("industry_sector") or ""),
                company_size=str(item.get("company_size") or ""),
                business_model=str(item.get("business_model") or ""),
                years_in_operation=str(item.get("years_in_operation") or ""),
                annual_revenue=str(item.get("annual_revenue") or ""),
                company_website=str(item.get("company_website") or ""),
                company_linkedin=str(item.get("company_linkedin") or ""),
                main_products_services=str(item.get("main_products_services") or ""),
                products=products,
                value_proposition=str(item.get("value_proposition") or ""),
                target_customer_segment=str(item.get("target_customer_segment") or ""),
                geographic_markets=[str(x) for x in (item.get("geographic_markets") or []) if str(x).strip()],
                market_position=str(item.get("market_position") or ""),
                growth_stage=str(item.get("growth_stage") or ""),
                main_competitors=[str(x) for x in (item.get("main_competitors") or []) if str(x).strip()],
                differentiation_factors=[str(x) for x in (item.get("differentiation_factors") or []) if str(x).strip()],
                pricing_strategy=str(item.get("pricing_strategy") or ""),
                distribution_channels=[str(x) for x in (item.get("distribution_channels") or []) if str(x).strip()],
                team_size=str(item.get("team_size") or ""),
                typical_budget=str(item.get("typical_budget") or ""),
                project_methodology=str(item.get("project_methodology") or ""),
                project_types=[str(x) for x in (item.get("project_types") or []) if str(x).strip()],
                success_metrics=[str(x) for x in (item.get("success_metrics") or []) if str(x).strip()],
            )
        )

    if not companies:
        empty = _empty_company()
        companies = [empty]
        active_company_id = empty.id
    else:
        active_company_id = data.get("active_company_id")
        if not active_company_id or not any(c.id == active_company_id for c in companies):
            active_company_id = companies[0].id

    links_raw = data.get("project_company_links") if isinstance(data.get("project_company_links"), dict) else {}
    company_ids = {c.id for c in companies}
    project_company_links = {
        str(k): str(v)
        for k, v in links_raw.items()
        if str(k).strip() and str(v) in company_ids
    }

    store = UserProfileStore(
        version=2,
        personal=personal,
        companies=companies,
        active_company_id=active_company_id,
        project_company_links=project_company_links,
    )
    return _model_to_dict(store)


def _get_business_profile(settings: dict | None) -> dict:
    raw = (settings or {}).get("business_profile")
    return _normalize_profile_store(raw)


def _password_matches_any_political_or_legacy(user: User, password: str) -> bool:
    for h in (
        user.re_real_password_hash,
        user.re_mock_password_hash,
        user.re_purge_password_hash,
        user.po_real_password_hash,
        user.po_mock_password_hash,
        user.po_purge_password_hash,
        user.password_hash,
        user.real_password_hash,
        user.mock_password_hash,
        user.purge_password_hash,
    ):
        if h and verify_password(password, h):
            return True
    return False


def _me_update_targets_real_estate(app: str | None) -> bool:
    if not app or not str(app).strip():
        return False
    normalized = str(app).strip().lower().replace("_", "-")
    return normalized in ("real-estate", "realestate")


@router.post("/register", response_model=TokenResponse)
async def register(user_data: UserRegister, db: AsyncSession = Depends(get_db)):
    """Register a new user"""
    # Check if user exists
    result = await db.execute(select(User).where(User.email == user_data.email))
    existing_user = result.scalar_one_or_none()
    
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )
    
    # Determine if this is the first registered user
    total_users_res = await db.execute(select(func.count()).select_from(User))
    total_users = total_users_res.scalar() or 0
    is_first_user = total_users == 0

    # Create new user
    new_user = User(
        email=user_data.email,
        password_hash=get_password_hash(user_data.password),
        full_name=user_data.full_name,
        is_superuser=is_first_user
    )
    
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    from app.services.tag_seed import ensure_system_tags_for_user
    from app.services.category_seed import ensure_user_tag_categories
    await ensure_system_tags_for_user(db, new_user.id)
    await ensure_user_tag_categories(db, new_user.id)
    await db.commit()
    
    # Create access token
    access_token = create_access_token(
        data={"sub": str(new_user.id)},
        expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    
    return TokenResponse(
        access_token=access_token,
        user_id=str(new_user.id),
        email=new_user.email,
        mode="real"
    )

@router.post("/login", response_model=TokenResponse)
async def login(credentials: UserLogin, db: AsyncSession = Depends(get_db)):
    """Login user"""
    result = await db.execute(select(User).where(User.email == credentials.email))
    user = result.scalar_one_or_none()
    
    if not user or not verify_password(credentials.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password"
        )
    
    # Restrict regular login to superuser accounts only
    if not user.is_active or not user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Action not permitted"
        )
    
    access_token = create_access_token(
        data={"sub": str(user.id)},
        expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    
    return TokenResponse(
        access_token=access_token,
        user_id=str(user.id),
        email=user.email,
        mode="real"
    )

@router.post("/register/multi")
async def register_multi(user_data: UserRegisterMulti, db: AsyncSession = Depends(get_db)):
    """Register user with three distinct passwords for mode-based access"""
    # Check if user exists
    result = await db.execute(select(User).where(User.email == user_data.email))
    existing_user = result.scalar_one_or_none()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )

    # Determine if this is the first registered user
    total_users_res = await db.execute(select(func.count()).select_from(User))
    total_users = total_users_res.scalar() or 0
    is_first_user = total_users == 0

    new_user = User(
        email=user_data.email,
        password_hash=get_password_hash(user_data.real_password),
        real_password_hash=get_password_hash(user_data.real_password),
        mock_password_hash=get_password_hash(user_data.mock_password),
        purge_password_hash=get_password_hash(user_data.purge_password),
        full_name=user_data.full_name,
        is_active=True,
        is_superuser=is_first_user
    )

    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    from app.services.tag_seed import ensure_system_tags_for_user
    from app.services.category_seed import ensure_user_tag_categories
    await ensure_system_tags_for_user(db, new_user.id)
    await ensure_user_tag_categories(db, new_user.id)
    await db.commit()

    access_token = create_access_token(
        data={"sub": str(new_user.id), "mode": "real"},
        expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    )

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user_id": str(new_user.id),
        "email": new_user.email,
        "mode": "real"
    }

@router.post("/login/multi")
async def login_multi(credentials: UserLoginMulti, db: AsyncSession = Depends(get_db)):
    """Login using one of three passwords: real, mock, purge"""
    result = await db.execute(select(User).where(User.email == credentials.email))
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")

    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User account is inactive")

    mode = None
    if user.real_password_hash and verify_password(credentials.password, user.real_password_hash):
        mode = "real"
    elif user.mock_password_hash and verify_password(credentials.password, user.mock_password_hash):
        mode = "mock"
    elif user.purge_password_hash and verify_password(credentials.password, user.purge_password_hash):
        mode = "purge"
    else:
        # Fallback to legacy password if present
        if user.password_hash and verify_password(credentials.password, user.password_hash):
            mode = "real"
        else:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")

    # If purge mode, require explicit confirmation and strict gating
    if mode == "purge":
        if not settings.PURGE_ENABLED:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Action not permitted")
        # Prompt for confirmation phrase first so UI can reveal input
        if not credentials.confirm_phrase or credentials.confirm_phrase != settings.PURGE_CONFIRM_PHRASE:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Additional confirmation required")
        # Only enforce superuser once confirmation is provided
        if not user.is_superuser:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Action not permitted")

        # Execute purge (clients and properties)
        try:
            from sqlalchemy import delete as sa_delete
            # Delete properties
            await db.execute(sa_delete(Property))
            # Delete real-estate clients
            await db.execute(sa_delete(RealEstateClient))
            # Delete political contacts
            await db.execute(sa_delete(Contact))
            await db.commit()
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Purge failed: {str(e)}")

        access_token = create_access_token(
            data={"sub": str(user.id), "mode": "purge"},
            expires_delta=timedelta(minutes=5)
        )
        return {
            "access_token": access_token,
            "token_type": "bearer",
            "user_id": str(user.id),
            "email": user.email,
            "mode": "purge",
            "purge": "completed"
        }

    # real or mock modes
    access_token = create_access_token(
        data={"sub": str(user.id), "mode": mode},
        expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user_id": str(user.id),
        "email": user.email,
        "mode": mode
    }

# Real Estate specific registration/login (three passwords)
@router.post("/register/real-estate")
async def register_real_estate(data: AppRegister, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.email == data.email))
    existing = result.scalar_one_or_none()
    if existing:
        # Enforce one-time registration per app
        if existing.re_mock_password_hash:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Real Estate already registered for this user")
        existing.re_mock_password_hash = get_password_hash(data.mock_password)
        await db.commit()
        await db.refresh(existing)
        token = create_access_token(data={"sub": str(existing.id), "mode": "mock", "app": "real-estate"}, expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
        return {"access_token": token, "token_type": "bearer", "user_id": str(existing.id), "email": existing.email, "mode": "mock", "app": "real-estate"}
    # Create new user
    # Determine if this is the first registered user
    total_users_res = await db.execute(select(func.count()).select_from(User))
    total_users = total_users_res.scalar() or 0
    is_first_user = total_users == 0
    new_user = User(
        email=data.email,
        full_name=data.full_name,
        re_mock_password_hash=get_password_hash(data.mock_password),
        is_active=True,
        is_superuser=is_first_user
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)
    token = create_access_token(data={"sub": str(new_user.id), "mode": "mock", "app": "real-estate"}, expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
    return {"access_token": token, "token_type": "bearer", "user_id": str(new_user.id), "email": new_user.email, "mode": "mock", "app": "real-estate"}

@router.post("/login/real-estate")
async def login_real_estate(data: AppLogin, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.email == data.email))
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")
    mode = None
    if user.re_real_password_hash and verify_password(data.password, user.re_real_password_hash):
        mode = "real"
    elif user.re_mock_password_hash and verify_password(data.password, user.re_mock_password_hash):
        mode = "mock"
    elif user.re_purge_password_hash and verify_password(data.password, user.re_purge_password_hash):
        mode = "purge"
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")
    if mode == "purge":
        if not settings.PURGE_ENABLED:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Action not permitted")
        # Prompt for confirmation phrase first so UI can reveal input
        if not data.confirm_phrase or data.confirm_phrase != settings.PURGE_CONFIRM_PHRASE:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Additional confirmation required")
        # Only enforce superuser once confirmation is provided
        if not user.is_superuser:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Action not permitted")
        try:
            from sqlalchemy import delete as sa_delete
            # Purge Real Estate data: properties and clients
            await db.execute(sa_delete(Property))
            await db.execute(sa_delete(RealEstateClient))
            await db.commit()
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Purge failed: {str(e)}")
        token = create_access_token(data={"sub": str(user.id), "mode": "purge", "app": "real-estate"}, expires_delta=timedelta(minutes=5))
        await _webauthn_cleanup_after_password_login(db, user.id)
        return {"access_token": token, "token_type": "bearer", "user_id": str(user.id), "email": user.email, "mode": "purge", "app": "real-estate", "purge": "completed"}
    token = create_access_token(data={"sub": str(user.id), "mode": mode, "app": "real-estate"}, expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
    await _webauthn_cleanup_after_password_login(db, user.id)
    return {"access_token": token, "token_type": "bearer", "user_id": str(user.id), "email": user.email, "mode": mode, "app": "real-estate"}

# Political specific registration/login (three passwords)
@router.post("/register/political")
async def register_political(data: AppRegister, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.email == data.email))
    existing = result.scalar_one_or_none()
    if existing:
        # Enforce one-time registration per app
        if existing.po_mock_password_hash:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Political app already registered for this user")
        existing.po_mock_password_hash = get_password_hash(data.mock_password)
        await db.commit()
        await db.refresh(existing)
        token = create_access_token(data={"sub": str(existing.id), "mode": "mock", "app": "political"}, expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
        return {"access_token": token, "token_type": "bearer", "user_id": str(existing.id), "email": existing.email, "mode": "mock", "app": "political"}
    # Determine if this is the first registered user
    total_users_res = await db.execute(select(func.count()).select_from(User))
    total_users = total_users_res.scalar() or 0
    is_first_user = total_users == 0

    new_user = User(
        email=data.email,
        full_name=data.full_name,
        po_mock_password_hash=get_password_hash(data.mock_password),
        is_active=True,
        is_superuser=is_first_user
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    from app.services.tag_seed import ensure_system_tags_for_user
    from app.services.category_seed import ensure_user_tag_categories
    await ensure_system_tags_for_user(db, new_user.id)
    await ensure_user_tag_categories(db, new_user.id)
    await db.commit()

    token = create_access_token(data={"sub": str(new_user.id), "mode": "mock", "app": "political"}, expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
    return {"access_token": token, "token_type": "bearer", "user_id": str(new_user.id), "email": new_user.email, "mode": "mock", "app": "political"}

@router.post("/register/real-estate/complete-passwords")
async def complete_passwords_real_estate(data: CompleteAppPasswords, current_user: User = Depends(verify_token), db: AsyncSession = Depends(get_db)):
    if not current_user.is_superuser:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Action not permitted")
    result = await db.execute(select(User).where(User.id == current_user.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.re_real_password_hash or user.re_purge_password_hash is not None:
        raise HTTPException(status_code=409, detail="Passwords already set")
    user.re_real_password_hash = get_password_hash(data.real_password)
    user.re_purge_password_hash = get_password_hash(data.purge_password)
    await db.commit()
    await db.refresh(user)
    return {"status": "ok"}

@router.post("/register/political/complete-passwords")
async def complete_passwords_political(data: CompleteAppPasswords, current_user: User = Depends(verify_token), db: AsyncSession = Depends(get_db)):
    if not current_user.is_superuser:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Action not permitted")
    result = await db.execute(select(User).where(User.id == current_user.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.po_real_password_hash or user.po_purge_password_hash is not None:
        raise HTTPException(status_code=409, detail="Passwords already set")
    user.po_real_password_hash = get_password_hash(data.real_password)
    user.po_purge_password_hash = get_password_hash(data.purge_password)
    await db.commit()
    await db.refresh(user)
    return {"status": "ok"}

@router.post("/login/political")
async def login_political(data: AppLogin, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.email == data.email))
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")
    mode = None
    if user.po_real_password_hash and verify_password(data.password, user.po_real_password_hash):
        mode = "real"
    elif user.po_mock_password_hash and verify_password(data.password, user.po_mock_password_hash):
        mode = "mock"
    elif user.po_purge_password_hash and verify_password(data.password, user.po_purge_password_hash):
        mode = "purge"
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")
    if mode == "purge":
        if not settings.PURGE_ENABLED:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Action not permitted")
        # Prompt for confirmation phrase first so UI can reveal input
        if not data.confirm_phrase or data.confirm_phrase != settings.PURGE_CONFIRM_PHRASE:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Additional confirmation required")
        # Only enforce superuser once confirmation is provided
        if not user.is_superuser:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Action not permitted")
        try:
            from sqlalchemy import delete as sa_delete
            # Political purge: delete contacts and meeting-related records
            await db.execute(sa_delete(Contact))
            await db.execute(sa_delete(MeetingParticipant))
            await db.execute(sa_delete(MeetingDocument))
            await db.execute(sa_delete(MeetingAnalysis))
            await db.execute(sa_delete(Meeting))
            await db.commit()
            # Remove recordings from filesystem
            import os
            import shutil
            recordings_dir = settings.RECORDINGS_DIR
            if recordings_dir and os.path.isdir(recordings_dir):
                try:
                    shutil.rmtree(recordings_dir)
                    os.makedirs(recordings_dir, exist_ok=True)
                except Exception:
                    # Swallow filesystem errors to avoid blocking purge
                    pass
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Purge failed: {str(e)}")
        token = create_access_token(data={"sub": str(user.id), "mode": "purge", "app": "political"}, expires_delta=timedelta(minutes=5))
        await _webauthn_cleanup_after_password_login(db, user.id)
        return {"access_token": token, "token_type": "bearer", "user_id": str(user.id), "email": user.email, "mode": "purge", "app": "political", "purge": "completed"}
    token = create_access_token(data={"sub": str(user.id), "mode": mode, "app": "political"}, expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
    await _webauthn_cleanup_after_password_login(db, user.id)
    return {"access_token": token, "token_type": "bearer", "user_id": str(user.id), "email": user.email, "mode": mode, "app": "political"}

@router.get("/me")
async def get_current_user(current_user: User = Depends(verify_token)):
    """Get current user information"""
    return {
        "id": str(current_user.id),
        "email": current_user.email,
        "full_name": current_user.full_name,
        "is_active": current_user.is_active,
        "is_superuser": current_user.is_superuser,
        "re_has_real": bool(current_user.re_real_password_hash),
        "re_has_mock": bool(current_user.re_mock_password_hash),
        "re_has_purge": bool(current_user.re_purge_password_hash),
        "po_has_real": bool(current_user.po_real_password_hash),
        "po_has_mock": bool(current_user.po_mock_password_hash),
        "po_has_purge": bool(current_user.po_purge_password_hash),
        "settings": current_user.settings or {},
    }


@router.post("/refresh-session")
async def refresh_session(current_user: User = Depends(verify_token)):
    """Issue a fresh access token for the current authenticated session."""
    mode = getattr(current_user, "auth_mode", None)
    app = getattr(current_user, "auth_app", None)
    access_token = _issue_access_token_for_user(
        current_user,
        mode=mode,
        app=app,
    )
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user_id": str(current_user.id),
        "email": current_user.email,
        "mode": mode,
        "app": app,
    }


@router.get("/me/profile")
async def get_user_profile(current_user: User = Depends(verify_token)):
    """Return per-account business profile used for AI chat personalization."""
    return {"profile": _get_business_profile(current_user.settings)}


@router.put("/me/profile")
async def update_user_profile(
    data: UserProfileStore,
    current_user: User = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
):
    """Persist per-account business profile into users.settings.business_profile."""
    result = await db.execute(select(User).where(User.id == current_user.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    normalized = _normalize_profile_store(_model_to_dict(data))
    existing = user.settings or {}
    merged = {**existing, "business_profile": normalized}
    user.settings = merged
    await db.commit()
    await db.refresh(user)
    return {"status": "ok", "profile": normalized}


@router.patch("/me/settings")
async def update_user_settings(
    data: UserSettingsUpdate,
    current_user: User = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
):
    """Update per-account UI settings (shallow merge into users.settings JSONB)."""
    patch: dict = {}
    if data.chatbot_avatar is not None:
        if data.chatbot_avatar not in VALID_CHATBOT_AVATARS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Avatar chatbot non valido",
            )
        patch["chatbot_avatar"] = data.chatbot_avatar
    if data.visible_tag_panel_categories is not None:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in data.visible_tag_panel_categories:
            key = str(raw or "").strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            cleaned.append(key)
        patch["visible_tag_panel_categories"] = cleaned

    if not patch:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nessun campo da aggiornare",
        )

    result = await db.execute(select(User).where(User.id == current_user.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    existing = user.settings or {}
    merged = {**existing, **patch}
    user.settings = merged
    await db.commit()
    await db.refresh(user)
    return {"status": "ok", "settings": merged}


class PersonalAreaGoalUpdate(BaseModel):
    id: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    progress: Optional[int] = None
    current_step: Optional[int] = None


class PersonalAreaPatch(BaseModel):
    """Partial update for goals / self_contact_id / personal links / situazione."""
    goal: Optional[PersonalAreaGoalUpdate] = None
    self_contact_id: Optional[str] = None
    clear_self_contact: Optional[bool] = None
    personal_links: Optional[List[str]] = None
    # When True (default if personal_links sent), rebuild Situazione attuale after save
    refresh_snapshot: Optional[bool] = None
    # Optional override applied after link refresh (user-edited sintesi)
    situazione: Optional[str] = None


class PersonalAreaLinkSelfBody(BaseModel):
    contact_id: Optional[str] = None
    meeting_id: Optional[str] = None
    speaker_label: Optional[str] = None


# ── Area Personale helpers ────────────────────────────────────────────────────

def _self_psychometric_empty(psy: Any) -> bool:
    if not isinstance(psy, dict) or not psy:
        return True
    hf = psy.get("human_factors")
    if isinstance(hf, dict) and hf:
        return False
    fp = psy.get("conversational_fingerprint")
    if isinstance(fp, dict) and fp:
        return False
    bi = psy.get("personal_behavioral_identity")
    if isinstance(bi, dict) and (
        bi.get("personality_traits")
        or bi.get("values")
        or bi.get("communication_style")
    ):
        return False
    if psy.get("psychometric_profiles"):
        return False
    return True


async def _personal_area_payload(db: AsyncSession, area: dict) -> dict:
    """Attach self_psychometric slice for frontend twin dashboard."""
    from app.services.personal_area_service import load_self_psychometric

    out = dict(area) if isinstance(area, dict) else {}
    try:
        out["self_psychometric"] = await load_self_psychometric(db, out)
    except Exception:
        out["self_psychometric"] = None
    return out


@router.get("/me/personal-area")
async def get_personal_area(
    current_user: User = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
):
    """Return Area Personale; auto-link self twin and refresh when meetings/links are newer."""
    from app.services.personal_area_service import (
        enrich_self_twin_psychometrics,
        ensure_personal_area_from_meetings,
        ensure_self_contact,
        get_personal_area_from_settings,
        should_refresh_personal_area,
    )

    result = await db.execute(select(User).where(User.id == current_user.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    try:
        area = await ensure_self_contact(db, user)
        result = await db.execute(select(User).where(User.id == current_user.id))
        user = result.scalar_one_or_none() or user
        if await should_refresh_personal_area(db, user.id, area):
            area = await ensure_personal_area_from_meetings(db, user)
    except Exception:
        area = get_personal_area_from_settings(user.settings)

    area = area if isinstance(area, dict) else {}
    payload = await _personal_area_payload(db, area)

    # Backfill self twin psychometrics when snapshot is fresh but profile was never enriched
    # (e.g. feature shipped after last meeting). Cooldown lives inside enrich_*.
    if area.get("self_contact_id") and _self_psychometric_empty(payload.get("self_psychometric")):
        try:
            await enrich_self_twin_psychometrics(db, user, run_extraction=True)
            payload = await _personal_area_payload(db, area)
        except Exception:
            pass

    return {"personal_area": payload}


def _apply_situazione_override(area: dict, text: Optional[str]) -> dict:
    """Write user-edited sintesi into snapshot + path."""
    if text is None:
        return area
    sit = str(text or "").strip()
    snap = dict(area.get("snapshot") or {})
    path = dict(area.get("path") or {})
    snap["situazione"] = sit
    path["situazione"] = sit
    area["snapshot"] = snap
    area["path"] = path
    return area


@router.patch("/me/personal-area")
async def patch_personal_area(
    data: PersonalAreaPatch,
    current_user: User = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
):
    """Update goals / self_contact_id / personal_links / situazione. Links refresh by default."""
    from app.services.personal_area_service import (
        get_personal_area_from_settings,
        link_self_speaker,
        persist_personal_area,
        save_personal_links_and_refresh,
    )

    result = await db.execute(select(User).where(User.id == current_user.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if data.self_contact_id:
        try:
            area = await link_self_speaker(db, user, contact_id=data.self_contact_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "ok", "personal_area": await _personal_area_payload(db, area)}

    if data.personal_links is not None:
        do_refresh = True if data.refresh_snapshot is None else bool(data.refresh_snapshot)
        if do_refresh:
            from app.services.ai_usage import enforce_ai_budget, set_usage_context

            await enforce_ai_budget(db, current_user)
            set_usage_context(current_user.id, "personal_area")
            area = await save_personal_links_and_refresh(db, user, data.personal_links)
        else:
            area = get_personal_area_from_settings(user.settings)
            from app.services.personal_area_service import normalize_personal_links

            area["personal_links"] = normalize_personal_links(data.personal_links)
            area = await persist_personal_area(db, user, area)

        if data.goal or data.situazione is not None:
            # Prefer the just-saved area; fall back to settings if needed
            if not isinstance(area, dict):
                await db.refresh(user)
                area = get_personal_area_from_settings(user.settings)
            else:
                area = dict(area)
            if data.goal:
                goals = list(area.get("goals") or [])
                if not goals:
                    from app.services.personal_area_service import empty_personal_area

                    goals = empty_personal_area()["goals"]
                g0 = dict(goals[0])
                if data.goal.title is not None:
                    g0["title"] = data.goal.title.strip()
                if data.goal.description is not None:
                    g0["description"] = data.goal.description.strip()
                if data.goal.progress is not None:
                    g0["progress"] = max(0, min(100, int(data.goal.progress)))
                if data.goal.current_step is not None:
                    g0["current_step"] = max(1, min(5, int(data.goal.current_step)))
                area["goals"] = [g0] + list(goals[1:])
            if data.situazione is not None:
                area = _apply_situazione_override(area, data.situazione)
            area = await persist_personal_area(db, user, area)

        return {"status": "ok", "personal_area": await _personal_area_payload(db, area)}

    area = get_personal_area_from_settings(user.settings)
    if data.clear_self_contact:
        area["self_contact_id"] = None
        area["setup_needed"] = True
    if data.situazione is not None:
        area = _apply_situazione_override(area, data.situazione)
    if data.goal:
        goals = list(area.get("goals") or [])
        if not goals:
            from app.services.personal_area_service import empty_personal_area

            goals = empty_personal_area()["goals"]
        g0 = dict(goals[0])
        if data.goal.title is not None:
            g0["title"] = data.goal.title.strip()
        if data.goal.description is not None:
            g0["description"] = data.goal.description.strip()
        if data.goal.progress is not None:
            g0["progress"] = max(0, min(100, int(data.goal.progress)))
        if data.goal.current_step is not None:
            step_n = max(1, min(5, int(data.goal.current_step)))
            g0["current_step"] = step_n
            steps = list(g0.get("steps") or [])
            for i, st in enumerate(steps):
                if not isinstance(st, dict):
                    continue
                idx = i + 1
                st = dict(st)
                st["status"] = "done" if idx < step_n else ("current" if idx == step_n else "pending")
                steps[i] = st
            g0["steps"] = steps
        area["goals"] = [g0] + list(goals[1:])

    saved = await persist_personal_area(db, user, area)
    return {"status": "ok", "personal_area": await _personal_area_payload(db, saved)}


@router.post("/me/personal-area/link-self")
async def link_personal_area_self(
    data: PersonalAreaLinkSelfBody,
    current_user: User = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
):
    """Collega la tua voce: auto-ensure self, or set contact_id / meeting speaker label."""
    from app.services.personal_area_service import ensure_self_contact, link_self_speaker

    result = await db.execute(select(User).where(User.id == current_user.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Empty body → auto-create / resolve self twin from account
    if not data.contact_id and not (data.meeting_id and data.speaker_label):
        area = await ensure_self_contact(db, user)
        return {"status": "ok", "personal_area": await _personal_area_payload(db, area)}

    try:
        # Speaker-only link still needs a self contact for map persistence
        if data.meeting_id and data.speaker_label and not data.contact_id:
            area = await ensure_self_contact(db, user)
            result = await db.execute(select(User).where(User.id == current_user.id))
            user = result.scalar_one_or_none() or user
            area = await link_self_speaker(
                db,
                user,
                contact_id=area.get("self_contact_id"),
                meeting_id=data.meeting_id,
                speaker_label=data.speaker_label,
            )
        else:
            area = await link_self_speaker(
                db,
                user,
                contact_id=data.contact_id,
                meeting_id=data.meeting_id,
                speaker_label=data.speaker_label,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok", "personal_area": await _personal_area_payload(db, area)}


@router.post("/me/personal-area/refresh")
async def refresh_personal_area(
    current_user: User = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
):
    """Manual twin refresh: re-aggregate meetings where self speaker is known."""
    from app.services.ai_usage import enforce_ai_budget, set_usage_context
    from app.services.personal_area_service import rebuild_snapshot_from_meetings

    await enforce_ai_budget(db, current_user)
    set_usage_context(current_user.id, "personal_area")
    result = await db.execute(select(User).where(User.id == current_user.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    area = await rebuild_snapshot_from_meetings(db, user)
    return {"status": "ok", "personal_area": await _personal_area_payload(db, area)}


@router.post("/me/personal-area/ricalcola-percorso")
async def ricalcola_percorso(
    current_user: User = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
):
    """Rate-limited AI rewrite of 5-step path + weekly next steps."""
    from app.services.ai_usage import enforce_ai_budget, set_usage_context
    from app.services.personal_area_service import recalculate_path

    await enforce_ai_budget(db, current_user)
    set_usage_context(current_user.id, "personal_area")
    result = await db.execute(select(User).where(User.id == current_user.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    area, err = await recalculate_path(db, user, force=bool(current_user.is_superuser))
    if err:
        raise HTTPException(status_code=429, detail=err)
    return {"status": "ok", "personal_area": await _personal_area_payload(db, area)}


@router.patch("/me")
async def update_current_user(
    data: UserMeUpdate,
    current_user: User = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
):
    """Update profile name, email, and/or app passwords (real / mock / purge)."""

    def _pw_nonempty(s: str | None) -> bool:
        return s is not None and str(s).strip() != ""

    if (
        data.full_name is None
        and data.email is None
        and not _pw_nonempty(data.new_password)
        and not _pw_nonempty(data.new_mock_password)
        and not _pw_nonempty(data.new_purge_password)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nessun campo da aggiornare",
        )

    result = await db.execute(select(User).where(User.id == current_user.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if data.email is not None:
        other = await db.execute(select(User).where(User.email == data.email, User.id != user.id))
        if other.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email già registrata",
            )
        user.email = data.email

    if data.full_name is not None:
        user.full_name = data.full_name

    if _pw_nonempty(data.new_password):
        if len(data.new_password or "") < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="La password deve avere almeno 8 caratteri",
            )
        new_hash = get_password_hash(data.new_password or "")
        if _me_update_targets_real_estate(data.app):
            if user.re_real_password_hash:
                user.re_real_password_hash = new_hash
            elif user.re_mock_password_hash:
                user.re_mock_password_hash = new_hash
            if user.password_hash:
                user.password_hash = new_hash
        else:
            user.po_real_password_hash = new_hash
            user.password_hash = new_hash

    if _pw_nonempty(data.new_mock_password):
        if len(data.new_mock_password or "") < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="La password simulata deve avere almeno 8 caratteri",
            )
        mh = get_password_hash(data.new_mock_password or "")
        if _me_update_targets_real_estate(data.app):
            user.re_mock_password_hash = mh
        else:
            user.po_mock_password_hash = mh

    if _pw_nonempty(data.new_purge_password):
        if len(data.new_purge_password or "") < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="La password di eliminazione contenuti deve avere almeno 8 caratteri",
            )
        ph = get_password_hash(data.new_purge_password or "")
        if _me_update_targets_real_estate(data.app):
            user.re_purge_password_hash = ph
        else:
            user.po_purge_password_hash = ph

    await db.commit()
    await db.refresh(user)
    return {
        "id": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "is_active": user.is_active,
        "is_superuser": user.is_superuser,
        "re_has_real": bool(user.re_real_password_hash),
        "re_has_mock": bool(user.re_mock_password_hash),
        "re_has_purge": bool(user.re_purge_password_hash),
        "po_has_real": bool(user.po_real_password_hash),
        "po_has_mock": bool(user.po_mock_password_hash),
        "po_has_purge": bool(user.po_purge_password_hash),
    }


@router.delete("/me")
async def delete_current_user(
    body: UserMeDelete,
    current_user: User = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
):
    """Delete the authenticated user after password confirmation."""
    result = await db.execute(select(User).where(User.id == current_user.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if not _password_matches_any_political_or_legacy(user, body.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Password non corretta",
        )

    uid = user.id

    from app.models.tag import Tag, InterestGroup

    await db.execute(sa_delete(Appointment).where(Appointment.created_by == uid))
    await db.execute(sa_delete(Meeting).where(Meeting.created_by == uid))
    await db.execute(sa_delete(Contact).where(Contact.created_by == uid))
    await db.execute(sa_delete(Project).where(or_(Project.owner_id == uid, Project.created_by == uid)))
    await db.execute(sa_delete(Property).where(Property.created_by == uid))
    await db.execute(sa_delete(RealEstateClient).where(RealEstateClient.created_by == uid))
    # Interest groups reference tags — delete groups before tags
    await db.execute(sa_delete(InterestGroup).where(InterestGroup.created_by == uid))
    await db.execute(sa_delete(Tag).where(Tag.created_by == uid))
    await db.execute(
        sa_update(MeetingModelType)
        .where(MeetingModelType.created_by == uid)
        .values(created_by=None)
    )
    await db.execute(sa_update(Task).where(Task.created_by == uid).values(created_by=None))
    await db.execute(sa_delete(User).where(User.id == uid))
    await db.commit()
    return {"status": "deleted"}


