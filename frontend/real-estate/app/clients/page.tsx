'use client'

import { useState, useEffect, useCallback } from 'react'
import Sidebar from '@/components/Sidebar'
import TopNav from '@/components/TopNav'
import ClientsTable from '@/components/ClientsTable'
import ClientImportModal from '@/components/ClientImportModal'
import ClientCreateModal from '@/components/ClientCreateModal'
import UnifiedMap from '@/components/UnifiedMap'
import { useData } from '@/contexts/DataContext'
import AuthGuard from '@/components/AuthGuard'
import { getClientsPaginated } from '@/lib/api'

const PAGE_SIZE = 20

export default function ClientsPage() {
  const { clients, refreshClients, refreshAll } = useData()
  const [viewMode, setViewMode] = useState<'table' | 'map'>('table')
  const [isImportModalOpen, setIsImportModalOpen] = useState(false)
  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false)
  const [showPropertiesOnMap, setShowPropertiesOnMap] = useState(false)
  const [filters, setFilters] = useState({
    search: '',
    area_of_interest: '',
    status: '',
    phone: '',
    budget_min: '',
    budget_max: '',
    has_coordinates: undefined as boolean | undefined,
    transaction_type: ''
  })

  // Paginated state for table view
  const [tableClients, setTableClients] = useState<any[]>([])
  const [hasMore, setHasMore] = useState(true)
  const [isLoadingMore, setIsLoadingMore] = useState(false)
  const [isInitialLoad, setIsInitialLoad] = useState(true)

  const loadPage = useCallback(async (skip: number, append: boolean, currentFilters: typeof filters) => {
    setIsLoadingMore(true)
    try {
      const data = await getClientsPaginated(currentFilters, skip, PAGE_SIZE)
      const items = Array.isArray(data) ? data : []
      setTableClients(prev => append ? [...prev, ...items] : items)
      setHasMore(items.length === PAGE_SIZE)
    } catch (err) {
      console.error('Failed to load clients:', err)
      setHasMore(false)
    } finally {
      setIsLoadingMore(false)
      setIsInitialLoad(false)
    }
  }, [])

  const loadMore = useCallback(() => {
    if (isLoadingMore || !hasMore) return
    loadPage(tableClients.length, true, filters)
  }, [isLoadingMore, hasMore, tableClients.length, loadPage, filters])

  const handleClientsChanged = useCallback(() => {
    refreshAll()
    if (viewMode === 'table') {
      setTableClients([])
      setHasMore(true)
      setIsInitialLoad(true)
      loadPage(0, false, filters)
    }
  }, [viewMode, filters, refreshAll, loadPage])

  // Initial load and filter change - reset and load first page
  useEffect(() => {
    if (viewMode !== 'table') return
    setTableClients([])
    setHasMore(true)
    setIsInitialLoad(true)
    loadPage(0, false, filters)
  }, [viewMode, filters.search, filters.area_of_interest, filters.status, filters.phone, filters.budget_min, filters.budget_max, filters.has_coordinates, filters.transaction_type])

  // Load all clients for map view when switching to map (high limit to get full list)
  useEffect(() => {
    if (viewMode === 'map') {
      refreshClients({ ...filters, limit: 10000 })
    }
  }, [viewMode, filters.search, filters.area_of_interest, filters.status, filters.phone, filters.budget_min, filters.budget_max, filters.has_coordinates, filters.transaction_type, refreshClients])

  // Client-side filter for map view (has_coordinates)
  const clientsListForMap = clients.filter((client) => {
    if (filters.has_coordinates === true) return !!(client.latitude && client.longitude)
    if (filters.has_coordinates === false) return !(client.latitude && client.longitude)
    return true
  })

  return (
    <AuthGuard>
      <div className="flex h-screen bg-dark-50">
        <Sidebar />
        <div className="flex-1 flex flex-col overflow-hidden">
          <TopNav />
          <main className="flex-1 overflow-auto bg-dark-50">
          <div className="p-4 sm:p-6">
            <div className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-4 mb-6">
              <div>
                <div className="flex flex-wrap items-center gap-2 sm:gap-3">
                  <h1 className="text-2xl sm:text-3xl font-bold text-white">CLIENTI</h1>
                  <div className="flex gap-1 sm:gap-2 bg-dark-300 rounded-lg p-1">
                    <button
                      onClick={() => setViewMode('table')}
                      className={`px-2 sm:px-3 py-1.5 rounded-md text-sm transition-colors ${
                        viewMode === 'table'
                          ? 'bg-primary-500 text-white'
                          : 'text-gray-400 hover:text-white'
                      }`}
                    >
                      Tabella
                    </button>
                    <button
                      onClick={() => setViewMode('map')}
                      className={`px-2 sm:px-3 py-1.5 rounded-md text-sm transition-colors ${
                        viewMode === 'map'
                          ? 'bg-primary-500 text-white'
                          : 'text-gray-400 hover:text-white'
                      }`}
                    >
                      Mappa
                    </button>
                  </div>
                </div>
                <p className="text-sm text-gray-400 mt-1">Gestisci i tuoi clienti</p>
              </div>
              <div className="flex flex-wrap gap-2 sm:gap-4">
                <button
                  onClick={() => setIsImportModalOpen(true)}
                  className="bg-primary-500 hover:bg-primary-600 text-white px-2 sm:px-3 py-1.5 rounded-md text-sm flex items-center gap-1"
                >
                <svg className="w-4 h-4 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12" />
                </svg>
                <span>Importa csv/xlsx</span>
              </button>
                <button
                  onClick={() => setIsCreateModalOpen(true)}
                  className="bg-primary-500 hover:bg-primary-600 text-white px-2 sm:px-3 py-1.5 rounded-md text-sm flex items-center gap-1"
                >
                  <span className="text-base">+</span>
                  <span>Aggiungi Cliente</span>
                </button>
              </div>
            </div>
            
            {viewMode === 'table' ? (
              <ClientsTable
                clients={tableClients}
                filters={filters}
                onFilterChange={setFilters}
                onRefresh={handleClientsChanged}
                onLoadMore={loadMore}
                hasMore={hasMore}
                isLoadingMore={isLoadingMore}
                isInitialLoad={isInitialLoad}
              />
            ) : (
              <div className="space-y-4">
                {/* Filters for map view */}
                <div className="bg-dark-200 rounded-lg p-4 border border-dark-400">
                  <ClientsTable
                    clients={[]}
                    filters={filters}
                    onFilterChange={setFilters}
                    onRefresh={() => refreshAll()}
                    showTableOnly={false}
                    showFiltersOnly={true}
                  />
                  <div className="mt-4 flex items-center gap-4">
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={showPropertiesOnMap}
                        onChange={(e) => setShowPropertiesOnMap(e.target.checked)}
                        className="w-4 h-4 rounded border-dark-600 bg-dark-700 text-primary-500 focus:ring-primary-500 focus:ring-2 cursor-pointer accent-primary-500"
                      />
                      <span className="text-sm text-gray-300">Mostra immobili sulla mappa</span>
                    </label>
                  </div>
                </div>
                
                {/* Map */}
                <div className="min-h-[280px] sm:min-h-[500px] h-[calc(100vh-320px)] sm:h-[calc(100vh-400px)] rounded-lg border border-dark-400" style={{ position: 'relative' }}>
                  <UnifiedMap 
                    filters={filters} 
                    showProperties={showPropertiesOnMap} 
                    showClients={true}
                  />
                </div>
                
                {/* Table below map showing all filtered items */}
                <div className="bg-dark-200 rounded-lg border border-dark-400 mt-4">
                  <div className="p-4 border-b border-dark-400">
                    <h3 className="text-lg font-semibold text-white">
                      Clienti filtrati ({clientsListForMap.filter(c => c.latitude && c.longitude).length})
                    </h3>
                  </div>
                  <div className="p-4">
                    <ClientsTable
                      clients={clientsListForMap.filter(c => c.latitude && c.longitude)}
                      filters={filters}
                      onFilterChange={setFilters}
                      onRefresh={() => refreshAll()}
                      showTableOnly={true}
                    />
                  </div>
                </div>
              </div>
            )}
          </div>
          </main>
        </div>
        
        {isImportModalOpen && (
          <ClientImportModal
            isOpen={isImportModalOpen}
            onClose={() => {
              setIsImportModalOpen(false)
              handleClientsChanged()
            }}
          />
        )}
        <ClientCreateModal
          isOpen={isCreateModalOpen}
          onClose={() => setIsCreateModalOpen(false)}
          onSuccess={handleClientsChanged}
        />
      </div>
    </AuthGuard>
  )
}

