"""
Real Estate Management router
"""

from fastapi import APIRouter, Depends, HTTPException, status, UploadFile, File, Form
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, and_, delete
from sqlalchemy.orm import selectinload
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime
from uuid import UUID

from app.database import get_db
from app.models.user import User
from app.models.property import Property, PropertyPhoto, PropertyDocument, RealEstateClient, Appointment
from app.core.security import verify_token
from app.core.config import settings
import aiofiles
import os
import pandas as pd
import io
import re
import json

router = APIRouter()

@router.get("/b2/diagnostics")
async def b2_diagnostics(
    current_user: User = Depends(verify_token)
):
    """
    Diagnostic endpoint to check Backblaze B2 configuration
    Helps troubleshoot 403 errors and CORS issues
    """
    from app.utils.b2_diagnostics import check_b2_configuration
    diagnostics = check_b2_configuration()
    return diagnostics

# Pydantic schemas
class PropertyCreate(BaseModel):
    code: str
    owner: Optional[str] = None
    address: str
    zone: Optional[str] = None
    cadastral_data: Optional[str] = None
    description: Optional[str] = None
    sensible_notes: Optional[str] = None
    price: Optional[float] = None
    status: str = "active"
    is_active: bool = True

class PropertyUpdate(BaseModel):
    owner: Optional[str] = None
    address: Optional[str] = None
    zone: Optional[str] = None
    cadastral_data: Optional[str] = None
    description: Optional[str] = None
    sensible_notes: Optional[str] = None
    price: Optional[float] = None
    status: Optional[str] = None
    is_active: Optional[bool] = None

class ClientCreate(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    area_of_interest: Optional[str] = None
    budget: Optional[float] = None
    notes: Optional[str] = None
    status: Optional[str] = None
    transaction_type: Optional[str] = None  # 'buy' | 'rent'

class ClientUpdate(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    area_of_interest: Optional[str] = None
    budget: Optional[float] = None
    notes: Optional[str] = None
    status: Optional[str] = None
    transaction_type: Optional[str] = None  # 'buy' | 'rent'

class AppointmentCreate(BaseModel):
    property_id: Optional[UUID] = None
    client_id: Optional[UUID] = None
    title: Optional[str] = None
    start_time: datetime
    end_time: Optional[datetime] = None
    notes: Optional[str] = None
    
    from pydantic import validator

    @validator('end_time', pre=True)
    def convert_empty_string_to_none(cls, v):
        """Convert empty strings to None for optional datetime fields"""
        if v == '' or v is None:
            return None
        return v

    @validator('property_id', pre=True)
    def convert_empty_string_property_id_to_none(cls, v):
        """Convert empty strings to None for optional UUID fields"""
        if v == '' or v is None:
            return None
        return v

    @validator('client_id', pre=True)
    def convert_empty_string_client_id_to_none(cls, v):
        """Convert empty strings to None for optional UUID fields"""
        if v == '' or v is None:
            return None
        return v

class AppointmentUpdate(BaseModel):
    property_id: Optional[UUID] = None
    client_id: Optional[UUID] = None
    title: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    notes: Optional[str] = None
    status: Optional[str] = None
    
    from pydantic import validator

    @validator('end_time', 'start_time', pre=True)
    def convert_empty_string_to_none(cls, v):
        """Convert empty strings to None for optional datetime fields"""
        if v == '' or v is None:
            return None
        return v

    @validator('property_id', 'client_id', pre=True)
    def convert_empty_string_uuid_to_none(cls, v):
        """Convert empty strings to None for optional UUID fields"""
        if v == '' or v is None:
            return None
        return v

# Properties endpoints
@router.get("/properties/map")
async def get_properties_map(
    zone: Optional[str] = None,
    is_active: Optional[bool] = None,
    status: Optional[str] = None,
    code: Optional[str] = None,
    owner_name: Optional[str] = None,
    locality: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get properties for map visualization with coordinates - geocodes addresses if coordinates missing"""
    from app.services.geocoding_service import geocoding_service
    
    query = select(Property)
    
    # Build filters
    filters_list = []
    
    if zone or locality:
        zone_search = zone or locality
        filters_list.append(Property.zone.ilike(f"%{zone_search}%"))
    if is_active is not None:
        filters_list.append(Property.is_active == is_active)
    if status:
        filters_list.append(Property.status == status)
    if code:
        filters_list.append(Property.code.ilike(f"%{code}%"))
    if owner_name:
        filters_list.append(Property.owner.ilike(f"%{owner_name}%"))
    
    if filters_list:
        query = query.where(and_(*filters_list))
    
    result = await db.execute(query)
    properties = result.scalars().all()
    
    print(f"Found {len(properties)} properties for map")
    
    property_data = []
    for p in properties:
        location = None
        
        # If coordinates exist, use them
        if p.latitude and p.longitude:
            location = {
                "lat": float(p.latitude),
                "lng": float(p.longitude)
            }
        # Skip geocoding for now to speed up response - can be done via batch endpoint
        # elif p.address:
        #     try:
        #         coords = await geocoding_service.geocode_address(p.address)
        #         if coords:
        #             lat, lng = coords
        #             location = {"lat": lat, "lng": lng}
        #     except Exception as e:
        #         print(f"Geocoding failed for property {p.id}: {e}")
        
        property_data.append({
            "id": str(p.id),
            "code": p.code,
            "address": p.address,
            "zone": p.zone,
            "price": float(p.price) if p.price else None,
            "status": p.status,
            "location": location
        })
    
    print(f"Returning {len(property_data)} properties with {sum(1 for p in property_data if p['location'])} having coordinates")
    return property_data

@router.get("/clients/map")
async def get_clients_map(
    area_of_interest: Optional[str] = None,
    status: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get clients for map visualization - geocodes area_of_interest if coordinates missing"""
    from app.services.geocoding_service import geocoding_service
    # Mock mode: return a small sample with fixed coordinates
    if getattr(current_user, "auth_mode", None) == "mock":
        sample = [
            {
                "id": "00000000-0000-0000-0000-00000000c201",
                "name": "Marco Neri",
                "area_of_interest": "Navigli, Milano",
                "budget": 320000.0,
                "location": {"lat": 45.4489, "lng": 9.1744},
            },
            {
                "id": "00000000-0000-0000-0000-00000000c202",
                "name": "Sara Conti",
                "area_of_interest": "Nord Milano",
                "budget": 300000.0,
                "location": {"lat": 45.5231, "lng": 9.1606},
            },
            {
                "id": "00000000-0000-0000-0000-00000000c203",
                "name": "Studio Riva",
                "area_of_interest": "Centro, Milano",
                "budget": 1200000.0,
                "location": {"lat": 45.4642, "lng": 9.1900},
            },
        ]
        # Apply simple filters client-side compatible
        if area_of_interest:
            al = area_of_interest.lower()
            sample = [c for c in sample if c["area_of_interest"].lower().find(al) != -1]
        if status:
            # status not included in map payload for mock; ignore or filter none
            pass
        return sample
    
    query = select(RealEstateClient)
    
    filters = []
    if area_of_interest:
        filters.append(RealEstateClient.area_of_interest.ilike(f"%{area_of_interest}%"))
    if status:
        filters.append(RealEstateClient.status == status)
    
    if filters:
        query = query.where(and_(*filters))
    
    result = await db.execute(query)
    clients = result.scalars().all()
    
    client_data = []
    for client in clients:
        location = None
        
        if client.area_of_interest:
            # First, try to find a property in the same zone with coordinates
            prop_query = select(Property).where(
                (Property.zone.ilike(f"%{client.area_of_interest}%")) &
                (Property.latitude.isnot(None)) &
                (Property.longitude.isnot(None))
            ).limit(1)
            prop_result = await db.execute(prop_query)
            prop = prop_result.scalar_one_or_none()
            
            if prop:
                # Use property location as approximate client location
                location = {
                    "lat": float(prop.latitude),
                    "lng": float(prop.longitude)
                }
            # Skip geocoding for now to speed up response - can be done via batch endpoint
            # else:
            #     # Geocode the area_of_interest directly
            #     try:
            #         coords = await geocoding_service.geocode_address(client.area_of_interest)
            #         if coords:
            #             lat, lng = coords
            #             location = {"lat": lat, "lng": lng}
            #     except Exception as e:
            #         print(f"Geocoding failed for client {client.id}: {e}")
        
        client_data.append({
            "id": str(client.id),
            "name": f"{client.first_name or ''} {client.last_name or ''}".strip(),
            "area_of_interest": client.area_of_interest,
            "budget": float(client.budget) if client.budget else None,
            "location": location
        })
    
    return client_data

@router.get("/properties")
async def list_properties(
    skip: int = 0,
    limit: int = 100,
    q: Optional[str] = None,
    code: Optional[str] = None,
    owner: Optional[str] = None,
    owner_name: Optional[str] = None,
    owner_phone: Optional[str] = None,
    zone: Optional[str] = None,
    city: Optional[str] = None,
    locality: Optional[str] = None,
    street: Optional[str] = None,
    property_type: Optional[str] = None,
    rooms: Optional[int] = None,
    price_min: Optional[float] = None,
    price_max: Optional[float] = None,
    status: Optional[str] = None,
    status_filter: Optional[str] = None,
    type: Optional[str] = None,
    is_active: Optional[bool] = None,
    has_coordinates: Optional[bool] = None,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    radius_km: Optional[float] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """List properties with filters"""
    # If user is in mock mode, return a small, realistic-looking sample
    if getattr(current_user, "auth_mode", None) == "mock":
        sample = [
            {
                "id": "00000000-0000-0000-0000-000000000101",
                "code": "RE-1023",
                "owner": "A. Rossi",
                "address": "Via Garibaldi 12, Milano",
                "zone": "Centro",
                "price": 489000.0,
                "status": "in trattativa",
                "is_active": True,
                "property_type": "appartamento",
                "rooms": 3,
                "latitude": 45.4654,
                "longitude": 9.1859,
            },
            {
                "id": "00000000-0000-0000-0000-000000000102",
                "code": "RE-1088",
                "owner": "L. Bianchi",
                "address": "Viale Monza 221, Milano",
                "zone": "Nord",
                "price": 329000.0,
                "status": "disponibile",
                "is_active": True,
                "property_type": "bilocale",
                "rooms": 2,
                "latitude": 45.5120,
                "longitude": 9.2369,
            },
            {
                "id": "00000000-0000-0000-0000-000000000103",
                "code": "RE-1155",
                "owner": "Studio Verdi",
                "address": "Corso Sempione 67, Milano",
                "zone": "Sempione",
                "price": 615000.0,
                "status": "nuovo",
                "is_active": True,
                "property_type": "attico",
                "rooms": 4,
                "latitude": 45.4823,
                "longitude": 9.1711,
            },
        ]
        return sample
    query = select(Property)
    
    filters_list = []
    # Generic query across multiple fields (OR)
    if q:
        filters_list.append(or_(
            Property.code.ilike(f"%{q}%"),
            Property.owner.ilike(f"%{q}%"),
            Property.address.ilike(f"%{q}%"),
            Property.zone.ilike(f"%{q}%")
        ))
    if code:
        filters_list.append(Property.code.ilike(f"%{code}%"))
    if owner or owner_name:
        owner_search = owner or owner_name
        filters_list.append(Property.owner.ilike(f"%{owner_search}%"))
    if owner_phone:
        # Note: phone is stored in owner field or separate field - adjust based on schema
        filters_list.append(Property.owner.ilike(f"%{owner_phone}%"))
    if zone or locality:
        zone_search = zone or locality
        filters_list.append(Property.zone.ilike(f"%{zone_search}%"))
    if city:
        filters_list.append(or_(
            Property.address.ilike(f"%{city}%"),
            Property.zone.ilike(f"%{city}%")
        ))
    if street:
        filters_list.append(Property.address.ilike(f"%{street}%"))
    if property_type:
        # Assuming property_type is stored in a field - adjust based on actual schema
        # For now, we'll search in description or notes
        filters_list.append(or_(
            Property.description.ilike(f"%{property_type}%"),
            Property.cadastral_data.ilike(f"%{property_type}%")
        ))
    if rooms is not None:
        # Assuming rooms is stored as string or number - adjust based on schema
        # This might need to be adjusted based on how rooms are stored
        pass  # Add room filtering when schema is confirmed
    if price_min is not None:
        filters_list.append(Property.price >= price_min)
    if price_max is not None:
        filters_list.append(Property.price <= price_max)
    if status:
        filters_list.append(Property.status == status)
    elif status_filter == 'not_closed':
        # Non chiusi = not venduto and not affittato
        filters_list.append(Property.status.notin_(['venduto', 'affittato']))
    if is_active is not None:
        filters_list.append(Property.is_active == is_active)
    if has_coordinates is True:
        filters_list.append(Property.latitude.isnot(None))
        filters_list.append(Property.longitude.isnot(None))
    elif has_coordinates is False:
        filters_list.append(or_(
            Property.latitude.is_(None),
            Property.longitude.is_(None)
        ))
    
    if filters_list:
        query = query.where(and_(*filters_list))
    
    query = query.offset(skip).limit(limit)
    result = await db.execute(query)
    properties = result.scalars().all()

    def to_dict(p: Property):
        return {
            "id": str(p.id),
            "code": p.code,
            "owner": p.owner,
            "address": p.address,
            "zone": p.zone,
            "price": float(p.price) if p.price else None,
            "status": p.status,
            "is_active": p.is_active,
            "property_type": getattr(p, 'property_type', None),
            "rooms": getattr(p, 'rooms', None),
            "latitude": float(p.latitude) if p.latitude else None,
            "longitude": float(p.longitude) if p.longitude else None
        }

    # Optional geospatial filtering by lat/lng within a radius (km)
    if lat is not None and lng is not None:
        # Default radius to 2km if not provided
        r_km = radius_km if radius_km is not None else 2.0
        import math

        def haversine(lat1, lon1, lat2, lon2):
            R = 6371.0  # Earth radius in km
            phi1 = math.radians(lat1)
            phi2 = math.radians(lat2)
            dphi = math.radians(lat2 - lat1)
            dlambda = math.radians(lon2 - lon1)
            a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
            c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
            return R * c

        filtered = []
        for p in properties:
            if p.latitude is not None and p.longitude is not None:
                try:
                    dist = haversine(float(p.latitude), float(p.longitude), float(lat), float(lng))
                    if dist <= r_km:
                        filtered.append(p)
                except Exception:
                    # Skip any invalid coords
                    continue
        return [to_dict(p) for p in filtered]

    return [to_dict(p) for p in properties]

@router.post("/properties")
async def create_property(
    property_data: PropertyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Create a new property"""
    # Check if code exists
    result = await db.execute(select(Property).where(Property.code == property_data.code))
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Property code already exists")
    
    new_property = Property(
        **property_data.dict(),
        created_by=current_user.id
    )
    
    db.add(new_property)
    await db.commit()
    await db.refresh(new_property)
    
    return {"id": str(new_property.id), "code": new_property.code}

async def _process_properties_import_file(upload: UploadFile, mapping_json: Optional[str], db: AsyncSession, current_user: User):
        content = await upload.read()
        mapping = None
        if mapping_json:
            try:
                mapping = json.loads(mapping_json)
            except:
                mapping = None

        # Detect file type
        if upload.filename.endswith('.csv'):
            if mapping:
                df = pd.read_csv(io.BytesIO(content), header=0)
            else:
                df = pd.read_csv(io.BytesIO(content), skiprows=3, header=None)
        elif upload.filename.endswith(('.xlsx', '.xls')):
            if mapping:
                df = pd.read_excel(io.BytesIO(content), header=0)
            else:
                df = pd.read_excel(io.BytesIO(content), skiprows=3, header=None)
        else:
            raise HTTPException(status_code=400, detail="Unsupported file format. Use CSV or Excel (.xlsx, .xls)")

        def clean_text(text):
            if pd.isna(text) or not text:
                return None
            cleaned = str(text).strip()
            cleaned = cleaned.replace('|', '').replace('"', '').replace("'", '').strip()
            cleaned = cleaned.rstrip(' -').strip()
            return cleaned if cleaned else None

        def parse_price(price_str):
            if pd.isna(price_str) or not price_str:
                return None
            try:
                cleaned = str(price_str).replace("'", "").replace("€", "").replace(" ", "").strip()
                cleaned = cleaned.replace(",", ".")
                return float(cleaned)
            except:
                return None

        imported_local = []
        errors_local = []
        skipped_local = []

        for idx, row in df.iterrows():
            try:
                property_code = None
                status = None
                date = None
                timestamp = None
                agent = None
                property_type = None
                address = None
                owner = None
                phone = None
                zone = None
                rooms = None
                price = None

                if mapping:
                    if 'code' in mapping and mapping['code'] in df.columns:
                        code_val = row[mapping['code']]
                        property_code = str(code_val).strip() if not pd.isna(code_val) else None

                    if 'address' in mapping and mapping['address'] in df.columns:
                        address_val = row[mapping['address']]
                        address = clean_text(address_val) if not pd.isna(address_val) else None

                    if 'owner' in mapping and mapping['owner'] in df.columns:
                        owner_val = row[mapping['owner']]
                        owner = str(owner_val).strip() if not pd.isna(owner_val) else None

                    if 'phone' in mapping and mapping['phone'] in df.columns:
                        phone_val = row[mapping['phone']]
                        phone = str(phone_val).strip() if not pd.isna(phone_val) else None

                    if 'zone' in mapping and mapping['zone'] in df.columns:
                        zone_val = row[mapping['zone']]
                        zone = clean_text(zone_val) if not pd.isna(zone_val) else None

                    if 'price' in mapping and mapping['price'] in df.columns:
                        price_val = row[mapping['price']]
                        price = parse_price(price_val) if not pd.isna(price_val) else None

                    if 'status' in mapping and mapping['status'] in df.columns:
                        status_val = row[mapping['status']]
                        status = str(status_val).strip() if not pd.isna(status_val) else None

                    if 'property_type' in mapping and mapping['property_type'] in df.columns:
                        property_type_val = row[mapping['property_type']]
                        property_type = str(property_type_val).strip() if not pd.isna(property_type_val) else None

                    if 'rooms' in mapping and mapping['rooms'] in df.columns:
                        rooms_val = row[mapping['rooms']]
                        rooms = str(rooms_val).strip() if not pd.isna(rooms_val) else None
                else:
                    if len(row) > 3 and not pd.isna(row.iloc[3]) and str(row.iloc[3]).strip():
                        code_candidate = str(row.iloc[3]).strip()
                        if code_candidate and not code_candidate.startswith('http') and any(c.isalnum() for c in code_candidate):
                            property_code = code_candidate
                            status = row.iloc[4] if len(row) > 4 else None
                            date = row.iloc[5] if len(row) > 5 else None
                            timestamp = row.iloc[6] if len(row) > 6 else None
                            agent = row.iloc[7] if len(row) > 7 else None
                            property_type = row.iloc[8] if len(row) > 8 else None
                            address = row.iloc[9] if len(row) > 9 else None
                            owner = row.iloc[10] if len(row) > 10 else None
                            phone = row.iloc[11] if len(row) > 11 else None
                            zone = row.iloc[12] if len(row) > 12 else None
                            rooms = row.iloc[13] if len(row) > 13 else None
                            price = row.iloc[14] if len(row) > 14 else None

                    if not property_code and len(row) > 27 and not pd.isna(row.iloc[27]) and str(row.iloc[27]).strip():
                        code_candidate = str(row.iloc[27]).strip()
                        if code_candidate and not code_candidate.startswith('http') and any(c.isalnum() for c in code_candidate):
                            status = row.iloc[3] if len(row) > 3 else None
                            property_type = row.iloc[6] if len(row) > 6 else None
                            address = row.iloc[7] if len(row) > 7 else None
                            owner = row.iloc[8] if len(row) > 8 else None
                            phone = row.iloc[9] if len(row) > 9 else None
                            zone = row.iloc[10] if len(row) > 10 else None
                            rooms = row.iloc[11] if len(row) > 11 else None
                            price = row.iloc[12] if len(row) > 12 else None
                            property_code = code_candidate
                            date = row.iloc[28] if len(row) > 28 else None
                            timestamp = row.iloc[29] if len(row) > 29 else None
                            agent = row.iloc[30] if len(row) > 30 else None

                if not property_code or not str(property_code).strip():
                    continue

                existing = await db.execute(select(Property).where(Property.code == property_code))
                if existing.scalar_one_or_none():
                    skipped_local.append(f"Property {property_code} already exists")
                    continue

                if address and not pd.isna(address):
                    address = clean_text(address) or str(address).strip()
                if zone and not pd.isna(zone):
                    zone = clean_text(zone) or str(zone).strip()

                description_parts = []
                if not pd.isna(property_type) and str(property_type).strip():
                    description_parts.append(f"Tipo: {str(property_type).strip()}")
                if not pd.isna(rooms) and str(rooms).strip() and str(rooms) != '-':
                    description_parts.append(f"Stanze: {str(rooms).strip()}")
                description = "\n".join(description_parts) if description_parts else None

                notes_parts = []
                if not pd.isna(agent) and str(agent).strip():
                    notes_parts.append(f"Agente: {str(agent).strip()}")
                if not pd.isna(date) and str(date).strip():
                    notes_parts.append(f"Data: {str(date).strip()}")
                if not pd.isna(timestamp) and str(timestamp).strip():
                    notes_parts.append(f"Timestamp: {str(timestamp).strip()}")
                if not pd.isna(phone) and str(phone).strip():
                    notes_parts.append(f"Telefono proprietario: {str(phone).strip()}")
                sensible_notes = "\n".join(notes_parts) if notes_parts else None

                parsed_price = parse_price(price)

                status_str = None
                if not pd.isna(status) and str(status).strip():
                    status_str = str(status).strip().lower()
                    if status_str in ['visitabile', 'attesa', 'venduto', 'affittato']:
                        status_str = status_str
                    else:
                        status_str = 'active'
                else:
                    status_str = 'active'

                property_data = {
                    "code": property_code,
                    "owner": str(owner).strip() if not pd.isna(owner) and owner else None,
                    "address": address if address else "Indirizzo non specificato",
                    "zone": str(zone).strip() if not pd.isna(zone) and zone else None,
                    "description": description,
                    "sensible_notes": sensible_notes,
                    "price": parsed_price,
                    "status": status_str,
                    "is_active": True,
                    "created_by": current_user.id
                }

                property_data = {k: v for k, v in property_data.items() if v is not None or k == "address"}

                new_property = Property(**property_data)
                db.add(new_property)
                await db.flush()

                imported_local.append({
                    "id": str(new_property.id),
                    "code": property_code,
                    "address": address,
                    "zone": zone,
                    "price": parsed_price
                })
            except Exception as e:
                errors_local.append(f"Row {idx + 4}: {str(e)}")
                continue

        return imported_local, skipped_local, errors_local
@router.post("/properties/import")
async def import_properties(
    file: UploadFile = File(...),
    column_mapping: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Import properties from CSV/Excel file with column mapping or Intermedia PROPOSTA format"""
    import json
    imported, skipped, errors = await _process_properties_import_file(file, column_mapping, db, current_user)
    await db.commit()
    return {
        "imported": len(imported),
        "properties": imported,
        "skipped": skipped if skipped else None,
        "errors": errors if errors else None
    }

@router.post("/properties/import/batch")
async def import_properties_batch(
    files: List[UploadFile] = File(...),
    column_mapping: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Import multiple property files sequentially (CSV/Excel) with optional column mapping"""
    if not files or len(files) == 0:
        raise HTTPException(status_code=400, detail="No files uploaded")

    total_imported = []
    total_skipped: List[str] = []
    total_errors: List[str] = []

    for upload in files:
        try:
            imported, skipped, errors = await _process_properties_import_file(upload, column_mapping, db, current_user)
            total_imported.extend(imported)
            if skipped:
                total_skipped.extend(skipped)
            if errors:
                total_errors.extend(errors)
        finally:
            # Ensure file is released
            await upload.close()

    await db.commit()

    return {
        "files": len(files),
        "imported": len(total_imported),
        "properties": total_imported,
        "skipped": total_skipped if total_skipped else None,
        "errors": total_errors if total_errors else None
    }

def generate_fresh_photo_url(stored_url: str) -> Optional[str]:
    """Helper function to generate fresh signed URL for a photo"""
    from app.utils.photo_upload import generate_signed_url_for_photo
    if not stored_url:
        return None
    
    # Only regenerate if it's a Backblaze URL and we're using signed URLs
    # For public URLs or local paths, return as-is
    use_signed = os.getenv("B2_USE_SIGNED_URLS", "true").lower() == "true"
    
    if use_signed and ('backblazeb2.com' in stored_url or (os.getenv("B2_PUBLIC_URL") and stored_url.startswith(os.getenv("B2_PUBLIC_URL", "")))):
        try:
            fresh_url = generate_signed_url_for_photo(stored_url)
            # Only return fresh URL if generation succeeded, otherwise return original
            return fresh_url if fresh_url else stored_url
        except Exception as e:
            print(f"Error generating fresh URL: {str(e)}")
            return stored_url  # Return original on error
    
    # If it's a local file path or public URL, return as-is
    return stored_url

@router.get("/properties/{property_id}")
async def get_property(
    property_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get property details"""
    result = await db.execute(select(Property).where(Property.id == property_id))
    property = result.scalar_one_or_none()
    
    if not property:
        raise HTTPException(status_code=404, detail="Property not found")
    
    # Get photos and documents
    photos_result = await db.execute(
        select(PropertyPhoto).where(PropertyPhoto.property_id == property_id)
    )
    photos = photos_result.scalars().all()
    
    docs_result = await db.execute(
        select(PropertyDocument).where(PropertyDocument.property_id == property_id)
    )
    documents = docs_result.scalars().all()
    
    return {
        "id": str(property.id),
        "code": property.code,
        "owner": property.owner,
        "address": property.address,
        "zone": property.zone,
        "cadastral_data": property.cadastral_data,
        "description": property.description,
        "sensible_notes": property.sensible_notes,
        "price": float(property.price) if property.price else None,
        "status": property.status,
        "is_active": property.is_active,
        "latitude": float(property.latitude) if property.latitude else None,
        "longitude": float(property.longitude) if property.longitude else None,
        "billquant_site_visit_id": property.billquant_site_visit_id,
        "photos": [
            {
                "id": str(p.id), 
                "file_path": p.file_path, 
                "file_name": p.file_name,
                "url": generate_fresh_photo_url(p.file_path) if p.file_path else None
            } 
            for p in photos
        ],
        "documents": [
            {
                "id": str(d.id),
                "file_path": d.file_path,
                "file_name": d.file_name,
                "url": generate_fresh_photo_url(d.file_path) if d.file_path else None
            }
            for d in documents
        ]
    }

@router.put("/properties/{property_id}")
async def update_property(
    property_id: UUID,
    property_data: PropertyUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Update property"""
    result = await db.execute(select(Property).where(Property.id == property_id))
    property = result.scalar_one_or_none()
    
    if not property:
        raise HTTPException(status_code=404, detail="Property not found")
    
    # Update only provided fields
    update_data = property_data.dict(exclude_unset=True)
    for key, value in update_data.items():
        setattr(property, key, value)
    
    await db.commit()
    await db.refresh(property)
    
    return {
        "id": str(property.id),
        "code": property.code,
        "status": property.status
    }

@router.post("/properties/{property_id}/photos")
async def upload_property_photo(
    property_id: UUID,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Upload property photo with compression and Backblaze B2 storage"""
    from app.utils.photo_upload import process_and_upload_photo
    
    # Verify property exists
    result = await db.execute(select(Property).where(Property.id == property_id))
    property_obj = result.scalar_one_or_none()
    if not property_obj:
        raise HTTPException(status_code=404, detail="Property not found")
    
    # Read file content
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Empty file")
    
    try:
        # Process (compress/resize) and upload to Backblaze B2
        photo_url = process_and_upload_photo(content, file.filename or "photo.jpg", str(property_id))
        
        if not photo_url:
            raise HTTPException(status_code=500, detail="Failed to upload photo to Backblaze")
        
        # Set billquant_site_visit_id if not already set (use property_id as the folder/query ID)
        if not property_obj.billquant_site_visit_id:
            property_obj.billquant_site_visit_id = str(property_id)
            await db.commit()
        
        # Create database record with Backblaze URL
        photo = PropertyPhoto(
            property_id=property_id,
            file_path=photo_url,  # Store Backblaze URL instead of local path
            file_name=file.filename,
            file_size=len(content),
            mime_type="image/jpeg"  # Always JPEG after compression
        )
        
        db.add(photo)
        await db.commit()
        await db.refresh(photo)
        
        return {
            "id": str(photo.id),
            "file_path": photo_url,
            "url": photo_url,
            "billquant_site_visit_id": property_obj.billquant_site_visit_id
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        print(f"Error uploading photo: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error uploading photo: {str(e)}")

@router.post("/properties/{property_id}/documents")
async def upload_property_document(
    property_id: UUID,
    file: UploadFile = File(...),
    document_type: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Upload a property document to Backblaze B2 and create DB record"""
    from app.utils.photo_upload import upload_to_backblaze
    # Verify property exists
    result = await db.execute(select(Property).where(Property.id == property_id))
    property_obj = result.scalar_one_or_none()
    if not property_obj:
        raise HTTPException(status_code=404, detail="Property not found")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Empty file")

    try:
        # Deduce content type
        content_type = file.content_type or "application/octet-stream"
        filename = file.filename or "document"
        # Reject images for document endpoint
        image_exts = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.heic', '.heif')
        if (content_type.startswith('image/')) or (filename.lower().endswith(image_exts)):
            raise HTTPException(status_code=400, detail="I documenti non possono essere immagini. Usa l'area Foto sopra.")
        folder = f"properties/{property_id}/docs"
        url = upload_to_backblaze(content, filename, folder, content_type)
        if not url:
            raise HTTPException(status_code=500, detail="Failed to upload document")

        document = PropertyDocument(
            property_id=property_id,
            file_path=url,
            file_name=filename,
            file_size=len(content),
            mime_type=content_type,
            document_type=document_type
        )
        db.add(document)
        await db.commit()
        await db.refresh(document)

        return {
            "id": str(document.id),
            "file_path": document.file_path,
            "url": document.file_path,
            "file_name": document.file_name,
            "mime_type": document.mime_type,
            "document_type": document.document_type
        }
    except Exception as e:
        await db.rollback()
        print(f"Error uploading document: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error uploading document: {str(e)}")

@router.get("/properties/{property_id}/photos/list")
async def list_property_photos_from_backblaze(
    property_id: UUID,
    db: AsyncSession = Depends(get_db)
):
    """
    List all photos from Backblaze B2 for a property.
    Public endpoint (no Bearer token required).
    """
    from app.utils.photo_upload import list_photos_from_backblaze
    
    # Verify property exists
    result = await db.execute(select(Property).where(Property.id == property_id))
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Property not found")
    
    try:
        photos = list_photos_from_backblaze(str(property_id))
        return {
            "success": True,
            "property_id": str(property_id),
            "photos": photos,
            "count": len(photos)
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        print(f"Error listing photos: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error listing photos: {str(e)}")

@router.get("/properties/{property_id}/photos/list/public")
async def list_property_photos_public(
    property_id: UUID,
    ts: int,  # Unix timestamp (seconds)
    sig: str, # HMAC SHA256 hex digest of f"{property_id}.{ts}"
    db: AsyncSession = Depends(get_db)
):
    """
    Public, signed endpoint to list photos without Bearer token.
    Signature: HMAC-SHA256(secret, f"{property_id}.{ts}") sent as hex in `sig`.
    Time window: 5 minutes.
    """
    from app.core.config import settings
    from app.utils.photo_upload import list_photos_from_backblaze
    import hmac, hashlib
    from datetime import datetime, timezone

    # Require shared secret configured
    secret = settings.SITE_PLANNER_SHARED_SECRET
    if not secret:
        raise HTTPException(status_code=403, detail="Public listing disabled")

    # Check timestamp freshness (±5 minutes)
    now = int(datetime.now(timezone.utc).timestamp())
    if abs(now - int(ts)) > 300:
        raise HTTPException(status_code=403, detail="Signature expired")

    # Verify HMAC signature
    message = f"{property_id}.{ts}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        raise HTTPException(status_code=403, detail="Invalid signature")

    # Verify property exists
    result = await db.execute(select(Property).where(Property.id == property_id))
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Property not found")

    try:
        photos = list_photos_from_backblaze(str(property_id))
        return {
            "success": True,
            "property_id": str(property_id),
            "photos": photos,
            "count": len(photos)
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        print(f"Error listing photos (public): {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error listing photos: {str(e)}")

@router.delete("/properties/{property_id}/photos/{photo_id}")
async def delete_property_photo(
    property_id: UUID,
    photo_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete a property photo"""
    # Verify property exists
    result = await db.execute(select(Property).where(Property.id == property_id))
    property_obj = result.scalar_one_or_none()
    if not property_obj:
        raise HTTPException(status_code=404, detail="Property not found")
    
    # Verify photo exists and belongs to this property
    photo_result = await db.execute(
        select(PropertyPhoto).where(
            PropertyPhoto.id == photo_id,
            PropertyPhoto.property_id == property_id
        )
    )
    photo = photo_result.scalar_one_or_none()
    if not photo:
        raise HTTPException(status_code=404, detail="Photo not found")
    
    try:
        # Delete from Backblaze B2 if it's a Backblaze URL
        if photo.file_path and ('backblazeb2.com' in photo.file_path or 's3.' in photo.file_path):
            try:
                from app.utils.photo_upload import B2_BUCKET_NAME, B2_ENDPOINT_URL, B2_APPLICATION_KEY_ID, B2_APPLICATION_KEY
                import boto3
                from botocore.config import Config
                
                # Extract key from URL
                from urllib.parse import urlparse, unquote
                parsed = urlparse(photo.file_path)
                key = unquote(parsed.path.lstrip('/'))
                
                # Remove bucket name from path if present
                if key.startswith(f"{B2_BUCKET_NAME}/"):
                    key = key[len(f"{B2_BUCKET_NAME}/"):]
                
                # Delete from Backblaze B2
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
                s3_client.delete_object(Bucket=B2_BUCKET_NAME, Key=key)
            except Exception as e:
                # Log error but don't fail - we'll still delete from database
                print(f"Warning: Failed to delete photo from Backblaze B2: {str(e)}")
        
        # Delete from database
        await db.delete(photo)
        await db.commit()
        
        return {"success": True, "message": "Photo deleted successfully"}
    except Exception as e:
        await db.rollback()
        print(f"Error deleting photo: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error deleting photo: {str(e)}")

@router.delete("/properties/{property_id}/documents/{document_id}")
async def delete_property_document(
    property_id: UUID,
    document_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete a property document from Backblaze and database"""
    # Verify property exists
    result = await db.execute(select(Property).where(Property.id == property_id))
    property_obj = result.scalar_one_or_none()
    if not property_obj:
        raise HTTPException(status_code=404, detail="Property not found")

    # Verify document exists
    doc_result = await db.execute(
        select(PropertyDocument).where(
            PropertyDocument.id == document_id,
            PropertyDocument.property_id == property_id
        )
    )
    document = doc_result.scalar_one_or_none()
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")

    try:
        # Delete from Backblaze if URL present
        if document.file_path and ('backblazeb2.com' in document.file_path or 's3.' in document.file_path):
            try:
                from app.utils.photo_upload import B2_BUCKET_NAME, B2_ENDPOINT_URL, B2_APPLICATION_KEY_ID, B2_APPLICATION_KEY
                import boto3
                from botocore.config import Config
                from urllib.parse import urlparse, unquote
                parsed = urlparse(document.file_path)
                key = unquote(parsed.path.lstrip('/'))
                if key.startswith(f"{B2_BUCKET_NAME}/"):
                    key = key[len(f"{B2_BUCKET_NAME}/"):]

                region_match = None
                if 'backblazeb2.com' in B2_ENDPOINT_URL:
                    parts = B2_ENDPOINT_URL.replace('https://', '').replace('http://', '').split('.')
                    if len(parts) >= 2 and parts[0] == 's3':
                        region_match = parts[1]

                s3_config = Config(signature_version='s3v4', s3={'addressing_style': 'virtual'})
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
                s3_client.delete_object(Bucket=B2_BUCKET_NAME, Key=key)
            except Exception as e:
                print(f"Warning: Failed to delete document from Backblaze B2: {str(e)}")

        await db.delete(document)
        await db.commit()
        return {"success": True, "message": "Document deleted successfully"}
    except Exception as e:
        await db.rollback()
        print(f"Error deleting document: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error deleting document: {str(e)}")

# Clients endpoints
@router.get("/clients")
async def list_clients(
    skip: int = 0,
    limit: int = 100,
    search: Optional[str] = None,
    area_of_interest: Optional[str] = None,
    phone: Optional[str] = None,
    budget_min: Optional[float] = None,
    budget_max: Optional[float] = None,
    status: Optional[str] = None,
    transaction_type: Optional[str] = None,
    has_coordinates: Optional[bool] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """List clients with filters"""
    # Mock mode returns a small sample list
    if getattr(current_user, "auth_mode", None) == "mock":
        return [
            {
                "id": "00000000-0000-0000-0000-00000000c201",
                "first_name": "Marco",
                "last_name": "Neri",
                "email": "m.neri@example.com",
                "phone": "+39 345 778 1122",
                "area_of_interest": "Navigli, Milano",
                "budget": 320000.0,
                "status": "active",
                "transaction_type": "buy",
                "latitude": 45.4489,
                "longitude": 9.1744,
            },
            {
                "id": "00000000-0000-0000-0000-00000000c202",
                "first_name": "Sara",
                "last_name": "Conti",
                "email": "s.conti@example.com",
                "phone": "+39 320 556 9043",
                "area_of_interest": "Nord Milano",
                "budget": 300000.0,
                "status": "active",
                "transaction_type": "buy",
                "latitude": 45.5231,
                "longitude": 9.1606,
            },
            {
                "id": "00000000-0000-0000-0000-00000000c203",
                "first_name": "Studio",
                "last_name": "Riva",
                "email": "studio.riva@example.com",
                "phone": "+39 02 1234 5678",
                "area_of_interest": "Centro, Milano",
                "budget": 1200000.0,
                "status": "active",
                "transaction_type": "rent",
                "latitude": 45.4642,
                "longitude": 9.1900,
            },
        ]
    query = select(RealEstateClient)
    
    filters = []
    if search:
        filters.append(or_(
            RealEstateClient.first_name.ilike(f"%{search}%"),
            RealEstateClient.last_name.ilike(f"%{search}%"),
            RealEstateClient.phone.ilike(f"%{search}%"),
            RealEstateClient.email.ilike(f"%{search}%"),
            RealEstateClient.area_of_interest.ilike(f"%{search}%")
        ))
    if area_of_interest:
        filters.append(RealEstateClient.area_of_interest.ilike(f"%{area_of_interest}%"))
    if phone:
        filters.append(RealEstateClient.phone.ilike(f"%{phone}%"))
    if budget_min is not None:
        filters.append(RealEstateClient.budget >= budget_min)
    if budget_max is not None:
        filters.append(RealEstateClient.budget <= budget_max)
    if status:
        filters.append(RealEstateClient.status == status)
    if transaction_type:
        filters.append(RealEstateClient.transaction_type == transaction_type)
    if has_coordinates is True:
        filters.append(RealEstateClient.latitude.isnot(None))
        filters.append(RealEstateClient.longitude.isnot(None))
    elif has_coordinates is False:
        filters.append(or_(
            RealEstateClient.latitude.is_(None),
            RealEstateClient.longitude.is_(None)
        ))
    
    if filters:
        query = query.where(and_(*filters))
    
    query = query.offset(skip).limit(limit)
    result = await db.execute(query)
    clients = result.scalars().all()
    
    return [{
        "id": str(c.id),
        "first_name": c.first_name,
        "last_name": c.last_name,
        "phone": c.phone,
        "email": c.email,
        "area_of_interest": c.area_of_interest,
        "budget": float(c.budget) if c.budget else None,
        "status": c.status,
        "transaction_type": c.transaction_type,
        "latitude": float(c.latitude) if c.latitude else None,
        "longitude": float(c.longitude) if c.longitude else None
    } for c in clients]

@router.get("/clients/{client_id}")
async def get_client(
    client_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get client details"""
    result = await db.execute(select(RealEstateClient).where(RealEstateClient.id == client_id))
    client = result.scalar_one_or_none()
    
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    
    return {
        "id": str(client.id),
        "first_name": client.first_name,
        "last_name": client.last_name,
        "phone": client.phone,
        "email": client.email,
        "area_of_interest": client.area_of_interest,
        "budget": float(client.budget) if client.budget else None,
        "status": client.status,
        "transaction_type": client.transaction_type,
        "notes": client.notes,
        "latitude": float(client.latitude) if client.latitude else None,
        "longitude": float(client.longitude) if client.longitude else None,
        "geocoding_data": client.geocoding_data
    }

@router.post("/clients")
async def create_client(
    client_data: ClientCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Create a new client"""
    new_client = RealEstateClient(
        **client_data.dict(exclude_none=True),
        created_by=current_user.id
    )
    
    db.add(new_client)
    await db.commit()
    await db.refresh(new_client)
    
    return {"id": str(new_client.id)}

@router.put("/clients/{client_id}")
async def update_client(
    client_id: UUID,
    client_data: ClientUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Update client"""
    result = await db.execute(select(RealEstateClient).where(RealEstateClient.id == client_id))
    client = result.scalar_one_or_none()
    
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    
    # Update only provided fields
    update_data = client_data.dict(exclude_unset=True)
    for key, value in update_data.items():
        setattr(client, key, value)
    
    await db.commit()
    await db.refresh(client)
    
    return {
        "id": str(client.id),
        "first_name": client.first_name,
        "last_name": client.last_name,
        "status": client.status
    }

@router.post("/clients/import")
async def import_clients(
    file: UploadFile = File(...),
    column_mapping: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Import clients from CSV/Excel file with column mapping"""
    import json
    
    content = await file.read()
    mapping = None
    if column_mapping:
        try:
            mapping = json.loads(column_mapping)
        except:
            pass
    
    # Detect file type and read with header
    if file.filename.endswith('.csv'):
        df = pd.read_csv(io.BytesIO(content), header=0)
    elif file.filename.endswith(('.xlsx', '.xls')):
        df = pd.read_excel(io.BytesIO(content), header=0)
    else:
        raise HTTPException(status_code=400, detail="Unsupported file format. Use CSV or Excel (.xlsx, .xls)")
    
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
    
    def parse_price(price_str):
        """Parse price from format like '200'000,00 €' to float"""
        if pd.isna(price_str) or not price_str:
            return None
        try:
            # Remove currency symbols and spaces, replace comma with dot
            cleaned = str(price_str).replace("'", "").replace("€", "").replace(" ", "").strip()
            cleaned = cleaned.replace(",", ".")
            return float(cleaned)
        except:
            return None

    def parse_transaction_type(val):
        """Normalize transaction type from various labels to 'buy' or 'rent'."""
        if pd.isna(val) or not val:
            return None
        s = str(val).strip().lower()
        # Remove accents and trim
        s = re.sub(r"[\s]+", " ", s)
        # Map common Italian/English terms
        buy_terms = {"buy", "acquisto", "compra", "acquistare", "acquirente"}
        rent_terms = {"rent", "affitto", "locazione", "affittare", "condurre"}
        if s in buy_terms:
            return "buy"
        if s in rent_terms:
            return "rent"
        return None
    
    def split_name(full_name):
        """Split full name into first_name and last_name"""
        if pd.isna(full_name) or not full_name:
            return None, None
        parts = str(full_name).strip().split()
        if len(parts) == 1:
            return parts[0], None
        elif len(parts) >= 2:
            return parts[0], " ".join(parts[1:])
        return None, None
    
    imported = []
    errors = []
    
    # Use column mapping if provided, otherwise use hardcoded positions
    for idx, row in df.iterrows():
        try:
            full_name = None
            phone = None
            email = None
            area_of_interest = None
            budget = None
            transaction_type = None
            
            if mapping:
                # Use column mapping
                first_name_val = None
                last_name_val = None
                
                if 'first_name' in mapping and mapping['first_name'] in df.columns:
                    first_name_val = row[mapping['first_name']] if not pd.isna(row[mapping['first_name']]) else None
                
                if 'last_name' in mapping and mapping['last_name'] in df.columns:
                    last_name_val = row[mapping['last_name']] if not pd.isna(row[mapping['last_name']]) else None
                
                # If first_name is provided but last_name is not, check if first_name contains full name
                if first_name_val and not last_name_val:
                    full_name_str = str(first_name_val).strip()
                    # If it contains spaces, it's likely a full name - split it
                    if ' ' in full_name_str:
                        first_name_val, last_name_val = split_name(full_name_str)
                    else:
                        # Single word, use as first_name only
                        first_name_val = full_name_str
                        last_name_val = None
                elif first_name_val and last_name_val:
                    # Both provided, use as is
                    first_name_val = str(first_name_val).strip()
                    last_name_val = str(last_name_val).strip()
                
                if first_name_val:
                    full_name = str(first_name_val).strip()
                    if last_name_val:
                        full_name += f" {str(last_name_val).strip()}"
                
                if 'phone' in mapping and mapping['phone'] in df.columns:
                    phone_val = row[mapping['phone']]
                    phone = str(phone_val).strip() if not pd.isna(phone_val) else None
                
                if 'email' in mapping and mapping['email'] in df.columns:
                    email_val = row[mapping['email']]
                    email = str(email_val).strip() if not pd.isna(email_val) else None
                
                if 'area_of_interest' in mapping and mapping['area_of_interest'] in df.columns:
                    area_val = row[mapping['area_of_interest']]
                    area_of_interest = clean_text(area_val) if not pd.isna(area_val) else None
                
                if 'budget' in mapping and mapping['budget'] in df.columns:
                    budget_val = row[mapping['budget']]
                    budget = parse_price(budget_val) if not pd.isna(budget_val) else None
                if 'transaction_type' in mapping and mapping['transaction_type'] in df.columns:
                    tt_val = row[mapping['transaction_type']]
                    transaction_type = parse_transaction_type(tt_val)
            else:
                # Fallback to hardcoded pattern detection (original logic)
                # Check pattern 1: Contact info at columns 2-6
                if len(row) > 2 and not pd.isna(row.iloc[2]) and str(row.iloc[2]).strip():
                    name_candidate = str(row.iloc[2]).strip()
                    if name_candidate and not name_candidate.startswith('http') and any(c.isalpha() for c in name_candidate):
                        full_name = name_candidate
                        phone = row.iloc[3] if len(row) > 3 else None
            
            # Determine first_name and last_name
            if mapping and 'first_name' in mapping and mapping['first_name'] in df.columns:
                # Use the already processed first_name_val and last_name_val from above
                first_name = first_name_val
                last_name = last_name_val
            elif full_name:
                # No mapping or no first_name in mapping, split full_name
                first_name, last_name = split_name(full_name)
            else:
                # Skip if no name found
                continue
            
            # Skip if no first_name found
            if not first_name or not str(first_name).strip():
                continue
            
            # Create client
            client_data = {
                "first_name": first_name,
                "last_name": last_name,
                "phone": phone,
                "email": email,
                "area_of_interest": area_of_interest,
                "budget": budget,
                "transaction_type": transaction_type,
                "status": "active",
                "created_by": current_user.id
            }
            
            # Remove None values
            client_data = {k: v for k, v in client_data.items() if v is not None}
            
            new_client = RealEstateClient(**client_data)
            db.add(new_client)
            await db.flush()  # Flush to get the ID without committing
            
            imported.append({
                "id": str(new_client.id),
                "name": f"{first_name} {last_name}".strip(),
                "phone": client_data.get("phone"),
                "area_of_interest": area_of_interest
            })
        except Exception as e:
            errors.append(f"Row {idx + 4}: {str(e)}")  # +4 because we skipped 3 rows and pandas is 0-indexed
            continue
    
    await db.commit()
    
    return {
        "imported": len(imported),
        "clients": imported,
        "errors": errors if errors else None
    }

@router.post("/clients/import/batch")
async def import_clients_batch(
    files: List[UploadFile] = File(...),
    column_mapping: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Import multiple client files sequentially (CSV/Excel) with optional column mapping"""
    if not files or len(files) == 0:
        raise HTTPException(status_code=400, detail="No files uploaded")

    total_imported = []
    total_errors: List[str] = []

    for file in files:
        try:
            content = await file.read()
            mapping = None
            if column_mapping:
                try:
                    mapping = json.loads(column_mapping)
                except:
                    mapping = None

            # Detect file type and read with header
            if file.filename.endswith('.csv'):
                df = pd.read_csv(io.BytesIO(content), header=0)
            elif file.filename.endswith(('.xlsx', '.xls')):
                df = pd.read_excel(io.BytesIO(content), header=0)
            else:
                total_errors.append(f"Unsupported file format for {file.filename}")
                continue

            def clean_text(text):
                if pd.isna(text) or not text:
                    return None
                cleaned = str(text).strip()
                cleaned = cleaned.replace('|', '').replace('"', '').replace("'", '').strip()
                cleaned = cleaned.rstrip(' -').strip()
                return cleaned if cleaned else None

            def parse_price(price_str):
                if pd.isna(price_str) or not price_str:
                    return None
                try:
                    cleaned = str(price_str).replace("'", "").replace("€", "").replace(" ", "").strip()
                    cleaned = cleaned.replace(",", ".")
                    return float(cleaned)
                except:
                    return None

            def parse_transaction_type(val):
                if pd.isna(val) or not val:
                    return None
                s = str(val).strip().lower()
                s = re.sub(r"[\s]+", " ", s)
                buy_terms = {"buy", "acquisto", "compra", "acquistare", "acquirente"}
                rent_terms = {"rent", "affitto", "locazione", "affittare", "condurre"}
                if s in buy_terms:
                    return "buy"
                if s in rent_terms:
                    return "rent"
                return None

            def split_name(full_name):
                if pd.isna(full_name) or not full_name:
                    return None, None
                parts = str(full_name).strip().split()
                if len(parts) == 1:
                    return parts[0], None
                elif len(parts) >= 2:
                    return parts[0], " ".join(parts[1:])
                return None, None

            for idx, row in df.iterrows():
                try:
                    full_name = None
                    phone = None
                    email = None
                    area_of_interest = None
                    budget = None
                    transaction_type = None

                    first_name_val = None
                    last_name_val = None

                    if mapping:
                        if 'first_name' in mapping and mapping['first_name'] in df.columns:
                            first_name_val = row[mapping['first_name']] if not pd.isna(row[mapping['first_name']]) else None
                        if 'last_name' in mapping and mapping['last_name'] in df.columns:
                            last_name_val = row[mapping['last_name']] if not pd.isna(row[mapping['last_name']]) else None
                        if first_name_val and not last_name_val:
                            full_name_str = str(first_name_val).strip()
                            if ' ' in full_name_str:
                                first_name_val, last_name_val = split_name(full_name_str)
                            else:
                                first_name_val = full_name_str
                                last_name_val = None
                        elif first_name_val and last_name_val:
                            first_name_val = str(first_name_val).strip()
                            last_name_val = str(last_name_val).strip()
                        if first_name_val:
                            full_name = str(first_name_val).strip()
                            if last_name_val:
                                full_name += f" {str(last_name_val).strip()}"
                        if 'phone' in mapping and mapping['phone'] in df.columns:
                            phone_val = row[mapping['phone']]
                            phone = str(phone_val).strip() if not pd.isna(phone_val) else None
                        if 'email' in mapping and mapping['email'] in df.columns:
                            email_val = row[mapping['email']]
                            email = str(email_val).strip() if not pd.isna(email_val) else None
                        if 'area_of_interest' in mapping and mapping['area_of_interest'] in df.columns:
                            area_val = row[mapping['area_of_interest']]
                            area_of_interest = clean_text(area_val) if not pd.isna(area_val) else None
                        if 'budget' in mapping and mapping['budget'] in df.columns:
                            budget_val = row[mapping['budget']]
                            budget = parse_price(budget_val) if not pd.isna(budget_val) else None
                        if 'transaction_type' in mapping and mapping['transaction_type'] in df.columns:
                            tt_val = row[mapping['transaction_type']]
                            transaction_type = parse_transaction_type(tt_val)
                    else:
                        if 'name' in df.columns:
                            full_name = str(row['name']).strip() if not pd.isna(row['name']) else None
                        elif 'full_name' in df.columns:
                            full_name = str(row['full_name']).strip() if not pd.isna(row['full_name']) else None
                        if 'phone' in df.columns:
                            phone = str(row['phone']).strip() if not pd.isna(row['phone']) else None
                        if 'email' in df.columns:
                            email = str(row['email']).strip() if not pd.isna(row['email']) else None
                        if 'area' in df.columns:
                            area_of_interest = clean_text(row['area']) if not pd.isna(row['area']) else None
                        if 'budget' in df.columns:
                            budget = parse_price(row['budget']) if not pd.isna(row['budget']) else None

                    # Derive first/last name
                    if not first_name_val and full_name:
                        first_name_val, last_name_val = split_name(full_name)

                    if not first_name_val or not str(first_name_val).strip():
                        continue

                    client_data = {
                        "first_name": first_name_val,
                        "last_name": last_name_val,
                        "phone": phone,
                        "email": email,
                        "area_of_interest": area_of_interest,
                        "budget": budget,
                        "transaction_type": transaction_type,
                        "status": "active",
                        "created_by": current_user.id
                    }
                    client_data = {k: v for k, v in client_data.items() if v is not None}

                    new_client = RealEstateClient(**client_data)
                    db.add(new_client)
                    await db.flush()

                    total_imported.append({
                        "id": str(new_client.id),
                        "name": f"{first_name_val} {last_name_val}".strip(),
                        "phone": client_data.get("phone"),
                        "area_of_interest": area_of_interest
                    })
                except Exception as e:
                    total_errors.append(f"Row {idx + 2} ({file.filename}): {str(e)}")
                    continue
        finally:
            await file.close()

    await db.commit()

    return {
        "files": len(files),
        "imported": len(total_imported),
        "clients": total_imported,
        "errors": total_errors if total_errors else None
    }

class DeleteClientsRequest(BaseModel):
    client_ids: List[UUID]

@router.delete("/clients/{client_id}")
async def delete_client(
    client_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete a client"""
    result = await db.execute(select(RealEstateClient).where(RealEstateClient.id == client_id))
    client = result.scalar_one_or_none()
    
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    
    await db.execute(delete(RealEstateClient).where(RealEstateClient.id == client_id))
    await db.commit()
    
    return {"status": "deleted", "id": str(client_id)}

@router.post("/clients/delete")
async def delete_clients(
    request: DeleteClientsRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete multiple clients"""
    if not request.client_ids:
        raise HTTPException(status_code=400, detail="No client IDs provided")
    
    # Verify clients exist
    result = await db.execute(
        select(RealEstateClient).where(RealEstateClient.id.in_(request.client_ids))
    )
    clients = result.scalars().all()
    
    if not clients:
        raise HTTPException(status_code=404, detail="No clients found")
    
    client_ids_list = [c.id for c in clients]
    
    # Delete clients
    await db.execute(
        delete(RealEstateClient).where(RealEstateClient.id.in_(client_ids_list))
    )
    await db.commit()
    
    return {
        "status": "deleted",
        "count": len(clients),
        "ids": [str(c.id) for c in clients]
    }

# Appointments endpoints
@router.get("/appointments")
async def list_appointments(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    property_id: Optional[UUID] = None,
    client_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """List appointments with filters"""
    query = select(Appointment)
    
    filters = []
    if start_date:
        filters.append(Appointment.start_time >= start_date)
    if end_date:
        filters.append(Appointment.start_time <= end_date)
    if property_id:
        filters.append(Appointment.property_id == property_id)
    if client_id:
        filters.append(Appointment.client_id == client_id)
    
    if filters:
        query = query.where(and_(*filters))
    
    query = query.order_by(Appointment.start_time)
    result = await db.execute(query)
    appointments = result.scalars().all()
    
    return [{
        "id": str(a.id),
        "property_id": str(a.property_id) if a.property_id else None,
        "client_id": str(a.client_id) if a.client_id else None,
        "title": a.title,
        "start_time": a.start_time.isoformat(),
        "end_time": a.end_time.isoformat() if a.end_time else None,
        "notes": a.notes,
        "status": a.status
    } for a in appointments]

@router.get("/appointments/{appointment_id}")
async def get_appointment(
    appointment_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Get a single appointment by ID"""
    result = await db.execute(
        select(Appointment).where(Appointment.id == appointment_id)
    )
    appointment = result.scalar_one_or_none()
    
    if not appointment:
        raise HTTPException(status_code=404, detail="Appointment not found")
    
    # Load related property if exists
    property_data = None
    if appointment.property_id:
        prop_result = await db.execute(select(Property).where(Property.id == appointment.property_id))
        prop = prop_result.scalar_one_or_none()
        if prop:
            property_data = {
                "id": str(prop.id),
                "code": prop.code,
                "address": prop.address,
                "zone": prop.zone
            }
    
    # Load related client if exists
    client_data = None
    if appointment.client_id:
        client_result = await db.execute(select(RealEstateClient).where(RealEstateClient.id == appointment.client_id))
        client = client_result.scalar_one_or_none()
        if client:
            client_data = {
                "id": str(client.id),
                "first_name": client.first_name,
                "last_name": client.last_name,
                "phone": client.phone,
                "area_of_interest": client.area_of_interest
            }
    
    return {
        "id": str(appointment.id),
        "property_id": str(appointment.property_id) if appointment.property_id else None,
        "client_id": str(appointment.client_id) if appointment.client_id else None,
        "property": property_data,
        "client": client_data,
        "title": appointment.title,
        "start_time": appointment.start_time.isoformat(),
        "end_time": appointment.end_time.isoformat() if appointment.end_time else None,
        "notes": appointment.notes,
        "status": appointment.status
    }

@router.put("/appointments/{appointment_id}")
async def update_appointment(
    appointment_id: UUID,
    appointment_data: AppointmentUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Update an appointment"""
    result = await db.execute(select(Appointment).where(Appointment.id == appointment_id))
    appointment = result.scalar_one_or_none()
    
    if not appointment:
        raise HTTPException(status_code=404, detail="Appointment not found")
    
    # Update fields
    update_data = appointment_data.dict(exclude_unset=True)
    for key, value in update_data.items():
        setattr(appointment, key, value)
    
    await db.commit()
    await db.refresh(appointment)
    
    return {"id": str(appointment.id), "status": "updated"}

@router.delete("/appointments/{appointment_id}")
async def delete_appointment(
    appointment_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete an appointment"""
    result = await db.execute(select(Appointment).where(Appointment.id == appointment_id))
    appointment = result.scalar_one_or_none()
    
    if not appointment:
        raise HTTPException(status_code=404, detail="Appointment not found")
    
    await db.execute(delete(Appointment).where(Appointment.id == appointment_id))
    await db.commit()
    
    return {"status": "deleted", "id": str(appointment_id)}

@router.post("/appointments")
async def create_appointment(
    appointment_data: AppointmentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Create a new appointment"""
    from datetime import timedelta
    
    # Set default end_time to 30 minutes after start_time if not provided
    appointment_dict = appointment_data.dict()
    if not appointment_dict.get('end_time') and appointment_dict.get('start_time'):
        appointment_dict['end_time'] = appointment_dict['start_time'] + timedelta(minutes=30)
    
    new_appointment = Appointment(
        **appointment_dict,
        created_by=current_user.id
    )
    
    db.add(new_appointment)
    await db.commit()
    await db.refresh(new_appointment)
    
    return {"id": str(new_appointment.id)}

class DeletePropertiesRequest(BaseModel):
    property_ids: List[UUID]

class ZoneGeocodeRequest(BaseModel):
    zone_name: str

@router.delete("/properties/{property_id}")
async def delete_property(
    property_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete a property"""
    result = await db.execute(select(Property).where(Property.id == property_id))
    property = result.scalar_one_or_none()
    
    if not property:
        raise HTTPException(status_code=404, detail="Property not found")
    
    await db.execute(delete(Property).where(Property.id == property_id))
    await db.commit()
    
    return {"status": "deleted", "id": str(property_id)}

@router.post("/properties/delete")
async def delete_properties(
    request: DeletePropertiesRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Delete multiple properties"""
    if not request.property_ids:
        raise HTTPException(status_code=400, detail="No property IDs provided")
    
    # Verify properties exist
    result = await db.execute(
        select(Property).where(Property.id.in_(request.property_ids))
    )
    properties = result.scalars().all()
    
    if not properties:
        raise HTTPException(status_code=404, detail="No properties found")
    
    property_ids_list = [p.id for p in properties]
    
    # Delete properties
    await db.execute(
        delete(Property).where(Property.id.in_(property_ids_list))
    )
    await db.commit()
    
    return {
        "status": "deleted",
        "count": len(properties),
        "ids": [str(p.id) for p in properties]
    }

class GeocodePropertiesRequest(BaseModel):
    property_ids: Optional[List[UUID]] = None

class GeocodeClientsRequest(BaseModel):
    client_ids: Optional[List[UUID]] = None

@router.post("/properties/{property_id}/geocode")
async def geocode_property(
    property_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Geocode a single property and save coordinates to database"""
    from app.services.geocoding_service import geocoding_service
    import json
    
    result = await db.execute(select(Property).where(Property.id == property_id))
    property = result.scalar_one_or_none()
    
    if not property:
        raise HTTPException(status_code=404, detail="Property not found")
    
    if not property.address or property.address == "Indirizzo non specificato":
        raise HTTPException(status_code=400, detail="Property has no address to geocode")
    
    # Build full address string for better geocoding results
    full_address = property.address
    if property.zone and property.zone.strip() and property.zone != property.address:
        full_address = f"{property.address}, {property.zone}"
    
    try:
        # Get full response including geocoding data
        result = await geocoding_service.geocode_address(full_address, return_full_response=True)
        if result and isinstance(result, dict):
            coords = result.get("coords")
            geocoding_data = result.get("data")
            
            if coords:
                lat, lng = coords
                property.latitude = lat
                property.longitude = lng
                # Store full geocoding response as JSON
                if geocoding_data:
                    property.geocoding_data = geocoding_data
                
                await db.commit()
                await db.refresh(property)
                return {
                    "success": True,
                    "latitude": lat,
                    "longitude": lng,
                    "address": full_address,
                    "geocoding_data": geocoding_data
                }
        elif result:
            # Backward compatibility - if just coords returned
            lat, lng = result
            property.latitude = lat
            property.longitude = lng
            await db.commit()
            await db.refresh(property)
            return {
                "success": True,
                "latitude": lat,
                "longitude": lng,
                "address": full_address
            }
        else:
            return {
                "success": False,
                "message": f"Impossibile geocodificare l'indirizzo '{full_address}'. Il servizio potrebbe non essere disponibile o l'indirizzo potrebbe non essere valido."
            }
    except Exception as e:
        error_msg = str(e)
        print(f"Geocoding failed for property {property_id}: {error_msg}")
        # Provide more specific error messages
        if "connection" in error_msg.lower() or "timeout" in error_msg.lower():
            detail = f"Impossibile connettersi al servizio di geocodifica. Verifica la connessione internet. Errore: {error_msg}"
        else:
            detail = f"Errore durante la geocodifica: {error_msg}"
        raise HTTPException(status_code=500, detail=detail)

@router.post("/properties/geocode")
async def geocode_properties(
    request: GeocodePropertiesRequest = GeocodePropertiesRequest(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)  # Requires authentication - will return 401 if not authenticated
):
    """Geocode properties and save coordinates to database - requires authentication"""
    # Authentication check happens via verify_token dependency above
    # If user is not authenticated, FastAPI will return 401 before this code runs
    from app.services.geocoding_service import geocoding_service
    import asyncio
    import random
    
    # Get properties to geocode
    if request.property_ids:
        query = select(Property).where(Property.id.in_(request.property_ids))
    else:
        # Geocode all properties without coordinates
        query = select(Property).where(
            or_(
                Property.latitude.is_(None),
                Property.longitude.is_(None)
            )
        )
    
    result = await db.execute(query)
    properties = result.scalars().all()
    
    results = []
    
    for idx, property in enumerate(properties):
        # Add random delay between requests (0.1 to 0.5 seconds) to avoid rate limiting
        # Skip delay for first item
        if idx > 0:
            delay = random.uniform(0.1, 0.5)
            await asyncio.sleep(delay)
        if not property.address or property.address == "Indirizzo non specificato":
            results.append({
                "id": str(property.id),
                "code": property.code,
                "address": property.address,
                "success": False,
                "message": "Nessun indirizzo valido"
            })
            continue
        
        try:
            # Build full address string for better geocoding results
            full_address = property.address
            if property.zone and property.zone.strip() and property.zone != property.address:
                full_address = f"{property.address}, {property.zone}"
            
            # Get full response including geocoding data
            result = await geocoding_service.geocode_address(full_address, return_full_response=True)
            if result and isinstance(result, dict):
                coords = result.get("coords")
                geocoding_data = result.get("data")
                
                if coords:
                    lat, lng = coords
                    property.latitude = lat
                    property.longitude = lng
                    if geocoding_data:
                        property.geocoding_data = geocoding_data
                    
                    results.append({
                        "id": str(property.id),
                        "code": property.code,
                        "address": full_address,
                        "success": True,
                        "latitude": lat,
                        "longitude": lng
                    })
                else:
                    results.append({
                        "id": str(property.id),
                        "code": property.code,
                        "address": full_address,
                        "success": False,
                        "message": "Indirizzo non trovato"
                    })
            elif result:
                # Backward compatibility
                lat, lng = result
                property.latitude = lat
                property.longitude = lng
                results.append({
                    "id": str(property.id),
                    "code": property.code,
                    "address": full_address,
                    "success": True,
                    "latitude": lat,
                    "longitude": lng
                })
            else:
                results.append({
                    "id": str(property.id),
                    "code": property.code,
                    "address": full_address,
                    "success": False,
                    "message": "Indirizzo non trovato"
                })
        except Exception as e:
            print(f"Geocoding failed for property {property.id}: {e}")
            error_msg = str(e)
            if "connection" in error_msg.lower() or "timeout" in error_msg.lower():
                message = "Errore di connessione al servizio di geocodifica"
            else:
                message = f"Errore: {error_msg}"
            results.append({
                "id": str(property.id),
                "code": property.code,
                "address": property.address,
                "success": False,
                "message": message
            })
    
    await db.commit()
    
    geocoded = sum(1 for r in results if r.get("success"))
    failed = len(results) - geocoded
    
    return {
        "results": results,
        "geocoded": geocoded,
        "failed": failed,
        "total": len(results)
    }

# Export endpoints
class ExportRequest(BaseModel):
    ids: List[UUID]
    format: str = "csv"  # 'csv' or 'xlsx'
    columns: Optional[List[str]] = None

def _validate_export_format(fmt: str):
    f = (fmt or "csv").lower()
    if f not in ("csv", "xlsx"):
        raise HTTPException(status_code=400, detail="Unsupported format. Use 'csv' or 'xlsx'.")
    return f

@router.post("/properties/export")
async def export_properties(
    request: ExportRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    fmt = _validate_export_format(request.format)
    if not request.ids:
        raise HTTPException(status_code=400, detail="No property IDs provided")

    result = await db.execute(select(Property).where(Property.id.in_(request.ids)))
    properties = result.scalars().all()
    if not properties:
        raise HTTPException(status_code=404, detail="No properties found")

    # Default columns (exclude coordinates)
    default_cols = [
        "code", "owner", "address", "zone", "price", "status"
    ]
    cols = request.columns or default_cols

    rows = []
    for p in properties:
        row = {}
        for c in cols:
            val = getattr(p, c, None)
            if c == "price" and val is not None:
                try:
                    val = float(val)
                except Exception:
                    pass
            row[c] = val
        rows.append(row)

    df = pd.DataFrame(rows, columns=cols)
    now = datetime.utcnow().strftime("%Y%m%d%H%M%S")
    filename = f"properties_export_{now}.{fmt}"

    if fmt == "csv":
        buffer = io.StringIO()
        df.to_csv(buffer, index=False)
        buffer.seek(0)
        return StreamingResponse(
            iter([buffer.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )
    else:
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="Properties")
        buffer.seek(0)
        return StreamingResponse(
            buffer,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )

@router.post("/clients/export")
async def export_clients(
    request: ExportRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    fmt = _validate_export_format(request.format)
    if not request.ids:
        raise HTTPException(status_code=400, detail="No client IDs provided")

    result = await db.execute(select(RealEstateClient).where(RealEstateClient.id.in_(request.ids)))
    clients = result.scalars().all()
    if not clients:
        raise HTTPException(status_code=404, detail="No clients found")

    default_cols = [
        "first_name", "last_name", "phone", "email", "area_of_interest", "budget", "status", "transaction_type"
    ]
    cols = request.columns or default_cols

    rows = []
    for c in clients:
        row = {}
        for k in cols:
            val = getattr(c, k, None)
            if k == "budget" and val is not None:
                try:
                    val = float(val)
                except Exception:
                    pass
            row[k] = val
        rows.append(row)

    df = pd.DataFrame(rows, columns=cols)
    now = datetime.utcnow().strftime("%Y%m%d%H%M%S")
    filename = f"clients_export_{now}.{fmt}"

    if fmt == "csv":
        buffer = io.StringIO()
        df.to_csv(buffer, index=False)
        buffer.seek(0)
        return StreamingResponse(
            iter([buffer.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )
    else:
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="Clients")
        buffer.seek(0)
        return StreamingResponse(
            buffer,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )

@router.post("/clients/{client_id}/geocode")
async def geocode_client(
    client_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Geocode a single client's area_of_interest and save coordinates to database"""
    from app.services.geocoding_service import geocoding_service
    
    result = await db.execute(select(RealEstateClient).where(RealEstateClient.id == client_id))
    client = result.scalar_one_or_none()
    
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    
    if not client.area_of_interest:
        raise HTTPException(status_code=400, detail="Client has no area of interest to geocode")
    
    try:
        # Get full response including geocoding data, biasing to local region if configured
        result = await geocoding_service.geocode_address(
            client.area_of_interest,
            return_full_response=True,
            region_hint=None  # Use default from settings
        )
        if result and isinstance(result, dict):
            coords = result.get("coords")
            geocoding_data = result.get("data")
            
            if coords:
                lat, lng = coords
                client.latitude = lat
                client.longitude = lng
                # Store full geocoding response as JSON
                if geocoding_data:
                    client.geocoding_data = geocoding_data
                
                await db.commit()
                await db.refresh(client)
                return {
                    "success": True,
                    "latitude": lat,
                    "longitude": lng,
                    "area_of_interest": client.area_of_interest,
                    "geocoding_data": geocoding_data
                }
        elif result:
            # Backward compatibility
            lat, lng = result
            client.latitude = lat
            client.longitude = lng
            await db.commit()
            await db.refresh(client)
            return {
                "success": True,
                "latitude": lat,
                "longitude": lng,
                "area_of_interest": client.area_of_interest
            }
        else:
            return {
                "success": False,
                "message": f"Impossibile geocodificare la zona '{client.area_of_interest}'. Il servizio potrebbe non essere disponibile o la zona potrebbe non essere valida."
            }
    except Exception as e:
        error_msg = str(e)
        print(f"Geocoding failed for client {client_id}: {error_msg}")
        if "connection" in error_msg.lower() or "timeout" in error_msg.lower():
            detail = f"Impossibile connettersi al servizio di geocodifica. Verifica la connessione internet. Errore: {error_msg}"
        else:
            detail = f"Errore durante la geocodifica: {error_msg}"
        raise HTTPException(status_code=500, detail=detail)

@router.post("/clients/geocode")
async def geocode_clients(
    request: GeocodeClientsRequest = GeocodeClientsRequest(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Geocode clients' area_of_interest and save coordinates to database"""
    from app.services.geocoding_service import geocoding_service
    import asyncio
    import random
    
    # Get clients to geocode
    if request.client_ids:
        query = select(RealEstateClient).where(RealEstateClient.id.in_(request.client_ids))
    else:
        # Geocode all clients without coordinates
        query = select(RealEstateClient).where(
            or_(
                RealEstateClient.latitude.is_(None),
                RealEstateClient.longitude.is_(None)
            )
        )
    
    result = await db.execute(query)
    clients = result.scalars().all()
    
    results = []
    
    for idx, client in enumerate(clients):
        # Add random delay between requests (0.1 to 0.5 seconds) to avoid rate limiting
        # Skip delay for first item
        if idx > 0:
            delay = random.uniform(0.1, 0.5)
            await asyncio.sleep(delay)
        if not client.area_of_interest:
            results.append({
                "id": str(client.id),
                "name": f"{client.first_name or ''} {client.last_name or ''}".strip() or 'Cliente',
                "area_of_interest": None,
                "success": False,
                "message": "Nessuna zona di interesse valida"
            })
            continue
        
        try:
            # Get full response including geocoding data
            result = await geocoding_service.geocode_address(client.area_of_interest, return_full_response=True)
            if result and isinstance(result, dict):
                coords = result.get("coords")
                geocoding_data = result.get("data")
                
                if coords:
                    lat, lng = coords
                    client.latitude = lat
                    client.longitude = lng
                    if geocoding_data:
                        client.geocoding_data = geocoding_data
                    
                    results.append({
                        "id": str(client.id),
                        "name": f"{client.first_name or ''} {client.last_name or ''}".strip() or 'Cliente',
                        "area_of_interest": client.area_of_interest,
                        "success": True,
                        "latitude": lat,
                        "longitude": lng
                    })
                else:
                    results.append({
                        "id": str(client.id),
                        "name": f"{client.first_name or ''} {client.last_name or ''}".strip() or 'Cliente',
                        "area_of_interest": client.area_of_interest,
                        "success": False,
                        "message": "Zona non trovata"
                    })
            elif result:
                # Backward compatibility
                lat, lng = result
                client.latitude = lat
                client.longitude = lng
                results.append({
                    "id": str(client.id),
                    "name": f"{client.first_name or ''} {client.last_name or ''}".strip() or 'Cliente',
                    "area_of_interest": client.area_of_interest,
                    "success": True,
                    "latitude": lat,
                    "longitude": lng
                })
            else:
                results.append({
                    "id": str(client.id),
                    "name": f"{client.first_name or ''} {client.last_name or ''}".strip() or 'Cliente',
                    "area_of_interest": client.area_of_interest,
                    "success": False,
                    "message": "Zona non trovata"
                })
        except Exception as e:
            print(f"Geocoding failed for client {client.id}: {e}")
            error_msg = str(e)
            if "connection" in error_msg.lower() or "timeout" in error_msg.lower():
                message = "Errore di connessione al servizio di geocodifica"
            else:
                message = f"Errore: {error_msg}"
            results.append({
                "id": str(client.id),
                "name": f"{client.first_name or ''} {client.last_name or ''}".strip() or 'Cliente',
                "area_of_interest": client.area_of_interest,
                "success": False,
                "message": message
            })
    
    await db.commit()
    
    geocoded = sum(1 for r in results if r.get("success"))
    failed = len(results) - geocoded
    
    return {
        "results": results,
        "geocoded": geocoded,
        "failed": failed,
        "total": len(results)
    }

class ZoneGeocodeRequest(BaseModel):
    zone_name: str

@router.post("/geocode/zone")
async def geocode_zone(
    request: ZoneGeocodeRequest,
    current_user: User = Depends(verify_token)
):
    """
    Geocode a zone name (zona di interesse) to get coordinates
    Used for location-based filtering
    """
    from app.services.geocoding_service import geocoding_service
    
    zone_name = request.zone_name
    if not zone_name or not zone_name.strip():
        raise HTTPException(status_code=400, detail="Zone name is required")
    
    try:
        result = await geocoding_service.geocode_address(zone_name.strip(), return_full_response=True)
        
        if result and result.get('coords'):
            lat, lng = result['coords']
            return {
                "success": True,
                "latitude": lat,
                "longitude": lng,
                "zone_name": zone_name.strip(),
                "source": result.get('source', 'unknown')
            }
        else:
            return {
                "success": False,
                "message": f"Impossibile trovare le coordinate per '{zone_name}'",
                "zone_name": zone_name.strip()
            }
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Errore durante la geocodifica della zona: {str(e)}"
        )

