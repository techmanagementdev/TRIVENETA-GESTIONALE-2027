'use client'

import { useState, useEffect } from 'react'
import { XMarkIcon } from '@heroicons/react/24/outline'
import { format } from 'date-fns'
import { createAppointment, getProperties, getClients } from '@/lib/api'
import AlertModal from './AlertModal'

interface AppointmentModalProps {
  isOpen: boolean
  onClose: () => void
  selectedDate?: Date | null
}

export default function AppointmentModal({ isOpen, onClose, selectedDate }: AppointmentModalProps) {
  // Helper function to add 30 minutes to a datetime string
  const add30Minutes = (datetimeStr: string): string => {
    if (!datetimeStr) return ''
    const date = new Date(datetimeStr)
    date.setMinutes(date.getMinutes() + 30)
    return format(date, "yyyy-MM-dd'T'HH:mm")
  }

  const [formData, setFormData] = useState({
    property_id: '',
    client_id: '',
    title: '',
    start_time: selectedDate ? format(selectedDate, "yyyy-MM-dd'T'HH:mm") : '',
    end_time: '',
    notes: ''
  })
  const [properties, setProperties] = useState([])
  const [clients, setClients] = useState([])
  const [loading, setLoading] = useState(false)
  const [propertyQuery, setPropertyQuery] = useState('')
  const [propertyResults, setPropertyResults] = useState<any[]>([])
  const [searchingProps, setSearchingProps] = useState(false)
  const [showPropDropdown, setShowPropDropdown] = useState(false)
  const [propInputFocused, setPropInputFocused] = useState(false)
  const [clientQuery, setClientQuery] = useState('')
  const [clientResults, setClientResults] = useState<any[]>([])
  const [searchingClients, setSearchingClients] = useState(false)
  const [showClientDropdown, setShowClientDropdown] = useState(false)
  const [clientInputFocused, setClientInputFocused] = useState(false)
  const [alertModal, setAlertModal] = useState<{ isOpen: boolean; title: string; message: string; variant: 'success' | 'error' | 'warning' | 'info' }>({
    isOpen: false,
    title: '',
    message: '',
    variant: 'info'
  })

  useEffect(() => {
    if (isOpen) {
      loadData()
      if (selectedDate) {
        const startTime = format(selectedDate, "yyyy-MM-dd'T'HH:mm")
        setFormData(prev => ({
          ...prev,
          start_time: startTime,
          end_time: prev.end_time || add30Minutes(startTime) // Set default 30 min if empty
        }))
      }
    }
  }, [isOpen, selectedDate])

  const loadData = async () => {
    try {
      const [propsData, clientsData] = await Promise.all([
        getProperties(),
        getClients()
      ])
      setProperties(propsData)
      setClients(clientsData)
    } catch (error) {
      console.error('Failed to load data:', error)
    }
  }

  // Debounced property search based on query
  useEffect(() => {
    const handler = setTimeout(async () => {
      const q = propertyQuery.trim()
      if (!q) {
        setPropertyResults([])
        if (!propInputFocused) setShowPropDropdown(false)
        return
      }
      setSearchingProps(true)
      try {
        // Support "lat,lng[,r]" format for region-based search
        const parts = q.split(',').map(s => s.trim())
        let results: any[] = []
        if (parts.length >= 2 && !isNaN(Number(parts[0])) && !isNaN(Number(parts[1]))) {
          const lat = Number(parts[0])
          const lng = Number(parts[1])
          const radius_km = parts.length >= 3 && !isNaN(Number(parts[2])) ? Number(parts[2]) : 2
          results = await getProperties({ lat, lng, radius_km })
        } else {
          // Generic keyword search across code, owner, address, zone (OR)
          results = await getProperties({ q })
        }
        setPropertyResults(results || [])
        if (propInputFocused) setShowPropDropdown(true)
      } catch (err) {
        console.error('Property search failed:', err)
      } finally {
        setSearchingProps(false)
      }
    }, 300)
    return () => clearTimeout(handler)
  }, [propertyQuery, propInputFocused])

  // Debounced client search based on query (name, phone, email, area_of_interest)
  useEffect(() => {
    const handler = setTimeout(async () => {
      const q = clientQuery.trim()
      if (!q) {
        setClientResults([])
        if (!clientInputFocused) setShowClientDropdown(false)
        return
      }
      setSearchingClients(true)
      try {
        const results = await getClients({ search: q })
        setClientResults(results || [])
        if (clientInputFocused) setShowClientDropdown(true)
      } catch (err) {
        console.error('Client search failed:', err)
      } finally {
        setSearchingClients(false)
      }
    }, 300)
    return () => clearTimeout(handler)
  }, [clientQuery, clientInputFocused])

  const selectProperty = (prop: any) => {
    setFormData({ ...formData, property_id: prop.id })
    setPropertyQuery(`${prop.code || ''} ${prop.address || ''}`.trim())
    setPropInputFocused(false)
    setShowPropDropdown(false)
  }

  const searchNearMe = async () => {
    if (!('geolocation' in navigator)) return
    setSearchingProps(true)
    navigator.geolocation.getCurrentPosition(async (pos) => {
      try {
        const lat = pos.coords.latitude
        const lng = pos.coords.longitude
        // Try reverse geocoding to a city name for a friendlier UX
        const cityName = await (async () => {
          try {
            const resp = await fetch(`https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat=${lat}&lon=${lng}`)
            const data = await resp.json()
            const addr = data?.address || {}
            const city = addr.city || addr.town || addr.village || addr.municipality || addr.county || addr.state
            return city as string | undefined
          } catch {
            return undefined
          }
        })()

        let results: any[] = []
        if (cityName && cityName.trim()) {
          setPropertyQuery(cityName.trim())
          results = await getProperties({ q: cityName.trim() })
        } else {
          // Fallback: radius-based search when reverse geocoding fails
          const radius_km = 2
          results = await getProperties({ lat, lng, radius_km })
          setPropertyQuery(`${lat.toFixed(5)},${lng.toFixed(5)}`)
        }
        setPropertyResults(results || [])
        setShowPropDropdown(true)
      } catch (e) {
        console.error('Near me search failed:', e)
      } finally {
        setSearchingProps(false)
      }
    })
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setLoading(true)
    
    try {
      // If end_time is empty, calculate default 30 minutes from start_time
      let endTime = formData.end_time
      if (!endTime || !endTime.trim()) {
        if (formData.start_time) {
          endTime = add30Minutes(formData.start_time)
        }
      }
      
      // Clean the form data: convert empty strings to null for optional fields
      const cleanedData: any = {
        start_time: formData.start_time || null,
        end_time: endTime && endTime.trim() ? endTime : null,
        property_id: formData.property_id && formData.property_id.trim() ? formData.property_id : null,
        client_id: formData.client_id && formData.client_id.trim() ? formData.client_id : null,
        title: formData.title && formData.title.trim() ? formData.title : null,
        notes: formData.notes && formData.notes.trim() ? formData.notes : null,
      }
      
      await createAppointment(cleanedData)
      onClose()
    } catch (error) {
      console.error('Failed to create appointment:', error)
      setAlertModal({
        isOpen: true,
        title: 'Errore',
        message: 'Errore nella creazione dell\'appuntamento',
        variant: 'error'
      })
    } finally {
      setLoading(false)
    }
  }

  if (!isOpen) return null

  return (
    <div
      className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50 p-4"
      role="presentation"
      onClick={onClose}
    >
      <div
        className="card w-full max-w-2xl shadow-2xl border border-dark-400"
        role="dialog"
        aria-modal="true"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex justify-between items-center p-6 border-b border-dark-400">
          <div>
            <h2 className="text-2xl font-bold text-white">Nuovo Appuntamento</h2>
            <p className="text-sm text-gray-400 mt-1">Crea un nuovo appuntamento</p>
          </div>
          <button
            onClick={onClose}
            className="text-gray-400 hover:text-white transition-colors"
          >
            <XMarkIcon className="w-6 h-6" />
          </button>
        </div>
        
        <form onSubmit={handleSubmit} className="p-6 space-y-6">
          <div className="relative">
            <label className="block text-sm font-medium text-gray-300 mb-2">
              Immobile
            </label>
            <div className="flex gap-2">
              <input
                type="text"
                value={propertyQuery}
                onChange={(e) => setPropertyQuery(e.target.value)}
                onFocus={() => { setPropInputFocused(true); if (propertyQuery) setShowPropDropdown(true) }}
                onBlur={() => { setPropInputFocused(false); setShowPropDropdown(false) }}
                placeholder="Cerca per Proprietario, Indirizzo, Zona o lat,lng[,r]"
                className="input flex-1"
              />
              <button
                type="button"
                className="px-3 py-2 bg-primary-500 hover:bg-primary-600 text-white rounded"
                onClick={searchNearMe}
              >
                Vicino a me
              </button>
            </div>
            {showPropDropdown && (
              <div className="absolute z-50 mt-2 w-full max-h-64 overflow-y-auto bg-dark-300 border border-dark-500 rounded-lg shadow-xl">
                {searchingProps ? (
                  <div className="p-3 text-sm text-gray-400">Ricerca...</div>
                ) : propertyResults.length === 0 ? (
                  <div className="p-3 text-sm text-gray-400">Nessun risultato</div>
                ) : (
                  propertyResults.map((prop: any) => {
                    const owner = prop.owner || ''
                    const address = prop.address || ''
                    const zone = prop.zone || ''
                    const code = prop.code || ''
                    return (
                        <button
                        key={prop.id}
                        type="button"
                        className="w-full text-left p-3 hover:bg-dark-400/50 transition-colors"
                          onMouseDown={(e) => { e.preventDefault(); selectProperty(prop) }}
                      >
                        <div className="text-sm text-white">
                          <span className="font-semibold">Codice:</span> {code}
                        </div>
                        <div className="text-xs text-gray-300">
                          <span className="font-semibold">Proprietario:</span> {owner}
                        </div>
                        <div className="text-xs text-gray-300">
                          <span className="font-semibold">Indirizzo:</span> {address}
                        </div>
                        <div className="text-xs text-gray-300">
                          <span className="font-semibold">Zona:</span> {zone}
                        </div>
                        {prop.latitude && prop.longitude && (
                          <div className="text-xs text-gray-400">Lat: {prop.latitude} · Lng: {prop.longitude}</div>
                        )}
                      </button>
                    )
                  })
                )}
              </div>
            )}
          </div>

          <div className="relative">
            <label className="block text-sm font-medium text-gray-300 mb-2">
              Cliente
            </label>
            <input
              type="text"
              value={clientQuery}
              onChange={(e) => setClientQuery(e.target.value)}
              onFocus={() => { setClientInputFocused(true); if (clientQuery) setShowClientDropdown(true) }}
              onBlur={() => { setClientInputFocused(false); setShowClientDropdown(false) }}
              placeholder="Cerca per Nome, Telefono o Indirizzo"
              className="input w-full"
            />
            {showClientDropdown && (
              <div className="absolute z-50 mt-2 w-full max-h-64 overflow-y-auto bg-dark-300 border border-dark-500 rounded-lg shadow-xl">
                {searchingClients ? (
                  <div className="p-3 text-sm text-gray-400">Ricerca...</div>
                ) : clientResults.length === 0 ? (
                  <div className="p-3 text-sm text-gray-400">Nessun risultato</div>
                ) : (
                  clientResults.map((c: any) => {
                    const name = `${c.first_name || ''} ${c.last_name || ''}`.trim()
                    const phone = c.phone || ''
                    const email = c.email || ''
                    const area = c.area_of_interest || ''
                    return (
                        <button
                        key={c.id}
                        type="button"
                        className="w-full text-left p-3 hover:bg-dark-400/50 transition-colors"
                          onMouseDown={(e) => {
                            e.preventDefault()
                            setFormData({ ...formData, client_id: c.id })
                            setClientQuery([name, phone || email].filter(Boolean).join(' - '))
                            setClientInputFocused(false)
                            setShowClientDropdown(false)
                          }}
                      >
                        <div className="text-sm text-white">
                          <span className="font-semibold">Cliente:</span> {name || '—'}
                        </div>
                        {phone && (
                          <div className="text-xs text-gray-300"><span className="font-semibold">Telefono:</span> {phone}</div>
                        )}
                        {email && (
                          <div className="text-xs text-gray-300"><span className="font-semibold">Email:</span> {email}</div>
                        )}
                        {area && (
                          <div className="text-xs text-gray-300"><span className="font-semibold">Zona/Interesse:</span> {area}</div>
                        )}
                      </button>
                    )
                  })
                )}
              </div>
            )}
          </div>

          <div>
            <label className="block text-sm font-medium text-gray-300 mb-2">
              Titolo
            </label>
            <input
              type="text"
              value={formData.title}
              onChange={(e) => setFormData({ ...formData, title: e.target.value })}
              className="input"
              placeholder="Titolo appuntamento"
            />
          </div>

          <div className="flex gap-6 items-end">
            <div className="flex-1 max-w-[320px]">
              <label className="block text-sm font-medium text-gray-300 mb-2">
                Data e Ora Inizio
              </label>
              <div className="flex gap-2">
                <input
                  type="date"
                  value={formData.start_time.split('T')[0] || ''}
                  onChange={(e) => {
                    const date = e.target.value
                    const time = formData.start_time.split('T')[1] || '09:00'
                    const newStartTime = `${date}T${time}`
                    setFormData({ 
                      ...formData, 
                      start_time: newStartTime,
                      end_time: formData.end_time ? formData.end_time.replace(/^\d{4}-\d{2}-\d{2}/, date) : add30Minutes(newStartTime)
                    })
                  }}
                  className="input w-40"
                />
                <input
                  type="time"
                  value={formData.start_time.split('T')[1] || ''}
                  onChange={(e) => {
                    const date = formData.start_time.split('T')[0]
                    const newStartTime = `${date}T${e.target.value}`
                    setFormData({ 
                      ...formData, 
                      start_time: newStartTime,
                      end_time: formData.end_time || add30Minutes(newStartTime)
                    })
                  }}
                  className="input w-28"
                />
              </div>
            </div>

            <div className="flex-1 max-w-[320px]">
              <label className="block text-sm font-medium text-gray-300 mb-2">
                Data e Ora Fine <span className="text-xs text-gray-500">(opzionale, default: 30 min)</span>
              </label>
              <div className="flex gap-2">
                <input
                  type="date"
                  value={formData.end_time ? formData.end_time.split('T')[0] : (formData.start_time ? formData.start_time.split('T')[0] : '')}
                  onChange={(e) => {
                    const date = e.target.value
                    const time = formData.end_time ? formData.end_time.split('T')[1] : (formData.start_time ? add30Minutes(formData.start_time).split('T')[1] : '')
                    setFormData({ ...formData, end_time: `${date}T${time}` })
                  }}
                  className="input w-40"
                />
                <input
                  type="time"
                  value={formData.end_time ? formData.end_time.split('T')[1] : ''}
                  onChange={(e) => {
                    const date = formData.end_time ? formData.end_time.split('T')[0] : (formData.start_time ? formData.start_time.split('T')[0] : '')
                    setFormData({ ...formData, end_time: `${date}T${e.target.value}` })
                  }}
                  className="input w-28"
                />
              </div>
            </div>
          </div>

          <div>
            <label className="block text-sm font-medium text-gray-300 mb-2">
              Note
            </label>
            <textarea
              value={formData.notes}
              onChange={(e) => setFormData({ ...formData, notes: e.target.value })}
              rows={4}
              className="input"
            />
          </div>

          <div className="flex justify-end gap-4 pt-4 border-t border-dark-400">
            <button
              type="button"
              onClick={onClose}
              className="btn-secondary"
            >
              Annulla
            </button>
            <button
              type="submit"
              disabled={loading}
              className="btn-primary disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {loading ? 'Salvataggio...' : 'Salva'}
            </button>
          </div>
        </form>
      </div>

      <AlertModal
        isOpen={alertModal.isOpen}
        onClose={() => setAlertModal({ ...alertModal, isOpen: false })}
        title={alertModal.title}
        message={alertModal.message}
        variant={alertModal.variant}
      />
    </div>
  )
}



