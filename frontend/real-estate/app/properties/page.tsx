'use client'

import { useState, useEffect, useCallback } from 'react'
import Sidebar from '@/components/Sidebar'
import TopNav from '@/components/TopNav'
import PropertiesTable from '@/components/PropertiesTable'
import PropertyDetail from '@/components/PropertyDetail'
import PropertyImportModal from '@/components/PropertyImportModal'
import PropertyCreateModal from '@/components/PropertyCreateModal'
import UnifiedMap from '@/components/UnifiedMap'
import { useData } from '@/contexts/DataContext'
import AuthGuard from '@/components/AuthGuard'
import { getPropertiesPaginated } from '@/lib/api'

const PAGE_SIZE = 20

export default function PropertiesPage() {
  const { properties, refreshProperties, refreshAll } = useData()
  const [viewMode, setViewMode] = useState<'table' | 'map'>('table')
  const [selectedProperty, setSelectedProperty] = useState<string | null>(null)
  const [isImportModalOpen, setIsImportModalOpen] = useState(false)
  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false)
  const [showClientsOnMap, setShowClientsOnMap] = useState(true)
  const [filters, setFilters] = useState({
    code: '',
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
    type: '',
    is_active: undefined as boolean | undefined,
    has_coordinates: undefined as boolean | undefined
  })

  // Paginated state for table view
  const [tableProperties, setTableProperties] = useState<any[]>([])
  const [hasMore, setHasMore] = useState(true)
  const [isLoadingMore, setIsLoadingMore] = useState(false)
  const [isInitialLoad, setIsInitialLoad] = useState(true)

  const loadPage = useCallback(async (skip: number, append: boolean, currentFilters: typeof filters) => {
    setIsLoadingMore(true)
    try {
      const data = await getPropertiesPaginated(currentFilters, skip, PAGE_SIZE)
      const items = Array.isArray(data) ? data : []
      setTableProperties(prev => append ? [...prev, ...items] : items)
      setHasMore(items.length === PAGE_SIZE)
    } catch (err) {
      console.error('Failed to load properties:', err)
      setHasMore(false)
    } finally {
      setIsLoadingMore(false)
      setIsInitialLoad(false)
    }
  }, [])

  const loadMore = useCallback(() => {
    if (isLoadingMore || !hasMore) return
    loadPage(tableProperties.length, true, filters)
  }, [isLoadingMore, hasMore, tableProperties.length, loadPage, filters])

  const handlePropertiesChanged = useCallback(() => {
    refreshAll()
    if (viewMode === 'table') {
      setTableProperties([])
      setHasMore(true)
      setIsInitialLoad(true)
      loadPage(0, false, filters)
    }
  }, [viewMode, filters, refreshAll, loadPage])

  // Initial load and filter change - reset and load first page
  useEffect(() => {
    if (viewMode !== 'table') return
    setTableProperties([])
    setHasMore(true)
    setIsInitialLoad(true)
    loadPage(0, false, filters)
  }, [viewMode, filters.code, filters.owner_name, filters.owner_phone, filters.city, filters.locality, filters.street, filters.property_type, filters.rooms, filters.price_min, filters.price_max, filters.status, filters.status_filter, filters.type, filters.is_active, filters.has_coordinates, loadPage])

  // Load all properties for map view when switching to map
  useEffect(() => {
    if (viewMode === 'map') {
      refreshProperties({ ...filters, limit: 10000 })
    }
  }, [viewMode, filters.code, filters.owner_name, filters.owner_phone, filters.city, filters.locality, filters.street, filters.property_type, filters.rooms, filters.price_min, filters.price_max, filters.status, filters.status_filter, filters.type, filters.is_active, filters.has_coordinates, refreshProperties])

  // Client-side filter for map view (has_coordinates)
  const propertiesListForMap = properties.filter((p) => {
    if (filters.has_coordinates === true) return !!(p.latitude && p.longitude)
    if (filters.has_coordinates === false) return !(p.latitude && p.longitude)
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
            <div className="flex flex-wrap items-center gap-2 sm:gap-3">
              <h1 className="text-2xl sm:text-3xl font-bold text-white">IMMOBILI</h1>
              <div className="flex gap-1 sm:gap-2 bg-dark-300 rounded-lg p-1">
                <button
                  onClick={() => setViewMode('table')}
                  className={`px-3 sm:px-4 py-1.5 sm:py-2 rounded-md text-sm transition-colors ${
                    viewMode === 'table'
                      ? 'bg-primary-500 text-white'
                      : 'text-gray-400 hover:text-white'
                  }`}
                >
                  Tabella
                </button>
                <button
                  onClick={() => setViewMode('map')}
                  className={`px-3 sm:px-4 py-1.5 sm:py-2 rounded-md text-sm transition-colors ${
                    viewMode === 'map'
                      ? 'bg-primary-500 text-white'
                      : 'text-gray-400 hover:text-white'
                  }`}
                >
                  Mappa
                </button>
              </div>
            </div>
            <div className="flex flex-wrap gap-2 sm:gap-4">
              <button
                onClick={() => setIsImportModalOpen(true)}
                className="bg-primary-500 hover:bg-primary-600 text-white px-3 sm:px-4 py-1.5 sm:py-2 rounded-lg flex items-center gap-1.5 sm:gap-2 text-sm sm:text-base"
              >
                <svg className="w-4 h-4 sm:w-5 sm:h-5 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12" />
                </svg>
                <span>Importa csv/xlsx</span>
              </button>
              <button 
                onClick={() => setIsCreateModalOpen(true)}
                className="bg-primary-500 hover:bg-primary-600 text-white px-3 sm:px-4 py-1.5 sm:py-2 rounded-lg flex items-center gap-1.5 sm:gap-2 text-sm sm:text-base"
              >
                <span className="text-lg sm:text-xl">+</span>
                <span>Aggiungi</span>
              </button>
            </div>
          </div>
          
          {viewMode === 'table' ? (
            <PropertiesTable
              properties={tableProperties}
              filters={filters}
              onFilterChange={setFilters}
              onSelectProperty={setSelectedProperty}
              onRefresh={handlePropertiesChanged}
              onLoadMore={loadMore}
              hasMore={hasMore}
              isLoadingMore={isLoadingMore}
              isInitialLoad={isInitialLoad}
            />
          ) : (
            <div className="space-y-4">
              {/* Filters for map view */}
              <div className="bg-dark-200 rounded-lg p-4 border border-dark-400">
                <PropertiesTable
                  properties={[]}
                  filters={filters}
                  onFilterChange={setFilters}
                  onSelectProperty={() => {}}
                  onRefresh={() => refreshAll()}
                  showTableOnly={false}
                  showFiltersOnly={true}
                />
                <div className="mt-4 flex items-center gap-4">
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={showClientsOnMap}
                      onChange={(e) => setShowClientsOnMap(e.target.checked)}
                      className="w-4 h-4 rounded border-dark-600 bg-dark-700 text-primary-500 focus:ring-primary-500 focus:ring-2 cursor-pointer accent-primary-500"
                    />
                    <span className="text-sm text-gray-300">Mostra clienti sulla mappa</span>
                  </label>
                </div>
              </div>
              
              {/* Map */}
              <div className="min-h-[280px] sm:min-h-[500px] h-[calc(100vh-320px)] sm:h-[calc(100vh-400px)] rounded-lg border border-dark-400" style={{ position: 'relative' }}>
                <UnifiedMap 
                  filters={filters} 
                  showProperties={true} 
                  showClients={showClientsOnMap}
                />
              </div>
              
              {/* Table below map showing all filtered items */}
              <div className="bg-dark-200 rounded-lg border border-dark-400 mt-4">
                <div className="p-4 border-b border-dark-400">
                  <h3 className="text-lg font-semibold text-white">
                    Immobili filtrati ({propertiesListForMap.filter(p => p.latitude && p.longitude).length})
                  </h3>
                </div>
                <div className="p-4">
                  <PropertiesTable
                    properties={propertiesListForMap.filter(p => p.latitude && p.longitude)}
                    filters={filters}
                    onFilterChange={setFilters}
                    onSelectProperty={setSelectedProperty}
                    onRefresh={() => refreshAll()}
                    showTableOnly={true}
                  />
                </div>
              </div>
            </div>
          )}
          
          {selectedProperty && (
            <PropertyDetail
              propertyId={selectedProperty}
              onClose={() => setSelectedProperty(null)}
              onUpdate={handlePropertiesChanged}
            />
          )}
        </div>
      </main>
      
      {isImportModalOpen && (
        <PropertyImportModal
          isOpen={isImportModalOpen}
          onClose={() => {
            setIsImportModalOpen(false)
            handlePropertiesChanged()
          }}
        />
      )}
      <PropertyCreateModal
        isOpen={isCreateModalOpen}
        onClose={() => setIsCreateModalOpen(false)}
        onSuccess={handlePropertiesChanged}
      />
        </div>
      </div>
    </AuthGuard>
  )
}



