import axios from 'axios'

const RAW_API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000'

function normalizePublicApiBaseUrl(raw: string): string {
  const trimmed = raw
    .trim()
    .replace(/\/+$/, '')
    .replace(/\/api\/?$/i, '')
  if (!trimmed || !/^https?:\/\//i.test(trimmed)) {
    return trimmed
  }
  try {
    const url = new URL(trimmed)
    const host = url.hostname.toLowerCase()
    const allowInsecureHttp =
      host === 'localhost' || host === '127.0.0.1' || host === '[::1]'
    if (url.protocol === 'http:' && !allowInsecureHttp) {
      url.protocol = 'https:'
    }
    return url.origin
  } catch {
    return /^http:\/\//i.test(trimmed) && !/localhost|127\.0\.0\.1/i.test(trimmed)
      ? trimmed.replace(/^http:\/\//i, 'https://')
      : trimmed
  }
}

const API_URL = normalizePublicApiBaseUrl(RAW_API_URL)

export const publicApiBaseUrl = API_URL

const api = axios.create({
  baseURL: `${API_URL}/api`,
  headers: {
    'Content-Type': 'application/json',
  },
})

const refreshApi = axios.create({
  baseURL: `${API_URL}/api`,
  headers: {
    'Content-Type': 'application/json',
  },
})

const AUTH_EXCLUDED_ENDPOINTS = ['/auth/login', '/auth/register', '/biometric/login/complete', '/auth/refresh-session']
const SESSION_REFRESH_THRESHOLD_SECONDS = 10 * 60
const SESSION_REFRESH_COOLDOWN_MS = 60 * 1000
let sessionRefreshInFlight: Promise<any> | null = null
let lastSessionRefreshAttemptAt = 0

function decodeJwtPayload(token: string): { exp?: number } | null {
  try {
    const payloadPart = token.split('.')[1]
    if (!payloadPart) return null
    const base64 = payloadPart.replace(/-/g, '+').replace(/_/g, '/')
    const normalized = base64.padEnd(Math.ceil(base64.length / 4) * 4, '=')
    return JSON.parse(atob(normalized))
  } catch {
    return null
  }
}

function isTokenExpiringSoon(token: string, thresholdSeconds: number = SESSION_REFRESH_THRESHOLD_SECONDS): boolean {
  const payload = decodeJwtPayload(token)
  const exp = payload?.exp
  if (!exp || typeof exp !== 'number') return true
  const now = Math.floor(Date.now() / 1000)
  return exp - now <= thresholdSeconds
}

function isAuthExcludedUrl(url: string): boolean {
  return AUTH_EXCLUDED_ENDPOINTS.some((endpoint) => url.includes(endpoint))
}

function isAuthPagePath(path: string): boolean {
  return (
    path === '/login' ||
    path === '/auth/login' ||
    path === '/auth/register' ||
    path === '/auth/setup-passwords'
  )
}

async function maybeRefreshSession(force: boolean = false) {
  if (typeof window === 'undefined') return null
  const token = localStorage.getItem('access_token')
  if (!token) return null
  if (!force && !isTokenExpiringSoon(token)) return null
  if (!force && Date.now() - lastSessionRefreshAttemptAt < SESSION_REFRESH_COOLDOWN_MS) return null
  if (sessionRefreshInFlight) return sessionRefreshInFlight

  lastSessionRefreshAttemptAt = Date.now()
  sessionRefreshInFlight = refreshApi
    .post('/auth/refresh-session', null, {
      headers: { Authorization: `Bearer ${token}` },
    })
    .then((response) => {
      if (response.data?.access_token) {
        localStorage.setItem('access_token', response.data.access_token)
      }
      return response.data
    })
    .catch((error) => {
      if (error?.response?.status === 401) {
        localStorage.removeItem('access_token')
        const path = window.location.pathname
        if (!isAuthPagePath(path)) {
          window.location.href = '/login'
        }
      }
      return null
    })
    .finally(() => {
      sessionRefreshInFlight = null
    })

  return sessionRefreshInFlight
}

// Add auth token to requests
api.interceptors.request.use(async (config) => {
  const requestUrl = String(config?.url || '')
  if (!isAuthExcludedUrl(requestUrl)) {
    await maybeRefreshSession(false)
  }
  const token = localStorage.getItem('access_token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

function isAuthenticationExpiredError(error: any): boolean {
  const status = error?.response?.status
  if (status === 401) return true

  const detail = error?.response?.data?.detail
  const detailText =
    typeof detail === 'string'
      ? detail
      : Array.isArray(detail)
        ? detail.join(' ')
        : ''

  return /could not validate credentials|token|expired|invalid credentials|not authenticated/i.test(detailText)
}

function redirectToLoginIfNeeded() {
  if (typeof window === 'undefined') return
  const path = window.location.pathname
  if (path === '/login' || path === '/auth/login' || path === '/auth/register') return
  window.location.href = '/login'
}

// Add response interceptor for auth expiry + debugging
api.interceptors.response.use(
  (response) => {
    return response
  },
  (error) => {
    const requestUrl = String(error?.config?.url || '')
    const isExcludedAuthRequest = AUTH_EXCLUDED_ENDPOINTS.some((endpoint) => requestUrl.includes(endpoint))
    if (!isExcludedAuthRequest && isAuthenticationExpiredError(error)) {
      localStorage.removeItem('access_token')
      redirectToLoginIfNeeded()
    }

    console.error('API Error:', error.response?.status, error.config?.url, error.response?.data || error.message)
    return Promise.reject(error)
  }
)

// Helper function to clean filters - remove empty strings and convert numeric strings to numbers
const cleanFilters = (filters: any): any => {
  const cleaned: any = {}
  for (const [key, value] of Object.entries(filters)) {
    // Skip empty strings, null, and undefined (but keep false for booleans)
    if (value === '' || value === null || value === undefined) {
      continue
    }
    // Convert numeric string fields to numbers
    if (['rooms', 'price_min', 'price_max', 'budget_min', 'budget_max'].includes(key)) {
      const numValue = Number(value)
      if (!isNaN(numValue)) {
        cleaned[key] = numValue
      }
    } else {
      // Include boolean values (true/false) and other values
      cleaned[key] = value
    }
  }
  return cleaned
}

// Real Estate API
export const getProperties = async (filters?: any) => {
  const cleanedFilters = filters ? cleanFilters(filters) : {}
  const response = await api.get('/real-estate/properties', { params: cleanedFilters })
  return response.data
}

/** Paginated properties - pass skip and limit. Returns array; hasMore = items.length === limit */
export const getPropertiesPaginated = async (filters: any, skip: number, limit: number = 20) => {
  const cleanedFilters = cleanFilters({ ...filters, skip, limit })
  const response = await api.get('/real-estate/properties', { params: cleanedFilters })
  return response.data
}

export const getProperty = async (id: string) => {
  const response = await api.get(`/real-estate/properties/${id}`)
  return response.data
}

export const updateProperty = async (id: string, data: any) => {
  const response = await api.put(`/real-estate/properties/${id}`, data)
  return response.data
}

export const createProperty = async (data: any) => {
  const response = await api.post('/real-estate/properties', data)
  return response.data
}

export const importProperties = async (file: File, columnMapping?: Record<string, string>) => {
  const formData = new FormData()
  formData.append('file', file)
  if (columnMapping) {
    formData.append('column_mapping', JSON.stringify(columnMapping))
  }
  const response = await api.post('/real-estate/properties/import', formData, {
    headers: { 
      'Content-Type': 'multipart/form-data',
    }
  })
  return response.data
}

export const importPropertiesBatch = async (files: File[], columnMapping?: Record<string, string>) => {
  const formData = new FormData()
  files.forEach((f) => formData.append('files', f))
  if (columnMapping) {
    formData.append('column_mapping', JSON.stringify(columnMapping))
  }
  const response = await api.post('/real-estate/properties/import/batch', formData, {
    headers: {
      'Content-Type': 'multipart/form-data',
    },
    maxBodyLength: Infinity,
  })
  return response.data
}

export const getClients = async (filters?: any) => {
  const cleanedFilters = filters ? cleanFilters(filters) : {}
  const response = await api.get('/real-estate/clients', { params: cleanedFilters })
  return response.data
}

/** Paginated clients - pass skip and limit. Returns array; hasMore = items.length === limit */
export const getClientsPaginated = async (filters: any, skip: number, limit: number = 20) => {
  const cleanedFilters = cleanFilters({ ...filters, skip, limit })
  const response = await api.get('/real-estate/clients', { params: cleanedFilters })
  return response.data
}

export const getClient = async (clientId: string) => {
  const response = await api.get(`/real-estate/clients/${clientId}`)
  return response.data
}

export const updateClient = async (clientId: string, data: any) => {
  const response = await api.put(`/real-estate/clients/${clientId}`, data)
  return response.data
}

export const getPropertiesMap = async (filters?: any) => {
  const cleanedFilters = filters ? cleanFilters(filters) : {}
  
  try {
    const response = await api.get('/real-estate/properties/map', { 
      params: cleanedFilters,
      timeout: 30000 // 30 second timeout
    })
    return response.data
  } catch (error: any) {
    console.error('❌ Error fetching properties map:', error)
    if (error.response) {
      console.error('❌ Response status:', error.response.status)
      console.error('❌ Response data:', error.response.data)
      console.error('❌ Response headers:', error.response.headers)
    } else if (error.request) {
      console.error('❌ Request made but no response received:', error.request)
      console.error('❌ Request URL:', error.config?.url)
      console.error('❌ Request method:', error.config?.method)
    } else {
      console.error('❌ Error setting up request:', error.message)
    }
    throw error
  }
}

export const getClientsMap = async (filters?: any) => {
  const cleanedFilters = filters ? cleanFilters(filters) : {}
  try {
    const response = await api.get('/real-estate/clients/map', { 
      params: cleanedFilters,
      timeout: 30000 // 30 second timeout
    })
    return response.data
  } catch (error: any) {
    console.error('Error fetching clients map:', error)
    if (error.response) {
      console.error('Response status:', error.response.status)
      console.error('Response data:', error.response.data)
    }
    throw error
  }
}

export const geocodeProperty = async (propertyId: string) => {
  // Check authentication before making request
  const token = localStorage.getItem('access_token')
  if (!token) {
    throw new Error('Not authenticated')
  }
  
  const response = await api.post(`/real-estate/properties/${propertyId}/geocode`)
  return response.data
}

export const geocodeProperties = async (propertyIds?: string[]) => {
  // Check authentication before making request
  const token = localStorage.getItem('access_token')
  if (!token) {
    throw new Error('Not authenticated')
  }
  
  // Build request body - only include property_ids if provided
  const requestBody: any = {}
  if (propertyIds && propertyIds.length > 0) {
    requestBody.property_ids = propertyIds
  }
  
  const response = await api.post('/real-estate/properties/geocode', requestBody)
  return response.data
}

export const geocodeClient = async (clientId: string) => {
  const token = localStorage.getItem('access_token')
  if (!token) {
    throw new Error('Not authenticated')
  }
  
  const response = await api.post(`/real-estate/clients/${clientId}/geocode`)
  return response.data
}

export const geocodeClients = async (clientIds?: string[]) => {
  const token = localStorage.getItem('access_token')
  if (!token) {
    throw new Error('Not authenticated')
  }
  
  const requestBody: any = {}
  if (clientIds && clientIds.length > 0) {
    requestBody.client_ids = clientIds
  }
  
  const response = await api.post('/real-estate/clients/geocode', requestBody)
  return response.data
}

export const geocodeZone = async (zoneName: string) => {
  const token = localStorage.getItem('access_token')
  if (!token) {
    throw new Error('Not authenticated')
  }
  
  const response = await api.post('/real-estate/geocode/zone', {
    zone_name: zoneName
  })
  return response.data
}

export const createClient = async (data: any) => {
  const response = await api.post('/real-estate/clients', data)
  return response.data
}

export const importClients = async (file: File, columnMapping?: Record<string, string>) => {
  const formData = new FormData()
  formData.append('file', file)
  if (columnMapping) {
    formData.append('column_mapping', JSON.stringify(columnMapping))
  }
  const response = await api.post('/real-estate/clients/import', formData, {
    headers: { 
      'Content-Type': 'multipart/form-data',
    }
  })
  return response.data
}

export const importClientsBatch = async (files: File[], columnMapping?: Record<string, string>) => {
  const formData = new FormData()
  files.forEach((f) => formData.append('files', f))
  if (columnMapping) {
    formData.append('column_mapping', JSON.stringify(columnMapping))
  }
  const response = await api.post('/real-estate/clients/import/batch', formData, {
    headers: {
      'Content-Type': 'multipart/form-data',
    },
    maxBodyLength: Infinity,
  })
  return response.data
}

export const deleteClient = async (clientId: string) => {
  const response = await api.delete(`/real-estate/clients/${clientId}`)
  return response.data
}

export const deleteClients = async (clientIds: string[]) => {
  const response = await api.post('/real-estate/clients/delete', {
    client_ids: clientIds
  })
  return response.data
}

export const exportSelectedClients = async (clientIds: string[], format: 'csv' | 'xlsx' = 'csv') => {
  const response = await api.post('/real-estate/clients/export', {
    ids: clientIds,
    format
  }, {
    responseType: 'blob'
  })
  return response.data
}

export const deleteProperty = async (propertyId: string) => {
  const response = await api.delete(`/real-estate/properties/${propertyId}`)
  return response.data
}

export const uploadPropertyPhoto = async (propertyId: string, file: File) => {
  const formData = new FormData()
  formData.append('file', file)
  const response = await api.post(`/real-estate/properties/${propertyId}/photos`, formData, {
    headers: { 
      'Content-Type': 'multipart/form-data',
    }
  })
  return response.data
}

export const listPropertyPhotos = async (propertyId: string) => {
  // Bearer token added via interceptor
  const response = await api.get(`/real-estate/properties/${propertyId}/photos/list`)
  return response.data
}

export const deletePropertyPhoto = async (propertyId: string, photoId: string) => {
  const response = await api.delete(`/real-estate/properties/${propertyId}/photos/${photoId}`)
  return response.data
}

export const uploadPropertyDocument = async (propertyId: string, file: File, documentType?: string) => {
  const formData = new FormData()
  formData.append('file', file)
  if (documentType) formData.append('document_type', documentType)
  const response = await api.post(`/real-estate/properties/${propertyId}/documents`, formData, {
    headers: {
      'Content-Type': 'multipart/form-data',
    },
  })
  return response.data
}

export const deletePropertyDocument = async (propertyId: string, documentId: string) => {
  const response = await api.delete(`/real-estate/properties/${propertyId}/documents/${documentId}`)
  return response.data
}

export const deleteProperties = async (propertyIds: string[]) => {
  const response = await api.post('/real-estate/properties/delete', {
    property_ids: propertyIds
  })
  return response.data
}

export const exportSelectedProperties = async (propertyIds: string[], format: 'csv' | 'xlsx' = 'csv') => {
  const response = await api.post('/real-estate/properties/export', {
    ids: propertyIds,
    format
  }, {
    responseType: 'blob'
  })
  return response.data
}

export const getAppointments = async (filters?: any) => {
  const response = await api.get('/real-estate/appointments', { params: filters })
  return response.data
}

export const createAppointment = async (data: any) => {
  const response = await api.post('/real-estate/appointments', data)
  return response.data
}

export const getAppointment = async (id: string) => {
  const response = await api.get(`/real-estate/appointments/${id}`)
  return response.data
}

export const updateAppointment = async (id: string, data: any) => {
  const response = await api.put(`/real-estate/appointments/${id}`, data)
  return response.data
}

export const deleteAppointment = async (id: string) => {
  const response = await api.delete(`/real-estate/appointments/${id}`)
  return response.data
}

// Auth API
export const login = async (email: string, password: string) => {
  const response = await api.post('/auth/login', { email, password })
  if (response.data.access_token) {
    localStorage.setItem('access_token', response.data.access_token)
  }
  return response.data
}

export const register = async (email: string, password: string, full_name: string) => {
  const response = await api.post('/auth/register', { email, password, full_name })
  if (response.data.access_token) {
    localStorage.setItem('access_token', response.data.access_token)
  }
  return response.data
}

export const logout = () => {
  localStorage.removeItem('access_token')
  window.location.href = '/login'
}

export const getCurrentUser = async () => {
  const response = await api.get('/auth/me')
  return response.data
}

export const refreshSessionToken = async () => {
  return maybeRefreshSession(true)
}

export const refreshSessionIfNeeded = async () => {
  return maybeRefreshSession(false)
}

export const updateCurrentUser = async (data: {
  full_name?: string
  email?: string
  new_password?: string
  app?: 'political' | 'real-estate'
}) => {
  const response = await api.patch('/auth/me', data)
  return response.data
}

export const deleteCurrentUserAccount = async (password: string) => {
  const response = await api.delete('/auth/me', { data: { password } })
  return response.data
}

