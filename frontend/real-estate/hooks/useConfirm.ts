"use client"

import { useState } from 'react'

type ConfirmVariant = 'danger' | 'primary' | 'secondary'

interface ConfirmState {
	isOpen: boolean
	title: string
	message: string
	confirmText?: string
	variant?: ConfirmVariant
	loading?: boolean
	onConfirm?: () => void | Promise<void>
}

export function useConfirm() {
	const [confirm, setConfirm] = useState<ConfirmState>({
		isOpen: false,
		title: 'Conferma',
		message: '',
		confirmText: 'Conferma',
		variant: 'primary',
		loading: false,
		onConfirm: undefined,
	})

	const showConfirm = (
		message: string,
		onConfirm: () => void | Promise<void>,
		confirmText: string = 'Conferma',
		variant: ConfirmVariant = 'primary',
		title: string = 'Conferma'
	) => {
		setConfirm({ isOpen: true, title, message, confirmText, variant, loading: false, onConfirm })
	}

	const closeConfirm = () => setConfirm((prev) => ({ ...prev, isOpen: false }))

	const handleConfirm = async () => {
		if (!confirm.onConfirm) return
		setConfirm((prev) => ({ ...prev, loading: true }))
		try {
			await confirm.onConfirm()
		} finally {
			setConfirm((prev) => ({ ...prev, loading: false, isOpen: false }))
		}
	}

	return { confirm, showConfirm, closeConfirm, handleConfirm }
}

