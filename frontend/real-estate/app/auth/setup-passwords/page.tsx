"use client"

import { useState } from 'react'
import { useRouter } from 'next/navigation'

export default function SetupPasswordsRealEstate() {
  const router = useRouter()
  const [realPassword, setRealPassword] = useState('')
  const [purgePassword, setPurgePassword] = useState('')
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const apiUrl = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000'

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    setMessage('')
    try {
      const token = typeof window !== 'undefined' ? localStorage.getItem('access_token') : null
      if (!token) throw new Error('Not authenticated')
      const res = await fetch(`${apiUrl}/api/auth/register/real-estate/complete-passwords`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify({ real_password: realPassword, purge_password: purgePassword })
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) throw new Error((data && data.detail) || 'Failed to set passwords')
      setMessage('Passwords set. Redirecting...')
      setTimeout(() => { router.push('/'); router.refresh() }, 500)
    } catch (err: any) {
      setError(err.message)
    }
  }

  return (
    <div className="min-h-screen bg-dark-50 flex items-center justify-center py-12 px-4 sm:px-6 lg:px-8">
      <div className="max-w-md w-full space-y-8">
        {error && <div className="bg-red-900/20 border-l-4 border-red-500 text-red-300 px-4 py-3 rounded-lg">{error}</div>}
        {message && <div className="bg-green-900/20 border-l-4 border-green-500 text-green-300 px-4 py-3 rounded-lg">{message}</div>}
        <form onSubmit={onSubmit} className="bg-dark-200 p-6 rounded-xl border border-dark-300 space-y-4">
          <input type="password" className="w-full p-2 rounded bg-dark-300 text-white" placeholder="Real password" value={realPassword} onChange={e=>setRealPassword(e.target.value)} />
          <input type="password" className="w-full p-2 rounded bg-dark-300 text-white" placeholder="Purge password" value={purgePassword} onChange={e=>setPurgePassword(e.target.value)} />
          <button type="submit" className="w-full bg-primary-600 hover:bg-primary-500 text-white font-semibold py-2 rounded">Save</button>
        </form>
      </div>
    </div>
  )
}
