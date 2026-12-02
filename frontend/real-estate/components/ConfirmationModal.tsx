"use client"

import { XMarkIcon, ExclamationTriangleIcon, CheckCircleIcon } from '@heroicons/react/24/outline'
import React from 'react'

type ConfirmVariant = 'danger' | 'primary' | 'secondary'

interface ConfirmationModalProps {
	isOpen: boolean
	onClose: () => void
	onConfirm: () => void | Promise<void>
	title?: string
	message?: string | React.ReactNode
	confirmText?: string
	cancelText?: string
	variant?: ConfirmVariant
	loading?: boolean
}

export default function ConfirmationModal({
	isOpen,
	onClose,
	onConfirm,
	title = 'Conferma',
	message = '',
	confirmText = 'Conferma',
	cancelText = 'Annulla',
	variant = 'primary',
	loading = false
}: ConfirmationModalProps) {
	if (!isOpen) return null

	const variantClasses = {
		primary: 'btn-primary',
		secondary: 'btn-secondary',
		danger: 'px-4 py-2 bg-red-600 hover:bg-red-700 text-white rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed'
	}

	const Icon = variant === 'danger' ? ExclamationTriangleIcon : CheckCircleIcon
	const badge = variant === 'danger' ? 'bg-red-500/20 text-red-400' : 'bg-blue-500/20 text-blue-400'

	return (
		<div className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50 p-4" role="dialog" aria-modal="true">
			<div className="card w-full max-w-lg shadow-2xl border border-dark-400">
				<div className="flex justify-between items-center p-6 border-b border-dark-400">
					<div className="flex items-center gap-3">
						<span className={`inline-flex items-center justify-center w-9 h-9 rounded-lg ${badge}`}>
							<Icon className="w-6 h-6" />
						</span>
						<h2 className="text-xl font-bold text-white">{title}</h2>
					</div>
					<button onClick={onClose} className="text-gray-400 hover:text-white transition-colors" aria-label="Chiudi">
						<XMarkIcon className="w-6 h-6" />
					</button>
				</div>

				<div className="p-6">
					{typeof message === 'string' ? (
						<p className="text-gray-200 whitespace-pre-line">{message}</p>
					) : (
						message
					)}
				</div>

				<div className="flex justify-end gap-3 p-6 pt-0">
					<button onClick={onClose} className="btn-secondary" disabled={loading}>{cancelText}</button>
					<button onClick={onConfirm} className={variantClasses[variant]} disabled={loading}>
						{loading ? 'Attendere...' : confirmText}
					</button>
				</div>
			</div>
		</div>
	)
}

