'use client'

import { useState, useEffect } from 'react'
import { XMarkIcon, MapPinIcon, HomeIcon, KeyIcon } from '@heroicons/react/24/outline'
import { getClient, updateClient, geocodeClient } from '@/lib/api'
import ClientInlineMap from './ClientInlineMap'
import AlertModal from './AlertModal'

interface ClientDetailProps {
  clientId: string
  onClose: () => void
  onUpdate?: () => void
}

export default function ClientDetail({ clientId, onClose, onUpdate }: ClientDetailProps) {
  const [client, setClient] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [isEditing, setIsEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [alertModal, setAlertModal] = useState<{ isOpen: boolean; title: string; message: string; variant: 'success' | 'error' | 'warning' | 'info' }>({
    isOpen: false,
    title: '',
    message: '',
    variant: 'info'
  })
  const [editedData, setEditedData] = useState({
    first_name: '',
    last_name: '',
    phone: '',
    email: '',
    area_of_interest: '',
    budget: '',
    status: 'active',
    transaction_type: '',
    notes: ''
  })

  useEffect(() => {
    loadClient()
  }, [clientId])

  useEffect(() => {
    if (client) {
      setEditedData({
        first_name: client.first_name || '',
        last_name: client.last_name || '',
        phone: client.phone || '',
        email: client.email || '',
        area_of_interest: client.area_of_interest || '',
        budget: client.budget ? client.budget.toString() : '',
        status: client.status || 'active',
        transaction_type: client.transaction_type || '',
        notes: client.notes || ''
      })
    }
  }, [client])

  const loadClient = async () => {
    try {
      const data = await getClient(clientId)
      setClient(data)
    } catch (error) {
      console.error('Failed to load client:', error)
    } finally {
      setLoading(false)
    }
  }

  const handleSave = async () => {
    if (!client) return
    
    setSaving(true)
    try {
      const updatePayload: any = {
        first_name: editedData.first_name || null,
        last_name: editedData.last_name || null,
        phone: editedData.phone || null,
        email: editedData.email || null,
        area_of_interest: editedData.area_of_interest || null,
        status: editedData.status,
        transaction_type: editedData.transaction_type ? editedData.transaction_type : null,
        notes: editedData.notes || null
      }
      
      // Parse budget - remove any formatting and convert to number
      if (editedData.budget && editedData.budget.trim()) {
        // Remove currency symbols, spaces, and thousands separators
        let budgetStr = editedData.budget.trim()
        budgetStr = budgetStr.replace(/[€$£,\s']/g, '')
        // Replace comma with dot if it's a decimal separator
        if (budgetStr.includes(',') && !budgetStr.includes('.')) {
          budgetStr = budgetStr.replace(',', '.')
        }
        const budgetNum = parseFloat(budgetStr)
        if (!isNaN(budgetNum) && budgetNum >= 0) {
          updatePayload.budget = budgetNum
        } else {
          updatePayload.budget = null
        }
      } else {
        updatePayload.budget = null
      }
      
      await updateClient(clientId, updatePayload)
      
      // If area_of_interest changed, geocode the new address
      const areaChanged = editedData.area_of_interest !== client.area_of_interest
      if (areaChanged && editedData.area_of_interest && editedData.area_of_interest.trim()) {
        try {
          console.log('Geocoding client after area_of_interest update...')
          await geocodeClient(clientId)
          console.log('Geocoding completed')
          
          // Wait a moment for database to update
          await new Promise(resolve => setTimeout(resolve, 500))
        } catch (geocodeError) {
          // Don't fail the save if geocoding fails, just log it
          console.warn('Geocoding failed after area update:', geocodeError)
        }
      }
      
      // Reload client to get updated coordinates
      await loadClient()
      setIsEditing(false)
      
      // Always call onUpdate to refresh the DataContext and map
      // This ensures the map shows updated coordinates
      if (onUpdate) {
        console.log('Calling onUpdate to refresh DataContext and map...')
        // Use setTimeout to ensure the refresh happens after state updates
        setTimeout(() => {
          onUpdate()
        }, 100)
      }
    } catch (error) {
      console.error('Failed to update client:', error)
      setAlertModal({
        isOpen: true,
        title: 'Errore',
        message: 'Errore durante l\'aggiornamento del cliente',
        variant: 'error'
      })
    } finally {
      setSaving(false)
    }
  }

  const handleCancel = () => {
    if (client) {
      setEditedData({
        first_name: client.first_name || '',
        last_name: client.last_name || '',
        phone: client.phone || '',
        email: client.email || '',
        area_of_interest: client.area_of_interest || '',
        budget: client.budget ? client.budget.toString() : '',
        status: client.status || 'active',
        transaction_type: client.transaction_type || '',
        notes: client.notes || ''
      })
    }
    setIsEditing(false)
  }

  const getStatusColor = (status: string) => {
    switch (status?.toLowerCase()) {
      case 'active':
      case 'attivo':
        return 'bg-green-500/20 text-green-400'
      case 'presentazione':
        return 'bg-blue-500/20 text-blue-400'
      case 'visite':
        return 'bg-yellow-500/20 text-yellow-400'
      case 'ok_cliente':
        return 'bg-purple-500/20 text-purple-400'
      case 'inactive':
      case 'inattivo':
        return 'bg-gray-500/20 text-gray-400'
      default:
        return 'bg-gray-500/20 text-gray-400'
    }
  }

  const formatName = () => {
    const parts = [editedData.first_name, editedData.last_name].filter(Boolean)
    return parts.length > 0 ? parts.join(' ') : 'Cliente'
  }

  return (
    <div className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50">
      <div className="bg-dark-200 rounded-xl shadow-2xl w-full max-w-4xl m-4 max-h-[90vh] overflow-auto border border-dark-400">
        <div className="flex justify-between items-center p-6 border-b border-dark-400 sticky top-0 bg-dark-200">
          <h2 className="text-2xl font-bold text-white">
            {loading ? 'Caricamento...' : formatName()}
          </h2>
          <div className="flex items-center gap-3">
            {!loading && client && (
              <>
                {isEditing ? (
                  <>
                    <button
                      onClick={handleSave}
                      disabled={saving}
                      className="px-4 py-2 bg-primary-500 hover:bg-primary-600 text-white rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
                    >
                      {saving ? (
                        <span>Salvataggio...</span>
                      ) : (
                        <span>Salva modifiche</span>
                      )}
                    </button>
                    <button
                      onClick={handleCancel}
                      disabled={saving}
                      className="px-4 py-2 bg-dark-400 hover:bg-dark-500 text-white rounded-lg transition-colors"
                    >
                      Annulla
                    </button>
                  </>
                ) : (
                  <button
                    onClick={() => setIsEditing(true)}
                    className="px-4 py-2 bg-primary-500 hover:bg-primary-600 text-white rounded-lg transition-colors flex items-center gap-2"
                  >
                    <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
                    </svg>
                    <span>Modifica</span>
                  </button>
                )}
              </>
            )}
            <button onClick={onClose} className="text-gray-400 hover:text-white transition-colors">
              <XMarkIcon className="w-6 h-6" />
            </button>
          </div>
        </div>
        
        <div className="p-6 space-y-6">
          {loading ? (
            <div className="text-center py-12 text-gray-400">Caricamento...</div>
          ) : !client ? (
            <div className="text-center py-12 text-red-400">Cliente non trovato</div>
          ) : (
            <>
              {/* Inline Map - shown if coordinates are available */}
              {client.latitude && client.longitude && (
                <div>
                  <ClientInlineMap
                    latitude={client.latitude}
                    longitude={client.longitude}
                    areaOfInterest={client.area_of_interest}
                    name={formatName()}
                  />
                </div>
              )}
              
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Nome</label>
                  <input
                    type="text"
                    value={isEditing ? editedData.first_name : (client.first_name || '')}
                    onChange={(e) => setEditedData({ ...editedData, first_name: e.target.value })}
                    className="input"
                    readOnly={!isEditing}
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Cognome</label>
                  <input
                    type="text"
                    value={isEditing ? editedData.last_name : (client.last_name || '')}
                    onChange={(e) => setEditedData({ ...editedData, last_name: e.target.value })}
                    className="input"
                    readOnly={!isEditing}
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Telefono</label>
                  <input
                    type="text"
                    value={isEditing ? editedData.phone : (client.phone || '')}
                    onChange={(e) => setEditedData({ ...editedData, phone: e.target.value })}
                    className="input"
                    readOnly={!isEditing}
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Email</label>
                  <input
                    type="email"
                    value={isEditing ? editedData.email : (client.email || '')}
                    onChange={(e) => setEditedData({ ...editedData, email: e.target.value })}
                    className="input"
                    readOnly={!isEditing}
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Operazione</label>
                  {isEditing ? (
                    <select
                      value={editedData.transaction_type}
                      onChange={(e) => setEditedData({ ...editedData, transaction_type: e.target.value })}
                      className="input"
                    >
                      <option value="" className="bg-dark-400">Non specificato</option>
                      <option value="buy" className="bg-dark-400">Acquisto</option>
                      <option value="rent" className="bg-dark-400">Affitto</option>
                    </select>
                  ) : (
                    client?.transaction_type === 'buy' || client?.transaction_type === 'rent' ? (
                      <span className={`px-3 py-2 text-sm rounded-lg font-medium inline-flex items-center gap-2 ${
                        client.transaction_type === 'buy' ? 'bg-emerald-500/20 text-emerald-300' : 'bg-cyan-500/20 text-cyan-300'
                      }`}>
                        {client.transaction_type === 'buy' ? (
                          <>
                            <HomeIcon className="w-4 h-4" />
                            <span>Acquisto</span>
                          </>
                        ) : (
                          <>
                            <KeyIcon className="w-4 h-4" />
                            <span>Affitto</span>
                          </>
                        )}
                      </span>
                    ) : null
                  )}
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Zona di Interesse</label>
                  <input
                    type="text"
                    value={isEditing ? editedData.area_of_interest : (client.area_of_interest || '')}
                    onChange={(e) => setEditedData({ ...editedData, area_of_interest: e.target.value })}
                    className="input"
                    readOnly={!isEditing}
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Budget</label>
                  <input
                    type="text"
                    value={isEditing ? editedData.budget : (client.budget ? `€ ${client.budget.toLocaleString()}` : '')}
                    onChange={(e) => setEditedData({ ...editedData, budget: e.target.value })}
                    className="input"
                    readOnly={!isEditing}
                    placeholder={isEditing ? "Es: 250000" : ""}
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Stato</label>
                  {isEditing ? (
                    <select
                      value={editedData.status}
                      onChange={(e) => setEditedData({ ...editedData, status: e.target.value })}
                      className="input"
                    >
                      <option value="active" className="bg-dark-400">Attivo</option>
                      <option value="presentazione" className="bg-dark-400">Presentazione</option>
                      <option value="visite" className="bg-dark-400">Visite</option>
                      <option value="ok_cliente" className="bg-dark-400">Ok del Cliente</option>
                      <option value="inactive" className="bg-dark-400">Inattivo</option>
                    </select>
                  ) : (
                    <span className={`px-3 py-2 text-sm rounded-lg font-medium inline-block ${getStatusColor(client.status || 'active')}`}>
                      {client.status || 'active'}
                    </span>
                  )}
                </div>
              </div>
              
              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Note</label>
                <textarea
                  value={isEditing ? editedData.notes : (client.notes || '')}
                  onChange={(e) => setEditedData({ ...editedData, notes: e.target.value })}
                  rows={4}
                  className="input"
                  readOnly={!isEditing}
                />
              </div>
            </>
          )}
        </div>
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
