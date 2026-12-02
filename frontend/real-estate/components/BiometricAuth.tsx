'use client'

import { useState } from 'react'
import { FingerPrintIcon } from '@heroicons/react/24/outline'

interface BiometricAuthProps {
  onSuccess: (token: string, deviceId: string) => void
  onError: (error: string) => void
  mode: 'register' | 'login'
  deviceId?: string
}

export default function BiometricAuth({ onSuccess, onError, mode, deviceId }: BiometricAuthProps) {
  const [loading, setLoading] = useState(false)
  const API_URL = process.env.NEXT_PUBLIC_API_URL
  const requireApi = () => {
    if (!API_URL) {
      onError('API URL not configured. Set NEXT_PUBLIC_API_URL.')
      return false
    }
    return true
  }
  
  // Auto-generate device name from browser/OS info (anonymous)
  const getDeviceName = () => {
    if (typeof window === 'undefined') return 'Device'
    const ua = navigator.userAgent
    const platform = navigator.platform || 'Unknown'
    // Generate a simple identifier without personal info
    const deviceType = /Mobile|Android|iPhone|iPad/.test(ua) ? 'Mobile' : 'Desktop'
    return `${deviceType} Device`
  }

  const isWebAuthnSupported = () => {
    return typeof window !== 'undefined' && 
           'PublicKeyCredential' in window &&
           typeof PublicKeyCredential !== 'undefined'
  }

  const handleBiometricRegister = async () => {
    if (!isWebAuthnSupported()) {
      onError('Biometric authentication is not supported on this device/browser')
      return
    }

    setLoading(true)
    try {
      if (!requireApi()) return
      const startResponse = await fetch(`${API_URL}/api/biometric/register/start`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ device_name: getDeviceName() })
      })

      if (!startResponse.ok) {
        throw new Error('Failed to start registration')
      }

      const { challenge, options, device_id, temp_user_id } = await startResponse.json()
      localStorage.setItem('device_id', device_id)

      // Helper to decode base64url to Uint8Array
      const base64urlDecode = (str: string): Uint8Array => {
        let base64 = str.replace(/-/g, '+').replace(/_/g, '/')
        while (base64.length % 4) {
          base64 += '='
        }
        const binary = atob(base64)
        return Uint8Array.from(binary, c => c.charCodeAt(0))
      }

      const publicKeyCredentialCreationOptions = {
        ...options,
        challenge: base64urlDecode(options.challenge),
        user: {
          ...options.user,
          id: base64urlDecode(options.user.id),
        },
        pubKeyCredParams: options.pubKeyCredParams || [
          { type: 'public-key', alg: -7 },
          { type: 'public-key', alg: -257 },
        ],
      }

      const credential = await navigator.credentials.create({
        publicKey: publicKeyCredentialCreationOptions
      }) as PublicKeyCredential

      if (!credential) {
        throw new Error('Failed to create credential')
      }

      // Helper function to encode ArrayBuffer to base64url
      const base64urlEncode = (buffer: ArrayBuffer): string => {
        const bytes = new Uint8Array(buffer)
        let binary = ''
        for (let i = 0; i < bytes.length; i++) {
          binary += String.fromCharCode(bytes[i])
        }
        return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=/g, '')
      }

      const response = credential.response as AuthenticatorAttestationResponse
      const credentialData = {
        id: credential.id,
        rawId: base64urlEncode(credential.rawId),
        response: {
          clientDataJSON: base64urlEncode(response.clientDataJSON),
          attestationObject: base64urlEncode(response.attestationObject),
        },
        type: credential.type,
      }

      const completeResponse = await fetch(`${API_URL}/api/biometric/register/complete`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          challenge,
          credential: credentialData,
          device_id,
          temp_user_id,
          device_name: getDeviceName()
        })
      })

      if (!completeResponse.ok) {
        const error = await completeResponse.json()
        throw new Error(error.detail || 'Registration failed')
      }

      const result = await completeResponse.json()
      onSuccess(result.access_token, result.device_id)
    } catch (error: any) {
      onError(error.message || 'Biometric registration failed')
    } finally {
      setLoading(false)
    }
  }

  const handleBiometricLogin = async () => {
    if (!isWebAuthnSupported()) {
      onError('Biometric authentication is not supported on this device/browser')
      return
    }

    if (!deviceId) {
      onError('Device ID not found. Please register first.')
      return
    }

    setLoading(true)
    try {
      if (!requireApi()) return
      const startResponse = await fetch(`${API_URL}/api/biometric/login/start`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ device_id: deviceId })
      })

      if (!startResponse.ok) {
        throw new Error('Failed to start authentication')
      }

      const { challenge, options } = await startResponse.json()

      // Helper to decode base64url to Uint8Array
      const base64urlDecode = (str: string): Uint8Array => {
        let base64 = str.replace(/-/g, '+').replace(/_/g, '/')
        while (base64.length % 4) {
          base64 += '='
        }
        const binary = atob(base64)
        return Uint8Array.from(binary, c => c.charCodeAt(0))
      }

      const { allowCredentials: allowFromServer, ...optionRest } = options
      const mappedAllowCredentials = Array.isArray(allowFromServer) && allowFromServer.length > 0
        ? allowFromServer.map((cred: { id: string; type?: string; transports?: string[] }) => ({
            ...cred,
            id: base64urlDecode(cred.id),
          }))
        : undefined

      const publicKeyCredentialRequestOptions: PublicKeyCredentialRequestOptions = {
        ...optionRest,
        challenge: base64urlDecode(options.challenge),
        ...(mappedAllowCredentials ? { allowCredentials: mappedAllowCredentials } : {}),
      }

      const credential = await navigator.credentials.get({
        publicKey: publicKeyCredentialRequestOptions
      }) as PublicKeyCredential

      if (!credential) {
        throw new Error('Failed to get credential')
      }

      // Helper function to encode ArrayBuffer to base64url
      const base64urlEncode = (buffer: ArrayBuffer | null): string | null => {
        if (!buffer) return null
        const bytes = new Uint8Array(buffer)
        let binary = ''
        for (let i = 0; i < bytes.length; i++) {
          binary += String.fromCharCode(bytes[i])
        }
        return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=/g, '')
      }

      const response = credential.response as AuthenticatorAssertionResponse
      const credentialData = {
        id: credential.id,
        rawId: base64urlEncode(credential.rawId),
        response: {
          clientDataJSON: base64urlEncode(response.clientDataJSON),
          authenticatorData: base64urlEncode(response.authenticatorData),
          signature: base64urlEncode(response.signature),
          userHandle: response.userHandle ? base64urlEncode(response.userHandle) : null,
        },
        type: credential.type,
      }

      const completeResponse = await fetch(`${API_URL}/api/biometric/login/complete`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          challenge,
          credential: credentialData,
          device_id: deviceId
        })
      })

      if (!completeResponse.ok) {
        const error = await completeResponse.json()
        throw new Error(error.detail || 'Authentication failed')
      }

      const result = await completeResponse.json()
      onSuccess(result.access_token, result.device_id)
    } catch (error: any) {
      onError(error.message || 'Biometric authentication failed')
    } finally {
      setLoading(false)
    }
  }

  if (!isWebAuthnSupported()) {
    return (
      <div className="bg-yellow-50 border border-yellow-200 rounded-lg p-4">
        <p className="text-sm text-yellow-800">
          Biometric authentication is not supported on this device or browser.
          Please use email/password authentication instead.
        </p>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <button
        onClick={mode === 'register' ? handleBiometricRegister : handleBiometricLogin}
        disabled={loading}
        className="w-full bg-primary-600 hover:bg-primary-700 text-white font-semibold px-6 py-3 rounded-lg shadow-md flex items-center justify-center gap-3 disabled:opacity-50 disabled:cursor-not-allowed transition-all duration-200"
      >
        {loading ? (
          <span>Processing...</span>
        ) : (
          <>
            <FingerPrintIcon className="w-5 h-5" />
            <span>
              {mode === 'register' 
                ? 'Register' 
                : 'Login'}
            </span>
          </>
        )}
      </button>
    </div>
  )
}
