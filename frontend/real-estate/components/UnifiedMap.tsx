'use client'

import { useEffect, useRef, useState, useCallback } from 'react'
import { useData } from '@/contexts/DataContext'
import { XMarkIcon } from '@heroicons/react/24/outline'
import { geocodeZone } from '@/lib/api'
import { isWithinRadius } from '@/utils/distance'

interface UnifiedMapProps {
  filters?: any
  showClients?: boolean
  showProperties?: boolean
}

// Status color mapping
const getStatusColor = (status: string): string => {
  const colors: Record<string, string> = {
    'active': '#22c55e',
    'visitabile': '#3b82f6',
    'attesa': '#eab308',
    'venduto': '#a855f7',
    'affittato': '#06b6d4',
  }
  return colors[status] || '#6b7280'
}

export default function UnifiedMap({ 
  filters = {}, 
  showClients = true, 
  showProperties = true
}: UnifiedMapProps) {
  const { allProperties, allClients, isLoading } = useData()
  
  console.log('UnifiedMap render:', {
    allPropertiesCount: allProperties.length,
    allClientsCount: allClients.length,
    isLoading,
    showProperties,
    showClients,
    filters
  })
  const mapContainer = useRef<HTMLDivElement>(null)
  const map = useRef<any>(null)
  const markersRef = useRef<any[]>([])
  const clientMarkersRef = useRef<any[]>([])
  const clustersRef = useRef<any>(null)
  const leafletRef = useRef<any>(null)
  const [mapLoaded, setMapLoaded] = useState(false)
  const [isClient, setIsClient] = useState(false)
  const [zoneCoordinates, setZoneCoordinates] = useState<{ lat: number; lng: number } | null>(null)
  const [isGeocodingZone, setIsGeocodingZone] = useState(false)
  const [zoneGeocodeError, setZoneGeocodeError] = useState<string | null>(null)
  
  // Default radius for zone filtering (in kilometers)
  const ZONE_FILTER_RADIUS_KM = 10

  // Geocode zone filter when it changes
  // Check both area_of_interest (for clients) and locality/zone (for properties)
  useEffect(() => {
    const zoneFilter = filters.area_of_interest || filters.locality || filters.zone || ''
    
    if (zoneFilter && zoneFilter.trim()) {
      // Debounce geocoding to avoid too many requests
      const timeoutId = setTimeout(async () => {
        setIsGeocodingZone(true)
        setZoneGeocodeError(null)
        try {
          const result = await geocodeZone(zoneFilter.trim())
          if (result.success) {
            setZoneCoordinates({
              lat: result.latitude,
              lng: result.longitude
            })
            setZoneGeocodeError(null)
          } else {
            setZoneCoordinates(null)
            setZoneGeocodeError(result.message || 'Impossibile geocodificare la zona')
          }
        } catch (error: any) {
          console.error('Zone geocoding error:', error)
          setZoneCoordinates(null)
          setZoneGeocodeError('Errore durante la geocodifica della zona')
        } finally {
          setIsGeocodingZone(false)
        }
      }, 1000) // Wait 1 second after user stops typing
      
      return () => clearTimeout(timeoutId)
    } else {
      setZoneCoordinates(null)
      setZoneGeocodeError(null)
    }
  }, [filters.area_of_interest, filters.locality, filters.zone])

  // Filter data based on filters - only apply filters if explicitly set
  // By default, show ALL items with coordinates (no filtering)
  const filteredProperties = allProperties.filter((property) => {
    // Only show items with coordinates on map (required for map display)
    if (!property.latitude || !property.longitude) return false
    
    // Apply filters only if they have non-empty values
    if (filters.code && filters.code.trim() && !property.code?.toLowerCase().includes(filters.code.toLowerCase())) {
      return false
    }
    if (filters.owner_name && filters.owner_name.trim() && !property.owner?.toLowerCase().includes(filters.owner_name.toLowerCase())) {
      return false
    }
    if (filters.status && filters.status.trim() && property.status !== filters.status) {
      return false
    }
    if (filters.property_type && filters.property_type.trim() && property.property_type !== filters.property_type) {
      return false
    }
    if (filters.price_min && filters.price_min.toString().trim() && property.price && Number(property.price) < Number(filters.price_min)) {
      return false
    }
    if (filters.price_max && filters.price_max.toString().trim() && property.price && Number(property.price) > Number(filters.price_max)) {
      return false
    }
    
    // Location-based filtering: if zone coordinates are available, filter by distance
    // Check if any zone filter is set (area_of_interest, locality, or zone)
    const zoneFilter = filters.area_of_interest || filters.locality || filters.zone || ''
    
    if (zoneFilter && zoneFilter.trim()) {
      if (zoneCoordinates && showProperties) {
        // Use distance-based filtering when coordinates are available
        const propertyLat = Number(property.latitude)
        const propertyLng = Number(property.longitude)
        
        if (!isNaN(propertyLat) && !isNaN(propertyLng)) {
          const withinRadius = isWithinRadius(
            zoneCoordinates.lat,
            zoneCoordinates.lng,
            propertyLat,
            propertyLng,
            ZONE_FILTER_RADIUS_KM
          )
          if (!withinRadius) {
            return false
          }
        }
      } else if (!zoneCoordinates && !isGeocodingZone) {
        // Fallback to text-based filtering if coordinates not available (geocoding failed or not started)
        const zoneLower = zoneFilter.toLowerCase()
        if (!property.zone?.toLowerCase().includes(zoneLower) && 
            !property.address?.toLowerCase().includes(zoneLower)) {
          return false
        }
      }
    }
    
    return true
  })

  const filteredClients = allClients.filter((client) => {
    // Only show items with coordinates on map (required for map display)
    if (!client.latitude || !client.longitude) return false
    
    // Apply filters only if they have non-empty values
    if (filters.search && filters.search.trim()) {
      const searchLower = filters.search.toLowerCase()
      const name = [client.first_name, client.last_name].filter(Boolean).join(' ').toLowerCase()
      if (!name.includes(searchLower) && 
          !client.area_of_interest?.toLowerCase().includes(searchLower) &&
          !client.phone?.includes(filters.search)) {
        return false
      }
    }
    
    // Location-based filtering: if zone coordinates are available, filter by distance
    // Check if area_of_interest filter is set
    const zoneFilter = filters.area_of_interest || filters.locality || filters.zone || ''
    
    if (zoneFilter && zoneFilter.trim()) {
      if (zoneCoordinates && showClients) {
        // Use distance-based filtering when coordinates are available
        const clientLat = Number(client.latitude)
        const clientLng = Number(client.longitude)
        
        if (!isNaN(clientLat) && !isNaN(clientLng)) {
          const withinRadius = isWithinRadius(
            zoneCoordinates.lat,
            zoneCoordinates.lng,
            clientLat,
            clientLng,
            ZONE_FILTER_RADIUS_KM
          )
          if (!withinRadius) {
            return false
          }
        }
      } else if (!zoneCoordinates && !isGeocodingZone) {
        // Fallback to text-based filtering if coordinates not available (geocoding failed or not started)
        const zoneLower = zoneFilter.toLowerCase()
        if (!client.area_of_interest?.toLowerCase().includes(zoneLower)) {
          return false
        }
      }
    }
    
    if (filters.status && filters.status.trim() && client.status !== filters.status) {
      return false
    }
    if (filters.budget_min && filters.budget_min.toString().trim() && client.budget && Number(client.budget) < Number(filters.budget_min)) {
      return false
    }
    if (filters.budget_max && filters.budget_max.toString().trim() && client.budget && Number(client.budget) > Number(filters.budget_max)) {
      return false
    }
    
    return true
  })

  // Removed viewport-based filtering as requested

  // Load Leaflet only on client side
  useEffect(() => {
    setIsClient(true)
    
    let initTimer: NodeJS.Timeout
    let retryTimer: NodeJS.Timeout
    
    const initializeMap = () => {
      if (!mapContainer.current) {
        console.error('Map container not found')
        setMapLoaded(true)
        return
      }

      // Check if container has dimensions
      const rect = mapContainer.current.getBoundingClientRect()
      if (rect.width === 0 || rect.height === 0) {
        console.warn('Map container has no dimensions, retrying...', rect)
        // Retry after a short delay
        retryTimer = setTimeout(() => {
          if (mapContainer.current) {
            const retryRect = mapContainer.current.getBoundingClientRect()
            if (retryRect.width === 0 || retryRect.height === 0) {
              console.error('Map container still has no dimensions after retry')
              setMapLoaded(true)
              return
            }
            initializeMap()
          }
        }, 500)
        return
      }
      
      import('leaflet').then((L) => {
        leafletRef.current = L.default
        
        delete (L.default.Icon.Default.prototype as any)._getIconUrl
        L.default.Icon.Default.mergeOptions({
          iconRetinaUrl: 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/images/marker-icon-2x.png',
          iconUrl: 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/images/marker-icon.png',
          shadowUrl: 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/images/marker-shadow.png',
        })
        
        if (mapContainer.current && !map.current && leafletRef.current) {
          const L = leafletRef.current
          
          try {
            console.log('Initializing map in container:', {
              width: mapContainer.current.offsetWidth,
              height: mapContainer.current.offsetHeight,
              clientWidth: mapContainer.current.clientWidth,
              clientHeight: mapContainer.current.clientHeight
            })
            
            map.current = L.map(mapContainer.current, {
              center: [46.07, 11.12],
              zoom: 11,
              zoomControl: true,
            })

            L.tileLayer('https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png', {
              attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>',
              subdomains: 'abcd',
              maxZoom: 19,
            }).addTo(map.current)

            console.log('Map and tile layer created')

            // Force map to invalidate size after a short delay to ensure container is rendered
            setTimeout(() => {
              if (map.current) {
                map.current.invalidateSize()
                console.log('Map size invalidated')
              }
            }, 300)

            setMapLoaded(true)
            console.log('Map initialized successfully')
          } catch (error) {
            console.error('Failed to initialize map:', error)
            setMapLoaded(true)
          }
        } else {
          console.warn('Cannot initialize map:', {
            hasContainer: !!mapContainer.current,
            hasMap: !!map.current,
            hasLeaflet: !!leafletRef.current
          })
          setMapLoaded(true)
        }
      }).catch((error) => {
        console.error('Failed to load Leaflet:', error)
        setMapLoaded(true)
      })
    }
    
    // Wait a bit to ensure container is mounted and has dimensions
    initTimer = setTimeout(initializeMap, 200)
    
    return () => {
      if (initTimer) clearTimeout(initTimer)
      if (retryTimer) clearTimeout(retryTimer)
      if (map.current && leafletRef.current) {
        map.current.remove()
        map.current = null
      }
      markersRef.current = []
      clientMarkersRef.current = []
      clustersRef.current = null
    }
  }, [])

  // Update map markers when data or filters change
  useEffect(() => {
    if (!map.current || !mapLoaded || !leafletRef.current || !isClient) {
      console.log('Map markers update skipped:', { 
        hasMap: !!map.current, 
        mapLoaded, 
        hasLeaflet: !!leafletRef.current, 
        isClient 
      })
      return
    }

    console.log('Updating map markers:', {
      allPropertiesCount: allProperties.length,
      allClientsCount: allClients.length,
      filteredPropertiesCount: filteredProperties.length,
      filteredClientsCount: filteredClients.length,
      showProperties,
      showClients,
      sampleProperty: allProperties[0] ? {
        id: allProperties[0].id,
        code: allProperties[0].code,
        hasLat: !!allProperties[0].latitude,
        hasLng: !!allProperties[0].longitude,
        latitude: allProperties[0].latitude,
        longitude: allProperties[0].longitude
      } : null,
      sampleClient: allClients[0] ? {
        id: allClients[0].id,
        hasLat: !!allClients[0].latitude,
        hasLng: !!allClients[0].longitude,
        latitude: allClients[0].latitude,
        longitude: allClients[0].longitude
      } : null
    })

    const L = leafletRef.current

    // Clear existing markers
    markersRef.current.forEach(marker => map.current?.removeLayer(marker))
    markersRef.current = []
    
    if (clustersRef.current) {
      map.current.removeLayer(clustersRef.current)
      clustersRef.current = null
    }

    clientMarkersRef.current.forEach(marker => map.current?.removeLayer(marker))
    clientMarkersRef.current = []

    // Add properties with coordinates
    if (showProperties) {
      const propertiesWithCoords = filteredProperties.filter(p => {
        const hasCoords = p.latitude != null && p.longitude != null && !isNaN(Number(p.latitude)) && !isNaN(Number(p.longitude))
        if (!hasCoords && p.latitude != null) {
          console.log('Property missing valid coordinates:', p.id, p.code, { lat: p.latitude, lng: p.longitude })
        }
        return hasCoords
      })
      console.log('Properties with coordinates:', propertiesWithCoords.length, propertiesWithCoords.slice(0, 3))
      
      if (propertiesWithCoords.length > 0) {
        const markerClusterGroup = L.layerGroup()

        propertiesWithCoords.forEach(property => {
          const lat = property.latitude!
          const lng = property.longitude!
          const statusColor = getStatusColor(property.status || 'active')
          
          const customIcon = L.divIcon({
            className: 'custom-marker',
            html: `<div style="
              font-size: 22px;
              line-height: 22px;
              filter: drop-shadow(0 1px 2px rgba(0,0,0,0.4));
            ">🏠</div>`,
            iconSize: [24, 24],
            iconAnchor: [12, 12],
          })

          const marker = L.marker([lat, lng], { icon: customIcon })
          
          const popupContent = `
            <div style="min-width: 200px; font-family: system-ui;">
              <div style="font-weight: bold; font-size: 14px; margin-bottom: 4px; color: #1f2937;">
                ${property.code || 'Immobile'}
              </div>
              <div style="font-size: 12px; color: #6b7280; margin-bottom: 2px;">
                ${property.address || ''}
              </div>
              <div style="font-size: 12px; color: #6b7280; margin-bottom: 4px;">
                ${property.zone || ''}
              </div>
              ${property.price ? `
                <div style="font-size: 14px; font-weight: 600; color: #3b82f6; margin-top: 4px;">
                  € ${Number(property.price).toLocaleString()}
                </div>
              ` : ''}
            </div>
          `
          
          marker.bindPopup(popupContent)
          markerClusterGroup.addLayer(marker)
          markersRef.current.push(marker)
        })

        markerClusterGroup.addTo(map.current)
        clustersRef.current = markerClusterGroup
      }
    }

    // Add client markers
    if (showClients) {
      const clientsWithCoords = filteredClients.filter(c => {
        const hasCoords = c.latitude != null && c.longitude != null && !isNaN(Number(c.latitude)) && !isNaN(Number(c.longitude))
        if (!hasCoords && c.latitude != null) {
          console.log('Client missing valid coordinates:', c.id, { lat: c.latitude, lng: c.longitude })
        }
        return hasCoords
      })
      console.log('Clients with coordinates:', clientsWithCoords.length, clientsWithCoords.slice(0, 3))
      
      clientsWithCoords.forEach(client => {
        const lat = client.latitude!
        const lng = client.longitude!
        
        const clientIcon = L.divIcon({
          className: 'client-marker',
          html: `<div style="
            font-size: 20px;
            line-height: 20px;
            filter: drop-shadow(0 1px 2px rgba(0,0,0,0.4));
          ">👤</div>`,
          iconSize: [20, 20],
          iconAnchor: [10, 10],
        })

        const marker = L.marker([lat, lng], { icon: clientIcon })
        
        const clientName = [client.first_name, client.last_name].filter(Boolean).join(' ') || 'Cliente'
        const popupContent = `
          <div style="min-width: 200px; font-family: system-ui;">
            <div style="font-weight: bold; font-size: 14px; margin-bottom: 4px; color: #1f2937;">
              ${clientName}
            </div>
            <div style="font-size: 12px; color: #6b7280; margin-bottom: 2px;">
              ${client.area_of_interest || ''}
            </div>
            ${client.budget ? `
              <div style="font-size: 14px; font-weight: 600; color: #3b82f6; margin-top: 4px;">
                Budget: € ${Number(client.budget).toLocaleString()}
              </div>
            ` : ''}
          </div>
        `
        
        marker.bindPopup(popupContent)
        map.current.addLayer(marker)
        clientMarkersRef.current.push(marker)
      })
    }

    // Fit bounds to show all markers
    console.log('Total markers added:', markersRef.current.length, 'clients:', clientMarkersRef.current.length)
    if (markersRef.current.length > 0 || clientMarkersRef.current.length > 0) {
      const allMarkers = [...markersRef.current, ...clientMarkersRef.current]
      if (allMarkers.length > 0) {
        try {
          const group = L.featureGroup(allMarkers)
          const bounds = group.getBounds()
          if (bounds.isValid()) {
            map.current.fitBounds(bounds.pad(0.1))
            console.log('Map bounds fitted to markers')
          } else {
            console.warn('Invalid bounds, not fitting')
          }
        } catch (error) {
          console.error('Error fitting bounds:', error)
        }
      } else {
        console.warn('No markers to fit bounds to')
      }
    } else {
      console.warn('No markers added to map')
    }
  }, [filteredProperties, filteredClients, mapLoaded, isClient, showClients, showProperties, allProperties, allClients])

  if (!isClient) {
    return <div className="w-full h-full bg-dark-200 flex items-center justify-center text-gray-400">Caricamento mappa...</div>
  }
  
  if (isLoading) {
    return <div className="w-full h-full bg-dark-200 flex items-center justify-center text-gray-400">Caricamento dati...</div>
  }

  const hasNoData = !isLoading && allProperties.length === 0 && allClients.length === 0
  const hasNoCoords = !isLoading && filteredProperties.length === 0 && filteredClients.length === 0 && (allProperties.length > 0 || allClients.length > 0)

  return (
    <div className="relative w-full h-full" style={{ minHeight: '400px' }}>
      <div 
        ref={mapContainer} 
        className="w-full h-full" 
        style={{ 
          minHeight: '400px',
          position: 'relative',
          zIndex: 0
        }} 
      />
      {!mapLoaded && (
        <div className="absolute inset-0 flex items-center justify-center bg-dark-200/90 backdrop-blur-sm z-20">
          <div className="text-center text-gray-400">
            <p className="text-lg mb-2">Caricamento mappa...</p>
          </div>
        </div>
      )}
      {mapLoaded && hasNoData && (
        <div className="absolute inset-0 flex items-center justify-center bg-dark-200/80 backdrop-blur-sm z-10">
          <div className="text-center text-gray-400">
            <p className="text-lg mb-2">Nessun dato disponibile</p>
            <p className="text-sm">Carica immobili o clienti per visualizzarli sulla mappa</p>
          </div>
        </div>
      )}
      {mapLoaded && hasNoCoords && (
        <div className="absolute inset-0 flex items-center justify-center bg-dark-200/80 backdrop-blur-sm z-10 pointer-events-none">
          <div className="text-center text-gray-400">
            <p className="text-lg mb-2">Nessun elemento con coordinate</p>
            <p className="text-sm">Geocodifica gli indirizzi per visualizzarli sulla mappa</p>
          </div>
        </div>
      )}
      
      {/* Zone geocoding status indicator */}
      {(isGeocodingZone || zoneGeocodeError || zoneCoordinates) && (
        <div className="absolute top-4 right-4 bg-dark-200 rounded-lg p-3 border border-dark-400 shadow-lg z-20 max-w-xs">
          {isGeocodingZone && (
            <div className="flex items-center gap-2 text-yellow-400">
              <span className="text-sm">Geocodifica zona in corso...</span>
            </div>
          )}
          {zoneGeocodeError && !isGeocodingZone && (
            <div className="flex items-center gap-2 text-red-400">
              <XMarkIcon className="w-4 h-4" />
              <span className="text-sm">{zoneGeocodeError}</span>
            </div>
          )}
          {zoneCoordinates && !isGeocodingZone && !zoneGeocodeError && (
            <div className="flex items-center gap-2 text-green-400">
              <svg className="w-4 h-4" fill="currentColor" viewBox="0 0 20 20">
                <path fillRule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z" clipRule="evenodd" />
              </svg>
              <span className="text-sm">Filtro per zona attivo (raggio {ZONE_FILTER_RADIUS_KM} km)</span>
            </div>
          )}
        </div>
      )}
    </div>
  )
}