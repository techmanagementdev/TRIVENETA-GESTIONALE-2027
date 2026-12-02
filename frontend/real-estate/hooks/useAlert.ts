"use client"

import { useState } from 'react'

type AlertVariant = 'success' | 'error' | 'warning' | 'info'

interface AlertState {
	isOpen: boolean
	title: string
	message: string
	variant: AlertVariant
}

export function useAlert() {
	const [alert, setAlert] = useState<AlertState>({
		isOpen: false,
		title: '',
		message: '',
		variant: 'info',
	})

	const showAlert = (title: string, message: string, variant: AlertVariant = 'info') => {
		setAlert({ isOpen: true, title, message, variant })
	}

	const closeAlert = () => setAlert((prev) => ({ ...prev, isOpen: false }))

	return { alert, showAlert, closeAlert }
}

