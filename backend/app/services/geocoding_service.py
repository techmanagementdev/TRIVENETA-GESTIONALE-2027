"""
Geocoding service for converting addresses to coordinates
Uses Photon API (Komoot) as primary service - free, no API key required
Falls back to Nominatim (OpenStreetMap) if Photon fails
"""

import httpx
import asyncio
import random
from typing import Optional, Tuple, Dict, Any
from app.core.config import settings
import os
import time

class GeocodingService:
    """Service for geocoding addresses to lat/lng coordinates using free services"""
    
    def __init__(self):
        # Photon API - free, no API key required, more reliable than Nominatim
        self.photon_url = "https://photon.komoot.io/api"
        # Nominatim as fallback
        self.nominatim_url = "https://nominatim.openstreetmap.org/search"
        self.max_retries = 3
        self.retry_delay = 1.0  # Delay between retries
        self.last_request_time = 0  # For rate limiting Nominatim
        self.photon_403_count = 0  # Track recent 403 errors
        self.photon_403_reset_time = 0  # Time to reset 403 counter
        self.photon_blocked_threshold = 3  # Skip Photon if 3+ 403s in last minute (more aggressive)
        self.photon_permanently_skipped = False  # Skip Photon entirely if it keeps blocking
    
    async def geocode_address(self, address: str, country_code: str = "IT", return_full_response: bool = False, region_hint: Optional[str] = None) -> Optional[Tuple[float, float] | Dict[str, Any]]:
        """
        Geocode an address to lat/lng coordinates using free services (Photon, then Nominatim)
        Returns (latitude, longitude) or None if geocoding fails (address not found)
        If return_full_response=True, returns dict with 'coords' and 'data' keys
        Raises Exception if there's a critical error (service unavailable, network issues)
        
        Note: This should only be called from authenticated endpoints.
        Uses free services - no API key required.
        """
        if not address or not address.strip():
            return None
        
        # Normalize and apply disambiguation/region hints
        raw_address = address.strip()
        # Expand some known ambiguous localities in Italy
        AMBIGUOUS_PLACES_IT = {
            "pergine": "Pergine Valsugana",
            "levico": "Levico Terme",
            "borgo": "Borgo Valsugana",
        }
        addr_lower = raw_address.lower()
        for key, expanded in AMBIGUOUS_PLACES_IT.items():
            if addr_lower == key or addr_lower.startswith(f"{key} "):
                raw_address = expanded
                break

        if country_code.upper() == "IT" and (region_hint or settings.GEOCODING_REGION_HINT):
            hint = (region_hint or settings.GEOCODING_REGION_HINT)
            if hint and hint.strip():
                raw_address = f"{raw_address}, {hint.strip()}"

        # Check if Photon has been blocked too frequently recently
        current_time = time.time()
        # Reset permanent skip after 5 minutes of no 403s
        if self.photon_permanently_skipped and current_time - self.photon_403_reset_time > 300:
            self.photon_permanently_skipped = False
            self.photon_403_count = 0
        
        if current_time - self.photon_403_reset_time > 60:  # Reset counter after 1 minute
            self.photon_403_count = 0
            self.photon_403_reset_time = current_time
        
        # Skip Photon if it's been blocked too frequently or permanently skipped
        skip_photon = self.photon_permanently_skipped or self.photon_403_count >= self.photon_blocked_threshold
        
        # Try Photon first (more reliable, faster) unless it's been blocked too much
        if not skip_photon and not self.photon_permanently_skipped:
            try:
                result = await self._geocode_photon(raw_address, country_code, return_full_response)
                if result:
                    if return_full_response:
                        return result
                    return result.get('coords') if isinstance(result, dict) else result
            except httpx.HTTPStatusError as e:
                # Handle HTTP errors - 403 means Photon is blocking, try Nominatim
                if e.response.status_code == 403:
                    self.photon_403_count += 1
                    self.photon_403_reset_time = current_time
                    # Permanently skip Photon if we get too many 403s
                    if self.photon_403_count >= 10:
                        self.photon_permanently_skipped = True
                        print(f"Photon API permanently blocked (10+ 403s), skipping Photon for all future requests")
                    # Add delay before trying Nominatim to avoid hammering services
                    await asyncio.sleep(random.uniform(0.3, 0.7))
                    # Only log first few to reduce spam
                    if self.photon_403_count <= 2:
                        print(f"Photon API blocked (403) for '{address}', trying Nominatim...")
                elif e.response.status_code == 429:
                    # Rate limited - add delay
                    await asyncio.sleep(random.uniform(0.5, 1.0))
                    print(f"Photon API rate limited (429) for '{address}', trying Nominatim...")
                else:
                    print(f"Photon HTTP error ({e.response.status_code}) for '{address}': {e}, trying Nominatim...")
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.NetworkError) as e:
                # Network errors - try Nominatim as fallback
                print(f"Photon geocoding connection error for '{address}': {e}, trying Nominatim...")
            except Exception as e:
                # Other errors - log and try Nominatim anyway
                print(f"Photon geocoding error for '{address}': {e}, trying Nominatim...")
        else:
            # Photon has been blocked too much, skip it and go straight to Nominatim
            if self.photon_403_count == self.photon_blocked_threshold:
                print(f"Photon API blocked too frequently ({self.photon_403_count} times), skipping Photon and using Nominatim only...")
        
        # Fallback to Nominatim if Photon fails
        try:
            result = await self._geocode_nominatim(raw_address, country_code, return_full_response)
            if result:
                if return_full_response:
                    return result
                return result.get('coords') if isinstance(result, dict) else result
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.NetworkError) as e:
            # Network errors - don't raise exception, just return None
            # This prevents 500 errors when services are temporarily unavailable
            print(f"Nominatim connection error for '{address}': {e}")
            return None
        except httpx.HTTPStatusError as e:
            # HTTP errors from Nominatim - log but don't raise
            print(f"Nominatim HTTP error ({e.response.status_code}) for '{address}': {e}")
            return None
        except Exception as e:
            error_str = str(e).lower()
            # For connection/timeout errors, return None instead of raising
            # This prevents 500 errors when services are temporarily unavailable
            if "connection" in error_str or "timeout" in error_str:
                print(f"Nominatim connection/timeout error for '{address}': {e}")
                return None
            # For other errors, just return None (address not found)
            print(f"Nominatim geocoding failed for '{address}': {e}")
        
        # If both services returned no results, address not found
        return None
    
    async def _geocode_photon(self, address: str, country_code: str = "IT", return_full_response: bool = False) -> Optional[Tuple[float, float] | Dict[str, Any]]:
        """Geocode using Photon API (Komoot) - free, no API key required"""
        if not address or not address.strip():
            return None
        
        # Use address as-is (exactly as provided, matching the fetch example)
        query = address.strip()
        
        # Build params exactly as shown in the fetch example: ?q=...&limit=1&lang=en
        params = {
            "q": query,
            "limit": 1,
            "lang": "en"  # English language for results (Italian not supported by Photon)
        }
        
        async with httpx.AsyncClient(timeout=20.0) as client:
            try:
                response = await client.get(
                    self.photon_url,
                    params=params,
                    timeout=20.0,
                    follow_redirects=True,
                    headers={
                        "Accept": "application/json",
                        "User-Agent": "OSINT-RealEstate-App/1.0"
                    }
                )
                response.raise_for_status()
                
                data = response.json()
                
                # Photon returns features array
                features = data.get("features", [])
                if features and len(features) > 0:
                    # Get coordinates from first result
                    geometry = features[0].get("geometry", {})
                    coordinates = geometry.get("coordinates", [])
                    
                    if coordinates and len(coordinates) >= 2:
                        # Photon returns [longitude, latitude]
                        lng = float(coordinates[0])
                        lat = float(coordinates[1])
                        
                        if return_full_response:
                            return {
                                "coords": (lat, lng),
                                "data": data,  # Full Photon response
                                "source": "photon"
                            }
                        return (lat, lng)
                
                return None
            except httpx.HTTPStatusError as e:
                # Re-raise HTTP errors to be handled by caller
                raise
            except Exception as e:
                # Re-raise other errors
                raise
    
    async def _geocode_nominatim(self, address: str, country_code: str = "IT", return_full_response: bool = False) -> Optional[Tuple[float, float] | Dict[str, Any]]:
        """Geocode using Nominatim (OpenStreetMap) - free, no API key required"""
        if not address or not address.strip():
            return None
        
        # Rate limiting: ensure at least 1 second between requests
        current_time = time.time()
        time_since_last_request = current_time - self.last_request_time
        if time_since_last_request < 1.0:
            await asyncio.sleep(1.0 - time_since_last_request)
        
        # Retry logic for Nominatim with exponential backoff
        max_retries = 3
        for attempt in range(max_retries):
            try:
                async with httpx.AsyncClient(timeout=20.0) as client:  # Increased timeout
                    params = {
                        "q": address,
                        "format": "json",
                        "limit": 1,
                        "countrycodes": country_code.lower(),
                        "addressdetails": 1
                    }
                    headers = {
                        "User-Agent": "OSINT-RealEstate-App/1.0"  # Required by Nominatim
                    }
                    
                    response = await client.get(
                        self.nominatim_url,
                        params=params,
                        headers=headers,
                        timeout=20.0,
                        follow_redirects=True
                    )
                    response.raise_for_status()
                    
                    data = response.json()
                    self.last_request_time = time.time()
                    
                    if data and len(data) > 0:
                        result = data[0]
                        lat = float(result.get("lat", 0))
                        lon = float(result.get("lon", 0))
                        if lat and lon:
                            if return_full_response:
                                return {
                                    "coords": (lat, lon),
                                    "data": data,  # Full Nominatim response
                                    "source": "nominatim"
                                }
                            return (lat, lon)
                    
                    return None
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.NetworkError) as e:
                # Network errors - retry with exponential backoff
                if attempt < max_retries - 1:
                    delay = (2 ** attempt) + random.uniform(0, 1)  # Exponential backoff: 1s, 2s, 4s
                    await asyncio.sleep(delay)
                    continue
                else:
                    # Last attempt failed, raise to be caught by caller
                    raise
            except httpx.HTTPStatusError as e:
                # HTTP errors - don't retry, just raise
                raise
            except Exception as e:
                # Other errors - don't retry
                raise

# Singleton instance
geocoding_service = GeocodingService()

