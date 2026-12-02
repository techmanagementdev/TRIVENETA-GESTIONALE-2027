"use client"

import { useState } from 'react'
import { XMarkIcon } from '@heroicons/react/24/outline'
import { createProperty, geocodeProperty } from '@/lib/api'
import AlertModal from './AlertModal'

interface PropertyCreateModalProps {
	isOpen: boolean
	onClose: () => void
	onSuccess?: () => void
}

export default function PropertyCreateModal({ isOpen, onClose, onSuccess }: PropertyCreateModalProps) {
	const [formData, setFormData] = useState({
		code: '',
		owner: '',
		address: '',
		zone: '',
		price: '',
		status: 'active',
		property_type: '',
		rooms: '',
		description: '',
		sensible_notes: ''
	})
	const [loading, setLoading] = useState(false)
	const [alertModal, setAlertModal] = useState<{ isOpen: boolean; title: string; message: string; variant: 'success' | 'error' | 'warning' | 'info' }>({
		isOpen: false,
		title: '',
		message: '',
		variant: 'info'
	})

	const reset = () => {
		setFormData({
			code: '',
			owner: '',
			address: '',
			zone: '',
			price: '',
			status: 'active',
			property_type: '',
			rooms: '',
			description: '',
			sensible_notes: ''
		})
	}

	const handleSubmit = async (e: React.FormEvent) => {
		e.preventDefault()
		setLoading(true)
		try {
			const payload: any = {
				code: formData.code?.trim(),
				owner: formData.owner?.trim() || null,
				address: formData.address?.trim(),
				zone: formData.zone?.trim() || null,
				status: formData.status || 'active',
				description: formData.description?.trim() || null,
				sensible_notes: formData.sensible_notes?.trim() || null,
				property_type: formData.property_type?.trim() || null,
			}

			// Parse price
			if (formData.price && formData.price.trim()) {
				let priceStr = formData.price.trim().replace(/[€$£,\s']/g, '')
				if (priceStr.includes(',') && !priceStr.includes('.')) {
					priceStr = priceStr.replace(',', '.')
				}
				const priceNum = parseFloat(priceStr)
				payload.price = !isNaN(priceNum) && priceNum >= 0 ? priceNum : null
			} else {
				payload.price = null
			}

			// Parse rooms
			if (formData.rooms && formData.rooms.trim()) {
				const roomsNum = parseInt(formData.rooms.trim(), 10)
				payload.rooms = !isNaN(roomsNum) && roomsNum >= 0 ? roomsNum : null
			} else {
				payload.rooms = null
			}

			if (!payload.code) {
				throw new Error('Il codice è obbligatorio')
			}
			if (!payload.address || payload.address === 'Indirizzo non specificato') {
				throw new Error("L'indirizzo è obbligatorio")
			}

			const created = await createProperty(payload)

			// Attempt geocoding if address provided
			if (created?.id && payload.address) {
				try {
					await geocodeProperty(created.id)
				} catch (geoErr) {
					console.warn('Geocoding failed after property creation:', geoErr)
				}
			}

			setAlertModal({
				isOpen: true,
				title: 'Successo',
				message: 'Immobile creato correttamente',
				variant: 'success'
			})
			if (onSuccess) onSuccess()
			setTimeout(() => {
				setAlertModal((prev) => ({ ...prev, isOpen: false }))
				onClose()
				reset()
			}, 600)
		} catch (error: any) {
			console.error('Failed to create property:', error)
			const detail = error?.response?.data?.detail || error?.message
			setAlertModal({
				isOpen: true,
				title: 'Errore',
				message: detail || 'Errore durante la creazione dell\'immobile',
				variant: 'error'
			})
		} finally {
			setLoading(false)
		}
	}

	if (!isOpen) return null

	return (
		<div className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50 p-4">
			<div className="card w-full max-w-3xl shadow-2xl border border-dark-400">
				<div className="flex justify-between items-center p-6 border-b border-dark-400">
					<div>
						<h2 className="text-2xl font-bold text-white">Nuovo Immobile</h2>
						<p className="text-sm text-gray-400 mt-1">Crea un nuovo immobile</p>
					</div>
					<button onClick={() => { onClose(); reset(); }} className="text-gray-400 hover:text-white transition-colors">
						<XMarkIcon className="w-6 h-6" />
					</button>
				</div>

				<form onSubmit={handleSubmit} className="p-6 space-y-6">
					<div className="grid grid-cols-2 gap-4">
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Codice</label>
							<input
								type="text"
								value={formData.code}
								onChange={(e) => setFormData({ ...formData, code: e.target.value })}
								className="input"
								placeholder="Es: APT-001"
								required
							/>
						</div>
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Proprietario</label>
							<input
								type="text"
								value={formData.owner}
								onChange={(e) => setFormData({ ...formData, owner: e.target.value })}
								className="input"
								placeholder="Nome proprietario"
							/>
						</div>
						<div className="col-span-2">
							<label className="block text-sm font-medium text-gray-300 mb-2">Indirizzo</label>
							<input
								type="text"
								value={formData.address}
								onChange={(e) => setFormData({ ...formData, address: e.target.value })}
								className="input"
								placeholder="Via, numero civico, città"
								required
							/>
						</div>
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Zona</label>
							<input
								type="text"
								value={formData.zone}
								onChange={(e) => setFormData({ ...formData, zone: e.target.value })}
								className="input"
								placeholder="Es: Centro Storico"
							/>
						</div>
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Prezzo</label>
							<input
								type="text"
								value={formData.price}
								onChange={(e) => setFormData({ ...formData, price: e.target.value })}
								className="input"
								placeholder="Es: 250000"
							/>
						</div>
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Stato</label>
							<select
								value={formData.status}
								onChange={(e) => setFormData({ ...formData, status: e.target.value })}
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
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Tipo Immobile</label>
							<input
								type="text"
								value={formData.property_type}
								onChange={(e) => setFormData({ ...formData, property_type: e.target.value })}
								className="input"
								placeholder="Es: Appartamento, Villa"
							/>
						</div>
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Stanze</label>
							<input
								type="number"
								value={formData.rooms}
								onChange={(e) => setFormData({ ...formData, rooms: e.target.value })}
								className="input"
								placeholder="Es: 3"
								min={0}
							/>
						</div>
					</div>

					<div>
						<label className="block text-sm font-medium text-gray-300 mb-2">Descrizione</label>
						<textarea
							value={formData.description}
							onChange={(e) => setFormData({ ...formData, description: e.target.value })}
							rows={4}
							className="input"
							placeholder="Dettagli aggiuntivi sull'immobile"
						/>
					</div>

					<div>
						<label className="block text-sm font-medium text-gray-300 mb-2">Note Sensibili</label>
						<textarea
							value={formData.sensible_notes}
							onChange={(e) => setFormData({ ...formData, sensible_notes: e.target.value })}
							rows={3}
							className="input"
							placeholder="Note riservate (non verranno mostrate pubblicamente)"
						/>
					</div>

					<div className="flex justify-end gap-4 pt-4 border-t border-dark-400">
						<button type="button" onClick={() => { onClose(); reset(); }} className="btn-secondary">Annulla</button>
						<button type="submit" disabled={loading} className="btn-primary disabled:opacity-50 disabled:cursor-not-allowed">
							{loading ? 'Creazione...' : 'Crea Immobile'}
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

