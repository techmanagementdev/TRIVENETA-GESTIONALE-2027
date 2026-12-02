'use client'

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'

/** Must match account page cleanup after delete */
export const DENOMINARE_STORAGE_KEY = 'real_estate_show_denominare'

type DenominareVisibilityContextValue = {
  showDenominare: boolean
}

const DenominareVisibilityContext = createContext<DenominareVisibilityContextValue | null>(null)

export function DenominareVisibilityProvider({ children }: { children: ReactNode }) {
  const [showDenominare, setShowDenominare] = useState(false)

  useEffect(() => {
    try {
      setShowDenominare(sessionStorage.getItem(DENOMINARE_STORAGE_KEY) === '1')
    } catch {
      setShowDenominare(false)
    }
  }, [])

  const toggle = useCallback(() => {
    setShowDenominare((prev) => {
      const next = !prev
      try {
        sessionStorage.setItem(DENOMINARE_STORAGE_KEY, next ? '1' : '0')
      } catch {
        /* private mode / disabled storage */
      }
      return next
    })
  }, [])

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.repeat) return
      const isE = e.code === 'KeyE'
      const isChord = (e.metaKey || e.ctrlKey) && e.altKey && !e.shiftKey && isE
      if (!isChord) return
      e.preventDefault()
      e.stopPropagation()
      toggle()
    }
    document.addEventListener('keydown', onKeyDown, { capture: true })
    return () => document.removeEventListener('keydown', onKeyDown, { capture: true })
  }, [toggle])

  const value = useMemo(() => ({ showDenominare }), [showDenominare])

  return (
    <DenominareVisibilityContext.Provider value={value}>{children}</DenominareVisibilityContext.Provider>
  )
}

export function useDenominareVisibility(): DenominareVisibilityContextValue {
  const ctx = useContext(DenominareVisibilityContext)
  if (!ctx) {
    throw new Error('useDenominareVisibility must be used within DenominareVisibilityProvider')
  }
  return ctx
}
