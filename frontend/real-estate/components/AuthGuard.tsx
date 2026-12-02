'use client'

import { useEffect, useState } from 'react'
import { useRouter, usePathname } from 'next/navigation'
import { getCurrentUser } from '@/lib/api'

interface AuthGuardProps {
  children: React.ReactNode
}

function isTokenExpired(token: string): boolean {
  try {
    const payloadPart = token.split('.')[1]
    if (!payloadPart) return true
    const base64 = payloadPart.replace(/-/g, '+').replace(/_/g, '/')
    const normalized = base64.padEnd(Math.ceil(base64.length / 4) * 4, '=')
    const payload = JSON.parse(atob(normalized)) as { exp?: number }
    if (!payload.exp) return false
    return payload.exp <= Math.floor(Date.now() / 1000)
  } catch {
    return true
  }
}

export default function AuthGuard({ children }: AuthGuardProps) {
  const router = useRouter()
  const pathname = usePathname()
  const [loading, setLoading] = useState(true)
  const [authenticated, setAuthenticated] = useState(false)

  useEffect(() => {
    checkAuth()
  }, [])

  const checkAuth = async () => {
    const token = localStorage.getItem('access_token')
    if (!token) {
      router.replace('/login')
      setLoading(false)
      return
    }

    if (isTokenExpired(token)) {
      localStorage.removeItem('access_token')
      if (pathname !== '/login') {
        router.replace('/login')
      }
      setLoading(false)
      return
    }

    try {
      await getCurrentUser()
      setAuthenticated(true)
    } catch (error: any) {
      // Token is invalid or expired
      localStorage.removeItem('access_token')
      if (pathname !== '/login') {
        router.replace('/login')
      }
    } finally {
      setLoading(false)
    }
  }

  // Wait for auth check to complete before showing content
  if (loading) {
    return (
      <div className="min-h-screen bg-dark-50 flex items-center justify-center">
        <div className="text-white">Caricamento...</div>
      </div>
    )
  }

  // Only show content if authenticated
  if (!authenticated) {
    return null // Will redirect to login
  }

  return <>{children}</>
}

