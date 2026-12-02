'use client'

import { useEffect, useRef, useState } from 'react'
import { XMarkIcon, MapPinIcon } from '@heroicons/react/24/outline'

interface ClientMapModalProps {
  isOpen: boolean
  onClose: () => void
  client: {
    id: string
    first_name?: string
    last_name?: string
    area_of_interest?: string
    latitude?: number
    longitude?: number
  }
}

// Dynamically import Leaflet
let L: typeof import('leaflet') | null = null

if (typeof window !== 'undefined') {
  import('leaflet').then(leaflet => {
    L = leaflet.default
    import('leaflet/dist/leaflet.css')
    // Fix for default marker icons in Leaflet with Next.js
    if (L) {
      const IconDefault = (L as any).Icon.Default
      delete (IconDefault.prototype as any)._getIconUrl
      IconDefault.mergeOptions({
      iconRetinaUrl: 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/images/marker-icon-2x.png',
      iconUrl: 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/images/marker-icon.png',
      shadowUrl: 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/images/marker-shadow.png',
      })
    }
  }).catch(error => console.error("Failed to load Leaflet:", error))
}

export default function ClientMapModal({ isOpen, onClose, client }: ClientMapModalProps) {
  const mapContainer = useRef<HTMLDivElement>(null)
  const map = useRef<any>(null)
  const markerRef = useRef<any>(null)
  const [mapLoaded, setMapLoaded] = useState(false)
  const [isClient, setIsClient] = useState(false)

  useEffect(() => {
    setIsClient(true)
  }, [])

  useEffect(() => {
    if (!isOpen || !isClient || !mapContainer.current || !L) return

    // Initialize map
    if (!map.current) {
      try {
        map.current = (L as any).map(mapContainer.current, {
          center: client.latitude && client.longitude 
            ? [client.latitude, client.longitude] 
            : [46.07, 11.12], // Default to Trento
          zoom: client.latitude && client.longitude ? 15 : 11,
          zoomControl: true,
        })

        // Add OpenStreetMap tile layer
        ;(L as any).tileLayer('https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png', {
          attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>',
          subdomains: 'abcd',
          maxZoom: 19,
        }).addTo(map.current)

        setMapLoaded(true)
      } catch (error) {
        console.error('Failed to initialize map:', error)
        setMapLoaded(true)
      }
    }

    // Add or update marker
    if (map.current && mapLoaded && client.latitude && client.longitude) {
      // Remove existing marker
      if (markerRef.current) {
        map.current.removeLayer(markerRef.current)
      }

      // Create custom icon (yellow for clients)
      const customIcon = (L as any).divIcon({
        className: 'custom-marker',
        html: `<div style="
          background-color: #fbbf24;
          width: 30px;
          height: 30px;
          border-radius: 50%;
          border: 4px solid white;
          box-shadow: 0 2px 8px rgba(0,0,0,0.4);
          display: flex;
          align-items: center;
          justify-content: center;
        ">
          <svg style="width: 16px; height: 16px; fill: white;" viewBox="0 0 20 20">
            <path d="M10 2C6.48 2 3.5 4.98 3.5 8.5c0 4.78 5.36 9.21 6.5 9.5 1.14-.29 6.5-4.72 6.5-9.5C16.5 4.98 13.52 2 10 2zm0 11c-1.38 0-2.5-1.12-2.5-2.5S8.62 8.5 10 8.5 12.5 9.62 12.5 11 11.38 13.5 10 13.5z"/>
          </svg>
        </div>`,
        iconSize: [30, 30],
        iconAnchor: [15, 15],
      })

      const marker = (L as any).marker([client.latitude, client.longitude], { icon: customIcon })
      
      const clientName = `${client.first_name || ''} ${client.last_name || ''}`.trim() || 'Cliente'
      const popupContent = `
        <div style="min-width: 200px; font-family: system-ui;">
          <div style="font-weight: bold; font-size: 14px; margin-bottom: 4px; color: #1f2937;">
            ${clientName}
          </div>
          ${client.area_of_interest ? `
            <div style="font-size: 12px; color: #6b7280; margin-bottom: 4px;">
              ${client.area_of_interest}
            </div>
          ` : ''}
        </div>
      `
      
      marker.bindPopup(popupContent)
      marker.addTo(map.current)
      markerRef.current = marker

      // Fit map to marker
      map.current.setView([client.latitude, client.longitude], 15)
    }

    return () => {
      if (map.current && markerRef.current) {
        map.current.removeLayer(markerRef.current)
        markerRef.current = null
      }
    }
  }, [isOpen, isClient, mapLoaded, client.latitude, client.longitude, client.first_name, client.last_name, client.area_of_interest])

  if (!isOpen) return null

  const clientName = `${client.first_name || ''} ${client.last_name || ''}`.trim() || 'Cliente'

  return (
    <div className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50 p-4">
      <div className="bg-dark-200 border border-dark-400 rounded-lg w-full max-w-4xl h-[80vh] flex flex-col">
        {/* Header */}
        <div className="flex items-center justify-between p-4 border-b border-dark-400">
          <div className="flex items-center gap-3">
            <MapPinIcon className="w-6 h-6 text-yellow-400" />
            <div>
              <h3 className="text-lg font-semibold text-white">{clientName}</h3>
              <p className="text-sm text-gray-400">{client.area_of_interest || 'Zona di interesse'}</p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="p-2 hover:bg-dark-300 rounded-lg text-gray-400 hover:text-white transition-colors"
          >
            <XMarkIcon className="w-6 h-6" />
          </button>
        </div>

        {/* Map */}
        <div className="flex-1 relative">
          {!client.latitude || !client.longitude ? (
            <div className="absolute inset-0 flex items-center justify-center bg-dark-300">
              <div className="text-center">
                <p className="text-gray-400 mb-2">Nessuna coordinata disponibile</p>
                <p className="text-sm text-gray-500">Geocodifica la zona di interesse per visualizzare la posizione sulla mappa</p>
              </div>
            </div>
          ) : (
            <div ref={mapContainer} className="w-full h-full" />
          )}
        </div>
      </div>
    </div>
  )
}













