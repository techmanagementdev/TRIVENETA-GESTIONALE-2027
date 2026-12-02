"use client"

import { useState } from 'react'
import { useRouter } from 'next/navigation'

export default function LoginPage() {
  const router = useRouter()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPhrase, setConfirmPhrase] = useState('')
  const [requireConfirm, setRequireConfirm] = useState(false)
  const [error, setError] = useState<string>('')

  const apiUrl = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000'

  const completeRealEstateLogin = async (accessToken: string) => {
    try {
      const meRes = await fetch(`${apiUrl}/api/auth/me`, {
        headers: { 'Authorization': `Bearer ${accessToken}` }
      })
      if (meRes.ok) {
        const me = await meRes.json()
        if (me.is_superuser && (!me.re_has_real || !me.re_has_purge)) {
          router.push('/auth/setup-passwords')
          router.refresh()
          return
        }
      }
    } catch {}
    router.push('/')
    router.refresh()
  }

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    try {
      const res = await fetch(`${apiUrl}/api/auth/login/real-estate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password, confirm_phrase: confirmPhrase || undefined }),
      })
      const data = await res.json()
      if (!res.ok) {
        if (res.status === 400) {
          setRequireConfirm(true)
          setError('Additional confirmation required')
          return
        }
        throw new Error((typeof data.detail === 'string' && data.detail) || 'Login failed')
      }
      localStorage.setItem('access_token', data.access_token)
      await completeRealEstateLogin(data.access_token)
    } catch (err: any) {
      setError(err.message)
    }
  }

  return (
    <div className="min-h-screen bg-dark-50 flex items-center justify-center py-12 px-4 sm:px-6 lg:px-8">
      <div className="max-w-md w-full space-y-8">
        {error && <div className="bg-red-900/20 border-l-4 border-red-500 text-red-300 px-4 py-3 rounded-lg">{error}</div>}
        <form onSubmit={onSubmit} className="bg-dark-200 p-6 rounded-xl border border-dark-300 space-y-4">
          <input className="w-full p-2 rounded bg-dark-300 text-white" placeholder="Email" value={email} onChange={e=>setEmail(e.target.value)} />
          <input type="password" className="w-full p-2 rounded bg-dark-300 text-white" placeholder="Password" value={password} onChange={e=>setPassword(e.target.value)} />
          {requireConfirm && (
            <input className="w-full p-2 rounded bg-dark-300 text-white" placeholder="Additional confirmation" value={confirmPhrase} onChange={e=>setConfirmPhrase(e.target.value)} />
          )}
          <button type="submit" className="w-full bg-primary-600 hover:bg-primary-500 text-white font-semibold py-2 rounded">Login</button>
        </form>
      </div>
    </div>
  )
}
