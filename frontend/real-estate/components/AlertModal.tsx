"use client"

import { XMarkIcon, CheckCircleIcon, ExclamationTriangleIcon, InformationCircleIcon, XCircleIcon } from '@heroicons/react/24/outline'
import React from 'react'

type AlertVariant = 'success' | 'error' | 'warning' | 'info'

interface AlertModalProps {
	isOpen: boolean
	onClose: () => void
	title?: string
	message?: string | React.ReactNode
	variant?: AlertVariant
}

const variantStyles: Record<AlertVariant, { icon: React.ElementType; ring: string; text: string; badge: string }> = {
	success: {
		icon: CheckCircleIcon,
		ring: 'ring-green-500/30',
		text: 'text-green-400',
		badge: 'bg-green-500/20 text-green-400'
	},
	error: {
		icon: XCircleIcon,
		ring: 'ring-red-500/30',
		text: 'text-red-400',
		badge: 'bg-red-500/20 text-red-400'
	},
	warning: {
		icon: ExclamationTriangleIcon,
		ring: 'ring-yellow-500/30',
		text: 'text-yellow-400',
		badge: 'bg-yellow-500/20 text-yellow-400'
	},
	info: {
		icon: InformationCircleIcon,
		ring: 'ring-blue-500/30',
		text: 'text-blue-400',
		badge: 'bg-blue-500/20 text-blue-400'
	}
}

export default function AlertModal({ isOpen, onClose, title = 'Avviso', message = '', variant = 'info' }: AlertModalProps) {
	if (!isOpen) return null

	const styles = variantStyles[variant]
	const Icon = styles.icon

	return (
		<div className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50 p-4" role="dialog" aria-modal="true">
			<div className={`card w-full max-w-lg shadow-2xl border border-dark-400 ring-1 ${styles.ring}`}>
				<div className="flex justify-between items-center p-6 border-b border-dark-400">
					<div className="flex items-center gap-3">
						<span className={`inline-flex items-center justify-center w-9 h-9 rounded-lg ${styles.badge}`}>
							<Icon className="w-6 h-6" />
						</span>
						<div>
							<h2 className="text-xl font-bold text-white">{title}</h2>
							<p className={`text-sm ${styles.text} mt-1 capitalize`}>{variant}</p>
						</div>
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
					<button onClick={onClose} className="btn-primary">Chiudi</button>
				</div>
			</div>
		</div>
	)
}

