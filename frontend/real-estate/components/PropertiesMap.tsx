'use client'

import { useEffect, useRef, useState } from 'react'
import { getPropertiesMap, getClientsMap, geocodeProperties } from '@/lib/api'
import { XMarkIcon } from '@heroicons/react/24/outline'

interface PropertiesMapProps {
  filters?: any
  onClose?: () => void
}

// Status color mapping
const getStatusColor = (status: string): string => {
  const colors: Record<string, string> = {
    'active': '#22c55e',      // green
    'visitabile': '#3b82f6',   // blue
    'attesa': '#eab308',       // yellow
    'venduto': '#a855f7',      // purple
    'affittato': '#06b6d4',    // cyan
  }
  return colors[status] || '#6b7280' // gray default
}

export default function PropertiesMap({ filters = {}, onClose }: PropertiesMapProps) {
  const mapContainer = useRef<HTMLDivElement>(null)
  const map = useRef<any>(null) // L.Map
  const markersRef = useRef<any[]>([]) // L.Marker[]
  const clustersRef = useRef<any>(null) // MarkerClusterGroup
  const clientMarkersRef = useRef<any[]>([]) // L.Marker[]
  const leafletRef = useRef<any>(null) // Store Leaflet module
  const [mapLoaded, setMapLoaded] = useState(false)
  const [showClients, setShowClients] = useState(true)
  const [properties, setProperties] = useState<any[]>([])
  const [clients, setClients] = useState<any[]>([])
  const [isGeocoding, setIsGeocoding] = useState(false)
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [isClient, setIsClient] = useState(false)
  const [isAuthenticated, setIsAuthenticated] = useState(false)

  // Check authentication before loading data
  useEffect(() => {
    const checkAuth = async () => {
      const token = localStorage.getItem('access_token')
      if (token) {
        try {
          // Verify token is valid by checking if we can get current user
          const { getCurrentUser } = await import('@/lib/api')
          await getCurrentUser()
          setIsAuthenticated(true)
        } catch (error) {
          console.error('Auth check failed:', error)
          setIsAuthenticated(false)
        }
      } else {
        setIsAuthenticated(false)
      }
    }
    
    if (typeof window !== 'undefined') {
      checkAuth()
    }
  }, [])

  // Load Leaflet only on client side and after authentication
  useEffect(() => {
    if (!isAuthenticated) return
    
    setIsClient(true)
    
    // Dynamically import Leaflet only on client
    import('leaflet').then((L) => {
      leafletRef.current = L.default
      
      // Fix for default marker icons in Leaflet with Next.js
      delete (L.default.Icon.Default.prototype as any)._getIconUrl
      L.default.Icon.Default.mergeOptions({
        iconRetinaUrl: 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/images/marker-icon-2x.png',
        iconUrl: 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/images/marker-icon.png',
        shadowUrl: 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/images/marker-shadow.png',
      })
      
      // Import CSS
      import('leaflet/dist/leaflet.css')
      
      // Initialize map after Leaflet is loaded
      if (mapContainer.current && !map.current && leafletRef.current) {
        const L = leafletRef.current
        
        try {
          // Initialize Leaflet map with OpenStreetMap
          map.current = L.map(mapContainer.current, {
            center: [46.07, 11.12], // [lat, lng] - Trento, Italy
            zoom: 11,
            zoomControl: true,
          })

          // Add OpenStreetMap tile layer with dark theme option
          // Using CartoDB Dark Matter for dark theme
          L.tileLayer('https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png', {
            attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>',
            subdomains: 'abcd',
            maxZoom: 19,
          }).addTo(map.current)

          // Leaflet doesn't have a 'load' event, so we'll set loaded immediately
          setMapLoaded(true)
        } catch (error) {
          console.error('Failed to initialize map:', error)
          setMapLoaded(true)
        }
      }
    }).catch((error) => {
      console.error('Failed to load Leaflet:', error)
      setMapLoaded(true)
    })
    
    // Load data only after authentication is confirmed
    loadMapData()

    return () => {
      if (map.current && leafletRef.current) {
        map.current.remove()
        map.current = null
      }
      markersRef.current = []
      clientMarkersRef.current = []
      clustersRef.current = null
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAuthenticated])

  useEffect(() => {
    // Reload data when filters or showClients changes
    // Only reload if authenticated and on client side
    if (isAuthenticated && isClient && (mapLoaded || !map.current)) {
      loadMapData()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters, showClients, isClient, isAuthenticated])

  const loadMapData = async () => {
    // Don't load data if not authenticated
    const token = localStorage.getItem('access_token')
    if (!token || !isAuthenticated) {
      console.log('Skipping data load - not authenticated')
      setIsLoading(false)
      return
    }
    
    setIsLoading(true)
    setError(null)
    console.log('Loading map data with filters:', filters)
    
    try {
      // Load properties with timeout
      const propertiesPromise = getPropertiesMap(filters)
      const timeoutPromise = new Promise((_, reject) => 
        setTimeout(() => reject(new Error('Request timeout after 30 seconds')), 30000)
      )
      
      const propertiesData = await Promise.race([propertiesPromise, timeoutPromise]) as any
      console.log('Properties loaded - raw data:', propertiesData)
      console.log('Properties loaded - type:', typeof propertiesData)
      console.log('Properties loaded - is array:', Array.isArray(propertiesData))
      console.log('Properties loaded - length:', propertiesData?.length || 0)
      
      // Handle different response formats
      let propertiesArray: any[] = []
      if (Array.isArray(propertiesData)) {
        propertiesArray = propertiesData
      } else if (propertiesData && typeof propertiesData === 'object') {
        // Check if it's an object with a data property
        if (Array.isArray(propertiesData.data)) {
          propertiesArray = propertiesData.data
        } else if (Array.isArray(propertiesData.properties)) {
          propertiesArray = propertiesData.properties
        } else {
          // Try to convert object values to array
          propertiesArray = Object.values(propertiesData)
        }
      }
      
      console.log('Properties array after processing:', propertiesArray.length, propertiesArray)
      
      // Check if properties need geocoding
      const propertiesWithoutCoords = propertiesArray.filter(
        p => p.address && (!p.location || !p.location.lat || !p.location.lng)
      )
      
      // Auto-geocode if there are properties without coordinates
      if (propertiesWithoutCoords.length > 0 && isAuthenticated) {
        console.log(`Auto-geocoding ${propertiesWithoutCoords.length} properties without coordinates...`)
        try {
          setIsGeocoding(true)
          await geocodeProperties()
          // Reload properties after geocoding
          const updatedPropertiesData = await getPropertiesMap(filters)
          let updatedPropertiesArray: any[] = []
          if (Array.isArray(updatedPropertiesData)) {
            updatedPropertiesArray = updatedPropertiesData
          } else if (updatedPropertiesData && typeof updatedPropertiesData === 'object') {
            if (Array.isArray(updatedPropertiesData.data)) {
              updatedPropertiesArray = updatedPropertiesData.data
            } else if (Array.isArray(updatedPropertiesData.properties)) {
              updatedPropertiesArray = updatedPropertiesData.properties
            } else {
              updatedPropertiesArray = Object.values(updatedPropertiesData)
            }
          }
          setProperties(updatedPropertiesArray)
          setIsGeocoding(false)
        } catch (geocodeError: any) {
          console.error('Auto-geocoding failed:', geocodeError)
          // Continue with properties as-is if geocoding fails
          setProperties(propertiesArray)
          setIsGeocoding(false)
        }
      } else {
        setProperties(propertiesArray)
      }
      
      // Load clients if enabled
      if (showClients) {
        try {
          const clientsPromise = getClientsMap(filters)
          const clientsTimeoutPromise = new Promise((_, reject) => 
            setTimeout(() => reject(new Error('Request timeout after 30 seconds')), 30000)
          )
          
          const clientsData = await Promise.race([clientsPromise, clientsTimeoutPromise]) as any
          console.log('Clients loaded:', clientsData?.length || 0, clientsData)
          setClients(Array.isArray(clientsData) ? clientsData : [])
        } catch (clientError: any) {
          console.error('Failed to load clients:', clientError)
          setError(clientError?.message || 'Failed to load clients')
          setClients([])
        }
      } else {
        setClients([])
      }
    } catch (error: any) {
      console.error('Failed to load map data:', error)
      const errorMessage = error?.response?.data?.detail || error?.message || 'Failed to load map data. Check console for details.'
      setError(errorMessage)
      setProperties([])
      setClients([])
    } finally {
      setIsLoading(false)
      console.log('Map data loading completed')
    }
  }

  // Update map markers when properties or clients change
  useEffect(() => {
    if (!map.current || !mapLoaded || !leafletRef.current || !isClient) return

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
    const propertiesWithCoords = properties.filter(p => p.location && p.location.lat && p.location.lng)
    
    if (propertiesWithCoords.length > 0) {
      // Create marker cluster group for better performance
      // Use regular layer group for now (markercluster is optional)
      const markerClusterGroup = L.layerGroup()

      propertiesWithCoords.forEach(property => {
        const { lat, lng } = property.location
        const statusColor = getStatusColor(property.status || 'active')
        
        // Create custom icon with status color
        const customIcon = L.divIcon({
          className: 'custom-marker',
          html: `<div style="
            background-color: ${statusColor};
            width: 20px;
            height: 20px;
            border-radius: 50%;
            border: 3px solid white;
            box-shadow: 0 2px 4px rgba(0,0,0,0.3);
          "></div>`,
          iconSize: [20, 20],
          iconAnchor: [10, 10],
        })

        const marker = L.marker([lat, lng], { icon: customIcon })
        
        // Create popup content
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

    // Add client markers
    if (showClients) {
      const clientsWithCoords = clients.filter(c => c.location && c.location.lat && c.location.lng)
      
      clientsWithCoords.forEach(client => {
        const { lat, lng } = client.location
        
        // Create client icon (yellow)
        const clientIcon = L.divIcon({
          className: 'client-marker',
          html: `<div style="
            background-color: #fbbf24;
            width: 16px;
            height: 16px;
            border-radius: 50%;
            border: 2px solid white;
            box-shadow: 0 2px 4px rgba(0,0,0,0.3);
          "></div>`,
          iconSize: [16, 16],
          iconAnchor: [8, 8],
        })

        const marker = L.marker([lat, lng], { icon: clientIcon })
        
        const popupContent = `
          <div style="min-width: 150px; font-family: system-ui;">
            <div style="font-weight: bold; font-size: 14px; margin-bottom: 4px; color: #1f2937;">
              ${client.name || 'Cliente'}
            </div>
            ${client.area_of_interest ? `
              <div style="font-size: 12px; color: #6b7280; margin-bottom: 4px;">
                ${client.area_of_interest}
              </div>
            ` : ''}
            ${client.budget ? `
              <div style="font-size: 12px; font-weight: 600; color: #3b82f6; margin-top: 4px;">
                Budget: € ${Number(client.budget).toLocaleString()}
              </div>
            ` : ''}
          </div>
        `
        
        marker.bindPopup(popupContent)
        marker.addTo(map.current)
        clientMarkersRef.current.push(marker)
      })
    }

    // Fit map to show all markers
    if (propertiesWithCoords.length > 0 || (showClients && clients.filter(c => c.location && c.location.lat && c.location.lng).length > 0)) {
      const allMarkers = [
        ...propertiesWithCoords.map(p => [p.location.lat, p.location.lng] as [number, number]),
        ...(showClients ? clients.filter(c => c.location && c.location.lat && c.location.lng).map(c => [c.location.lat, c.location.lng] as [number, number]) : [])
      ]
      
      if (allMarkers.length > 0) {
        const bounds = L.latLngBounds(allMarkers)
        map.current.fitBounds(bounds, { padding: [50, 50] })
      }
    }

  }, [properties, clients, showClients, mapLoaded, isClient])

  // Don't render map on server or if not authenticated
  if (!isClient || !isAuthenticated) {
    return (
      <div className="relative w-full h-full bg-dark-50 flex items-center justify-center">
        <div className="text-white">
          {!isAuthenticated ? 'Autenticazione in corso...' : 'Caricamento mappa...'}
        </div>
      </div>
    )
  }

  return (
    <div className="relative w-full h-full bg-dark-50">
      {onClose && (
        <button
          onClick={onClose}
          className="absolute top-4 right-4 z-[1000] p-2 bg-dark-200 hover:bg-dark-300 rounded-lg text-white transition-colors"
        >
          <XMarkIcon className="w-6 h-6" />
        </button>
      )}
      
      {/* Layer Controls */}
      <div className="absolute top-4 left-4 z-[1000] bg-dark-200 border border-dark-400 rounded-lg p-3 space-y-2 min-w-[200px]">
        {isLoading && (
          <div className="text-xs text-gray-400 mb-2">Caricamento...</div>
        )}
        {error && (
          <div className="text-xs text-red-400 mb-2">Errore: {error}</div>
        )}
        <label className="flex items-center gap-2 text-white text-sm cursor-pointer">
          <input
            type="checkbox"
            checked={showClients}
            onChange={(e) => setShowClients(e.target.checked)}
            className="rounded bg-dark-400 border-dark-500 text-primary-500 focus:ring-primary-500"
          />
          <span>Mostra Clienti</span>
        </label>
        <div className="text-xs text-gray-400 mt-2">
          <div>Immobili: {properties.length}</div>
          <div>Con coordinate: {properties.filter(p => p.location && p.location.lat && p.location.lng).length}</div>
          {showClients && <div>Clienti: {clients.length}</div>}
        </div>
        {properties.length > 0 && properties.filter(p => p.location && p.location.lat && p.location.lng).length === 0 && isAuthenticated && !isGeocoding && (
          <div className="text-xs text-yellow-400 mt-2 p-2 bg-yellow-500/10 rounded space-y-2">
            <div>⚠️ Nessun immobile ha coordinate.</div>
            <button
              onClick={async () => {
                // Double-check authentication before geocoding
                const token = localStorage.getItem('access_token')
                if (!token || !isAuthenticated) {
                  alert('Devi essere autenticato per geocodificare gli indirizzi.')
                  return
                }
                
                setIsGeocoding(true)
                try {
                  await geocodeProperties()
                  await loadMapData()
                } catch (error: any) {
                  console.error('Geocoding failed:', error)
                  if (error.response?.status === 401) {
                    alert('Sessione scaduta. Effettua il login e riprova.')
                  } else {
                    alert('Errore durante la geocodifica. Riprova più tardi.')
                  }
                } finally {
                  setIsGeocoding(false)
                }
              }}
              disabled={isGeocoding || !isAuthenticated}
              className="w-full px-3 py-1.5 bg-primary-500 hover:bg-primary-600 text-white text-xs rounded transition-colors disabled:opacity-50"
            >
              {isGeocoding ? 'Geocodifica in corso...' : 'Geocodifica indirizzi'}
            </button>
            <p className="text-[11px] text-gray-300">
              Inserisci manualmente un indirizzo corretto e geocodifica per mostrarlo sulla mappa.
            </p>
          </div>
        )}
      </div>

      {/* Legend */}
      <div className="absolute bottom-4 left-4 z-[1000] bg-dark-200 border border-dark-400 rounded-lg p-3 text-xs text-white">
        <div className="font-semibold mb-2">Legenda</div>
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <div className="w-3 h-3 rounded-full bg-green-500"></div>
            <span>Attivo</span>
          </div>
          <div className="flex items-center gap-2">
            <div className="w-3 h-3 rounded-full bg-blue-500"></div>
            <span>Visitabile</span>
          </div>
          <div className="flex items-center gap-2">
            <div className="w-3 h-3 rounded-full bg-yellow-500"></div>
            <span>Attesa</span>
          </div>
          <div className="flex items-center gap-2">
            <div className="w-3 h-3 rounded-full bg-purple-500"></div>
            <span>Venduto</span>
          </div>
          <div className="flex items-center gap-2">
            <div className="w-3 h-3 rounded-full bg-cyan-500"></div>
            <span>Affittato</span>
          </div>
          {showClients && (
            <div className="flex items-center gap-2 mt-2">
              <div className="w-3 h-3 rounded-full bg-yellow-400"></div>
              <span>Cliente</span>
            </div>
          )}
        </div>
      </div>

      <div ref={mapContainer} className="w-full h-full" />
    </div>
  )
}
