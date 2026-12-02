'use client'

import { useEffect, useRef } from 'react'
import { refreshSessionIfNeeded } from '@/lib/api'

const ACTIVE_IDLE_WINDOW_MS = 10 * 60 * 1000
const ACTIVITY_THROTTLE_MS = 15 * 1000
const CHECK_INTERVAL_MS = 60 * 1000

function isAuthPath(pathname: string): boolean {
  return (
    pathname === '/login' ||
    pathname === '/auth/login' ||
    pathname === '/auth/register' ||
    pathname === '/auth/setup-passwords'
  )
}

export default function SessionActivityKeepAlive() {
  const lastActivityRef = useRef<number>(Date.now())

  useEffect(() => {
    const markActivity = () => {
      const now = Date.now()
      if (now - lastActivityRef.current >= ACTIVITY_THROTTLE_MS) {
        lastActivityRef.current = now
      }
    }

    const events: Array<keyof WindowEventMap> = ['pointerdown', 'keydown', 'scroll', 'touchstart']
    for (const eventName of events) {
      window.addEventListener(eventName, markActivity, { passive: true })
    }

    return () => {
      for (const eventName of events) {
        window.removeEventListener(eventName, markActivity)
      }
    }
  }, [])

  useEffect(() => {
    let cancelled = false

    const shouldKeepAlive = () => {
      const token = localStorage.getItem('access_token')
      if (!token) return false
      if (isAuthPath(window.location.pathname)) return false
      const idleFor = Date.now() - lastActivityRef.current
      return idleFor <= ACTIVE_IDLE_WINDOW_MS
    }

    const tryRefresh = async () => {
      if (cancelled || !shouldKeepAlive()) return
      await refreshSessionIfNeeded()
    }

    const onFocus = () => {
      void tryRefresh()
    }
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        void tryRefresh()
      }
    }

    window.addEventListener('focus', onFocus)
    document.addEventListener('visibilitychange', onVisibilityChange)

    const intervalId = window.setInterval(() => {
      if (document.visibilityState !== 'visible') return
      void tryRefresh()
    }, CHECK_INTERVAL_MS)

    void tryRefresh()

    return () => {
      cancelled = true
      window.removeEventListener('focus', onFocus)
      document.removeEventListener('visibilitychange', onVisibilityChange)
      window.clearInterval(intervalId)
    }
  }, [])

  return null
}
