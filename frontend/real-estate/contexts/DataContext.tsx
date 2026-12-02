'use client'

import { createContext, useContext, useState, useEffect, ReactNode } from 'react'
import { getProperties, getClients } from '@/lib/api'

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

interface DataContextType {
  properties: Property[]
  clients: Client[]
  allProperties: Property[]
  allClients: Client[]
  isLoading: boolean
  refreshProperties: (filters?: any) => Promise<void>
  refreshClients: (filters?: any) => Promise<void>
  refreshAll: () => Promise<void>
}

const DataContext = createContext<DataContextType | undefined>(undefined)

export function DataProvider({ children }: { children: ReactNode }) {
  const [allProperties, setAllProperties] = useState<Property[]>([])
  const [allClients, setAllClients] = useState<Client[]>([])
  const [properties, setProperties] = useState<Property[]>([])
  const [clients, setClients] = useState<Client[]>([])
  const [isLoading, setIsLoading] = useState(true)

  const refreshProperties = async (filters: any = {}) => {
    try {
      const data = await getProperties(filters)
      setProperties(data)
      
      // Always fetch all properties in parallel to keep allProperties up to date
      // This ensures UnifiedMap always has access to the full dataset
      const hasFilters = filters && Object.keys(filters).length > 0 && !(Object.keys(filters).length === 1 && filters.is_active === undefined)
      if (hasFilters) {
        // Fetch all properties in background to update allProperties
        getProperties({}).then(allData => {
          console.log('Background fetch: Loaded all properties:', allData.length)
          setAllProperties(allData)
        }).catch(err => console.error('Failed to load all properties:', err))
      } else {
        // No filters, so this IS all properties
        console.log('No filters: Setting allProperties to:', data.length)
        setAllProperties(data)
      }
    } catch (error) {
      console.error('Failed to load properties:', error)
    }
  }

  const refreshClients = async (filters: any = {}) => {
    try {
      const data = await getClients(filters)
      setClients(data)
      
      // Always fetch all clients in parallel to keep allClients up to date
      const hasFilters = filters && Object.keys(filters).length > 0
      if (hasFilters) {
        // Fetch all clients in background to update allClients
        getClients({}).then(allData => {
          console.log('Background fetch: Loaded all clients:', allData.length)
          setAllClients(allData)
        }).catch(err => console.error('Failed to load all clients:', err))
      } else {
        // No filters, so this IS all clients
        console.log('No filters: Setting allClients to:', data.length)
        setAllClients(data)
      }
    } catch (error) {
      console.error('Failed to load clients:', error)
    }
  }

  const refreshAll = async () => {
    setIsLoading(true)
    try {
      await Promise.all([
        refreshProperties({}),
        refreshClients({})
      ])
    } finally {
      setIsLoading(false)
    }
  }

  // Prefetch data on mount
  useEffect(() => {
    const token = localStorage.getItem('access_token')
    if (token) {
      refreshAll()
    } else {
      setIsLoading(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  return (
    <DataContext.Provider
      value={{
        properties,
        clients,
        allProperties,
        allClients,
        isLoading,
        refreshProperties,
        refreshClients,
        refreshAll,
      }}
    >
      {children}
    </DataContext.Provider>
  )
}

export function useData() {
  const context = useContext(DataContext)
  if (context === undefined) {
    throw new Error('useData must be used within a DataProvider')
  }
  return context
}

