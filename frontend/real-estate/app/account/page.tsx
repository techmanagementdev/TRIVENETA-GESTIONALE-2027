'use client'

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import Sidebar from '@/components/Sidebar'
import TopNav from '@/components/TopNav'
import AuthGuard from '@/components/AuthGuard'
import { deleteCurrentUserAccount, getCurrentUser, logout, updateCurrentUser } from '@/lib/api'
import {
  ExclamationTriangleIcon,
  EyeIcon,
  EyeSlashIcon,
  LockClosedIcon,
  UserCircleIcon,
  XMarkIcon,
} from '@heroicons/react/24/outline'

function SectionCard({ icon, title, children }: { icon: React.ReactNode; title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-2xl border border-dark-400 bg-dark-200 overflow-hidden">
      <div className="flex items-center gap-3 px-6 py-4 border-b border-dark-400/60 bg-dark-300/30">
        <span className="flex items-center justify-center w-8 h-8 rounded-lg bg-primary-500/15 text-primary-400">
          {icon}
        </span>
        <h2 className="text-base font-semibold text-white">{title}</h2>
      </div>
      <div className="p-6 space-y-5">
        {children}
      </div>
    </div>
  )
}

function Field({ id, label, type = 'text', value, onChange, disabled, autoComplete, placeholder, hint }: {
  id: string; label: string; type?: string; value: string; onChange: (v: string) => void;
  disabled?: boolean; autoComplete?: string; placeholder?: string; hint?: string
}) {
  return (
    <div>
      <label htmlFor={id} className="block text-sm font-medium text-gray-300 mb-2">{label}</label>
      <input
        id={id}
        type={type}
        value={value}
        onChange={e => onChange(e.target.value)}
        disabled={disabled}
        autoComplete={autoComplete}
        placeholder={placeholder}
        className="w-full px-4 py-3 rounded-xl bg-dark-300 border border-dark-400 text-white text-sm placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-primary-500/60 focus:border-primary-500/50 disabled:opacity-50 transition-colors"
      />
      {hint && <p className="mt-1.5 text-xs text-gray-500">{hint}</p>}
    </div>
  )
}

function MsgBanner({ msg }: { msg: { type: 'ok' | 'err'; text: string } | null }) {
  if (!msg) return null
  return (
    <div className={`px-4 py-3 rounded-xl text-sm ${
      msg.type === 'ok'
        ? 'bg-emerald-500/15 text-emerald-200 border border-emerald-500/30'
        : 'bg-red-500/15 text-red-200 border border-red-500/30'
    }`}>
      {msg.text}
    </div>
  )
}

export default function AccountPage() {
  const [fullName, setFullName]       = useState('')
  const [email, setEmail]             = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [showNewPassword, setShowNewPassword] = useState(false)
  const [showDeletePassword, setShowDeletePassword] = useState(false)
  const [loading, setLoading]         = useState(true)
  const [savingProfile, setSavingProfile] = useState(false)
  const [savingPassword, setSavingPassword] = useState(false)
  const [profileMsg, setProfileMsg]   = useState<{ type: 'ok' | 'err'; text: string } | null>(null)
  const [passwordMsg, setPasswordMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null)

  const [deleteOpen, setDeleteOpen]       = useState(false)
  const [deletePassword, setDeletePassword] = useState('')
  const [deleting, setDeleting]           = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const me = await getCurrentUser()
      setFullName(me.full_name ?? '')
      setEmail(me.email ?? '')
    } catch {
      setProfileMsg({ type: 'err', text: 'Impossibile caricare il profilo.' })
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const handleSaveProfile = async () => {
    setSavingProfile(true)
    setProfileMsg(null)
    try {
      await updateCurrentUser({ full_name: fullName, email, app: 'real-estate' })
      await load()
      setProfileMsg({ type: 'ok', text: 'Informazioni aggiornate.' })
    } catch (err: unknown) {
      const detail = (err as any)?.response?.data?.detail
      setProfileMsg({ type: 'err', text: typeof detail === 'string' ? detail : 'Salvataggio non riuscito.' })
    } finally {
      setSavingProfile(false)
    }
  }

  const handleSavePassword = async () => {
    if (!newPassword.trim()) {
      setPasswordMsg({ type: 'err', text: 'Inserisci la nuova password.' })
      return
    }
    setSavingPassword(true)
    setPasswordMsg(null)
    try {
      await updateCurrentUser({ app: 'real-estate', new_password: newPassword.trim() })
      setNewPassword('')
      setShowNewPassword(false)
      setPasswordMsg({ type: 'ok', text: 'Password aggiornata.' })
    } catch (err: unknown) {
      const detail = (err as any)?.response?.data?.detail
      setPasswordMsg({ type: 'err', text: typeof detail === 'string' ? detail : 'Modifica password non riuscita.' })
    } finally {
      setSavingPassword(false)
    }
  }

  const handleDeleteConfirm = async () => {
    if (!deletePassword.trim()) return
    setDeleting(true)
    try {
      await deleteCurrentUserAccount(deletePassword)
      logout()
    } catch (err: unknown) {
      const detail = (err as any)?.response?.data?.detail
      setPasswordMsg({ type: 'err', text: typeof detail === 'string' ? detail : 'Eliminazione non riuscita.' })
      setDeleteOpen(false)
    } finally {
      setDeleting(false)
    }
  }

  return (
    <AuthGuard>
      <div className="flex min-h-screen h-screen bg-dark-50">
        <Sidebar />
        <div className="flex-1 flex flex-col overflow-hidden min-w-0">
          <TopNav />
          <main className="flex-1 overflow-auto bg-dark-50 min-w-0">
            <div className="max-w-2xl mx-auto px-4 sm:px-6 py-8">
              <div className="mb-8">
                <h1 className="text-3xl font-bold text-white mb-1">Denominare</h1>
                <p className="text-gray-400 text-sm">Gestisci le impostazioni del tuo account</p>
              </div>

              {loading && (
                <div className="flex items-center justify-center py-16">
                  <div className="flex items-center gap-3 text-gray-400">
                    <div className="w-5 h-5 rounded-full border-2 border-primary-500 border-t-transparent animate-spin" />
                    <span className="text-sm">Caricamento…</span>
                  </div>
                </div>
              )}

              {!loading && (
                <div className="space-y-6">

                  {/* ── Informazioni account ─────────────────────────────── */}
                  <SectionCard icon={<UserCircleIcon className="w-5 h-5" />} title="Informazioni account">
                    <MsgBanner msg={profileMsg} />
                    <Field id="re-acc-full-name" label="Nome e cognome" value={fullName} onChange={setFullName}
                      disabled={savingProfile} autoComplete="name" />
                    <Field id="re-acc-email" label="Email" type="email" value={email} onChange={setEmail}
                      disabled={savingProfile} autoComplete="email" />
                    <div className="flex justify-end pt-1">
                      <button
                        type="button"
                        onClick={handleSaveProfile}
                        disabled={savingProfile}
                        className="px-5 py-2.5 rounded-xl bg-primary-600 text-white text-sm font-semibold hover:bg-primary-500 disabled:opacity-50 transition-colors"
                      >
                        {savingProfile ? 'Salvataggio…' : 'Salva informazioni'}
                      </button>
                    </div>
                  </SectionCard>

                  {/* ── Sicurezza — cambio password ──────────────────────── */}
                  <SectionCard icon={<LockClosedIcon className="w-5 h-5" />} title="Sicurezza">
                    <MsgBanner msg={passwordMsg} />
                    <div>
                      <label htmlFor="re-acc-password" className="block text-sm font-medium text-gray-300 mb-2">Nuova password</label>
                      <div className="relative">
                        <input
                          id="re-acc-password"
                          type={showNewPassword ? 'text' : 'password'}
                          value={newPassword}
                          onChange={e => setNewPassword(e.target.value)}
                          disabled={savingPassword}
                          autoComplete="new-password"
                          placeholder="Lascia vuoto per non cambiare"
                          className="w-full px-4 py-3 pr-11 rounded-xl bg-dark-300 border border-dark-400 text-white text-sm placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-primary-500/60 focus:border-primary-500/50 disabled:opacity-50 transition-colors"
                        />
                        <button
                          type="button"
                          onClick={() => setShowNewPassword(v => !v)}
                          className="absolute inset-y-0 right-0 flex items-center px-3 text-gray-400 hover:text-white transition-colors"
                          tabIndex={-1}
                          aria-label={showNewPassword ? 'Nascondi password' : 'Mostra password'}
                        >
                          {showNewPassword ? <EyeSlashIcon className="w-5 h-5" /> : <EyeIcon className="w-5 h-5" />}
                        </button>
                      </div>
                    </div>
                    <div className="flex justify-end pt-1">
                      <button
                        type="button"
                        onClick={handleSavePassword}
                        disabled={savingPassword || !newPassword.trim()}
                        className="px-5 py-2.5 rounded-xl bg-primary-600 text-white text-sm font-semibold hover:bg-primary-500 disabled:opacity-50 transition-colors"
                      >
                        {savingPassword ? 'Aggiornamento…' : 'Aggiorna password'}
                      </button>
                    </div>
                  </SectionCard>

                  {/* ── Zona pericolo ────────────────────────────────────── */}
                  <div className="rounded-2xl border border-red-500/20 bg-red-500/5 p-6">
                    <div className="flex items-start justify-between gap-4">
                      <div>
                        <h3 className="text-base font-semibold text-red-300 mb-1">Elimina account</h3>
                        <p className="text-sm text-gray-400">Questa azione è permanente e non può essere annullata.</p>
                      </div>
                      <button
                        type="button"
                        onClick={() => { setDeleteOpen(true); setDeletePassword(''); setShowDeletePassword(false) }}
                        className="shrink-0 px-4 py-2 rounded-xl border border-red-500/40 text-red-300 text-sm font-medium hover:bg-red-500/15 transition-colors"
                      >
                        Elimina account
                      </button>
                    </div>
                  </div>

                  <p className="text-xs text-gray-500 pt-2">
                    <Link href="/" className="text-primary-400 hover:underline">
                      Torna alla home
                    </Link>
                  </p>

                </div>
              )}
            </div>
          </main>
        </div>
      </div>

      {/* ── Delete modal ──────────────────────────────────────────────────── */}
      {deleteOpen && (
        <div className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center z-50 p-4"
          role="dialog" aria-modal aria-labelledby="re-delete-account-title">
          <div className="w-full max-w-md rounded-2xl border border-dark-400 bg-dark-200 shadow-2xl overflow-hidden">
            <div className="flex items-center justify-between px-6 py-4 border-b border-dark-400">
              <div className="flex items-center gap-3">
                <span className="flex items-center justify-center w-9 h-9 rounded-xl bg-red-500/20 text-red-400">
                  <ExclamationTriangleIcon className="w-5 h-5" />
                </span>
                <h2 id="re-delete-account-title" className="text-lg font-bold text-white">Conferma eliminazione</h2>
              </div>
              <button type="button" onClick={() => !deleting && setDeleteOpen(false)} className="text-gray-400 hover:text-white transition-colors">
                <XMarkIcon className="w-5 h-5" />
              </button>
            </div>
            <div className="px-6 py-5 space-y-4">
              <p className="text-sm text-gray-300 leading-relaxed">
                Sei sicuro di voler eliminare definitivamente il tuo account? Tutti i dati verranno rimossi e non potranno essere recuperati.
              </p>
              <div>
                <label htmlFor="re-delete-password" className="block text-sm font-medium text-gray-300 mb-2">Password attuale</label>
                <div className="relative">
                  <input
                    id="re-delete-password"
                    type={showDeletePassword ? 'text' : 'password'}
                    autoComplete="current-password"
                    value={deletePassword}
                    onChange={e => setDeletePassword(e.target.value)}
                    className="w-full px-4 py-3 pr-11 rounded-xl bg-dark-300 border border-dark-400 text-white text-sm focus:outline-none focus:ring-2 focus:ring-red-500/50"
                  />
                  <button
                    type="button"
                    onClick={() => setShowDeletePassword(v => !v)}
                    className="absolute inset-y-0 right-0 flex items-center px-3 text-gray-400 hover:text-white transition-colors"
                    tabIndex={-1}
                    aria-label={showDeletePassword ? 'Nascondi password' : 'Mostra password'}
                  >
                    {showDeletePassword ? <EyeSlashIcon className="w-5 h-5" /> : <EyeIcon className="w-5 h-5" />}
                  </button>
                </div>
              </div>
            </div>
            <div className="flex justify-end gap-3 px-6 py-4 border-t border-dark-400">
              <button type="button" onClick={() => setDeleteOpen(false)} disabled={deleting}
                className="px-4 py-2.5 rounded-xl border border-dark-400 text-sm text-gray-200 hover:bg-dark-300 transition-colors disabled:opacity-50">
                Annulla
              </button>
              <button type="button" onClick={handleDeleteConfirm} disabled={deleting || !deletePassword.trim()}
                className="px-4 py-2.5 rounded-xl bg-red-600 text-white text-sm font-semibold hover:bg-red-700 transition-colors disabled:opacity-50">
                {deleting ? 'Eliminazione…' : 'Elimina definitivamente'}
              </button>
            </div>
          </div>
        </div>
      )}
    </AuthGuard>
  )
}
