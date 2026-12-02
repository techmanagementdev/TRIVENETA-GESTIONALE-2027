'use client'

import { useState, useEffect } from 'react'
import { XMarkIcon, TrashIcon } from '@heroicons/react/24/outline'
import { format, parseISO } from 'date-fns'
import { it } from 'date-fns/locale'
import { getAppointment, updateAppointment, deleteAppointment, getProperties, getClients } from '@/lib/api'
import PropertyDetail from './PropertyDetail'
import ClientDetail from './ClientDetail'
import AlertModal from './AlertModal'
import ConfirmationModal from './ConfirmationModal'

interface AppointmentDetailProps {
  appointmentId: string
  onClose: () => void
  onUpdate?: () => void
  onDelete?: () => void
}

export default function AppointmentDetail({ appointmentId, onClose, onUpdate, onDelete }: AppointmentDetailProps) {
  const [appointment, setAppointment] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [isEditing, setIsEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [properties, setProperties] = useState([])
  const [clients, setClients] = useState([])
  const [editedData, setEditedData] = useState({
    property_id: '',
    client_id: '',
    title: '',
    start_time: '',
    end_time: '',
    notes: '',
    status: 'scheduled'
  })
  const [alertModal, setAlertModal] = useState<{ isOpen: boolean; title: string; message: string; variant: 'success' | 'error' | 'warning' | 'info' }>({
    isOpen: false,
    title: '',
    message: '',
    variant: 'info'
  })
  const [confirmModal, setConfirmModal] = useState<{ isOpen: boolean; message: string }>({
    isOpen: false,
    message: ''
  })
  const [showPropertyDetail, setShowPropertyDetail] = useState(false)
  const [showClientDetail, setShowClientDetail] = useState(false)

  useEffect(() => {
    loadAppointment()
    loadOptions()
  }, [appointmentId])

  useEffect(() => {
    if (appointment) {
      setEditedData({
        property_id: appointment.property_id || '',
        client_id: appointment.client_id || '',
        title: appointment.title || '',
        start_time: appointment.start_time ? format(parseISO(appointment.start_time), "yyyy-MM-dd'T'HH:mm") : '',
        end_time: appointment.end_time ? format(parseISO(appointment.end_time), "yyyy-MM-dd'T'HH:mm") : '',
        notes: appointment.notes || '',
        status: appointment.status || 'scheduled'
      })
    }
  }, [appointment])

  const loadAppointment = async () => {
    try {
      const data = await getAppointment(appointmentId)
      setAppointment(data)
    } catch (error) {
      console.error('Failed to load appointment:', error)
      setAlertModal({
        isOpen: true,
        title: 'Errore',
        message: 'Errore nel caricamento dell\'appuntamento',
        variant: 'error'
      })
    } finally {
      setLoading(false)
    }
  }

  const loadOptions = async () => {
    try {
      const [propsData, clientsData] = await Promise.all([
        getProperties(),
        getClients()
      ])
      setProperties(propsData)
      setClients(clientsData)
    } catch (error) {
      console.error('Failed to load options:', error)
    }
  }

  const handleSave = async () => {
    if (!appointment) return
    
    setSaving(true)
    try {
      // Clean the form data: convert empty strings to null for optional fields
      const cleanedData: any = {
        start_time: editedData.start_time || null,
        end_time: editedData.end_time && editedData.end_time.trim() ? editedData.end_time : null,
        property_id: editedData.property_id && editedData.property_id.trim() ? editedData.property_id : null,
        client_id: editedData.client_id && editedData.client_id.trim() ? editedData.client_id : null,
        title: editedData.title && editedData.title.trim() ? editedData.title : null,
        notes: editedData.notes && editedData.notes.trim() ? editedData.notes : null,
        status: editedData.status || 'scheduled',
      }
      
      await updateAppointment(appointmentId, cleanedData)
      await loadAppointment()
      setIsEditing(false)
      if (onUpdate) {
        onUpdate()
      }
    } catch (error) {
      console.error('Failed to update appointment:', error)
      setAlertModal({
        isOpen: true,
        title: 'Errore',
        message: 'Errore durante l\'aggiornamento dell\'appuntamento',
        variant: 'error'
      })
    } finally {
      setSaving(false)
    }
  }

  const handleDeleteClick = () => {
    setConfirmModal({
      isOpen: true,
      message: 'Sei sicuro di voler eliminare questo appuntamento?'
    })
  }

  const handleDeleteConfirm = async () => {
    setConfirmModal({ isOpen: false, message: '' })
    setDeleting(true)
    try {
      await deleteAppointment(appointmentId)
      if (onDelete) {
        onDelete()
      }
      onClose()
    } catch (error) {
      console.error('Failed to delete appointment:', error)
      setAlertModal({
        isOpen: true,
        title: 'Errore',
        message: 'Errore durante l\'eliminazione dell\'appuntamento',
        variant: 'error'
      })
    } finally {
      setDeleting(false)
    }
  }

  const handleCancel = () => {
    if (appointment) {
      setEditedData({
        property_id: appointment.property_id || '',
        client_id: appointment.client_id || '',
        title: appointment.title || '',
        start_time: appointment.start_time ? format(parseISO(appointment.start_time), "yyyy-MM-dd'T'HH:mm") : '',
        end_time: appointment.end_time ? format(parseISO(appointment.end_time), "yyyy-MM-dd'T'HH:mm") : '',
        notes: appointment.notes || '',
        status: appointment.status || 'scheduled'
      })
    }
    setIsEditing(false)
  }

  const getStatusColor = (status: string) => {
    switch (status?.toLowerCase()) {
      case 'scheduled':
        return 'bg-blue-500/20 text-blue-400'
      case 'completed':
        return 'bg-green-500/20 text-green-400'
      case 'cancelled':
        return 'bg-red-500/20 text-red-400'
      default:
        return 'bg-gray-500/20 text-gray-400'
    }
  }

  if (loading) {
    return (
      <div
        className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50"
        role="presentation"
        onClick={onClose}
      >
        <div className="bg-dark-200 rounded-xl shadow-2xl p-8" onClick={(e) => e.stopPropagation()}>
          <div className="text-white">Caricamento...</div>
        </div>
      </div>
    )
  }

  if (!appointment) {
    return (
      <div
        className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50"
        role="presentation"
        onClick={onClose}
      >
        <div className="bg-dark-200 rounded-xl shadow-2xl p-8" onClick={(e) => e.stopPropagation()}>
          <div className="text-red-400">Appuntamento non trovato</div>
        </div>
      </div>
    )
  }

  return (
    <div
      className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50 p-4"
      role="presentation"
      onClick={onClose}
    >
      <div
        className="bg-dark-200 rounded-xl shadow-2xl w-full max-w-4xl max-h-[90vh] overflow-auto border border-dark-400"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-3 p-4 sm:p-6 border-b border-dark-400 sticky top-0 bg-dark-200 z-10">
          <h2 className="text-xl sm:text-2xl font-bold text-white">
            {appointment.title || 'Appuntamento'}
          </h2>
          <div className="flex flex-wrap items-center justify-end gap-2 sm:gap-3">
            {!loading && (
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
                  <>
                    <button
                      onClick={() => setIsEditing(true)}
                      className="px-4 py-2 bg-primary-500 hover:bg-primary-600 text-white rounded-lg transition-colors flex items-center gap-2"
                    >
                      <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
                      </svg>
                      <span>Modifica</span>
                    </button>
                    <button
                      onClick={handleDeleteClick}
                      disabled={deleting}
                      className="px-4 py-2 bg-red-500 hover:bg-red-600 text-white rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
                    >
                      <TrashIcon className="w-5 h-5" />
                      <span>Elimina</span>
                    </button>
                  </>
                )}
              </>
            )}
            <button onClick={onClose} className="text-gray-400 hover:text-white transition-colors">
              <XMarkIcon className="w-6 h-6" />
            </button>
          </div>
        </div>
        
        <div className="p-4 sm:p-6 space-y-6">
          {/* Participants Section */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-sm font-medium text-gray-300 mb-2">Immobile</label>
              {isEditing ? (
                <select
                  value={editedData.property_id}
                  onChange={(e) => setEditedData({ ...editedData, property_id: e.target.value })}
                  className="input"
                >
                  <option value="" className="bg-dark-400">Nessun immobile</option>
                  {properties.map((prop: any) => (
                    <option key={prop.id} value={prop.id} className="bg-dark-400">
                      {prop.code} - {prop.address}
                    </option>
                  ))}
                </select>
              ) : (
                <button
                  type="button"
                  className="input bg-dark-300 text-left hover:bg-dark-400/50 transition-colors"
                  onClick={() => appointment.property && setShowPropertyDetail(true)}
                  title={appointment.property ? 'Apri dettagli immobile' : undefined}
                >
                  {appointment.property ? (
                    <div>
                      <div className="font-medium text-white">{appointment.property.code}</div>
                      <div className="text-sm text-gray-400">{appointment.property.address}</div>
                      {appointment.property.zone && (
                        <div className="text-xs text-gray-500">{appointment.property.zone}</div>
                      )}
                    </div>
                  ) : (
                    <span className="text-gray-500">Nessun immobile</span>
                  )}
                </button>
              )}
            </div>
            
            <div>
              <label className="block text-sm font-medium text-gray-300 mb-2">Cliente</label>
              {isEditing ? (
                <select
                  value={editedData.client_id}
                  onChange={(e) => setEditedData({ ...editedData, client_id: e.target.value })}
                  className="input"
                >
                  <option value="" className="bg-dark-400">Nessun cliente</option>
                  {clients.map((client: any) => (
                    <option key={client.id} value={client.id} className="bg-dark-400">
                      {client.first_name} {client.last_name}
                    </option>
                  ))}
                </select>
              ) : (
                <button
                  type="button"
                  className="input bg-dark-300 text-left hover:bg-dark-400/50 transition-colors"
                  onClick={() => appointment.client && setShowClientDetail(true)}
                  title={appointment.client ? 'Apri dettagli cliente' : undefined}
                >
                  {appointment.client ? (
                    <div>
                      <div className="font-medium text-white">
                        {appointment.client.first_name} {appointment.client.last_name}
                      </div>
                      {appointment.client.phone && (
                        <div className="text-sm text-gray-400">{appointment.client.phone}</div>
                      )}
                      {appointment.client.area_of_interest && (
                        <div className="text-xs text-gray-500">{appointment.client.area_of_interest}</div>
                      )}
                    </div>
                  ) : (
                    <span className="text-gray-500">Nessun cliente</span>
                  )}
                </button>
              )}
            </div>
          </div>

          {/* Time Section */}
          <div>
            <label className="block text-sm font-medium text-gray-300 mb-2">Titolo</label>
            {isEditing ? (
              <input
                type="text"
                value={editedData.title}
                onChange={(e) => setEditedData({ ...editedData, title: e.target.value })}
                className="input"
                placeholder="Titolo appuntamento"
              />
            ) : (
              <div className="input bg-dark-300">
                {appointment.title || <span className="text-gray-500">Nessun titolo</span>}
              </div>
            )}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-sm font-medium text-gray-300 mb-2">Data e Ora Inizio</label>
              {isEditing ? (
                <div className="grid grid-cols-2 gap-2">
                  <input
                    type="date"
                    value={editedData.start_time.split('T')[0]}
                    onChange={(e) => {
                      const date = e.target.value
                      const time = editedData.start_time.split('T')[1] || '09:00'
                      setEditedData({ ...editedData, start_time: `${date}T${time}` })
                    }}
                    className="input"
                  />
                  <input
                    type="time"
                    value={editedData.start_time.split('T')[1] || ''}
                    onChange={(e) => {
                      const date = editedData.start_time.split('T')[0]
                      setEditedData({ ...editedData, start_time: `${date}T${e.target.value}` })
                    }}
                    className="input"
                  />
                </div>
              ) : (
                <div className="input bg-dark-300">
                  {appointment.start_time ? format(parseISO(appointment.start_time), "dd MMMM yyyy, HH:mm", { locale: it }) : '-'}
                </div>
              )}
            </div>
            
            <div>
              <label className="block text-sm font-medium text-gray-300 mb-2">Data e Ora Fine</label>
              {isEditing ? (
                <div className="grid grid-cols-2 gap-2">
                  <input
                    type="date"
                    value={editedData.end_time ? editedData.end_time.split('T')[0] : ''}
                    onChange={(e) => {
                      const date = e.target.value
                      const time = editedData.end_time ? editedData.end_time.split('T')[1] : '10:00'
                      setEditedData({ ...editedData, end_time: `${date}T${time}` })
                    }}
                    className="input"
                  />
                  <input
                    type="time"
                    value={editedData.end_time ? editedData.end_time.split('T')[1] : ''}
                    onChange={(e) => {
                      const date = editedData.end_time ? editedData.end_time.split('T')[0] : editedData.start_time.split('T')[0]
                      setEditedData({ ...editedData, end_time: `${date}T${e.target.value}` })
                    }}
                    className="input"
                  />
                </div>
              ) : (
                <div className="input bg-dark-300">
                  {appointment.end_time ? format(parseISO(appointment.end_time), "dd MMMM yyyy, HH:mm", { locale: it }) : <span className="text-gray-500">Non specificato</span>}
                </div>
              )}
            </div>
          </div>

          <div>
            <label className="block text-sm font-medium text-gray-300 mb-2">Stato</label>
            {isEditing ? (
              <select
                value={editedData.status}
                onChange={(e) => setEditedData({ ...editedData, status: e.target.value })}
                className="input"
              >
                <option value="scheduled" className="bg-dark-400">Programmato</option>
                <option value="completed" className="bg-dark-400">Completato</option>
                <option value="cancelled" className="bg-dark-400">Cancellato</option>
              </select>
            ) : (
              <span className={`px-3 py-2 text-sm rounded-lg font-medium inline-block ${getStatusColor(appointment.status || 'scheduled')}`}>
                {appointment.status || 'scheduled'}
              </span>
            )}
          </div>
          
          <div>
            <label className="block text-sm font-medium text-gray-300 mb-2">Note</label>
            {isEditing ? (
              <textarea
                value={editedData.notes}
                onChange={(e) => setEditedData({ ...editedData, notes: e.target.value })}
                rows={4}
                className="input"
                placeholder="Note sull'appuntamento"
              />
            ) : (
              <div className="input bg-dark-300 min-h-[100px]">
                {appointment.notes || <span className="text-gray-500">Nessuna nota</span>}
              </div>
            )}
          </div>
        </div>
      </div>

      <AlertModal
        isOpen={alertModal.isOpen}
        onClose={() => setAlertModal({ ...alertModal, isOpen: false })}
        title={alertModal.title}
        message={alertModal.message}
        variant={alertModal.variant}
      />

      <ConfirmationModal
        isOpen={confirmModal.isOpen}
        onClose={() => setConfirmModal({ ...confirmModal, isOpen: false })}
        onConfirm={handleDeleteConfirm}
        title="Conferma eliminazione"
        message={confirmModal.message}
        confirmText="Elimina"
        cancelText="Annulla"
        variant="danger"
        loading={deleting}
      />

      {/* Linked detail modals */}
      {showPropertyDetail && (appointment.property || appointment.property_id) && (
        <PropertyDetail
          propertyId={(appointment.property?.id || appointment.property_id) as string}
          onClose={() => setShowPropertyDetail(false)}
          onUpdate={onUpdate}
        />
      )}
      {showClientDetail && (appointment.client || appointment.client_id) && (
        <ClientDetail
          clientId={(appointment.client?.id || appointment.client_id) as string}
          onClose={() => setShowClientDetail(false)}
          onUpdate={onUpdate}
        />
      )}
    </div>
  )
}
