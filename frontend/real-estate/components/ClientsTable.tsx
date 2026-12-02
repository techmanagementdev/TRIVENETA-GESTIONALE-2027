'use client'

import { useState, useRef, useEffect } from 'react'
import { deleteClients, geocodeClient, getClient, exportSelectedClients } from '@/lib/api'
import { TrashIcon, ExclamationTriangleIcon, ChevronDownIcon, ChevronUpIcon, FunnelIcon, XMarkIcon, MapPinIcon } from '@heroicons/react/24/outline'
import ClientDetail from './ClientDetail'
import ClientMapModal from './ClientMapModal'
import AlertModal from './AlertModal'

interface Client {
  id: string
  first_name?: string
  last_name?: string
  phone?: string
  email?: string
  area_of_interest?: string
  budget?: number
  status?: string
  latitude?: number
  longitude?: number
}

interface ClientsTableProps {
  clients: Client[]
  filters: {
    search: string
    area_of_interest: string
    status: string
    phone?: string
    budget_min?: number | string
    budget_max?: number | string
    has_coordinates?: boolean
    transaction_type?: string
  }
  onFilterChange: (filters: any) => void
  onRefresh: () => void
  showTableOnly?: boolean
  showFiltersOnly?: boolean
  onLoadMore?: () => void
  hasMore?: boolean
  isLoadingMore?: boolean
  isInitialLoad?: boolean
}

export default function ClientsTable({
  clients,
  filters,
  onFilterChange,
  onRefresh,
  showTableOnly = false,
  showFiltersOnly = false,
  onLoadMore,
  hasMore = false,
  isLoadingMore = false,
  isInitialLoad = false
}: ClientsTableProps) {
  const [selectedClientIds, setSelectedClientIds] = useState<Set<string>>(new Set())
  const [isDeleting, setIsDeleting] = useState(false)
  const [showDeleteModal, setShowDeleteModal] = useState(false)
  const [showAdvancedFilters, setShowAdvancedFilters] = useState(false)
  const [selectedClientId, setSelectedClientId] = useState<string | null>(null)
  const [showMapModal, setShowMapModal] = useState(false)
  const [selectedClientForMap, setSelectedClientForMap] = useState<Client | null>(null)
  const [isGeocoding, setIsGeocoding] = useState<string | null>(null)
  const [budgetSortOrder, setBudgetSortOrder] = useState<'asc' | 'desc' | null>(null)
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

  const [alertModal, setAlertModal] = useState<{ isOpen: boolean; title: string; message: string; variant: 'success' | 'error' | 'warning' | 'info' }>({
    isOpen: false,
    title: '',
    message: '',
    variant: 'info'
  })

  const handleFilterChange = (key: string, value: any) => {
    onFilterChange({ ...filters, [key]: value })
  }

  const clearFilters = () => {
    onFilterChange({
      search: '',
      area_of_interest: '',
      status: '',
      budget_min: '',
      budget_max: '',
      phone: '',
      has_coordinates: undefined,
      transaction_type: ''
    })
    setBudgetSortOrder(null)
  }

  const handleBudgetSort = () => {
    if (budgetSortOrder === null) {
      setBudgetSortOrder('asc')
    } else if (budgetSortOrder === 'asc') {
      setBudgetSortOrder('desc')
    } else {
      setBudgetSortOrder(null)
    }
  }

  const handleMapFilter = () => {
    const next = mapFilterOrder === null ? 'with' : mapFilterOrder === 'with' ? 'without' : null
    const hasCoord = next === 'with' ? true : next === 'without' ? false : undefined
    onFilterChange({ ...filters, has_coordinates: hasCoord })
  }

  const hasActiveFilters = Object.entries(filters).some(([key, value]) => {
    return value !== '' && value !== null && value !== undefined
  })
  const formatPrice = (price?: number) => {
    if (!price) return '-'
    return new Intl.NumberFormat('it-IT', {
      style: 'currency',
      currency: 'EUR',
      minimumFractionDigits: 0
    }).format(price)
  }

  const formatName = (client: Client) => {
    const parts = [client.first_name, client.last_name].filter(Boolean)
    return parts.length > 0 ? parts.join(' ') : 'N/A'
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

  const handleSelectClient = (clientId: string) => {
    setSelectedClientIds(prev => {
      const newSet = new Set(prev)
      if (newSet.has(clientId)) {
        newSet.delete(clientId)
      } else {
        newSet.add(clientId)
      }
      return newSet
    })
  }

  const handleSelectAll = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.checked) {
      setSelectedClientIds(new Set(clients.map(c => c.id)))
    } else {
      setSelectedClientIds(new Set())
    }
  }

  const handleDeleteClick = () => {
    if (selectedClientIds.size === 0) return
    setShowDeleteModal(true)
  }

  const handleDeleteConfirm = async () => {
    setIsDeleting(true)
    try {
      await deleteClients(Array.from(selectedClientIds))
      setSelectedClientIds(new Set())
      setShowDeleteModal(false)
      onRefresh()
    } catch (error) {
      console.error('Failed to delete clients:', error)
      setAlertModal({
        isOpen: true,
        title: 'Errore',
        message: 'Errore durante l\'eliminazione dei clienti',
        variant: 'error'
      })
    } finally {
      setIsDeleting(false)
    }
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
    if (selectedClientIds.size === 0) return
    try {
      const res = await exportSelectedClients(Array.from(selectedClientIds), format)
      const filename = `clients_export.${format}`
      triggerDownload(res, filename)
    } catch (error) {
      console.error('Export failed:', error)
      setAlertModal({ isOpen: true, title: 'Errore', message: 'Errore durante l\'esportazione', variant: 'error' })
    }
  }

  const handleShowMap = async (client: Client) => {
    // If client already has coordinates, show map immediately
    if (client.latitude && client.longitude) {
      setSelectedClientForMap(client)
      setShowMapModal(true)
      return
    }

    // Otherwise, geocode first
    if (!client.area_of_interest || !client.area_of_interest.trim()) {
      setAlertModal({
        isOpen: true,
        title: 'Attenzione',
        message: 'Il cliente non ha una zona di interesse valida da geocodificare',
        variant: 'warning'
      })
      return
    }

    setIsGeocoding(client.id)
    try {
      const result = await geocodeClient(client.id)
      console.log('Geocoding result:', result)
      if (result.success) {
        // Reload client data to get updated coordinates
        const updatedClient = await getClient(client.id)
        setSelectedClientForMap(updatedClient)
        setShowMapModal(true)
        if (onRefresh) {
          onRefresh()
        }
      } else {
        const errorMsg = result.message || 'Impossibile geocodificare la zona di interesse. Il servizio di geocodifica potrebbe non essere disponibile o la zona potrebbe non essere valida.'
        setAlertModal({
          isOpen: true,
          title: 'Errore',
          message: errorMsg,
          variant: 'error'
        })
      }
    } catch (error: any) {
      console.error('Geocoding failed:', error)
      const errorMsg = error.response?.data?.detail || error.message || 'Errore durante la geocodifica. Riprova più tardi.'
      setAlertModal({
        isOpen: true,
        title: 'Errore',
        message: errorMsg,
        variant: 'error'
      })
    } finally {
      setIsGeocoding(null)
    }
  }

  return (
    <div className="card overflow-hidden">
      <div className="p-3 sm:p-4 border-b border-dark-400">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 mb-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3 sm:gap-4 flex-1 min-w-0 w-full">
            <div>
              <input
                type="text"
                placeholder="Cerca per nome..."
                value={filters.search || ''}
                onChange={(e) => handleFilterChange('search', e.target.value)}
                className="input w-full"
              />
            </div>
            <div>
              <input
                type="text"
                placeholder="Zona di interesse..."
                value={filters.area_of_interest || ''}
                onChange={(e) => handleFilterChange('area_of_interest', e.target.value)}
                className="input w-full"
              />
            </div>
            <div>
              <select
                value={filters.status || ''}
                onChange={(e) => handleFilterChange('status', e.target.value)}
                className="input w-full"
              >
                <option value="" className="bg-dark-400">Tutti gli stati</option>
                <option value="active" className="bg-dark-400">Attivo</option>
                <option value="inactive" className="bg-dark-400">Inattivo</option>
                <option value="presentazione" className="bg-dark-400">Presentazione</option>
                <option value="visite" className="bg-dark-400">Visite</option>
                <option value="ok_cliente" className="bg-dark-400">Ok del Cliente</option>
              </select>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2 sm:ml-4">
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
            {selectedClientIds.size > 0 && (
              <button
                onClick={handleDeleteClick}
                disabled={isDeleting}
                className="px-4 py-2 bg-red-500 hover:bg-red-600 text-white rounded-lg flex items-center gap-2 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                <TrashIcon className="w-5 h-5" />
                <span>Elimina ({selectedClientIds.size})</span>
              </button>
            )}
            {selectedClientIds.size > 0 && (
              <div className="flex items-center gap-2">
                <button onClick={() => handleExport('csv')} className="px-4 py-2 bg-dark-300 hover:bg-dark-400 text-white rounded-lg">Esporta CSV</button>
                <button onClick={() => handleExport('xlsx')} className="px-4 py-2 bg-dark-300 hover:bg-dark-400 text-white rounded-lg">Esporta XLSX</button>
              </div>
            )}
          </div>
        </div>

        {/* Advanced Filters Panel */}
        {showAdvancedFilters && (
          <div className="mt-4 p-4 bg-dark-300 rounded-lg border border-dark-400">
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Telefono</label>
                <input
                  type="text"
                  value={filters.phone || ''}
                  onChange={(e) => handleFilterChange('phone', e.target.value)}
                  className="input w-full"
                  placeholder="Telefono..."
                />
              </div>

              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Budget Min (€)</label>
                <input
                  type="number"
                  value={filters.budget_min || ''}
                  onChange={(e) => handleFilterChange('budget_min', e.target.value)}
                  className="input w-full"
                  placeholder="Min..."
                  min="0"
                />
              </div>

              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Budget Max (€)</label>
                <input
                  type="number"
                  value={filters.budget_max || ''}
                  onChange={(e) => handleFilterChange('budget_max', e.target.value)}
                  className="input w-full"
                  placeholder="Max..."
                  min="0"
                />
              </div>

              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Stato Avanzato</label>
                <select
                  value={filters.status || ''}
                  onChange={(e) => handleFilterChange('status', e.target.value)}
                  className="input w-full"
                >
                  <option value="" className="bg-dark-400">Tutti gli stati</option>
                  <option value="active" className="bg-dark-400">Attivo</option>
                  <option value="inactive" className="bg-dark-400">Inattivo</option>
                  <option value="presentazione" className="bg-dark-400">Presentazione</option>
                  <option value="visite" className="bg-dark-400">Visite</option>
                  <option value="ok_cliente" className="bg-dark-400">Ok del Cliente</option>
                </select>
              </div>
              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Operazione</label>
                <select
                  value={filters.transaction_type || ''}
                  onChange={(e) => handleFilterChange('transaction_type', e.target.value)}
                  className="input w-full"
                >
                  <option value="" className="bg-dark-400">Tutte le operazioni</option>
                  <option value="buy" className="bg-dark-400">Acquisto</option>
                  <option value="rent" className="bg-dark-400">Affitto</option>
                </select>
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
            <span className="text-sm text-gray-400">Caricamento clienti...</span>
          </div>
        ) : (
        <>
        <div className="overflow-x-auto">
        <table className="w-full table-fixed min-w-[700px]">
          <colgroup>
            <col style={{ width: '5.5rem' }} />
            <col style={{ width: '30%' }} />
            <col style={{ width: '18%' }} />
            <col style={{ width: '28%' }} />
            <col style={{ width: '14%' }} />
            <col style={{ width: '7.5%' }} />
          </colgroup>
          <thead className="bg-dark-300">
            <tr>
              <th className="px-4 py-2 text-left whitespace-nowrap">
                <label className="inline-flex items-center gap-1.5 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={clients.length > 0 && selectedClientIds.size === clients.length}
                    onChange={handleSelectAll}
                    onClick={(e) => e.stopPropagation()}
                  />
                  <span className="text-xs text-gray-400">Tutti</span>
                </label>
              </th>
              <th className="px-4 py-2 text-left text-[11px] font-medium text-gray-400 uppercase tracking-wider">
                Nome
              </th>
              <th className="px-4 py-2 text-left text-[11px] font-medium text-gray-400 uppercase tracking-wider">
                Telefono
              </th>
              <th className="px-4 py-2 text-left text-[11px] font-medium text-gray-400 uppercase tracking-wider">
                Zona di Interesse
              </th>
              <th className="px-4 py-2 text-left text-[11px] font-medium text-gray-400 uppercase tracking-wider">
                <div className="flex items-center gap-1 cursor-pointer group" onClick={handleBudgetSort}>
                  <span className="leading-none">Budget</span>
                  <span className="ml-1 flex items-center" style={{ verticalAlign: 'baseline' }}>
                    <SorterIcon sortOrder={budgetSortOrder} />
                  </span>
                </div>
              </th>
              <th className="px-4 py-2 text-left text-[11px] font-medium text-gray-400 uppercase tracking-wider">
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
            {clients.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-4 py-6 text-center text-gray-400">
                  Nessun cliente trovato
                </td>
              </tr>
            ) : (
              [...clients]
                .filter((client) => {
                  // Filter by coordinates based on mapFilterOrder
                  if (mapFilterOrder === 'with') {
                    return !!(client.latitude && client.longitude)
                  }
                  if (mapFilterOrder === 'without') {
                    return !(client.latitude && client.longitude)
                  }
                  return true
                })
                .sort((a, b) => {
                  // Sort by budget if sort order is set
                  if (budgetSortOrder === 'asc') {
                    const budgetA = a.budget || 0
                    const budgetB = b.budget || 0
                    return budgetA - budgetB
                  }
                  if (budgetSortOrder === 'desc') {
                    const budgetA = a.budget || 0
                    const budgetB = b.budget || 0
                    return budgetB - budgetA
                  }
                  return 0
                })
                .map((client) => (
                <tr 
                  key={client.id} 
                  onClick={() => setSelectedClientId(client.id)}
                  className={`hover:bg-dark-300 transition-colors cursor-pointer ${
                    selectedClientIds.has(client.id) ? 'bg-primary-500/10' : ''
                  }`}
                >
                  <td className="px-4 py-2 whitespace-nowrap">
                    <input
                      type="checkbox"
                      checked={selectedClientIds.has(client.id)}
                      onMouseDown={(e) => e.stopPropagation()}
                      onClick={(e) => e.stopPropagation()}
                      onChange={(e) => {
                        e.stopPropagation()
                        handleSelectClient(client.id)
                      }}
                    />
                  </td>
                  <td className="px-4 py-2">
                    <div className="text-sm font-medium text-white truncate">
                      {formatName(client)}
                    </div>
                  </td>
                  <td className="px-4 py-2">
                    <div className="text-sm text-gray-400 truncate">{client.phone || '-'}</div>
                  </td>
                  <td className="px-4 py-2">
                    <div className="text-sm text-gray-400 truncate">
                      {client.area_of_interest || '-'}
                    </div>
                  </td>
                  <td className="px-4 py-2">
                    <div className="text-sm text-white truncate">
                      {formatPrice(client.budget)}
                    </div>
                  </td>
                  <td className="px-4 py-2 whitespace-nowrap">
                    {client.latitude && client.longitude ? (
                      <button 
                        onClick={async (e) => {
                          e.stopPropagation()
                          if (e.altKey) {
                            // Re-geocode on Alt-click to fix ambiguous locations
                            setIsGeocoding(client.id)
                            try {
                              const result = await geocodeClient(client.id)
                              if (result?.success) {
                                const updated = await getClient(client.id)
                                setSelectedClientForMap(updated)
                                setShowMapModal(true)
                                onRefresh()
                              }
                            } catch (err) {
                              console.error('Re-geocode failed:', err)
                            } finally {
                              setIsGeocoding(null)
                            }
                          } else {
                            handleShowMap(client)
                          }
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
                          handleShowMap(client)
                        }}
                        disabled={isGeocoding === client.id}
                        className="w-7 h-7 rounded-full bg-gray-500/20 text-gray-400 hover:bg-gray-500/30 flex items-center justify-center transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                        title="Geocodifica e visualizza mappa. Inserisci manualmente una zona corretta e geocodifica per mostrarla sulla mappa."
                      >
                        {isGeocoding === client.id ? (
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
              <span className="text-sm text-gray-400">Caricamento altri clienti...</span>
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
                  Sei sicuro di voler eliminare {selectedClientIds.size} cliente/i?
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

      {/* Client Detail Modal */}
      {selectedClientId && (
        <ClientDetail
          clientId={selectedClientId}
          onClose={() => setSelectedClientId(null)}
          onUpdate={() => {
            setSelectedClientId(null)
            onRefresh()
          }}
        />
      )}

      {/* Map Modal */}
      {showMapModal && selectedClientForMap && (
        <ClientMapModal
          isOpen={showMapModal}
          onClose={() => {
            setShowMapModal(false)
            setSelectedClientForMap(null)
          }}
          client={selectedClientForMap}
        />
      )}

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
