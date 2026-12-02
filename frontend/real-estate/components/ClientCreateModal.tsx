"use client"

import { useState } from 'react'
import { XMarkIcon } from '@heroicons/react/24/outline'
import { createClient, geocodeClient } from '@/lib/api'
import AlertModal from './AlertModal'

interface ClientCreateModalProps {
	isOpen: boolean
	onClose: () => void
	onSuccess?: () => void
}

export default function ClientCreateModal({ isOpen, onClose, onSuccess }: ClientCreateModalProps) {
	const [formData, setFormData] = useState({
		first_name: '',
		last_name: '',
		phone: '',
		email: '',
		area_of_interest: '',
		budget: '',
		transaction_type: '',
		notes: ''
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
			first_name: '',
			last_name: '',
			phone: '',
			email: '',
			area_of_interest: '',
			budget: '',
			transaction_type: '',
			notes: ''
		})
	}

	const handleSubmit = async (e: React.FormEvent) => {
		e.preventDefault()
		setLoading(true)
		try {
			const payload: any = {
				first_name: formData.first_name?.trim() || null,
				last_name: formData.last_name?.trim() || null,
				phone: formData.phone?.trim() || null,
				email: formData.email?.trim() || null,
				area_of_interest: formData.area_of_interest?.trim() || null,
				notes: formData.notes?.trim() || null,
				transaction_type: formData.transaction_type ? formData.transaction_type : null,
			}

			if (formData.budget && formData.budget.trim()) {
				let budgetStr = formData.budget.trim().replace(/[€$£,\s']/g, '')
				if (budgetStr.includes(',') && !budgetStr.includes('.')) {
					budgetStr = budgetStr.replace(',', '.')
				}
				const budgetNum = parseFloat(budgetStr)
				payload.budget = !isNaN(budgetNum) && budgetNum >= 0 ? budgetNum : null
			} else {
				payload.budget = null
			}

			const created = await createClient(payload)

			// Attempt geocoding if area_of_interest provided
			if (created?.id && payload.area_of_interest) {
				try {
					await geocodeClient(created.id)
				} catch (geoErr) {
					// Non-blocking
					console.warn('Geocoding failed after client creation:', geoErr)
				}
			}

			setAlertModal({
				isOpen: true,
				title: 'Successo',
				message: 'Cliente creato correttamente',
				variant: 'success'
			})

			// Callback for refresh
			if (onSuccess) onSuccess()
			// Close modal shortly after success
			setTimeout(() => {
				setAlertModal((prev) => ({ ...prev, isOpen: false }))
				onClose()
				reset()
			}, 600)
		} catch (error: any) {
			console.error('Failed to create client:', error)
			const detail = error?.response?.data?.detail
			setAlertModal({
				isOpen: true,
				title: 'Errore',
				message: detail || 'Errore durante la creazione del cliente',
				variant: 'error'
			})
		} finally {
			setLoading(false)
		}
	}

	if (!isOpen) return null

	return (
		<div className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50 p-4">
			<div className="card w-full max-w-2xl shadow-2xl border border-dark-400">
				<div className="flex justify-between items-center p-6 border-b border-dark-400">
					<div>
						<h2 className="text-2xl font-bold text-white">Nuovo Cliente</h2>
						<p className="text-sm text-gray-400 mt-1">Crea un nuovo cliente</p>
					</div>
					<button onClick={() => { onClose(); reset(); }} className="text-gray-400 hover:text-white transition-colors">
						<XMarkIcon className="w-6 h-6" />
					</button>
				</div>

				<form onSubmit={handleSubmit} className="p-6 space-y-6">
					<div className="grid grid-cols-2 gap-4">
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Nome</label>
							<input
								type="text"
								value={formData.first_name}
								onChange={(e) => setFormData({ ...formData, first_name: e.target.value })}
								className="input"
								placeholder="Nome"
								required
							/>
						</div>
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Cognome</label>
							<input
								type="text"
								value={formData.last_name}
								onChange={(e) => setFormData({ ...formData, last_name: e.target.value })}
								className="input"
								placeholder="Cognome"
							/>
						</div>
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Telefono</label>
							<input
								type="text"
								value={formData.phone}
								onChange={(e) => setFormData({ ...formData, phone: e.target.value })}
								className="input"
								placeholder="Es: +39 333 1234567"
								required
							/>
						</div>
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Email</label>
							<input
								type="email"
								value={formData.email}
								onChange={(e) => setFormData({ ...formData, email: e.target.value })}
								className="input"
								placeholder="esempio@dominio.it"
							/>
						</div>
						<div className="col-span-2">
							<label className="block text-sm font-medium text-gray-300 mb-2">Zona di Interesse</label>
							<input
								type="text"
								value={formData.area_of_interest}
								onChange={(e) => setFormData({ ...formData, area_of_interest: e.target.value })}
								className="input"
								placeholder="Es: Trento, Centro Storico"
							/>
						</div>
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Budget</label>
							<input
								type="text"
								value={formData.budget}
								onChange={(e) => setFormData({ ...formData, budget: e.target.value })}
								className="input"
								placeholder="Es: 250000"
							/>
						</div>
						<div>
							<label className="block text-sm font-medium text-gray-300 mb-2">Operazione</label>
							<select
								value={formData.transaction_type}
								onChange={(e) => setFormData({ ...formData, transaction_type: e.target.value })}
								className="input"
							>
								<option value="" className="bg-dark-400">Non specificato</option>
								<option value="buy" className="bg-dark-400">Acquisto</option>
								<option value="rent" className="bg-dark-400">Affitto</option>
							</select>
						</div>
					</div>

					<div>
						<label className="block text-sm font-medium text-gray-300 mb-2">Note</label>
						<textarea
							value={formData.notes}
							onChange={(e) => setFormData({ ...formData, notes: e.target.value })}
							rows={4}
							className="input"
						/>
					</div>

					<div className="flex justify-end gap-4 pt-4 border-t border-dark-400">
						<button type="button" onClick={() => { onClose(); reset(); }} className="btn-secondary">Annulla</button>
						<button type="submit" disabled={loading} className="btn-primary disabled:opacity-50 disabled:cursor-not-allowed">
							{loading ? 'Creazione...' : 'Crea Cliente'}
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

