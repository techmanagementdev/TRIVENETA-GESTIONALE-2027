"""
Political/OSINT router
"""

from fastapi import APIRouter, Depends, HTTPException, status, UploadFile, File, Query, Form
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, and_, delete, not_, func
from pydantic import BaseModel, EmailStr, validator
from typing import Any, Optional, List, Dict, Tuple
from uuid import UUID
from collections import defaultdict
import json
import math
import re
import pandas as pd
import io

from app.database import get_db
from app.models.user import User
from app.models.contact import Contact, OSINTData, ContactDocument
from app.models.tag import ContactTag, Tag, InterestGroup, ContactInterestGroup
from app.models.psychometric import PsychometricProfile, CommunicationStrategy, QuestionnaireResponse, Questionnaire
from app.models.meeting import Meeting, MeetingParticipant, MeetingDocument, MeetingAnalysis
from app.models.property import Appointment
from app.core.security import verify_token
from datetime import datetime, timedelta, timezone

from app.utils.datetime_api import datetime_to_api_iso
from app.utils.political_b2_storage import audio_playback_url_from_stored
from app.services.telegram_invite_link import (
    attach_telegram_invite_links,
    get_telegram_bot_username_for_links,
    telegram_invite_url,
)
from app.services.meeting_cleanup import purge_meeting_record
from app.services.contact_access import (
    contact_accessible_filter,
    fetch_accessible_contact,
    assert_contact_writable,
    import_dedupe_scope_filter,
)
from app.services.tag_access import (
    fetch_accessible_interest_group,
    fetch_accessible_tag,
    interest_group_accessible_filter,
    tag_accessible_filter,
)
from app.services.appointment_access import (
    appointment_accessible_filter,
    fetch_accessible_appointment,
)
from app.services.meeting_access import meeting_accessible_filter
from app.services.contact_geocode import (
    GEOCODE_STATUS_PENDING,
    apply_address_change,
    clear_geocode,
    geocode_one_contact,
    mark_geocode_pending,
    process_geocode_batch,
    request_geocode_kick,
)

router = APIRouter()


async def _require_contact(
    db: AsyncSession,
    contact_id: UUID,
    user: User,
    *,
    write: bool = False,
) -> Contact:
    contact = await fetch_accessible_contact(db, contact_id, user)
    if write:
        assert_contact_writable(contact, user)
    return contact

def _empty_str_to_none(v):
    """Autosave often sends "" for cleared fields; EmailStr rejects that with 422."""
    if v is None:
        return None
    if isinstance(v, str) and not v.strip():
        return None
    return v


class ContactCreate(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[EmailStr] = None
    telegram_chat_id: Optional[str] = None
    telegram_username: Optional[str] = None
    address: Optional[str] = None
    province: Optional[str] = None
    notes: Optional[str] = None

    _normalize_email = validator("email", pre=True, allow_reuse=True)(_empty_str_to_none)
    _normalize_phone = validator("phone", pre=True, allow_reuse=True)(_empty_str_to_none)

class ContactUpdate(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[EmailStr] = None
    telegram_chat_id: Optional[str] = None
    telegram_username: Optional[str] = None
    address: Optional[str] = None
    province: Optional[str] = None
    notes: Optional[str] = None
    confidence_level: Optional[str] = None
    # When set (e.g. from address autocomplete), coordinates are stored without calling geocode again.
    latitude: Optional[float] = None
    longitude: Optional[float] = None

    _normalize_email = validator("email", pre=True, allow_reuse=True)(_empty_str_to_none)
    _normalize_phone = validator("phone", pre=True, allow_reuse=True)(_empty_str_to_none)

def _form_bool(v: Optional[str]) -> bool:
    if v is None or not str(v).strip():
        return False
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _import_dedupe_key_first_name(value: Optional[object]) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    s = str(value).strip().lower()
    return s


def _import_dedupe_key_phone_digits(value: Optional[object]) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return re.sub(r"\D", "", str(value))


@router.post("/contacts/import")
async def import_contacts(
    file: UploadFile = File(...),
    column_mapping: Optional[str] = Form(None),
    skip_geocode: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Import contacts from CSV/Excel file with column mapping"""
    import json

    # skip_geocode kept for API compatibility; geocoding is always async via geocode_status.
    _ = _form_bool(skip_geocode)

    content = await file.read()
    mapping = None
    if column_mapping:
        try:
            mapping = json.loads(column_mapping)
        except:
            pass
    
    filename = (file.filename or "").lower()

    # Detect file type
    if filename.endswith(('.vcf', '.vcard')):
        # Parse vCard file
        from app.utils.vcard_parser import parse_vcard_file, vcard_to_dataframe_format
        
        content_str = content.decode('utf-8', errors='ignore')
        parsed_contacts = parse_vcard_file(content_str)
        
        if not parsed_contacts:
            raise HTTPException(status_code=400, detail="Nessun contatto trovato nel file vCard")
        
        # Convert to DataFrame format
        columns, formatted_contacts = vcard_to_dataframe_format(parsed_contacts)
        
        # Create DataFrame from parsed contacts
        df = pd.DataFrame(formatted_contacts)
        
        # If no mapping provided, use automatic mapping for vCard
        if not mapping:
            # vCard already has structured data, create mapping automatically
            mapping = {}
            for col in columns:
                # Map standard vCard fields
                if col == 'first_name':
                    mapping['first_name'] = 'first_name'
                elif col == 'last_name':
                    mapping['last_name'] = 'last_name'
                elif col == 'full_name' and 'first_name' not in mapping:
                    # Use full_name if first_name/last_name not available
                    mapping['first_name'] = 'full_name'
                elif col == 'phone':
                    mapping['phone'] = 'phone'
                elif col == 'email':
                    mapping['email'] = 'email'
                elif col == 'address':
                    mapping['address'] = 'address'
            
    elif filename.endswith('.csv'):
        df = pd.read_csv(io.BytesIO(content), header=0, encoding="utf-8-sig")
    elif filename.endswith(('.xlsx', '.xls')):
        df = pd.read_excel(io.BytesIO(content), header=0)
    else:
        raise HTTPException(status_code=400, detail="Unsupported file format. Use CSV, Excel (.xlsx, .xls), or vCard (.vcf, .vcard)")
    
    def clean_text(text):
        """Clean special characters from text (addresses, zones, etc.)"""
        if pd.isna(text) or not text:
            return None
        # Remove special characters like |, ", and other unwanted characters
        cleaned = str(text).strip()
        # Remove common unwanted characters
        cleaned = cleaned.replace('|', '').replace('"', '').replace("'", '').strip()
        # Remove trailing dashes and spaces
        cleaned = cleaned.rstrip(' -').strip()
        return cleaned if cleaned else None

    # Map (normalized first name, phone digits) -> contact id for upsert within this import + DB
    dup_map: Dict[Tuple[str, str], UUID] = {}
    existing_rows = await db.execute(
        select(Contact.id, Contact.first_name, Contact.phone).where(
            Contact.first_name.is_not(None),
            Contact.phone.is_not(None),
            import_dedupe_scope_filter(current_user.id),
        )
    )
    for row in existing_rows.all():
        cid, fn, ph = row[0], row[1], row[2]
        fnk = _import_dedupe_key_first_name(fn)
        pdk = _import_dedupe_key_phone_digits(ph)
        if fnk and pdk and (fnk, pdk) not in dup_map:
            dup_map[(fnk, pdk)] = cid

    # Import file columns: full replace for these (missing in row -> NULL in DB)
    CORE_IMPORT_OVERWRITE_FIELDS = (
        "first_name",
        "last_name",
        "phone",
        "email",
        "address",
        "province",
        "notes",
    )
    EXTRA_IMPORT_FIELDS = ("telegram_chat_id", "telegram_username")

    async def enqueue_address_geocode(target: Contact, addr: Optional[str], prov: Optional[str]) -> None:
        """Never sync-geocode during import — mark pending for the background worker."""
        if not addr or not str(addr).strip():
            clear_geocode(target)
            return
        target.address = addr
        if prov is not None:
            target.province = prov
        mark_geocode_pending(target, clear_coords=True)

    imported = []
    imported_contacts = []
    created_count = 0
    updated_count = 0
    geocode_enqueued = 0
    for _, row in df.iterrows():
        contact_data = {}
        
        if mapping:
            # Use column mapping: mapping is { "field_key": "column_name" }
            for field_key, col_name in mapping.items():
                if col_name in df.columns and pd.notna(row[col_name]):
                    value = str(row[col_name]).strip()
                    # Clean address and province fields
                    if field_key in ['address', 'province']:
                        value = clean_text(value) or value
                    if value:  # Only add non-empty values
                        contact_data[field_key] = value
            
            # Special handling: if full_name is mapped to first_name, split it
            if 'first_name' in contact_data and 'full_name' in df.columns and pd.notna(row.get('full_name', None)):
                full_name = str(row['full_name']).strip()
                if full_name and not contact_data.get('last_name'):
                    # Split full_name if we don't have last_name
                    name_parts = full_name.split()
                    if len(name_parts) >= 2:
                        contact_data['first_name'] = name_parts[0]
                        contact_data['last_name'] = ' '.join(name_parts[1:])
                    elif len(name_parts) == 1:
                        contact_data['first_name'] = name_parts[0]
        else:
            # Fall back to default mapping (column name -> field name)
            # For vCard files, columns are already in standard format (first_name, last_name, etc.)
            # For CSV/Excel, use Italian/English keyword mapping
            default_mapping = {
                'nome': 'first_name',
                'name': 'first_name',
                'first_name': 'first_name',  # vCard standard
                'cognome': 'last_name',
                'surname': 'last_name',
                'last_name': 'last_name',  # vCard standard
                'full_name': 'first_name',  # vCard: use full_name as first_name if no first_name
                'telefono': 'phone',
                'phone': 'phone',
                'tel': 'phone',
                'email': 'email',
                'indirizzo': 'address',
                'address': 'address',
                'provincia': 'province',
                'province': 'province'
            }
            
            # Special handling for vCard: if full_name exists but first_name doesn't, use full_name
            if 'full_name' in df.columns and pd.notna(row.get('full_name', None)):
                if 'first_name' not in contact_data or not contact_data.get('first_name'):
                    full_name = str(row['full_name']).strip()
                    name_parts = full_name.split()
                    if name_parts:
                        contact_data['first_name'] = name_parts[0]
                        if len(name_parts) > 1:
                            contact_data['last_name'] = ' '.join(name_parts[1:])
            
            for col in df.columns:
                mapped_field = default_mapping.get(col.lower(), None)
                if mapped_field and pd.notna(row[col]):
                    value = str(row[col]).strip()
                    # Skip if we already have this field from full_name processing
                    if mapped_field == 'first_name' and 'first_name' in contact_data:
                        continue
                    # Clean address and province fields
                    if mapped_field in ['address', 'province']:
                        value = clean_text(value) or value
                    if value:  # Only add non-empty values
                        contact_data[mapped_field] = value
        
        if contact_data:
            fnk = _import_dedupe_key_first_name(contact_data.get("first_name"))
            pdk = _import_dedupe_key_phone_digits(contact_data.get("phone"))
            if fnk and pdk and (fnk, pdk) in dup_map:
                contact_id = dup_map[(fnk, pdk)]
                existing = await db.get(Contact, contact_id)
                if existing is None or existing.created_by != current_user.id:
                    dup_map.pop((fnk, pdk), None)
                else:
                    for field in CORE_IMPORT_OVERWRITE_FIELDS:
                        setattr(existing, field, contact_data.get(field))
                    for field in EXTRA_IMPORT_FIELDS:
                        if field in contact_data:
                            setattr(existing, field, contact_data[field])

                    if not existing.address:
                        clear_geocode(existing)
                    else:
                        await enqueue_address_geocode(
                            existing,
                            existing.address,
                            existing.province,
                        )
                        geocode_enqueued += 1

                    await db.flush()
                    imported_contacts.append(
                        {
                            "id": str(existing.id),
                            "first_name": existing.first_name,
                            "last_name": existing.last_name,
                            "phone": existing.phone,
                            "email": existing.email,
                            "address": existing.address,
                            "province": existing.province,
                            "geocode_status": existing.geocode_status,
                        }
                    )
                    imported.append(contact_data)
                    updated_count += 1
                    continue

            new_contact = Contact(
                **contact_data,
                confidence_level='low',
                enrichment_status='pending',
                created_by=current_user.id
            )
            db.add(new_contact)
            await db.flush()  # Flush to get the ID

            await enqueue_address_geocode(
                new_contact,
                contact_data.get("address"),
                contact_data.get("province"),
            )
            if new_contact.geocode_status == GEOCODE_STATUS_PENDING:
                geocode_enqueued += 1
            await db.flush()

            imported_contacts.append({
                "id": str(new_contact.id),
                "first_name": new_contact.first_name,
                "last_name": new_contact.last_name,
                "phone": new_contact.phone,
                "email": new_contact.email,
                "address": new_contact.address,
                "province": new_contact.province,
                "geocode_status": new_contact.geocode_status,
            })
            imported.append(contact_data)
            created_count += 1
            if fnk and pdk:
                dup_map[(fnk, pdk)] = new_contact.id

    await db.commit()
    if geocode_enqueued > 0:
        request_geocode_kick()
    return {
        "imported": created_count,
        "updated": updated_count,
        "contacts": imported_contacts,
        "geocode_enqueued": geocode_enqueued,
        "geocode_note": (
            "La geocodifica gira in background; i punti appariranno sulla mappa al prossimo aggiornamento."
            if geocode_enqueued
            else None
        ),
    }

@router.get("/contacts")
async def list_contacts(
    skip: int = 0,
    limit: int = Query(100, ge=1, le=500),
    search: Optional[str] = None,
    phone: Optional[str] = None,
    province: Optional[str] = None,
    confidence_level: Optional[str] = None,
    enrichment_status: Optional[str] = None,
    tag: Optional[str] = None,
    tags_any: Optional[str] = Query(
        None,
        description="Comma-separated tag UUIDs; contact matches if it has any of these tags",
    ),
    interest_group_id: Optional[UUID] = Query(
        None,
        description="When set, only contacts in this interest group; response includes group_role",
    ),
    include_meta: bool = Query(
        False,
        description="Include tags list and primary_profile_type per contact (extra queries)",
    ),
    near_lat: Optional[float] = None,
    near_lng: Optional[float] = None,
    near_km: Optional[float] = None,
    map_south: Optional[float] = None,
    map_north: Optional[float] = None,
    map_west: Optional[float] = None,
    map_east: Optional[float] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """List contacts with filters (search matches name, email, phone, address; phone digits are normalized)."""
    # Mock mode short-circuit: return 3 realistic sample contacts
    if getattr(current_user, "auth_mode", None) == "mock":
        mock_rows = [
            {
                "id": "00000000-0000-0000-0000-00000000p301",
                "first_name": "Giulia",
                "last_name": "Ferrari",
                "phone": "+39 351 223 9901",
                "email": "g.ferrari@example.com",
                "address": "Piazza della Signoria, Firenze",
                "province": "FI",
                "latitude": 43.7696,
                "longitude": 11.2558,
                "confidence_level": "green",
                "enrichment_status": "mock",
            },
            {
                "id": "00000000-0000-0000-0000-00000000p302",
                "first_name": "Luca",
                "last_name": "Romano",
                "phone": "+39 347 880 4412",
                "email": "l.romano@example.com",
                "address": "Via Toledo 118, Napoli",
                "province": "NA",
                "latitude": 40.8401,
                "longitude": 14.2525,
                "confidence_level": "yellow",
                "enrichment_status": "mock",
            },
            {
                "id": "00000000-0000-0000-0000-00000000p303",
                "first_name": "Chiara",
                "last_name": "Marini",
                "phone": "+39 338 555 7712",
                "email": "c.marini@example.com",
                "address": "Via del Corso 320, Roma",
                "province": "RM",
                "latitude": 41.9028,
                "longitude": 12.4964,
                "confidence_level": "orange",
                "enrichment_status": "mock",
            },
        ]
        if (
            map_south is not None
            and map_north is not None
            and map_west is not None
            and map_east is not None
        ):
            lo_lat = min(float(map_south), float(map_north))
            hi_lat = max(float(map_south), float(map_north))
            lo_lng = min(float(map_west), float(map_east))
            hi_lng = max(float(map_west), float(map_east))

            def _in_map_box(c):
                lat, lng = c.get("latitude"), c.get("longitude")
                if lat is None or lng is None:
                    return False
                return lo_lat <= float(lat) <= hi_lat and lo_lng <= float(lng) <= hi_lng

            mock_rows = [c for c in mock_rows if _in_map_box(c)]
        for row in mock_rows:
            if include_meta:
                row["tags"] = []
                row["primary_profile_type"] = None
                row["interest_groups"] = []
            if interest_group_id:
                row["group_role"] = "member"
        await attach_telegram_invite_links(mock_rows)
        return mock_rows
    query = select(Contact).where(contact_accessible_filter(current_user.id))
    
    filters = []
    if search:
        search = search.strip()
    if search:
        search_conds = [
            Contact.first_name.ilike(f"%{search}%"),
            Contact.last_name.ilike(f"%{search}%"),
            Contact.phone.ilike(f"%{search}%"),
            Contact.email.ilike(f"%{search}%"),
            Contact.address.ilike(f"%{search}%"),
        ]
        digits_only = re.sub(r"\D", "", search)
        if len(digits_only) >= 3:
            phone_digits = func.regexp_replace(Contact.phone, r"[^0-9]", "", "g")
            search_conds.append(phone_digits.like(f"%{digits_only}%"))
        filters.append(or_(*search_conds))
    if phone:
        phone = phone.strip()
        phone_conds = [Contact.phone.ilike(f"%{phone}%")]
        pdigits = re.sub(r"\D", "", phone)
        if len(pdigits) >= 3:
            phone_digits = func.regexp_replace(Contact.phone, r"[^0-9]", "", "g")
            phone_conds.append(phone_digits.like(f"%{pdigits}%"))
        filters.append(or_(*phone_conds))
    if province:
        filters.append(Contact.province == province)
    if confidence_level:
        filters.append(Contact.confidence_level == confidence_level)
    if enrichment_status:
        filters.append(Contact.enrichment_status == enrichment_status)
    tag_uuid_list: List[UUID] = []
    if tags_any and tags_any.strip():
        for part in tags_any.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                tag_uuid_list.append(UUID(part))
            except ValueError:
                pass
    if tag_uuid_list:
        owned_tags = (
            await db.execute(
                select(Tag.id).where(
                    Tag.id.in_(tag_uuid_list),
                    tag_accessible_filter(current_user.id),
                )
            )
        ).scalars().all()
        if owned_tags:
            filters.append(
                Contact.id.in_(
                    select(ContactTag.contact_id).where(ContactTag.tag_id.in_(list(owned_tags)))
                )
            )
        else:
            filters.append(Contact.id.is_(None))  # no accessible tags → empty result
    elif tag:
        try:
            tag_uuid = UUID(tag)
            owned = await db.execute(
                select(Tag.id).where(Tag.id == tag_uuid, tag_accessible_filter(current_user.id))
            )
            if owned.scalar_one_or_none() is not None:
                filters.append(
                    Contact.id.in_(
                        select(ContactTag.contact_id).where(ContactTag.tag_id == tag_uuid)
                    )
                )
            else:
                filters.append(Contact.id.is_(None))
        except ValueError:
            pass
    if interest_group_id:
        await fetch_accessible_interest_group(db, interest_group_id, current_user)
        filters.append(
            Contact.id.in_(
                select(ContactInterestGroup.contact_id).where(
                    ContactInterestGroup.interest_group_id == interest_group_id
                )
            )
        )
    if near_lat is not None and near_lng is not None and near_km is not None and near_km > 0:
        lat_rad = math.radians(float(near_lat))
        dlat = float(near_km) / 111.0
        cos_lat = math.cos(lat_rad)
        dlng = float(near_km) / (111.0 * max(abs(cos_lat), 0.2))
        lat = float(near_lat)
        lng = float(near_lng)
        filters.extend(
            [
                Contact.latitude.isnot(None),
                Contact.longitude.isnot(None),
                Contact.latitude.between(lat - dlat, lat + dlat),
                Contact.longitude.between(lng - dlng, lng + dlng),
            ]
        )
    if (
        map_south is not None
        and map_north is not None
        and map_west is not None
        and map_east is not None
    ):
        lo_lat = min(float(map_south), float(map_north))
        hi_lat = max(float(map_south), float(map_north))
        lo_lng = min(float(map_west), float(map_east))
        hi_lng = max(float(map_west), float(map_east))
        filters.extend(
            [
                Contact.latitude.isnot(None),
                Contact.longitude.isnot(None),
                Contact.latitude.between(lo_lat, hi_lat),
                Contact.longitude.between(lo_lng, hi_lng),
            ]
        )
    
    if filters:
        query = query.where(and_(*filters))
    
    query = query.order_by(
        Contact.last_name.asc().nulls_last(),
        Contact.first_name.asc().nulls_last(),
        Contact.id.asc(),
    )
    query = query.offset(skip).limit(limit)
    result = await db.execute(query)
    contacts = result.scalars().all()

    contact_ids = [c.id for c in contacts]
    tag_map: dict = defaultdict(list)
    prof_map: dict = {}
    role_map: dict = {}
    membership_map: dict = defaultdict(list)

    if contact_ids and include_meta:
        tr = await db.execute(
            select(ContactTag, Tag)
            .join(Tag)
            .where(ContactTag.contact_id.in_(contact_ids))
        )
        for ct, tg in tr.all():
            tag_map[ct.contact_id].append(
                {
                    "tag_id": str(tg.id),
                    "tag_name": tg.name,
                    "category": tg.category,
                }
            )
        pr = await db.execute(
            select(
                PsychometricProfile.contact_id,
                PsychometricProfile.profile_type,
                PsychometricProfile.source,
            ).where(PsychometricProfile.contact_id.in_(contact_ids))
        )
        prof_by_cid: Dict = defaultdict(list)
        for cid, ptype, src in pr.all():
            prof_by_cid[cid].append((src or "", ptype))
        for cid, items in prof_by_cid.items():
            manual = next((p for s, p in items if s == "gruppi_inline"), None)
            prof_map[cid] = manual if manual is not None else (items[0][1] if items else None)
        igr = await db.execute(
            select(ContactInterestGroup, InterestGroup)
            .join(InterestGroup, InterestGroup.id == ContactInterestGroup.interest_group_id)
            .where(ContactInterestGroup.contact_id.in_(contact_ids))
            .order_by(
                ContactInterestGroup.created_at.desc().nulls_last(),
                InterestGroup.name.asc(),
            )
        )
        for cig, ig in igr.all():
            membership_map[cig.contact_id].append(
                {
                    "interest_group_id": str(ig.id),
                    "name": ig.name,
                    "role": cig.role,
                    "joined_at": datetime_to_api_iso(cig.created_at)
                    if cig.created_at is not None
                    else None,
                }
            )

    if contact_ids and interest_group_id:
        rr = await db.execute(
            select(ContactInterestGroup).where(
                ContactInterestGroup.interest_group_id == interest_group_id,
                ContactInterestGroup.contact_id.in_(contact_ids),
            )
        )
        for cig in rr.scalars().all():
            role_map[cig.contact_id] = cig.role

    # Hide optional self-twin contact from Contatti list (voice matching only).
    self_contact_id = None
    try:
        from app.services.personal_area_service import self_contact_id_for_user

        self_contact_id = self_contact_id_for_user(current_user)
    except Exception:
        self_contact_id = None

    rows = []
    for c in contacts:
        if self_contact_id and str(c.id) == self_contact_id:
            continue
        # Also hide contacts marked is_self_twin in profile_data
        pd = c.profile_data if isinstance(c.profile_data, dict) else {}
        if pd.get("is_self_twin"):
            continue
        item = {
            "id": str(c.id),
            "first_name": c.first_name,
            "last_name": c.last_name,
            "phone": c.phone,
            "email": c.email,
            "telegram_chat_id": c.telegram_chat_id,
            "telegram_username": c.telegram_username,
            "address": c.address,
            "province": c.province,
            "latitude": float(c.latitude) if c.latitude is not None else None,
            "longitude": float(c.longitude) if c.longitude is not None else None,
            "geocode_status": c.geocode_status,
            "geocode_error": c.geocode_error,
            "confidence_level": c.confidence_level,
            "enrichment_status": c.enrichment_status,
            "profile_photo_path": c.profile_photo_path,
        }
        if include_meta:
            item["tags"] = tag_map.get(c.id, [])
            item["primary_profile_type"] = prof_map.get(c.id)
            item["interest_groups"] = membership_map.get(c.id, [])
            work_exps = []
            if c.profile_data and isinstance(c.profile_data, dict):
                work_exps = c.profile_data.get("work_experiences") or []
            current = work_exps[0] if work_exps else {}
            item["current_position"] = current.get("position") or None
            item["current_company"] = current.get("company") or None
        if interest_group_id:
            item["group_role"] = role_map.get(c.id)
        rows.append(item)
    await attach_telegram_invite_links(rows)
    # Soft-kick background geocode for pending contacts (does not block the list response).
    if any(getattr(c, "geocode_status", None) == GEOCODE_STATUS_PENDING for c in contacts):
        request_geocode_kick()
    return rows

@router.post("/contacts")
async def create_contact(
    contact_data: ContactCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Create a new contact"""
    payload = contact_data.dict()
    new_contact = Contact(
        **payload,
        confidence_level='black',  # Manual entry = highest confidence
        enrichment_status='manual',
        created_by=current_user.id
    )
    
    db.add(new_contact)

    # Enqueue geocode when address is set (background worker maps to lat/lng).
    if contact_data.address and str(contact_data.address).strip():
        mark_geocode_pending(new_contact, clear_coords=True)
    else:
        clear_geocode(new_contact)
    
    await db.commit()
    await db.refresh(new_contact)
    if new_contact.geocode_status == GEOCODE_STATUS_PENDING:
        request_geocode_kick()
    
    return {"id": str(new_contact.id), "geocode_status": new_contact.geocode_status}

class GeocodeContactsRequest(BaseModel):
    contact_ids: Optional[List[UUID]] = None
    corrected_address: Optional[str] = None

@router.post("/contacts/{contact_id}/geocode")
async def geocode_contact(
    contact_id: UUID,
    corrected_address: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Geocode a single contact immediately and persist status (edit modal / manual retry)."""
    contact = await _require_contact(db, contact_id, current_user, write=True)

    if corrected_address is not None and str(corrected_address).strip():
        contact.address = corrected_address.strip()

    if not contact.address or not str(contact.address).strip():
        clear_geocode(contact)
        await db.commit()
        raise HTTPException(status_code=400, detail="Contact has no address to geocode")

    mark_geocode_pending(contact, clear_coords=True)
    result = await geocode_one_contact(contact)
    await db.commit()
    await db.refresh(contact)

    if result.get("success"):
        return {
            "success": True,
            "latitude": float(contact.latitude) if contact.latitude is not None else None,
            "longitude": float(contact.longitude) if contact.longitude is not None else None,
            "address": result.get("address"),
            "geocode_status": contact.geocode_status,
        }
    return {
        "success": False,
        "message": contact.geocode_error or result.get("message") or "Geocodifica non riuscita",
        "geocode_status": contact.geocode_status,
        "geocode_error": contact.geocode_error,
    }


@router.post("/contacts/geocode")
async def geocode_contacts(
    request: GeocodeContactsRequest = GeocodeContactsRequest(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Enqueue contacts for geocode and process a limited batch (worker continues the rest)."""
    if request.contact_ids:
        q = select(Contact).where(
            Contact.id.in_(request.contact_ids),
            contact_accessible_filter(current_user.id),
        )
        contacts = (await db.execute(q)).scalars().all()
        for contact in contacts:
            if request.corrected_address and str(request.corrected_address).strip():
                contact.address = request.corrected_address.strip()
            if contact.address and str(contact.address).strip():
                mark_geocode_pending(contact, clear_coords=True)
            else:
                clear_geocode(contact)
        await db.commit()
        request_geocode_kick()
        summary = await process_geocode_batch(
            db,
            limit=min(40, max(1, len(request.contact_ids))),
            contact_ids=list(request.contact_ids),
            only_statuses=(GEOCODE_STATUS_PENDING,),
        )
        return {
            "enqueued": True,
            "geocoded": summary.get("geocoded", 0),
            "failed": summary.get("failed", 0),
            "processed": summary.get("processed", 0),
            "results": summary.get("results", []),
            "total": summary.get("processed", 0),
            "note": "Restano in coda i contatti non ancora processati; il worker continua in background.",
        }

    summary = await process_geocode_batch(db, limit=25)
    request_geocode_kick()
    return {
        "enqueued": True,
        "geocoded": summary.get("geocoded", 0),
        "failed": summary.get("failed", 0),
        "processed": summary.get("processed", 0),
        "results": summary.get("results", []),
        "total": summary.get("processed", 0),
    }


@router.get("/contacts/{contact_id}")
async def get_contact(
    contact_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get contact details with all related data"""
    contact = await _require_contact(db, contact_id, current_user)
    
    # Get tags
    tags_result = await db.execute(
        select(ContactTag, Tag)
        .join(Tag)
        .where(ContactTag.contact_id == contact_id)
    )
    tags = [{
        "tag_id": str(tag.id),
        "tag_name": tag.name,
        "category": tag.category,
        "color": tag.color,
        "level": ct.level
    } for ct, tag in tags_result.all()]
    
    # Get OSINT data
    osint_result = await db.execute(
        select(OSINTData).where(OSINTData.contact_id == contact_id)
    )
    osint_data = osint_result.scalars().all()
    
    # Get psychometric profiles
    psych_result = await db.execute(
        select(PsychometricProfile).where(PsychometricProfile.contact_id == contact_id)
    )
    psychometric_profiles = [{
        "id": str(p.id),
        "profile_type": p.profile_type,
        "scores": p.scores,
        "analysis_text": p.analysis_text,
        "confidence_level": p.confidence_level,
        "source": p.source
    } for p in psych_result.scalars().all()]

    # Get questionnaire results (latest per questionnaire)
    resp_result = await db.execute(
        select(QuestionnaireResponse, Questionnaire)
        .join(Questionnaire, Questionnaire.id == QuestionnaireResponse.questionnaire_id)
        .where(QuestionnaireResponse.contact_id == contact_id)
        .order_by(QuestionnaireResponse.created_at.desc())
    )
    resp_rows = resp_result.all()
    # Group by questionnaire_id, keep latest
    latest_by_qid = {}
    for r, q in resp_rows:
        if r.questionnaire_id not in latest_by_qid:
            latest_by_qid[r.questionnaire_id] = (r, q)
    questionnaire_results = [{
        "id": str(r.id),
        "questionnaire_id": str(r.questionnaire_id),
        "questionnaire_name": q.name,
        "type": q.type,
        "scores": r.scores,
        "meeting_id": str(r.meeting_id) if r.meeting_id else None,
        "created_at": r.created_at.isoformat()
    } for (r, q) in latest_by_qid.values()]
    
    # Get communication strategy
    strategy_result = await db.execute(
        select(CommunicationStrategy)
        .where(CommunicationStrategy.contact_id == contact_id)
        .order_by(CommunicationStrategy.updated_at.desc())
        .limit(1)
    )
    strategy = strategy_result.scalar_one_or_none()
    communication_strategy = {
        "tone_of_voice": strategy.tone_of_voice if strategy else None,
        "topics_of_interest": strategy.topics_of_interest if strategy else [],
        "topics_to_avoid": strategy.topics_to_avoid if strategy else [],
        "key_talking_points": strategy.key_talking_points if strategy else [],
        "recommendations": strategy.recommendations if strategy else {}
    } if strategy else None
    
    # Get documents
    docs_result = await db.execute(
        select(ContactDocument).where(ContactDocument.contact_id == contact_id)
    )
    documents = [{
        "id": str(d.id),
        "file_name": d.file_name,
        "title": d.title,
        "file_path": d.file_path,
        "analysis_data": d.analysis_data
    } for d in docs_result.scalars().all()]
    
    # Get meetings
    meetings_result = await db.execute(
        select(Meeting, MeetingParticipant)
        .join(MeetingParticipant)
        .where(MeetingParticipant.contact_id == contact_id)
    )
    meetings = [{
        "id": str(m.id),
        "title": m.title,
        "start_time": datetime_to_api_iso(m.start_time),
        "transcription_summary": m.transcription_summary,
        "main_topic": m.main_topic
    } for m, _ in meetings_result.all()]

    un = await get_telegram_bot_username_for_links()
    telegram_invite_link = telegram_invite_url(contact.id, un) if un else None

    return {
        "id": str(contact.id),
        "first_name": contact.first_name,
        "last_name": contact.last_name,
        "phone": contact.phone,
        "email": contact.email,
        "telegram_chat_id": contact.telegram_chat_id,
        "telegram_username": contact.telegram_username,
        "telegram_invite_link": telegram_invite_link,
        "address": contact.address,
        "province": contact.province,
        "latitude": float(contact.latitude) if contact.latitude else None,
        "longitude": float(contact.longitude) if contact.longitude else None,
        "geocode_status": contact.geocode_status,
        "geocode_error": contact.geocode_error,
        "geocode_attempts": contact.geocode_attempts,
        "geocoded_at": datetime_to_api_iso(contact.geocoded_at) if contact.geocoded_at else None,
        "profile_photo_path": contact.profile_photo_path,
        "confidence_level": contact.confidence_level,
        "enrichment_status": contact.enrichment_status,
        "notes": contact.notes,
        "tags": tags,
        "osint_data": [{
            "id": str(o.id),
            "source": o.source,
            "confidence_score": float(o.confidence_score) if o.confidence_score else None
        } for o in osint_data],
        "psychometric_profiles": psychometric_profiles,
        "questionnaire_results": questionnaire_results,
        "communication_strategy": communication_strategy,
        "documents": documents,
        "meetings": meetings,
        "profile_data": contact.profile_data or {},
        "gender": contact.gender,
        "birth_date": datetime_to_api_iso(contact.birth_date) if contact.birth_date else None,
        "birth_place": contact.birth_place,
        "marital_status": contact.marital_status,
        "citizenship": contact.citizenship,
        "tax_code": contact.tax_code,
        "emergency_contacts": contact.emergency_contacts or [],
        "created_at": datetime_to_api_iso(contact.created_at) if contact.created_at else None,
        "updated_at": datetime_to_api_iso(contact.updated_at) if contact.updated_at else None,
    }

@router.put("/contacts/{contact_id}")
async def update_contact(
    contact_id: UUID,
    contact_data: ContactUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Update a political contact's basic fields"""
    contact = await _require_contact(db, contact_id, current_user, write=True)

    update_data = contact_data.dict(exclude_unset=True)
    lat_in = update_data.pop("latitude", None) if "latitude" in update_data else None
    lng_in = update_data.pop("longitude", None) if "longitude" in update_data else None
    address_touched = "address" in update_data or "province" in update_data or lat_in is not None or lng_in is not None

    for key, value in update_data.items():
        if key == "telegram_username":
            if value is None:
                contact.telegram_username = None
            else:
                contact.telegram_username = str(value).strip().lstrip("@") or None
            continue
        if key in ("address", "province"):
            continue  # handled below via apply_address_change
        setattr(contact, key, value)

    kick = False
    if address_touched:
        if "province" in update_data:
            contact.province = (update_data["province"] or "").strip() or None
        kick = apply_address_change(
            contact,
            new_address=update_data["address"] if "address" in update_data else contact.address,
            new_province=None,  # already applied above when present
            latitude=lat_in,
            longitude=lng_in,
        )

    await db.commit()
    await db.refresh(contact)
    if kick:
        request_geocode_kick()

    return {
        "id": str(contact.id),
        "first_name": contact.first_name,
        "last_name": contact.last_name,
        "address": contact.address,
        "province": contact.province,
        "phone": contact.phone,
        "email": contact.email,
        "telegram_chat_id": contact.telegram_chat_id,
        "telegram_username": contact.telegram_username,
        "confidence_level": contact.confidence_level,
        "notes": contact.notes,
        "latitude": float(contact.latitude) if contact.latitude is not None else None,
        "longitude": float(contact.longitude) if contact.longitude is not None else None,
        "geocode_status": contact.geocode_status,
        "geocode_error": contact.geocode_error,
    }


class PrimaryProfileTypeBody(BaseModel):
    """Free-text profiling label edited from the Gruppi table (stored as a lightweight profile row)."""
    profile_type: Optional[str] = None


@router.put("/contacts/{contact_id}/primary-profile-type")
async def set_contact_primary_profile_type(
    contact_id: UUID,
    body: PrimaryProfileTypeBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    contact = await _require_contact(db, contact_id, current_user, write=True)

    raw = (body.profile_type or "").strip()
    text = raw[:100] if raw else ""

    await db.execute(
        delete(PsychometricProfile).where(
            PsychometricProfile.contact_id == contact_id,
            PsychometricProfile.source == "gruppi_inline",
        )
    )
    if text:
        db.add(
            PsychometricProfile(
                contact_id=contact_id,
                profile_type=text,
                scores={},
                analysis_text=None,
                confidence_level="medium",
                source="gruppi_inline",
            )
        )
    await db.commit()

    return {"primary_profile_type": text or None}

@router.post("/contacts/{contact_id}/photo")
async def upload_contact_photo(
    contact_id: UUID,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Upload contact profile photo to Backblaze B2 (political bucket)."""
    from app.utils.photo_upload import upload_to_backblaze
    from app.utils.political_b2_storage import political_upload_kwargs, political_bucket_name
    import os

    contact = await _require_contact(db, contact_id, current_user, write=True)

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="File vuoto.")

    from app.services.ai_usage import enforce_storage_budget
    await enforce_storage_budget(db, current_user, extra_bytes=len(content))

    # Sanitise filename and pick MIME type
    original_name = file.filename or "photo.jpg"
    safe_name = os.path.basename(original_name).replace(" ", "_")
    ext = os.path.splitext(safe_name)[1].lower()
    mime = {
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".png": "image/png", ".gif": "image/gif",
        ".webp": "image/webp",
    }.get(ext, file.content_type or "image/jpeg")

    # Upload to Backblaze B2 political bucket — same credentials as meeting docs
    folder = f"contacts/{contact_id}/photo"
    try:
        kw = political_upload_kwargs()
        url = upload_to_backblaze(content, safe_name, folder, mime, **kw)
    except Exception as exc:
        error_msg = str(exc)
        if "B2_POLITICAL" in error_msg or "B2_APPLICATION_KEY" in error_msg:
            raise HTTPException(
                status_code=503,
                detail="Backblaze B2 non configurato. Impostare B2_POLITICAL_BUCKET_NAME e le chiavi.",
            )
        raise HTTPException(status_code=500, detail=f"Upload fallito: {error_msg}")

    if not url:
        raise HTTPException(status_code=500, detail="Upload fallito: nessun URL restituito da B2.")

    contact.profile_photo_path = url
    contact.profile_photo_size = len(content)
    await db.commit()
    return {"status": "uploaded", "file_path": url}

@router.post("/contacts/{contact_id}/documents")
async def upload_contact_document(
    contact_id: UUID,
    file: UploadFile = File(...),
    title: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Upload document for contact"""
    contact = await _require_contact(db, contact_id, current_user, write=True)

    content = await file.read()

    from app.services.ai_usage import enforce_storage_budget
    await enforce_storage_budget(db, current_user, extra_bytes=len(content))

    # Save file
    import os
    from app.core.config import settings

    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    file_path = os.path.join(settings.UPLOAD_DIR, f"{contact_id}_doc_{file.filename}")

    with open(file_path, "wb") as f:
        f.write(content)

    new_doc = ContactDocument(
        contact_id=contact_id,
        file_path=file_path,
        file_name=file.filename,
        title=title or file.filename,
        file_size=len(content),
        mime_type=file.content_type
    )
    
    db.add(new_doc)
    await db.commit()
    await db.refresh(new_doc)
    
    return {"id": str(new_doc.id), "file_name": new_doc.file_name}

class ProfileDataUpdate(BaseModel):
    profile_data: Dict


class OsintEnrichRequest(BaseModel):
    custom_prompt: Optional[str] = None
    report_title: Optional[str] = None
    skip_dashboard: Optional[bool] = None
    # Override search/display name for this run (does not rename the contact record).
    contact_name: Optional[str] = None


@router.put("/contacts/{contact_id}/profile-data")
async def update_contact_profile_data(
    contact_id: UUID,
    body: ProfileDataUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Patch the contact's profile_data JSONB (deep-merge incoming keys into existing)."""
    contact = await _require_contact(db, contact_id, current_user, write=True)

    existing = contact.profile_data or {}
    merged = {**existing, **body.profile_data}
    contact.profile_data = merged
    from sqlalchemy import text as sa_text
    await db.execute(
        sa_text("UPDATE contacts SET profile_data = :data WHERE id = :id"),
        {"data": json.dumps(merged), "id": str(contact_id)},
    )
    await db.commit()
    return {"status": "ok", "profile_data": merged}


@router.post("/contacts/{contact_id}/extract-profile")
async def extract_contact_profile_endpoint(
    contact_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Trigger AI extraction of profile data from all meetings for this contact."""
    from app.services.contact_extraction_service import extract_contact_profile
    from app.services.ai_usage import enforce_ai_budget, set_usage_context
    import json as _json

    contact = await _require_contact(db, contact_id, current_user, write=True)
    await enforce_ai_budget(db, current_user)
    set_usage_context(current_user.id, "contact_extraction")

    contact_name = " ".join(filter(None, [contact.first_name, contact.last_name])) or "Contatto"

    # Fetch the most recent meetings for this contact (newest first).
    # Cap at _HISTORY_DB_LIMIT — older history rarely changes the profile and wastes RAM.
    from app.services.contact_extraction_service import _HISTORY_DB_LIMIT as _EXT_LIMIT
    meetings_result = await db.execute(
        select(Meeting, MeetingParticipant)
        .join(MeetingParticipant)
        .where(MeetingParticipant.contact_id == contact_id)
        .order_by(Meeting.start_time.desc())
        .limit(_EXT_LIMIT)
    )
    meeting_rows = meetings_result.all()
    # Deduplicate: a contact could theoretically have multiple participant rows per meeting
    seen_ids: set = set()
    unique_rows = []
    for row in meeting_rows:
        if row[0].id not in seen_ids:
            seen_ids.add(row[0].id)
            unique_rows.append(row)
    meeting_rows = unique_rows
    meeting_ids = [m.id for m, _ in meeting_rows]

    # Fetch all documents for these meetings
    docs_by_meeting: dict = {}
    if meeting_ids:
        docs_result = await db.execute(
            select(MeetingDocument).where(MeetingDocument.meeting_id.in_(meeting_ids))
        )
        for doc in docs_result.scalars().all():
            docs_by_meeting.setdefault(str(doc.meeting_id), []).append({
                "file_name": doc.file_name,
                "analysis_data": doc.analysis_data or {},
            })

    # All MeetingAnalysis rows are stored with contact_id=None (general analysis per meeting).
    # Fetch them all and pass as general_analysis; _extract_per_person_analysis will filter
    # by contact_id/name inside the per_person array.
    general_analysis_by_meeting: dict = {}
    if meeting_ids:
        gen_result = await db.execute(
            select(MeetingAnalysis).where(
                MeetingAnalysis.meeting_id.in_(meeting_ids),
            )
        )
        for ana in gen_result.scalars().all():
            general_analysis_by_meeting[str(ana.meeting_id)] = ana.data or {}

    meetings_data = []
    for m, mp in meeting_rows:
        mid = str(m.id)
        meetings_data.append({
            "id": mid,
            "title": m.title,
            "start_time": datetime_to_api_iso(m.start_time) if m.start_time else None,
            "end_time": datetime_to_api_iso(m.end_time) if m.end_time else None,
            "main_topic": m.main_topic,
            "description": m.description,
            "transcription": m.transcription,
            "transcription_summary": m.transcription_summary,
            "ai_summary": m.ai_summary,
            "transcription_diarized": m.transcription_diarized,
            "speaker_contact_map": m.speaker_contact_map,
            "documents": docs_by_meeting.get(mid, []),
            "contact_analysis": {},
            "general_analysis": general_analysis_by_meeting.get(mid, {}),
        })


    profile_data = await extract_contact_profile(
        contact_id=str(contact_id),
        contact_name=contact_name,
        meetings=meetings_data,
        existing_profile=contact.profile_data or {},
    )

    # If extraction failed (all models failed), return a clear error
    if profile_data is None:
        # Try to get last_error from logs (not ideal, but better than nothing)
        # Optionally, _openrouter_json could be refactored to return (result, last_error)
        raise HTTPException(status_code=500, detail="AI extraction failed for all models. Check backend logs for details.")

    # Persist via raw SQL to avoid ORM JSONB mutation detection issues
    from sqlalchemy import text as sa_text
    await db.execute(
        sa_text("UPDATE contacts SET profile_data = :data WHERE id = :id"),
        {"data": _json.dumps(profile_data), "id": str(contact_id)},
    )
    await db.commit()

    # Derive relationship-intel cards (strategic / human factors / trends) from meeting analyses
    try:
        from app.services.contact_intel_service import refresh_contact_intel
        await refresh_contact_intel(str(contact_id), db)
        refreshed = await db.execute(
            sa_text("SELECT profile_data FROM contacts WHERE id = :id"),
            {"id": str(contact_id)},
        )
        row = refreshed.fetchone()
        if row and row[0]:
            profile_data = row[0]
    except Exception as intel_exc:
        _log = __import__("logging").getLogger(__name__)
        _log.warning("extract-profile intel refresh failed contact_id=%s: %s", contact_id, intel_exc)

    confidence = profile_data.get("extraction_confidence", "none")
    warning = None
    if confidence == "none":
        from app.core.config import settings as _s
        if not str(getattr(_s, "OPENROUTER_API_KEY", "") or "").strip():
            warning = "OPENROUTER_API_KEY non configurata — nessuna chiamata AI effettuata"
        elif not meetings_data:
            warning = "Nessuna riunione trovata per questo contatto"
        else:
            warning = "AI non ha restituito dati — controlla i log del backend"
    return {"status": "ok", "profile_data": profile_data, "warning": warning}


@router.post("/contacts/{contact_id}/osint-enrich")
async def osint_enrich_contact_endpoint(
    contact_id: UUID,
    body: OsintEnrichRequest = OsintEnrichRequest(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Run unified OSINT enrichment: meetings + web search → dashboard sections + markdown report."""
    from app.services.ai_usage import enforce_ai_budget, set_usage_context
    from app.services.contact_osint_enrichment_service import enrich_contact_osint
    import json as _json
    import logging as _logging

    _log = _logging.getLogger(__name__)

    contact = await _require_contact(db, contact_id, current_user, write=True)
    await enforce_ai_budget(db, current_user)
    set_usage_context(current_user.id, "osint_enrichment")

    stored_name = " ".join(filter(None, [contact.first_name, contact.last_name])) or "Contatto"
    contact_name = (body.contact_name or "").strip() or stored_name
    custom_prompt = (body.custom_prompt or "").strip() or None
    report_title = (body.report_title or "").strip() or None
    # Default: always build structured dashboard unless explicitly skipped.
    skip_dashboard = bool(body.skip_dashboard) if body.skip_dashboard is not None else False

    profile_for_research = dict(contact.profile_data or {})
    if contact.email:
        profile_for_research["email"] = contact.email
    if contact.phone:
        profile_for_research["phone"] = contact.phone

    try:
        enrichment = await enrich_contact_osint(
            db=db,
            contact_id=str(contact_id),
            contact_name=contact_name,
            existing_profile=profile_for_research,
            custom_prompt=custom_prompt,
            skip_dashboard=skip_dashboard,
        )
    except Exception as e:
        _log.error("osint-enrich endpoint failed contact_id=%s: %s", contact_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"OSINT enrichment error: {type(e).__name__}")

    profile_data = enrichment.get("profile_data")
    report_markdown = enrichment.get("report_markdown") or ""

    if not isinstance(profile_data, dict):
        raise HTTPException(status_code=500, detail="OSINT enrichment returned invalid profile data")

    if enrichment.get("error") and not report_markdown:
        raise HTTPException(
            status_code=500,
            detail=enrichment.get("warning") or "OSINT enrichment failed",
        )

    contact_updates = profile_data.pop("_osint_contact_updates", None)
    if not isinstance(contact_updates, dict):
        contact_updates = {}

    # Fill empty contact columns from OSINT (never overwrite user-entered values)
    applied: Dict[str, Optional[str]] = {}
    if contact_updates.get("address") and not (contact.address and str(contact.address).strip()):
        applied["address"] = str(contact_updates["address"]).strip()
    if contact_updates.get("province") and not (contact.province and str(contact.province).strip()):
        applied["province"] = str(contact_updates["province"]).strip()
    if contact_updates.get("birth_place") and not (contact.birth_place and str(contact.birth_place).strip()):
        applied["birth_place"] = str(contact_updates["birth_place"]).strip()

    from sqlalchemy import text as sa_text
    set_parts = ["profile_data = :data"]
    params: Dict[str, Any] = {"data": _json.dumps(profile_data), "id": str(contact_id)}
    if "address" in applied:
        set_parts.append("address = :address")
        params["address"] = applied["address"]
    if "province" in applied:
        set_parts.append("province = :province")
        params["province"] = applied["province"]
    if "birth_place" in applied:
        set_parts.append("birth_place = :birth_place")
        params["birth_place"] = applied["birth_place"]

    try:
        await db.execute(
            sa_text(f"UPDATE contacts SET {', '.join(set_parts)} WHERE id = :id"),
            params,
        )
        await db.commit()
        await db.refresh(contact)
    except Exception as e:
        _log.error("osint-enrich db save failed contact_id=%s: %s", contact_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to save enrichment results")

    status = "ok" if report_markdown else "partial"
    resolved_title = report_title or f"Dossier OSINT — {contact_name}"
    return {
        "status": status,
        "profile_data": profile_data,
        "report_markdown": report_markdown,
        "report_title": resolved_title,
        "warning": enrichment.get("warning"),
        "web_sources_count": enrichment.get("web_sources_count", 0),
        "meetings_count": enrichment.get("meetings_count", 0),
        "spiderfoot_event_count": enrichment.get("spiderfoot_event_count", 0),
        "spiderfoot_scan_count": enrichment.get("spiderfoot_scan_count", 0),
        "contact": {
            "address": contact.address,
            "province": contact.province,
            "birth_place": contact.birth_place,
        },
    }


@router.post("/contacts/{contact_id}/fill-questionnaires")
async def fill_questionnaires_with_ai(
    contact_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Use AI to pre-fill all questionnaire responses for this contact based on meetings."""
    from app.services.contact_extraction_service import (
        prefill_questionnaire_with_ai,
        _build_meeting_content,
    )
    from app.services.ai_usage import enforce_ai_budget, set_usage_context
    from app.services.psychometric_scoring import score_questionnaire

    contact = await _require_contact(db, contact_id, current_user, write=True)
    await enforce_ai_budget(db, current_user)
    set_usage_context(current_user.id, "questionnaire_fill")

    contact_name = " ".join(filter(None, [contact.first_name, contact.last_name])) or "Contatto"

    # Fetch the most recent meetings (newest first, same cap as extract-profile endpoint)
    from app.services.contact_extraction_service import _HISTORY_DB_LIMIT as _EXT_LIMIT
    meetings_result = await db.execute(
        select(Meeting, MeetingParticipant)
        .join(MeetingParticipant)
        .where(MeetingParticipant.contact_id == contact_id)
        .order_by(Meeting.start_time.desc())
        .limit(_EXT_LIMIT)
    )
    meeting_rows = meetings_result.all()
    # Deduplicate
    seen_ids: set = set()
    unique_rows = []
    for row in meeting_rows:
        if row[0].id not in seen_ids:
            seen_ids.add(row[0].id)
            unique_rows.append(row)
    meeting_rows = unique_rows
    meeting_ids = [m.id for m, _ in meeting_rows]

    # Fetch documents
    docs_by_meeting: dict = {}
    if meeting_ids:
        docs_result = await db.execute(
            select(MeetingDocument).where(MeetingDocument.meeting_id.in_(meeting_ids))
        )
        for doc in docs_result.scalars().all():
            docs_by_meeting.setdefault(str(doc.meeting_id), []).append({
                "file_name": doc.file_name,
                "analysis_data": doc.analysis_data or {},
            })

    # Fetch MeetingAnalysis (per-person behavioral data)
    general_analysis_by_meeting: dict = {}
    if meeting_ids:
        gen_result = await db.execute(
            select(MeetingAnalysis).where(MeetingAnalysis.meeting_id.in_(meeting_ids))
        )
        for ana in gen_result.scalars().all():
            general_analysis_by_meeting[str(ana.meeting_id)] = ana.data or {}

    meetings_data = []
    for m, mp in meeting_rows:
        mid = str(m.id)
        meetings_data.append({
            "id": mid,
            "title": m.title,
            "start_time": datetime_to_api_iso(m.start_time) if m.start_time else None,
            "main_topic": m.main_topic,
            "description": m.description,
            "transcription": m.transcription,
            "transcription_summary": m.transcription_summary,
            "ai_summary": m.ai_summary,
            "transcription_diarized": m.transcription_diarized,
            "speaker_contact_map": m.speaker_contact_map,
            "documents": docs_by_meeting.get(mid, []),
            "contact_analysis": {},
            "general_analysis": general_analysis_by_meeting.get(mid, {}),
        })

    # Build rich meeting content (includes direct quotes + analysis snippets)
    mc = _build_meeting_content(str(contact_id), contact_name, meetings_data)

    # Fetch all questionnaires
    q_result = await db.execute(select(Questionnaire))
    questionnaires = q_result.scalars().all()

    # Pre-load existing responses to skip already-filled questionnaires
    existing_responses_result = await db.execute(
        select(QuestionnaireResponse).where(QuestionnaireResponse.contact_id == contact_id)
    )
    existing_q_ids = {str(r.questionnaire_id) for r in existing_responses_result.scalars().all()}

    filled = []
    skipped = []
    for q in questionnaires:
        # Skip if already filled — use force=True to re-run
        if str(q.id) in existing_q_ids:
            skipped.append(q.name)
            continue

        q_dict = {
            "id": str(q.id),
            "name": q.name,
            "type": q.type,
            "questions": q.questions or [],
        }
        prefill_result = await prefill_questionnaire_with_ai(
            questionnaire=q_dict,
            contact_name=contact_name,
            meetings=meetings_data,
            profile_data=contact.profile_data or {},
            analysis_snippets=mc.analysis_snippets,
        )
        responses_raw = prefill_result.get("responses") or {}
        if not responses_raw:
            continue

        # Score the responses
        questions_list = q.questions if isinstance(q.questions, list) else []
        try:
            scoring = score_questionnaire(
                instrument_type=q.type,
                questions=questions_list,
                responses=responses_raw,
            )
        except Exception:
            scoring = {
                "category_averages": {},
                "domain_scores": {},
                "dominant_category": None,
                "profile_summary": prefill_result.get("notes", ""),
            }

        # Upsert response record
        existing_resp = await db.execute(
            select(QuestionnaireResponse).where(
                QuestionnaireResponse.contact_id == contact_id,
                QuestionnaireResponse.questionnaire_id == q.id,
            )
        )
        resp = existing_resp.scalar_one_or_none()
        scores_data = {
            "category_averages": scoring.get("category_averages", {}),
            "domain_scores": scoring.get("domain_scores", {}),
            "dominant_category": scoring.get("dominant_category"),
        }
        if resp:
            resp.responses = responses_raw
            resp.scores = scores_data
        else:
            resp = QuestionnaireResponse(
                questionnaire_id=q.id,
                contact_id=contact_id,
                responses=responses_raw,
                scores=scores_data,
            )
            db.add(resp)

        # Upsert psychometric profile
        existing_prof = await db.execute(
            select(PsychometricProfile).where(
                PsychometricProfile.contact_id == contact_id,
                PsychometricProfile.profile_type == q.type,
            )
        )
        prof = existing_prof.scalar_one_or_none()
        if prof:
            prof.scores = scoring.get("category_averages", {})
            prof.analysis_text = scoring.get("profile_summary", "")
            prof.source = "ai_prefill"
        else:
            prof = PsychometricProfile(
                contact_id=contact_id,
                profile_type=q.type,
                scores=scoring.get("category_averages", {}),
                analysis_text=scoring.get("profile_summary", ""),
                confidence_level=str(round(prefill_result.get("confidence", 0.5), 2)),
                source="ai_prefill",
            )
            db.add(prof)

        filled.append({
            "questionnaire": q.name,
            "type": q.type,
            "confidence": prefill_result.get("confidence", 0.0),
            "dominant_category": scoring.get("dominant_category"),
        })

    await db.commit()
    return {
        "status": "ok",
        "filled": filled,
        "count": len(filled),
        "skipped": skipped,
        "meeting_count": len(meetings_data),
        "quote_count": mc.quote_count,
        "analysis_snippets_count": len(mc.analysis_snippets),
    }


@router.delete("/contacts/{contact_id}")
async def delete_contact(
    contact_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete a contact"""
    contact = await _require_contact(db, contact_id, current_user, write=True)
    
    await db.execute(delete(Contact).where(Contact.id == contact.id))
    await db.commit()
    
    return {"status": "deleted", "id": str(contact_id)}

class DeleteContactsRequest(BaseModel):
    contact_ids: List[UUID]

@router.post("/contacts/delete")
async def delete_contacts(
    request: DeleteContactsRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete multiple contacts"""
    if not request.contact_ids:
        raise HTTPException(status_code=400, detail="No contact IDs provided")
    
    # Only delete contacts owned by the caller (not global shared contacts)
    result = await db.execute(
        select(Contact).where(
            Contact.id.in_(request.contact_ids),
            Contact.created_by == current_user.id,
        )
    )
    contacts = result.scalars().all()
    
    if not contacts:
        raise HTTPException(status_code=404, detail="No contacts found")
    
    contact_ids_list = [c.id for c in contacts]
    
    # Delete contacts
    await db.execute(
        delete(Contact).where(Contact.id.in_(contact_ids_list))
    )
    await db.commit()
    
    return {
        "status": "deleted",
        "count": len(contacts),
        "ids": [str(c.id) for c in contacts]
    }

# Appointments endpoints for Political module
class AppointmentCreate(BaseModel):
    contact_id: Optional[UUID] = None
    title: Optional[str] = None
    start_time: datetime
    end_time: Optional[datetime] = None
    notes: Optional[str] = None
    location: Optional[str] = None
    is_online_meeting: Optional[bool] = False
    status: str = "scheduled"
    # Internal-only links to multiproject tasks (not sent to Google Calendar).
    task_ids: Optional[List[UUID]] = None

class AppointmentUpdate(BaseModel):
    contact_id: Optional[UUID] = None
    title: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    notes: Optional[str] = None
    location: Optional[str] = None
    is_online_meeting: Optional[bool] = None
    status: Optional[str] = None
    meeting_id: Optional[UUID] = None  # Link to recording/meeting
    task_ids: Optional[List[UUID]] = None

@router.get("/appointments")
async def list_appointments(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    contact_id: Optional[UUID] = None,
    has_recording: Optional[bool] = None,
    meeting_model: Optional[str] = None,
    skip: int = 0,
    limit: int = Query(200, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """List appointments with filters (for political module).

    Callers should pass start_date/end_date scoped to the visible calendar
    range (day/week/month) — without them this still returns at most `limit`
    of the most recent rows rather than the entire history.
    """
    from app.models.meeting import Meeting, MeetingParticipant

    query = select(Appointment).where(
        Appointment.property_id.is_(None),  # Only political appointments (no property_id)
        Appointment.client_id.is_(None),  # Only political appointments (no client_id)
        appointment_accessible_filter(current_user.id),
    )

    filters = []
    if start_date:
        filters.append(Appointment.start_time >= start_date)
    if end_date:
        filters.append(Appointment.start_time <= end_date)
    if contact_id:
        filters.append(Appointment.contact_id == contact_id)
    if has_recording is not None:
        if has_recording:
            filters.append(Appointment.meeting_id.isnot(None))
        else:
            filters.append(Appointment.meeting_id.is_(None))

    if filters:
        query = query.where(and_(*filters))

    # Fetched from two sources (appointments + orphan meetings) then merged/sorted/truncated
    # below, so each source is bounded by skip+limit rather than the final combined size.
    query = query.order_by(Appointment.start_time.desc()).offset(skip).limit(limit)
    result = await db.execute(query)
    appointments = result.scalars().all()

    # Also get meetings that don't have appointments linked (for recordings started without appointments)
    # Get all meeting IDs that are already linked to appointments
    linked_meeting_ids = select(Appointment.meeting_id).where(
        Appointment.meeting_id.isnot(None),
        Appointment.property_id.is_(None),
        Appointment.client_id.is_(None),
        appointment_accessible_filter(current_user.id),
    )

    meetings_without_appointments_query = select(Meeting).where(
        not_(Meeting.id.in_(linked_meeting_ids)),
        meeting_accessible_filter(current_user.id),
    )

    # Apply date and model filters to meetings
    meeting_filters = []
    if start_date:
        meeting_filters.append(Meeting.start_time >= start_date)
    if end_date:
        meeting_filters.append(Meeting.start_time <= end_date)
    if meeting_model:
        meeting_filters.append(Meeting.main_topic == meeting_model)
    if meeting_filters:
        meetings_without_appointments_query = meetings_without_appointments_query.where(and_(*meeting_filters))

    meetings_without_appointments_query = (
        meetings_without_appointments_query.order_by(Meeting.start_time.desc()).offset(skip).limit(limit)
    )
    meetings_result = await db.execute(meetings_without_appointments_query)
    meetings_without_appointments = meetings_result.scalars().all()

    # Batch-load only the columns we actually need for meetings referenced by appointments
    # (skips transcription/audio_file_path/ai_summary — often large text/blobs).
    meeting_ids = {a.meeting_id for a in appointments if a.meeting_id}
    meetings_by_id: dict = {}
    if meeting_ids:
        rows = await db.execute(
            select(Meeting.id, Meeting.main_topic, Meeting.transcription_diarized).where(
                Meeting.id.in_(meeting_ids)
            )
        )
        meetings_by_id = {row.id: row for row in rows.all()}

    # Batch-load contacts referenced by appointments
    contact_ids = {a.contact_id for a in appointments if a.contact_id}
    contacts_by_id: dict = {}
    if contact_ids:
        rows = await db.execute(select(Contact).where(Contact.id.in_(contact_ids)))
        contacts_by_id = {c.id: c for c in rows.scalars().all()}

    # Batch-load one participant contact per orphan meeting
    orphan_ids = [m.id for m in meetings_without_appointments]
    first_contact_by_meeting: dict = {}
    if orphan_ids:
        rows = await db.execute(
            select(MeetingParticipant.meeting_id, Contact)
            .join(Contact, MeetingParticipant.contact_id == Contact.id)
            .where(MeetingParticipant.meeting_id.in_(orphan_ids))
        )
        for meeting_id, contact in rows.all():
            first_contact_by_meeting.setdefault(meeting_id, contact)

    def _contact_payload(contact) -> Optional[dict]:
        if not contact:
            return None
        return {
            "id": str(contact.id),
            "first_name": contact.first_name,
            "last_name": contact.last_name,
            "phone": contact.phone,
            "email": contact.email,
        }

    def _needs_links_from_diarized(transcription_diarized, meeting_like) -> tuple:
        needs_contact_link = False
        needs_mention_link = False
        try:
            from app.services.plaud_post_import import meeting_needs_contact_link

            needs_contact_link = meeting_needs_contact_link(meeting_like)
            diar = transcription_diarized if isinstance(transcription_diarized, dict) else {}
            plaud = diar.get("plaud") if isinstance(diar.get("plaud"), dict) else {}
            needs_mention_link = bool(plaud.get("needs_mention_link")) or bool(
                plaud.get("unmatched_mentions")
            )
        except Exception:
            pass
        return needs_contact_link, needs_mention_link

    # Load contact details for each appointment
    appointments_list = []
    for a in appointments:
        contact_data = _contact_payload(contacts_by_id.get(a.contact_id)) if a.contact_id else None

        # Get meeting main_topic if appointment has a meeting
        main_topic = None
        needs_contact_link = False
        needs_mention_link = False
        if a.meeting_id:
            meeting_row = meetings_by_id.get(a.meeting_id)
            if meeting_row:
                main_topic = meeting_row.main_topic
                # Filter by meeting model if specified
                if meeting_model and meeting_row.main_topic != meeting_model:
                    continue
                # meeting_needs_contact_link only reads main_topic/transcription_diarized-shaped
                # attrs, so the column-limited row (a lightweight Row, not a Meeting instance)
                # satisfies its interface.
                needs_contact_link, needs_mention_link = _needs_links_from_diarized(
                    meeting_row.transcription_diarized, meeting_row
                )

        appointments_list.append({
            "id": str(a.id),
            "contact_id": str(a.contact_id) if a.contact_id else None,
            "meeting_id": str(a.meeting_id) if a.meeting_id else None,
            "google_event_id": a.google_event_id,
            "contact": contact_data,
            "title": a.title,
            "start_time": datetime_to_api_iso(a.start_time),
            "end_time": datetime_to_api_iso(a.end_time),
            "notes": a.notes,
            "location": a.location,
            "is_online_meeting": bool(a.is_online_meeting),
            "status": a.status,
            "main_topic": main_topic,
            "source": getattr(a, "source", None) or "local",
            "needs_contact_link": needs_contact_link,
            "needs_mention_link": needs_mention_link,
        })

    # Add meetings without appointments as virtual appointments
    for m in meetings_without_appointments:
        contact_data = _contact_payload(first_contact_by_meeting.get(m.id))
        needs_contact_link, needs_mention_link = _needs_links_from_diarized(m.transcription_diarized, m)

        appointments_list.append({
            "id": f"meeting_{m.id}",  # Virtual ID
            "contact_id": str(contact_data["id"]) if contact_data else None,
            "meeting_id": str(m.id),
            "contact": contact_data,
            "title": m.title or "Registrazione in corso",
            "start_time": datetime_to_api_iso(m.start_time),
            "end_time": datetime_to_api_iso(m.end_time),
            "notes": m.description,
            "location": None,
            "is_online_meeting": False,
            "status": m.status,
            "main_topic": m.main_topic,
            "source": "plaud" if (
                isinstance(m.transcription_diarized, dict)
                and isinstance((m.transcription_diarized or {}).get("plaud"), dict)
                and (m.transcription_diarized.get("plaud") or {}).get("account_file_id")
            ) else "local",
            "needs_contact_link": needs_contact_link,
            "needs_mention_link": needs_mention_link,
        })

    # Sort merged results by start_time descending (latest first) and cap at `limit`
    appointments_list.sort(key=lambda x: x["start_time"], reverse=True)
    return appointments_list[:limit]


@router.get("/appointments/search")
async def search_appointments_for_task_link(
    q: str = Query(..., min_length=1),
    limit: int = Query(30, ge=1, le=80),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Search political appointments by title, notes, or contact name (for linking to tasks)."""
    qpat = f"%{q.strip()}%"
    stmt = (
        select(Appointment, Contact)
        .outerjoin(Contact, Appointment.contact_id == Contact.id)
        .where(
            Appointment.property_id.is_(None),
            Appointment.client_id.is_(None),
            appointment_accessible_filter(current_user.id),
            or_(
                Appointment.title.ilike(qpat),
                Appointment.notes.ilike(qpat),
                Contact.first_name.ilike(qpat),
                Contact.last_name.ilike(qpat),
            ),
        )
        .order_by(Appointment.start_time.desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    out = []
    for a, c in result.all():
        contact_label = None
        if c:
            contact_label = " ".join(p for p in [c.first_name or "", c.last_name or ""] if p).strip() or None
        out.append(
            {
                "id": str(a.id),
                "title": a.title,
                "start_time": datetime_to_api_iso(a.start_time),
                "contact_label": contact_label,
                "meeting_id": str(a.meeting_id) if a.meeting_id else None,
                "contact_id": str(a.contact_id) if a.contact_id else None,
            }
        )
    return out


@router.get("/appointments/{appointment_id}")
async def get_appointment(
    appointment_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get a single appointment by ID"""
    appointment = await fetch_accessible_appointment(db, appointment_id, current_user)
    
    # Load related contact if exists
    contact_data = None
    if appointment.contact_id:
        contact_result = await db.execute(select(Contact).where(Contact.id == appointment.contact_id))
        contact = contact_result.scalar_one_or_none()
        if contact:
            contact_data = {
                "id": str(contact.id),
                "first_name": contact.first_name,
                "last_name": contact.last_name,
                "phone": contact.phone,
                "email": contact.email
            }
    
    # Load related meeting if exists
    meeting_data = None
    if appointment.meeting_id:
        meeting_result = await db.execute(select(Meeting).where(Meeting.id == appointment.meeting_id))
        meeting = meeting_result.scalar_one_or_none()
        if meeting:
            meeting_data = {
                "id": str(meeting.id),
                "title": meeting.title,
                "status": meeting.status,
                "audio_file_path": meeting.audio_file_path,
                "audio_playback_url": audio_playback_url_from_stored(meeting.audio_file_path),
                "transcription": meeting.transcription,
            }
    
    from app.services.appointment_task_links import linked_tasks_payload

    return {
        "id": str(appointment.id),
        "contact_id": str(appointment.contact_id) if appointment.contact_id else None,
        "meeting_id": str(appointment.meeting_id) if appointment.meeting_id else None,
        "google_event_id": appointment.google_event_id,
        "contact": contact_data,
        "meeting": meeting_data,
        "title": appointment.title,
        "start_time": datetime_to_api_iso(appointment.start_time),
        "end_time": datetime_to_api_iso(appointment.end_time),
        "notes": appointment.notes,
        "location": appointment.location,
        "is_online_meeting": bool(appointment.is_online_meeting),
        "status": appointment.status,
        "linked_tasks": await linked_tasks_payload(db, appointment.id),
    }


@router.post("/appointments")
async def create_appointment(
    appointment_data: AppointmentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Create a new appointment. If Google Calendar (SA or OAuth) is configured, also creates event in Google."""
    from datetime import timedelta
    from app.models.google_calendar import GoogleCalendarConnection
    from app.services.google_calendar_service import create_event
    from app.services.google_service_account import is_configured as sa_configured, get_calendar_id as sa_get_calendar_id

    appointment_dict = appointment_data.dict()
    task_ids = appointment_dict.pop("task_ids", None) or []
    if not appointment_dict.get('end_time') and appointment_dict.get('start_time'):
        appointment_dict['end_time'] = appointment_dict['start_time'] + timedelta(minutes=30)

    new_appointment = Appointment(
        **appointment_dict,
        created_by=current_user.id,
        source='local',
        needs_google_sync=False,
    )

    db.add(new_appointment)
    await db.commit()
    await db.refresh(new_appointment)

    conn = None
    if not sa_configured():
        conn_result = await db.execute(
            select(GoogleCalendarConnection).where(GoogleCalendarConnection.user_id == current_user.id)
        )
        conn = conn_result.scalar_one_or_none()

    google_calendar_synced: bool | None = None
    if (sa_configured() or conn) and new_appointment.source != 'google':
        participant_emails: list[str] = []
        participant_names: list[str] = []
        if new_appointment.contact_id:
            contact_result = await db.execute(select(Contact).where(Contact.id == new_appointment.contact_id))
            contact = contact_result.scalar_one_or_none()
            if contact:
                if contact.email:
                    participant_emails.append(contact.email)
                name = " ".join(p for p in [contact.first_name or "", contact.last_name or ""] if p).strip()
                if name and contact.email:
                    participant_names.append(f"{name} ({contact.email})")
                elif name:
                    participant_names.append(name)
                elif contact.email:
                    participant_names.append(contact.email)
        result = create_event(
            conn=conn,
            title=new_appointment.title or 'Appuntamento',
            start_time=new_appointment.start_time,
            end_time=new_appointment.end_time,
            description=new_appointment.notes,
            location=new_appointment.location,
            participant_emails=participant_emails,
            participant_names=participant_names or None,
            is_online_meeting=bool(new_appointment.is_online_meeting),
        )
        if result:
            new_appointment.google_event_id = result['id']
            new_appointment.google_etag = result.get('etag')
            new_appointment.google_calendar_id = sa_get_calendar_id() if sa_configured() else (conn.calendar_id or 'primary')
            new_appointment.last_synced_at = datetime.now(timezone.utc)
            google_calendar_synced = True
        else:
            new_appointment.needs_google_sync = True
            google_calendar_synced = False
        await db.commit()

    if task_ids:
        from app.services.appointment_task_links import set_appointment_task_links

        await set_appointment_task_links(db, new_appointment.id, task_ids, current_user.id)
        await db.commit()

    payload: dict = {"id": str(new_appointment.id)}
    if google_calendar_synced is not None:
        payload["google_calendar_synced"] = google_calendar_synced
        payload["needs_google_sync"] = bool(new_appointment.needs_google_sync)
    return payload

@router.put("/appointments/{appointment_id}")
async def update_appointment(
    appointment_id: UUID,
    appointment_data: AppointmentUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Update an appointment. If linked to Google Calendar, also updates the event in Google."""
    from app.models.google_calendar import GoogleCalendarConnection
    from app.services.google_calendar_service import create_event, update_event
    from app.services.google_service_account import is_configured as sa_configured, get_calendar_id as sa_get_calendar_id

    appointment = await fetch_accessible_appointment(db, appointment_id, current_user)

    update_data = appointment_data.dict(exclude_unset=True)
    task_ids = update_data.pop("task_ids", None)
    for key, value in update_data.items():
        setattr(appointment, key, value)

    conn = None
    google_calendar_synced: bool | None = None
    if not sa_configured():
        conn_result = await db.execute(
            select(GoogleCalendarConnection).where(GoogleCalendarConnection.user_id == current_user.id)
        )
        conn = conn_result.scalar_one_or_none()

    if (sa_configured() or conn) and appointment.source != 'google':
        participant_emails: list[str] = []
        participant_names: list[str] = []
        if appointment.contact_id:
            contact_result = await db.execute(select(Contact).where(Contact.id == appointment.contact_id))
            contact = contact_result.scalar_one_or_none()
            if contact:
                if contact.email:
                    participant_emails.append(contact.email)
                name = " ".join(p for p in [contact.first_name or "", contact.last_name or ""] if p).strip()
                if name and contact.email:
                    participant_names.append(f"{name} ({contact.email})")
                elif name:
                    participant_names.append(name)
                elif contact.email:
                    participant_names.append(contact.email)
        if appointment.google_event_id:
            res = update_event(
                conn,
                google_event_id=appointment.google_event_id,
                title=appointment.title or 'Appuntamento',
                start_time=appointment.start_time,
                end_time=appointment.end_time,
                description=appointment.notes,
                location=appointment.location,
                participant_emails=participant_emails,
                participant_names=participant_names or None,
                is_online_meeting=bool(appointment.is_online_meeting),
            )
            if res:
                appointment.google_etag = res.get('etag')
                appointment.last_synced_at = datetime.now(timezone.utc)
                google_calendar_synced = True
            else:
                appointment.needs_google_sync = True
                google_calendar_synced = False
        else:
            res = create_event(
                conn,
                title=appointment.title or 'Appuntamento',
                start_time=appointment.start_time,
                end_time=appointment.end_time,
                description=appointment.notes,
                location=appointment.location,
                participant_emails=participant_emails,
                participant_names=participant_names or None,
                is_online_meeting=bool(appointment.is_online_meeting),
            )
            if res:
                appointment.google_event_id = res['id']
                appointment.google_etag = res.get('etag')
                appointment.google_calendar_id = sa_get_calendar_id() if sa_configured() else (conn.calendar_id or 'primary')
                appointment.last_synced_at = datetime.now(timezone.utc)
                google_calendar_synced = True
            else:
                appointment.needs_google_sync = True
                google_calendar_synced = False

    await db.commit()
    await db.refresh(appointment)

    if task_ids is not None:
        from app.services.appointment_task_links import set_appointment_task_links

        await set_appointment_task_links(db, appointment_id, task_ids, current_user.id)
        await db.commit()

    return {
        "id": str(appointment.id),
        "status": "updated",
        "google_calendar_synced": google_calendar_synced,
        "needs_google_sync": bool(appointment.needs_google_sync),
    }

@router.delete("/appointments/{appointment_id}")
async def delete_appointment(
    appointment_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete an appointment. If linked to Google Calendar, also deletes the event in Google.

    When the appointment was the last political row pointing at a meeting, also removes that
    meeting (transcription, participants) and deletes stored audio / meeting documents.
    """
    from app.models.google_calendar import GoogleCalendarConnection
    from app.services.google_calendar_service import delete_event
    from app.services.google_service_account import is_configured as sa_configured

    appointment = await fetch_accessible_appointment(db, appointment_id, current_user)

    if appointment.google_event_id:
        conn = None
        if not sa_configured():
            conn_result = await db.execute(
                select(GoogleCalendarConnection).where(GoogleCalendarConnection.user_id == current_user.id)
            )
            conn = conn_result.scalar_one_or_none()
        if sa_configured() or conn:
            delete_event(conn=conn, google_event_id=appointment.google_event_id)

    linked_meeting_id = appointment.meeting_id
    await db.delete(appointment)
    await db.flush()

    if linked_meeting_id:
        other = await db.execute(
            select(Appointment.id).where(
                Appointment.meeting_id == linked_meeting_id,
                Appointment.property_id.is_(None),
                Appointment.client_id.is_(None),
                appointment_accessible_filter(current_user.id),
            ).limit(1)
        )
        if other.scalar_one_or_none() is None:
            await purge_meeting_record(db, linked_meeting_id)

    await db.commit()

    return {"status": "deleted", "id": str(appointment_id)}


GROUP_MEMBER_ROLES = frozenset({"leader", "manager", "member"})


class InterestGroupCreate(BaseModel):
    name: str
    description: Optional[str] = None
    tag_id: Optional[UUID] = None


class InterestGroupUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    tag_id: Optional[UUID] = None


class InterestGroupMemberBody(BaseModel):
    contact_id: UUID
    role: str


@router.get("/interest-groups")
async def list_interest_groups(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """List interest groups for the current account with member counts."""
    result = await db.execute(
        select(InterestGroup)
        .where(interest_group_accessible_filter(current_user.id))
        .order_by(InterestGroup.created_at.desc())
    )
    groups = result.scalars().all()
    count_by_group: Dict[UUID, int] = {}
    if groups:
        group_ids = [g.id for g in groups]
        cnt_rows = await db.execute(
            select(
                ContactInterestGroup.interest_group_id,
                func.count(ContactInterestGroup.contact_id),
            )
            .join(Contact, Contact.id == ContactInterestGroup.contact_id)
            .where(
                ContactInterestGroup.interest_group_id.in_(group_ids),
                contact_accessible_filter(current_user.id),
            )
            .group_by(ContactInterestGroup.interest_group_id)
        )
        for gid, n in cnt_rows.all():
            count_by_group[gid] = int(n or 0)
    return [
        {
            "id": str(g.id),
            "name": g.name,
            "description": g.description,
            "tag_id": str(g.tag_id) if g.tag_id else None,
            "member_count": count_by_group.get(g.id, 0),
        }
        for g in groups
    ]


@router.post("/interest-groups")
async def create_interest_group(
    data: InterestGroupCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    name = (data.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    if data.tag_id is not None:
        await fetch_accessible_tag(db, data.tag_id, current_user)
    g = InterestGroup(
        name=name,
        description=data.description,
        tag_id=data.tag_id,
        created_by=current_user.id,
    )
    db.add(g)
    await db.commit()
    await db.refresh(g)
    return {
        "id": str(g.id),
        "name": g.name,
        "description": g.description,
        "tag_id": str(g.tag_id) if g.tag_id else None,
        "member_count": 0,
    }


@router.patch("/interest-groups/{group_id}")
async def update_interest_group(
    group_id: UUID,
    data: InterestGroupUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    g = await fetch_accessible_interest_group(db, group_id, current_user)
    # Pydantic v1: use .dict() (model_dump is v2-only and crashes here with AttributeError)
    patch = data.dict(exclude_unset=True)
    if "name" in patch:
        g.name = (patch["name"] or "").strip()
        if not g.name:
            raise HTTPException(status_code=400, detail="name cannot be empty")
    if "description" in patch:
        g.description = patch["description"]
    if "tag_id" in patch:
        tid = patch["tag_id"]
        if tid is not None:
            await fetch_accessible_tag(db, tid, current_user)
        g.tag_id = tid
    await db.commit()
    await db.refresh(g)
    cnt_r = await db.execute(
        select(func.count(ContactInterestGroup.contact_id))
        .join(Contact, Contact.id == ContactInterestGroup.contact_id)
        .where(
            ContactInterestGroup.interest_group_id == g.id,
            contact_accessible_filter(current_user.id),
        )
    )
    n = int(cnt_r.scalar_one() or 0)
    return {
        "id": str(g.id),
        "name": g.name,
        "description": g.description,
        "tag_id": str(g.tag_id) if g.tag_id else None,
        "member_count": n,
    }


@router.delete("/interest-groups/{group_id}")
async def delete_interest_group(
    group_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    g = await fetch_accessible_interest_group(db, group_id, current_user)
    await db.delete(g)
    await db.commit()
    return {"status": "deleted", "id": str(group_id)}


@router.post("/interest-groups/{group_id}/members")
async def upsert_interest_group_member(
    group_id: UUID,
    body: InterestGroupMemberBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    role_norm = (body.role or "").strip().lower()
    if role_norm not in GROUP_MEMBER_ROLES:
        raise HTTPException(
            status_code=400,
            detail="role must be one of: leader, manager, member",
        )
    await fetch_accessible_interest_group(db, group_id, current_user)
    await _require_contact(db, body.contact_id, current_user)
    existing = await db.execute(
        select(ContactInterestGroup).where(
            ContactInterestGroup.contact_id == body.contact_id,
            ContactInterestGroup.interest_group_id == group_id,
        )
    )
    row = existing.scalar_one_or_none()
    if row:
        row.role = role_norm
    else:
        db.add(
            ContactInterestGroup(
                contact_id=body.contact_id,
                interest_group_id=group_id,
                role=role_norm,
            )
        )
    await db.commit()
    return {"status": "ok", "contact_id": str(body.contact_id), "role": role_norm}


@router.delete("/interest-groups/{group_id}/members/{contact_id}")
async def remove_interest_group_member(
    group_id: UUID,
    contact_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    await fetch_accessible_interest_group(db, group_id, current_user)
    await _require_contact(db, contact_id, current_user)
    result = await db.execute(
        delete(ContactInterestGroup).where(
            ContactInterestGroup.interest_group_id == group_id,
            ContactInterestGroup.contact_id == contact_id,
        )
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Membership not found")
    await db.commit()
    return {"status": "removed"}


