'use client'

import { useState, useEffect, useRef } from 'react'
import { XMarkIcon, MapPinIcon, TrashIcon, ArrowDownTrayIcon } from '@heroicons/react/24/outline'
import { getProperty, updateProperty, geocodeProperty, uploadPropertyPhoto, deletePropertyPhoto, uploadPropertyDocument, deletePropertyDocument } from '@/lib/api'
import PropertyMapModal from './PropertyMapModal'
import PropertyInlineMap from './PropertyInlineMap'
import PhotoUpload from './PhotoUpload'
import DocumentUpload from './DocumentUpload'
import { useAlert } from '@/hooks/useAlert'
import { useConfirm } from '@/hooks/useConfirm'
import AlertModal from './AlertModal'
import ConfirmationModal from './ConfirmationModal'

// Photo component to handle image loading with error handling and deletion
function PropertyPhoto({ 
  photo, 
  isEditing, 
  onDelete 
}: { 
  photo: any
  isEditing?: boolean
  onDelete?: () => void
}) {
  const photoUrl = photo.url || photo.file_path
  const [imageError, setImageError] = useState(false)
  const [currentSrc, setCurrentSrc] = useState(photoUrl)
  const errorTriedRef = useRef(false)
  
  const handleError = () => {
    // Only try fallback once to prevent infinite loop
    if (!errorTriedRef.current && photoUrl !== photo.file_path && photo.file_path) {
      errorTriedRef.current = true
      setCurrentSrc(photo.file_path)
    } else {
      setImageError(true)
    }
  }
  
  return (
    <div className="aspect-square bg-dark-300 rounded-lg flex items-center justify-center overflow-hidden group relative">
      {!imageError ? (
        <img 
          src={currentSrc} 
          alt={photo.file_name} 
          className="w-full h-full object-cover rounded-lg"
          onError={handleError}
        />
      ) : (
        <div className="w-full h-full flex items-center justify-center text-gray-500 text-xs">
          Immagine non disponibile
        </div>
      )}
      <div className="absolute inset-0 bg-black/0 group-hover:bg-black/40 transition-colors rounded-lg flex items-end justify-start p-2 opacity-0 group-hover:opacity-100">
        <span className="text-white text-xs px-2 py-1 bg-black/50 rounded">{photo.file_name}</span>
      </div>
      {/* Download button (always available) */}
      {currentSrc && (
        <a
          href={currentSrc}
          target="_blank"
          rel="noopener noreferrer"
          download
          onClick={(e) => e.stopPropagation()}
          className="absolute top-2 right-2 p-1.5 bg-transparent text-white rounded-full border border-white/80 hover:border-white opacity-100 lg:opacity-0 lg:group-hover:opacity-100 transition-opacity"
          title="Scarica foto"
        >
          <ArrowDownTrayIcon className="w-4 h-4 text-white" strokeWidth={2} />
        </a>
      )}
      {isEditing && onDelete && (
        <button
          onClick={(e) => {
            e.stopPropagation()
            onDelete()
          }}
          className="absolute top-2 right-2 p-1.5 bg-red-500 hover:bg-red-600 text-white rounded-lg opacity-0 group-hover:opacity-100 transition-opacity"
          title="Elimina foto"
        >
          <TrashIcon className="w-4 h-4" />
        </button>
      )}
    </div>
  )
}

interface PropertyDetailProps {
  propertyId: string
  onClose: () => void
  onUpdate?: () => void
}

export default function PropertyDetail({ propertyId, onClose, onUpdate }: PropertyDetailProps) {
  const [property, setProperty] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [isEditing, setIsEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [uploadingDoc, setUploadingDoc] = useState(false)
  const [deletingPhotoId, setDeletingPhotoId] = useState<string | null>(null)
  const [deletingDocumentId, setDeletingDocumentId] = useState<string | null>(null)
  const [showMapModal, setShowMapModal] = useState(false)
  const { alert, showAlert, closeAlert } = useAlert()
  const { confirm, showConfirm, closeConfirm, handleConfirm } = useConfirm()
  const [editedData, setEditedData] = useState({
    owner: '',
    address: '',
    zone: '',
    price: '',
    status: 'active',
    description: '',
    sensible_notes: ''
  })

  useEffect(() => {
    loadProperty()
  }, [propertyId])

  useEffect(() => {
    if (property) {
      setEditedData({
        owner: property.owner || '',
        address: property.address || '',
        zone: property.zone || '',
        price: property.price ? property.price.toString() : '',
        status: property.status || 'active',
        description: property.description || '',
        sensible_notes: property.sensible_notes || ''
      })
    }
  }, [property])

  const loadProperty = async () => {
    try {
      const data = await getProperty(propertyId)
      setProperty(data)
    } catch (error) {
      console.error('Failed to load property:', error)
    } finally {
      setLoading(false)
    }
  }

  const handleSave = async () => {
    if (!property) return
    
    setSaving(true)
    try {
      const updatePayload: any = {
        owner: editedData.owner || null,
        address: editedData.address || null,
        zone: editedData.zone || null,
        status: editedData.status,
        description: editedData.description || null,
        sensible_notes: editedData.sensible_notes || null
      }
      
      // Parse price - remove any formatting and convert to number
      if (editedData.price && editedData.price.trim()) {
        // Remove currency symbols, spaces, and thousands separators
        let priceStr = editedData.price.trim()
        priceStr = priceStr.replace(/[€$£,\s']/g, '')
        // Replace comma with dot if it's a decimal separator (e.g., "250000,50" -> "250000.50")
        // But preserve dots that are already decimal separators
        if (priceStr.includes(',') && !priceStr.includes('.')) {
          priceStr = priceStr.replace(',', '.')
        }
        const priceNum = parseFloat(priceStr)
        if (!isNaN(priceNum) && priceNum >= 0) {
          updatePayload.price = priceNum
        } else {
          updatePayload.price = null
        }
      } else {
        updatePayload.price = null
      }
      
      await updateProperty(propertyId, updatePayload)
      
      // If address or zone changed, geocode the new address
      const addressChanged = editedData.address !== property.address || editedData.zone !== property.zone
      if (addressChanged && editedData.address && editedData.address.trim() && editedData.address !== "Indirizzo non specificato") {
        try {
          await geocodeProperty(propertyId)
        } catch (geocodeError) {
          // Don't fail the save if geocoding fails, just log it
          console.warn('Geocoding failed after address update:', geocodeError)
        }
      }
      
      await loadProperty()
      setIsEditing(false)
      if (onUpdate) {
        onUpdate()
      }
    } catch (error) {
      console.error('Failed to update property:', error)
      showAlert('Errore', 'Errore durante l\'aggiornamento dell\'immobile', 'error')
    } finally {
      setSaving(false)
    }
  }

  const handleCancel = () => {
    if (property) {
      setEditedData({
        owner: property.owner || '',
        address: property.address || '',
        zone: property.zone || '',
        price: property.price ? property.price.toString() : '',
        status: property.status || 'active',
        description: property.description || '',
        sensible_notes: property.sensible_notes || ''
      })
    }
    setIsEditing(false)
  }

  const handlePhotoSelect = async (fileOrFiles: File | File[]) => {
    const files = Array.isArray(fileOrFiles) ? fileOrFiles : [fileOrFiles]
    
    setUploading(true)
    try {
      // Upload each photo
      for (const file of files) {
        await uploadPropertyPhoto(propertyId, file)
      }
      
      // Reload property to show new photos
      await loadProperty()
      
      if (onUpdate) {
        onUpdate()
      }
      
      showAlert('Successo', `Foto ${files.length > 1 ? 'caricate' : 'caricata'} con successo`, 'success')
    } catch (error: any) {
      console.error('Failed to upload photo:', error)
      showAlert('Errore', `Errore durante il caricamento della foto: ${error.response?.data?.detail || error.message || 'Errore sconosciuto'}`, 'error')
    } finally {
      setUploading(false)
    }
  }

  const handleDeletePhoto = (photoId: string) => {
    showConfirm(
      'Sei sicuro di voler eliminare questa foto? Questa azione non può essere annullata.',
      async () => {
        setDeletingPhotoId(photoId)
        try {
          await deletePropertyPhoto(propertyId, photoId)
          await loadProperty()
          if (onUpdate) {
            onUpdate()
          }
          showAlert('Successo', 'Foto eliminata con successo', 'success')
        } catch (error: any) {
          console.error('Failed to delete photo:', error)
          showAlert('Errore', `Errore durante l'eliminazione della foto: ${error.response?.data?.detail || error.message || 'Errore sconosciuto'}`, 'error')
        } finally {
          setDeletingPhotoId(null)
        }
      },
      'Elimina foto',
      'danger'
    )
  }

  const handleDocumentSelect = async (fileOrFiles: File | File[]) => {
    const files = Array.isArray(fileOrFiles) ? fileOrFiles : [fileOrFiles]
    setUploadingDoc(true)
    try {
      for (const file of files) {
        await uploadPropertyDocument(propertyId, file)
      }
      await loadProperty()
      if (onUpdate) onUpdate()
      showAlert('Successo', `Documento${files.length > 1 ? 'i' : ''} caricato${files.length > 1 ? 'i' : ''} con successo`, 'success')
    } catch (error: any) {
      console.error('Failed to upload document:', error)
      showAlert('Errore', `Errore durante il caricamento del documento: ${error.response?.data?.detail || error.message || 'Errore sconosciuto'}`, 'error')
    } finally {
      setUploadingDoc(false)
    }
  }

  const handleDeleteDocument = (documentId: string) => {
    showConfirm(
      'Eliminare questo documento? Questa azione non può essere annullata.',
      async () => {
        setDeletingDocumentId(documentId)
        try {
          await deletePropertyDocument(propertyId, documentId)
          await loadProperty()
          if (onUpdate) onUpdate()
          showAlert('Successo', 'Documento eliminato con successo', 'success')
        } catch (error: any) {
          console.error('Failed to delete document:', error)
          showAlert('Errore', `Errore durante l\'eliminazione del documento: ${error.response?.data?.detail || error.message || 'Errore sconosciuto'}`, 'error')
        } finally {
          setDeletingDocumentId(null)
        }
      },
      'Elimina documento',
      'danger'
    )
  }

  const getStatusColor = (status: string) => {
    switch (status?.toLowerCase()) {
      case 'active':
      case 'attivo':
        return 'bg-green-500/20 text-green-400'
      case 'visitabile':
        return 'bg-blue-500/20 text-blue-400'
      case 'attesa':
        return 'bg-yellow-500/20 text-yellow-400'
      case 'venduto':
        return 'bg-purple-500/20 text-purple-400'
      case 'affittato':
        return 'bg-cyan-500/20 text-cyan-400'
      case 'inactive':
      case 'inattivo':
        return 'bg-gray-500/20 text-gray-400'
      default:
        return 'bg-gray-500/20 text-gray-400'
    }
  }

  return (
    <div className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50 p-4">
      <div className="bg-dark-200 rounded-xl shadow-2xl w-full max-w-4xl max-h-[90vh] overflow-auto border border-dark-400">
        <div className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-3 p-4 sm:p-6 border-b border-dark-400 sticky top-0 bg-dark-200 z-10">
          <div className="flex flex-wrap items-center gap-2 sm:gap-3">
            <h2 className="text-xl sm:text-2xl font-bold text-white">
              {loading ? 'Caricamento...' : property?.code || 'Immobile'}
            </h2>
            {!loading && property && (
              <span className={`px-3 py-1.5 text-sm rounded-lg font-medium inline-block ${getStatusColor(isEditing ? editedData.status : (property.status || 'active'))}`}>
                {isEditing ? editedData.status : (property.status || 'active')}
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center justify-end gap-2 sm:gap-3">
            {!loading && property && (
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
        
        <div className="p-4 sm:p-6 space-y-6">
          {loading ? (
            <div className="text-center py-12 text-gray-400">Caricamento...</div>
          ) : !property ? (
            <div className="text-center py-12 text-red-400">Immobile non trovato</div>
          ) : (
            <>
              {/* Inline Map - shown if coordinates are available */}
              {property.latitude && property.longitude && (
                <div>
                  <PropertyInlineMap
                    latitude={property.latitude}
                    longitude={property.longitude}
                    address={property.address}
                    code={property.code}
                  />
                </div>
              )}
              
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Proprietario</label>
                  <input
                    type="text"
                    value={isEditing ? editedData.owner : (property.owner || '')}
                    onChange={(e) => setEditedData({ ...editedData, owner: e.target.value })}
                    className="input"
                    readOnly={!isEditing}
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Indirizzo</label>
                  <div className="flex gap-2">
                    <input
                      type="text"
                      value={isEditing ? editedData.address : (property.address || '')}
                      onChange={(e) => setEditedData({ ...editedData, address: e.target.value })}
                      className="input flex-1"
                      readOnly={!isEditing}
                    />
                    {!isEditing && property.latitude && property.longitude && (
                      <button
                        onClick={() => setShowMapModal(true)}
                        className="px-4 py-2 bg-primary-500/20 text-primary-400 hover:bg-primary-500/30 rounded-lg flex items-center gap-2 transition-colors"
                        title="Visualizza sulla mappa"
                      >
                        <MapPinIcon className="w-5 h-5" />
                        <span>Mappa</span>
                      </button>
                    )}
                  </div>
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Zona</label>
                  <input
                    type="text"
                    value={isEditing ? editedData.zone : (property.zone || '')}
                    onChange={(e) => setEditedData({ ...editedData, zone: e.target.value })}
                    className="input"
                    readOnly={!isEditing}
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-gray-300 mb-2">Prezzo</label>
                  <input
                    type="text"
                    value={isEditing ? editedData.price : (property.price ? `€ ${property.price.toLocaleString()}` : '')}
                    onChange={(e) => setEditedData({ ...editedData, price: e.target.value })}
                    className="input"
                    readOnly={!isEditing}
                    placeholder={isEditing ? "Es: 250000" : ""}
                  />
                </div>
                {isEditing && (
                  <div>
                    <label className="block text-sm font-medium text-gray-300 mb-2">Stato</label>
                    <select
                      value={editedData.status}
                      onChange={(e) => setEditedData({ ...editedData, status: e.target.value })}
                      className="input"
                    >
                      <option value="active" className="bg-dark-400">Attivo</option>
                      <option value="visitabile" className="bg-dark-400">Visitabile</option>
                      <option value="attesa" className="bg-dark-400">Attesa</option>
                      <option value="venduto" className="bg-dark-400">Venduto</option>
                      <option value="affittato" className="bg-dark-400">Affittato</option>
                      <option value="inactive" className="bg-dark-400">Inattivo</option>
                    </select>
                  </div>
                )}
              </div>
              
              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Descrizione</label>
                <textarea
                  value={isEditing ? editedData.description : (property.description || '')}
                  onChange={(e) => setEditedData({ ...editedData, description: e.target.value })}
                  rows={4}
                  className="input"
                  readOnly={!isEditing}
                />
              </div>
              
              <div>
                <div className="flex items-center justify-between mb-2">
                  <label className="block text-sm font-medium text-gray-300">Foto</label>
                  {property.billquant_site_visit_id && (
                    <a
                      href={`https://billquant-ai.onrender.com/project/2?query=${property.billquant_site_visit_id}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-xs px-3 py-1.5 bg-primary-500/20 text-primary-400 hover:bg-primary-500/30 rounded-lg border border-primary-500/50 flex items-center gap-2 transition-colors"
                      title="Apri nel Site Planner"
                    >
                      <MapPinIcon className="w-4 h-4" />
                      <span>Site Planner</span>
                    </a>
                  )}
                </div>
                {property.photos && property.photos.length > 0 && (
                  <div className="grid grid-cols-4 gap-4 mb-4">
                    {property.photos.map((photo: any) => (
                      <PropertyPhoto 
                        key={photo.id} 
                        photo={photo}
                        isEditing={isEditing}
                        onDelete={() => handleDeletePhoto(photo.id)}
                      />
                    ))}
                  </div>
                )}
                <PhotoUpload 
                  onPhotoSelect={handlePhotoSelect} 
                  disabled={uploading || isEditing}
                />
                {uploading && (
                  <div className="mt-2 text-sm text-primary-400">
                    <span>Caricamento foto...</span>
                  </div>
                )}
              </div>

              {/* Documents */}
              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Documenti</label>
                {property.documents && property.documents.length > 0 && (
                  <div className="space-y-2 mb-4">
                    {property.documents.map((doc: any) => (
                      <div key={doc.id} className="flex items-center justify-between bg-dark-300 rounded-lg px-3 py-2 border border-dark-400">
                        <a href={doc.url || doc.file_path} target="_blank" rel="noopener noreferrer" className="text-primary-300 hover:text-primary-200 truncate">
                          {doc.file_name}
                        </a>
                        {isEditing && (
                          <button
                            onClick={() => handleDeleteDocument(doc.id)}
                            className="px-2 py-1 text-xs bg-red-500 hover:bg-red-600 text-white rounded-md"
                          >
                            Elimina
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
                <DocumentUpload onSelect={handleDocumentSelect} disabled={uploadingDoc || isEditing} />
                {uploadingDoc && (
                  <div className="mt-2 text-sm text-primary-400">
                    <span>Caricamento documento...</span>
                  </div>
                )}
              </div>
              
              <div>
                <label className="block text-sm font-medium text-gray-300 mb-2">Note</label>
                <textarea
                  value={isEditing ? editedData.sensible_notes : (property.sensible_notes || '')}
                  onChange={(e) => setEditedData({ ...editedData, sensible_notes: e.target.value })}
                  rows={4}
                  className="input"
                  readOnly={!isEditing}
                />
              </div>
            </>
          )}
        </div>
      </div>
      
      {/* Map Modal */}
      {showMapModal && property && (
        <PropertyMapModal
          isOpen={showMapModal}
          onClose={() => setShowMapModal(false)}
          property={property}
        />
      )}
      
      {/* Alert Modal */}
      <AlertModal
        isOpen={alert.isOpen}
        onClose={closeAlert}
        title={alert.title}
        message={alert.message}
        variant={alert.variant}
      />
      
      {/* Confirmation Modal */}
      {confirm.isOpen && confirm.onConfirm && (
        <ConfirmationModal
          isOpen={confirm.isOpen}
          onClose={closeConfirm}
          onConfirm={handleConfirm}
          title={confirm.title}
          message={confirm.message}
          variant={confirm.variant}
        />
      )}
    </div>
  )
}



