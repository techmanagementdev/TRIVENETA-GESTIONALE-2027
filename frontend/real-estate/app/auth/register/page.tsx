"use client"

import { useState } from 'react'

export default function RegisterRealEstatePage() {
  const [email, setEmail] = useState('')
  const [fullName, setFullName] = useState('')
  const [mockPassword, setMockPassword] = useState('')
  const [message, setMessage] = useState<string>('')
  const [error, setError] = useState<string>('')

  const apiUrl = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000'

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    setMessage('')
    try {
      const res = await fetch(`${apiUrl}/api/auth/register/real-estate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email,
          full_name: fullName,
          mock_password: mockPassword,
        }),
      })
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || 'Registration failed')
      setMessage('Real Estate: registered successfully. Token issued for mock mode.')
      localStorage.setItem('access_token', data.access_token)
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
          <input className="w-full p-2 rounded bg-dark-300 text-white" placeholder="Email" value={email} onChange={e=>setEmail(e.target.value)} />
          <input className="w-full p-2 rounded bg-dark-300 text-white" placeholder="Full Name" value={fullName} onChange={e=>setFullName(e.target.value)} />
          <input type="password" className="w-full p-2 rounded bg-dark-300 text-white" placeholder="Password" value={mockPassword} onChange={e=>setMockPassword(e.target.value)} />
          <button type="submit" className="w-full bg-primary-600 hover:bg-primary-500 text-white font-semibold py-2 rounded">Register</button>
        </form>
      </div>
    </div>
  )
}
