'use client'

import { useState, useRef, useEffect } from 'react'
import { ChevronDownIcon, ChevronUpIcon, FunnelIcon, XMarkIcon, TrashIcon, ExclamationTriangleIcon, MapPinIcon } from '@heroicons/react/24/outline'
import { deleteProperties, geocodeProperty, getProperty, exportSelectedProperties } from '@/lib/api'
import PropertyMapModal from './PropertyMapModal'

interface Property {
  id: string
  code: string
  owner: string
  address: string
  zone: string
  status: string
  is_active: boolean
  price?: number
  property_type?: string
  rooms?: number
  latitude?: number
  longitude?: number
}

interface PropertiesTableProps {
  properties: Property[]
  filters: any
  onFilterChange: (filters: any) => void
  onSelectProperty: (id: string) => void
  onRefresh?: () => void
  showTableOnly?: boolean
  showFiltersOnly?: boolean
  onLoadMore?: () => void
  hasMore?: boolean
  isLoadingMore?: boolean
  isInitialLoad?: boolean
}

export default function PropertiesTable({
  properties,
  filters,
  onFilterChange,
  onSelectProperty,
  onRefresh,
  showTableOnly = false,
  showFiltersOnly = false,
  onLoadMore,
  hasMore = false,
  isLoadingMore = false,
  isInitialLoad = false
}: PropertiesTableProps) {
  const [showAdvancedFilters, setShowAdvancedFilters] = useState(false)
  const [selectedPropertyIds, setSelectedPropertyIds] = useState<Set<string>>(new Set())
  const [isDeleting, setIsDeleting] = useState(false)
  const [showDeleteModal, setShowDeleteModal] = useState(false)
  const [showMapModal, setShowMapModal] = useState(false)
  const [selectedPropertyForMap, setSelectedPropertyForMap] = useState<Property | null>(null)
  const [isGeocoding, setIsGeocoding] = useState<string | null>(null)
  const mapFilterOrder = filters.has_coordinates === true ? 'with' : filters.has_coordinates === false ? 'without' : null
  const loadMoreSentinelRef = useRef<HTMLDivElement>(null)

  // Intersection Observer for infinite scroll
  useEffect(() => {
    if (!onLoadMore || !hasMore || isLoadingMore) return
    const el = loadMoreSentinelRef.current
    if (!el) return
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0]?.isIntersecting) onLoadMore()
      },
      { rootMargin: '100px', threshold: 0.1 }
    )
    observer.observe(el)
    return () => observer.disconnect()
  }, [onLoadMore, hasMore, isLoadingMore])

  const handleFilterChange = (key: string, value: any) => {
    onFilterChange({ ...filters, [key]: value })
  }

  const clearFilters = () => {
    onFilterChange({
      type: '',
      owner_name: '',
      owner_phone: '',
      city: '',
      locality: '',
      street: '',
      property_type: '',
      rooms: '',
      price_min: '',
      price_max: '',
      status: '',
      status_filter: '',
      code: '',
      is_active: undefined,
      has_coordinates: undefined
    })
  }

  const handleMapFilter = () => {
    const next = mapFilterOrder === null ? 'with' : mapFilterOrder === 'with' ? 'without' : null
    const hasCoord = next === 'with' ? true : next === 'without' ? false : undefined
    onFilterChange({ ...filters, has_coordinates: hasCoord })
  }

  // Ant Design style sorter icon component
  const SorterIcon = ({ sortOrder }: { sortOrder: 'asc' | 'desc' | null }) => (
    <span className="inline-flex flex-col items-center justify-center" style={{ fontSize: '14px', lineHeight: 1, verticalAlign: 'middle' }}>
      <svg
        viewBox="0 0 1024 1024"
        style={{ width: '1em', height: '0.5em', display: 'block' }}
        fill="currentColor"
      >
        <path
          d="M858.9 689L530.5 308.2c-9.4-10.9-27.5-10.9-37 0L165.1 689c-12.2 14.2-1.2 35 18.5 35h656.8c19.7 0 30.7-20.8 18.5-35z"
          fill={sortOrder === 'asc' ? '#60a5fa' : '#bfbfbf'}
        />
      </svg>
      <svg
        viewBox="0 0 1024 1024"
        style={{ width: '1em', height: '0.5em', display: 'block', marginTop: '-0.1em' }}
        fill="currentColor"
      >
        <path
          d="M165.1 335L493.5 715.8c9.4 10.9 27.5 10.9 37 0L858.9 335c12.2-14.2 1.2-35-18.5-35H183.6c-19.7 0-30.7 20.8-18.5 35z"
          fill={sortOrder === 'desc' ? '#60a5fa' : '#bfbfbf'}
        />
      </svg>
    </span>
  )

  const hasActiveFilters = Object.entries(filters).some(([_key, value]) => {
    return value !== '' && value !== null && value !== undefined
  })

  const handleSelectProperty = (propertyId: string, e?: React.MouseEvent) => {
    if (e) {
      e.stopPropagation()
    }
    setSelectedPropertyIds(prev => {
      const newSet = new Set(prev)
      if (newSet.has(propertyId)) {
        newSet.delete(propertyId)
      } else {
        newSet.add(propertyId)
      }
      return newSet
    })
  }

  const handleSelectAll = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.checked) {
      setSelectedPropertyIds(new Set(properties.map(p => p.id)))
    } else {
      setSelectedPropertyIds(new Set())
    }
  }

  const handleDeleteClick = () => {
    if (selectedPropertyIds.size === 0) return
    setShowDeleteModal(true)
  }

  const triggerDownload = (blob: Blob, filename: string) => {
    const url = window.URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    window.URL.revokeObjectURL(url)
  }

  const handleExport = async (format: 'csv' | 'xlsx') => {
    if (selectedPropertyIds.size === 0) return
    try {
      const res = await exportSelectedProperties(Array.from(selectedPropertyIds), format)
      const filename = `properties_export.${format}`
      triggerDownload(res, filename)
    } catch (error) {
      console.error('Export failed:', error)
      alert('Errore durante l\'esportazione')
    }
  }

  const handleDeleteConfirm = async () => {
    setIsDeleting(true)
    try {
      await deleteProperties(Array.from(selectedPropertyIds))
      setSelectedPropertyIds(new Set())
      setShowDeleteModal(false)
      if (onRefresh) {
        onRefresh()
      }
    } catch (error) {
      console.error('Failed to delete properties:', error)
      alert('Errore durante l\'eliminazione degli immobili')
    } finally {
      setIsDeleting(false)
    }
  }

  const handleShowMap = async (property: Property) => {
    // If property already has coordinates, show map immediately
    if (property.latitude && property.longitude) {
      setSelectedPropertyForMap(property)
      setShowMapModal(true)
      return
    }

    // Otherwise, geocode first
    if (!property.address || property.address === 'Indirizzo non specificato') {
      alert('L\'immobile non ha un indirizzo valido da geocodificare')
      return
    }

    setIsGeocoding(property.id)
    try {
      const result = await geocodeProperty(property.id)
      console.log('Geocoding result:', result)
      if (result.success) {
        // Reload property data to get updated coordinates
        const updatedProperty = await getProperty(property.id)
        setSelectedPropertyForMap(updatedProperty)
        setShowMapModal(true)
        if (onRefresh) {
          onRefresh()
        }
      } else {
        const errorMsg = result.message || 'Impossibile geocodificare l\'indirizzo. Il servizio di geocodifica potrebbe non essere disponibile o l\'indirizzo potrebbe non essere valido.'
        alert(errorMsg)
      }
    } catch (error: any) {
      console.error('Geocoding failed:', error)
      console.error('Error response:', error.response)
      let errorMessage = 'Errore durante la geocodifica. Riprova più tardi.'
      
      if (error.response?.status === 400) {
        errorMessage = error.response.data?.detail || 'L\'immobile non ha un indirizzo valido'
      } else if (error.response?.status === 500) {
        const detail = error.response.data?.detail || ''
        if (detail.includes('connection') || detail.includes('Connection')) {
          errorMessage = 'Impossibile connettersi al servizio di geocodifica. Verifica la connessione internet e riprova.'
        } else {
          errorMessage = detail || 'Errore del server durante la geocodifica. Riprova più tardi.'
        }
      } else if (error.response?.status === 401) {
        errorMessage = 'Sessione scaduta. Effettua il login e riprova.'
      } else if (error.message) {
        errorMessage = error.message
      }
      
      alert(errorMessage)
    } finally {
      setIsGeocoding(null)
    }
  }

  return (
    <div className="card overflow-hidden">
      {/* Quick Filters Bar */}
      <div className="p-3 sm:p-4 border-b border-dark-400">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 mb-3">
          <div className="flex flex-wrap items-center gap-2 sm:gap-3 min-w-0">
            <input
              type="text"
              placeholder="Codice..."
              value={filters.code || ''}
              onChange={(e) => handleFilterChange('code', e.target.value)}
              className="input text-sm w-32 sm:w-48 min-w-0"
            />
            <input
              type="text"
              placeholder="Proprietario..."
              value={filters.owner_name || ''}
              onChange={(e) => handleFilterChange('owner_name', e.target.value)}
              className="input text-sm w-32 sm:w-48 min-w-0"
            />
            <input
              type="text"
              placeholder="Zona..."
              value={filters.locality || ''}
              onChange={(e) => handleFilterChange('locality', e.target.value)}
              className="input text-sm w-32 sm:w-48 min-w-0"
            />
            <select
              value={filters.status || ''}
              onChange={(e) => handleFilterChange('status', e.target.value)}
              className="input text-sm w-28 sm:w-40 min-w-0"
            >
              <option value="" className="bg-dark-400">Tutti gli stati</option>
              <option value="active" className="bg-dark-400">Attivo</option>
              <option value="visitabile" className="bg-dark-400">Visitabile</option>
              <option value="attesa" className="bg-dark-400">Attesa</option>
              <option value="venduto" className="bg-dark-400">Venduto</option>
              <option value="affittato" className="bg-dark-400">Affittato</option>
              <option value="inactive" className="bg-dark-400">Inattivo</option>
            </select>
            <label className="flex items-center gap-2 px-3 py-2 text-gray-300 bg-dark-300 rounded-lg">
              <input
                type="checkbox"
                checked={filters.status === 'active'}
                onChange={(e) => {
                  if (e.target.checked) {
                    handleFilterChange('status', 'active')
                  } else if (filters.status === 'active') {
                    handleFilterChange('status', '')
                  }
                }}
                className="rounded bg-dark-400 border-dark-500 text-primary-500 focus:ring-primary-500"
              />
              <span className="text-sm">Solo attivi</span>
            </label>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {hasActiveFilters && (
              <button
                onClick={clearFilters}
                className="px-3 py-2 text-sm text-gray-400 hover:text-white transition-colors flex items-center gap-1"
              >
                <XMarkIcon className="w-4 h-4" />
                <span>Pulisci</span>
              </button>
            )}
            <button
              onClick={() => setShowAdvancedFilters(!showAdvancedFilters)}
              className="px-3 py-2 text-sm bg-dark-300 hover:bg-dark-400 text-white rounded-lg transition-colors flex items-center gap-2"
            >
              <FunnelIcon className="w-4 h-4" />
              <span>Filtri avanzati</span>
              {showAdvancedFilters ? (
                <ChevronUpIcon className="w-4 h-4" />
              ) : (
                <ChevronDownIcon className="w-4 h-4" />
              )}
            </button>
            {selectedPropertyIds.size > 0 && (
              <button
                onClick={handleDeleteClick}
                disabled={isDeleting}
                className="px-4 py-2 bg-red-500 hover:bg-red-600 text-white rounded-lg flex items-center gap-2 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                <TrashIcon className="w-5 h-5" />
                <span>Elimina ({selectedPropertyIds.size})</span>
              </button>
            )}
            {selectedPropertyIds.size > 0 && (
              <div className="flex items-center gap-2">
                <button
                  onClick={() => handleExport('csv')}
                  className="px-4 py-2 bg-dark-300 hover:bg-dark-400 text-white rounded-lg"
                >
                  Esporta CSV
                </button>
                <button
                  onClick={() => handleExport('xlsx')}
                  className="px-4 py-2 bg-dark-300 hover:bg-dark-400 text-white rounded-lg"
                >
                  Esporta XLSX
                </button>
              </div>
            )}
          </div>
        </div>

        {/* Advanced Filters Panel */}
        {showAdvancedFilters && (
          <div className="mt-4 p-4 bg-dark-300 rounded-lg border border-dark-400 space-y-4">
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {/* TIPOLOGIA */}
              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Tipologia</label>
                <div className="flex gap-3">
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="radio"
                      name="type"
                      value="vendita"
                      checked={filters.type === 'vendita'}
                      onChange={(e) => handleFilterChange('type', e.target.value)}
                      className="text-primary-500 focus:ring-primary-500"
                    />
                    <span className="text-sm text-gray-300">Vendita</span>
                  </label>
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="radio"
                      name="type"
                      value="affitto"
                      checked={filters.type === 'affitto'}
                      onChange={(e) => handleFilterChange('type', e.target.value)}
                      className="text-primary-500 focus:ring-primary-500"
                    />
                    <span className="text-sm text-gray-300">Affitto</span>
                  </label>
                </div>
              </div>

              {/* PROPRIETARIO */}
              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Nominativo Proprietario</label>
                <input
                  type="text"
                  value={filters.owner_name || ''}
                  onChange={(e) => handleFilterChange('owner_name', e.target.value)}
                  className="input w-full"
                  placeholder="Nome proprietario..."
                />
              </div>

              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Telefono Proprietario</label>
                <input
                  type="text"
                  value={filters.owner_phone || ''}
                  onChange={(e) => handleFilterChange('owner_phone', e.target.value)}
                  className="input w-full"
                  placeholder="Telefono..."
                />
              </div>

              {/* IMMOBILE */}
              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Città</label>
                <input
                  type="text"
                  value={filters.city || ''}
                  onChange={(e) => handleFilterChange('city', e.target.value)}
                  className="input w-full"
                  placeholder="Città..."
                />
              </div>

              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Località</label>
                <input
                  type="text"
                  value={filters.locality || ''}
                  onChange={(e) => handleFilterChange('locality', e.target.value)}
                  className="input w-full"
                  placeholder="Località..."
                />
              </div>

              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Via</label>
                <input
                  type="text"
                  value={filters.street || ''}
                  onChange={(e) => handleFilterChange('street', e.target.value)}
                  className="input w-full"
                  placeholder="Via..."
                />
              </div>

              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Tipo Immobile</label>
                <select
                  value={filters.property_type || ''}
                  onChange={(e) => handleFilterChange('property_type', e.target.value)}
                  className="input w-full"
                >
                  <option value="" className="bg-dark-400">Tutti i tipi</option>
                  <option value="appartamento" className="bg-dark-400">Appartamento</option>
                  <option value="casa_indipendente" className="bg-dark-400">Casa Indipendente</option>
                  <option value="villa" className="bg-dark-400">Villa</option>
                  <option value="rustico" className="bg-dark-400">Rustico</option>
                  <option value="ufficio" className="bg-dark-400">Ufficio</option>
                  <option value="negozio" className="bg-dark-400">Negozio</option>
                </select>
              </div>

              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Stanze</label>
                <input
                  type="number"
                  value={filters.rooms || ''}
                  onChange={(e) => handleFilterChange('rooms', e.target.value)}
                  className="input w-full"
                  placeholder="Numero stanze..."
                  min="0"
                />
              </div>

              {/* PREZZO */}
              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Prezzo Min (€)</label>
                <input
                  type="number"
                  value={filters.price_min || ''}
                  onChange={(e) => handleFilterChange('price_min', e.target.value)}
                  className="input w-full"
                  placeholder="Min..."
                  min="0"
                />
              </div>

              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Prezzo Max (€)</label>
                <input
                  type="number"
                  value={filters.price_max || ''}
                  onChange={(e) => handleFilterChange('price_max', e.target.value)}
                  className="input w-full"
                  placeholder="Max..."
                  min="0"
                />
              </div>

              {/* STATO */}
              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Stato</label>
                <div className="flex gap-3">
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="radio"
                      name="status_filter"
                      value="active"
                      checked={filters.status_filter === 'active' || (!filters.status_filter && filters.status === 'active')}
                      onChange={(e) => handleFilterChange('status_filter', e.target.value)}
                      className="text-primary-500 focus:ring-primary-500"
                    />
                    <span className="text-sm text-gray-300">Attivo</span>
                  </label>
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="radio"
                      name="status_filter"
                      value="not_closed"
                      checked={filters.status_filter === 'not_closed'}
                      onChange={(e) => handleFilterChange('status_filter', e.target.value)}
                      className="text-primary-500 focus:ring-primary-500"
                    />
                    <span className="text-sm text-gray-300">Non chiusi</span>
                  </label>
                </div>
              </div>
            </div>
          </div>
        )}
      </div>
      
      {!showFiltersOnly && (
      <>
        {isInitialLoad ? (
          <div className="flex flex-col items-center justify-center py-16 gap-3">
            <svg className="animate-spin h-8 w-8 text-primary-500" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" aria-label="Caricamento">
              <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
              <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
            </svg>
            <span className="text-sm text-gray-400">Caricamento immobili...</span>
          </div>
        ) : (
        <>
      <div className="overflow-x-auto">
      <table className="w-full table-fixed min-w-[800px]">
        <colgroup>
          <col style={{ width: '3.5rem' }} />
          <col style={{ width: '14%' }} />
          <col style={{ width: '20%' }} />
          <col style={{ width: '30%' }} />
          <col style={{ width: '14%' }} />
          <col style={{ width: '12%' }} />
          <col style={{ width: '6.5%' }} />
        </colgroup>
        <thead className="bg-dark-300">
          <tr>
            <th className="px-4 py-2 text-left">
              <input
                type="checkbox"
                checked={properties.length > 0 && selectedPropertyIds.size === properties.length}
                onChange={handleSelectAll}
                onMouseDown={(e) => e.stopPropagation()}
                onClick={(e) => e.stopPropagation()}
                className="w-4 h-4 rounded border-dark-600 bg-dark-700 text-primary-500 focus:ring-primary-500 focus:ring-2 cursor-pointer accent-primary-500"
              />
            </th>
            <th className="px-4 py-2 text-left text-[11px] font-medium text-gray-400 uppercase">Codice</th>
            <th className="px-4 py-2 text-left text-[11px] font-medium text-gray-400 uppercase">Proprietario</th>
            <th className="px-4 py-2 text-left text-[11px] font-medium text-gray-400 uppercase">Indirizzo</th>
            <th className="px-4 py-2 text-left text-[11px] font-medium text-gray-400 uppercase">Zona</th>
            <th className="px-4 py-2 text-left text-[11px] font-medium text-gray-400 uppercase">Stato</th>
            <th className="px-4 py-2 text-left text-[11px] font-medium text-gray-400 uppercase">
              <div className="flex items-center gap-1 cursor-pointer group" onClick={handleMapFilter}>
                <span className="leading-none">Mappa</span>
                <span className="ml-1 flex items-center" style={{ verticalAlign: 'baseline' }}>
                  <SorterIcon sortOrder={mapFilterOrder === 'with' ? 'asc' : mapFilterOrder === 'without' ? 'desc' : null} />
                </span>
              </div>
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-dark-400">
          {properties.length === 0 ? (
            <tr>
              <td colSpan={7} className="px-4 py-6 text-center text-gray-400">
                Nessun immobile trovato
              </td>
            </tr>
          ) : (
            properties
              .filter((property) => {
                // Filter by coordinates based on mapFilterOrder
                if (mapFilterOrder === 'with') {
                  return !!(property.latitude && property.longitude)
                }
                if (mapFilterOrder === 'without') {
                  return !(property.latitude && property.longitude)
                }
                return true
              })
              .map((property) => (
              <tr
                key={property.id}
                className={`hover:bg-dark-300 transition-colors ${
                  selectedPropertyIds.has(property.id) ? 'bg-primary-500/10' : ''
                }`}
              >
                <td className="px-4 py-2 whitespace-nowrap">
                  <input
                    type="checkbox"
                    checked={selectedPropertyIds.has(property.id)}
                    onMouseDown={(e) => e.stopPropagation()}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => {
                      e.stopPropagation()
                      handleSelectProperty(property.id)
                    }}
                    className="w-4 h-4 rounded border-dark-600 bg-dark-700 text-primary-500 focus:ring-primary-500 focus:ring-2 cursor-pointer accent-primary-500"
                  />
                </td>
                <td 
                  className="px-4 py-2 text-sm font-medium text-white cursor-pointer truncate"
                  onClick={() => onSelectProperty(property.id)}
                >
                  {property.code}
                </td>
                <td 
                  className="px-4 py-2 text-sm text-gray-400 cursor-pointer truncate"
                  onClick={() => onSelectProperty(property.id)}
                >
                  {property.owner}
                </td>
                <td 
                  className="px-4 py-2 text-sm text-gray-400 cursor-pointer truncate"
                  onClick={() => onSelectProperty(property.id)}
                >
                  {property.address}
                </td>
                <td 
                  className="px-4 py-2 text-sm text-gray-400 cursor-pointer truncate"
                  onClick={() => onSelectProperty(property.id)}
                >
                  {property.zone}
                </td>
                <td 
                  className="px-4 py-2 cursor-pointer"
                  onClick={() => onSelectProperty(property.id)}
                >
                  <span className={`px-2 py-1 text-xs rounded-full font-medium ${
                    property.status === 'active' || property.status === 'attivo' 
                      ? 'bg-green-500/20 text-green-400'
                      : property.status === 'visitabile'
                      ? 'bg-blue-500/20 text-blue-400'
                      : property.status === 'attesa'
                      ? 'bg-yellow-500/20 text-yellow-400'
                      : property.status === 'venduto'
                      ? 'bg-purple-500/20 text-purple-400'
                      : property.status === 'affittato'
                      ? 'bg-cyan-500/20 text-cyan-400'
                      : property.status === 'inactive' || property.status === 'inattivo'
                      ? 'bg-gray-500/20 text-gray-400'
                      : 'bg-gray-500/20 text-gray-400'
                  }`}>
                    {property.status || 'active'}
                  </span>
                </td>
                <td className="px-4 py-2 whitespace-nowrap">
                  {property.latitude && property.longitude ? (
                    <button 
                      onClick={(e) => {
                        e.stopPropagation()
                        handleShowMap(property)
                      }}
                      className="w-7 h-7 rounded-full bg-primary-500/20 text-primary-400 hover:bg-primary-500/30 flex items-center justify-center transition-colors"
                      title="Visualizza mappa"
                    >
                      <MapPinIcon className="w-4 h-4" />
                    </button>
                  ) : (
                    <button 
                      onClick={(e) => {
                        e.stopPropagation()
                        handleShowMap(property)
                      }}
                      disabled={isGeocoding === property.id}
                      className="w-7 h-7 rounded-full bg-gray-500/20 text-gray-400 hover:bg-gray-500/30 flex items-center justify-center transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                      title="Geocodifica e visualizza mappa. Inserisci manualmente un indirizzo corretto e geocodifica per mostrarlo sulla mappa."
                    >
                      {isGeocoding === property.id ? (
                        <span className="text-xs">...</span>
                      ) : (
                        <MapPinIcon className="w-4 h-4" />
                      )}
                    </button>
                  )}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
      </div>
      {onLoadMore && (
        <>
          <div ref={loadMoreSentinelRef} className="h-1 flex-shrink-0" aria-hidden />
          {isLoadingMore && (
            <div className="flex items-center justify-center py-6 gap-2">
              <svg className="animate-spin h-5 w-5 text-primary-500" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" aria-label="Caricamento">
                <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
              </svg>
              <span className="text-sm text-gray-400">Caricamento altri immobili...</span>
            </div>
          )}
        </>
      )}
        </>
        )}
      </>
      )}

      {/* Delete Confirmation Modal */}
      {showDeleteModal && (
        <div className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50 p-4">
          <div className="bg-dark-200 border border-dark-400 rounded-lg p-6 max-w-md w-full">
            <div className="flex items-center gap-4 mb-4">
              <div className="flex-shrink-0 w-12 h-12 bg-red-500/20 rounded-full flex items-center justify-center">
                <ExclamationTriangleIcon className="w-6 h-6 text-red-400" />
              </div>
              <div>
                <h3 className="text-lg font-semibold text-white">Conferma eliminazione</h3>
                <p className="text-sm text-gray-400 mt-1">
                  Sei sicuro di voler eliminare {selectedPropertyIds.size} immobile/i?
                </p>
              </div>
            </div>
            <p className="text-sm text-gray-300 mb-6">
              Questa azione non può essere annullata.
            </p>
            <div className="flex gap-3 justify-end">
              <button
                onClick={() => setShowDeleteModal(false)}
                disabled={isDeleting}
                className="px-4 py-2 bg-dark-400 hover:bg-dark-500 text-white rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                Annulla
              </button>
              <button
                onClick={handleDeleteConfirm}
                disabled={isDeleting}
                className="px-4 py-2 bg-red-500 hover:bg-red-600 text-white rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
              >
                {isDeleting ? (
                  <span>Eliminazione...</span>
                ) : (
                  <>
                    <TrashIcon className="w-5 h-5" />
                    <span>Elimina</span>
                  </>
                )}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Map Modal */}
      {showMapModal && selectedPropertyForMap && (
        <PropertyMapModal
          isOpen={showMapModal}
          onClose={() => {
            setShowMapModal(false)
            setSelectedPropertyForMap(null)
          }}
          property={selectedPropertyForMap}
        />
      )}
    </div>
  )
}



