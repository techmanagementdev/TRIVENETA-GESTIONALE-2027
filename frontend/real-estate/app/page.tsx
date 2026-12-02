'use client'

import { useState, useEffect } from 'react'
import Sidebar from '@/components/Sidebar'
import TopNav from '@/components/TopNav'
import AgendaView from '@/components/AgendaView'
import TimelineBar from '@/components/TimelineBar'
import MonthView from '@/components/MonthView'
import AppointmentModal from '@/components/AppointmentModal'
import AppointmentDetail from '@/components/AppointmentDetail'
import AuthGuard from '@/components/AuthGuard'
import { getAppointments } from '@/lib/api'

export default function Home() {
  const [appointments, setAppointments] = useState([])
  const [viewMode, setViewMode] = useState<'day' | 'week' | 'month'>('day')
  const [isModalOpen, setIsModalOpen] = useState(false)
  const [selectedDate, setSelectedDate] = useState<Date | null>(null)
  const [selectedAppointmentId, setSelectedAppointmentId] = useState<string | null>(null)
  const [currentDate, setCurrentDate] = useState<Date>(new Date())

  useEffect(() => {
    loadAppointments()
  }, [])

  const loadAppointments = async () => {
    try {
      const data = await getAppointments()
      setAppointments(data)
    } catch (error) {
      console.error('Failed to load appointments:', error)
    }
  }

  const handleAddAppointment = (date?: Date) => {
    setSelectedDate(date || null)
    setIsModalOpen(true)
  }

  const handleCloseModal = () => {
    setIsModalOpen(false)
    setSelectedDate(null)
    loadAppointments()
  }

  const handleSelectAppointment = (appointmentId: string) => {
    setSelectedAppointmentId(appointmentId)
  }

  const handleCloseDetail = () => {
    setSelectedAppointmentId(null)
    loadAppointments()
  }

  const handleDeleteAppointment = () => {
    setSelectedAppointmentId(null)
    loadAppointments()
  }

  return (
    <AuthGuard>
      <div className="flex h-screen bg-dark-50">
        <Sidebar />
        <div className="flex-1 flex flex-col overflow-hidden">
          <TopNav />
          <main className="flex-1 overflow-auto bg-dark-50">
          <div className="p-4 sm:p-6 max-w-7xl mx-auto">
            <div className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-4 mb-6">
              <div>
                <h1 className="text-2xl sm:text-3xl font-bold text-white">AGENDA</h1>
                <p className="text-sm text-gray-400 mt-1">Gestisci i tuoi appuntamenti</p>
              </div>
            </div>
            {/* View navigation */}
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 mb-4">
              <div className="flex flex-wrap items-center gap-2 sm:gap-3">
                <div className="bg-dark-300/60 border border-dark-400 rounded-lg overflow-hidden flex-shrink-0">
                  <div className="flex text-sm">
                    {['day','week','month'].map((m) => (
                      <button
                        key={m}
                        onClick={() => setViewMode(m as 'day'|'week'|'month')}
                        className={`px-3 py-1.5 ${viewMode===m ? 'bg-primary-600 text-white' : 'text-gray-300 hover:bg-dark-400'}`}
                      >
                        {m === 'day' ? 'Giorno' : m === 'week' ? 'Settimana' : 'Mese'}
                      </button>
                    ))}
                  </div>
                </div>
                <button
                  onClick={() => handleAddAppointment()}
                  className="bg-primary-500 hover:bg-primary-600 text-white rounded-md px-3 py-1.5 text-sm flex items-center gap-1 flex-shrink-0"
                >
                  <span className="text-base">+</span>
                  <span className="text-sm">Aggiungi Appuntamento</span>
                </button>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  onClick={() => setCurrentDate(new Date(currentDate.getTime() - (viewMode === 'day' ? 1 : viewMode === 'week' ? 7 : 30) * 24 * 60 * 60 * 1000))}
                  className="px-3 py-1 bg-dark-300 hover:bg-dark-400 text-white rounded"
                  title="Precedente"
                >
                  ←
                </button>
                <button
                  onClick={() => setCurrentDate(new Date())}
                  className="px-3 py-1 bg-dark-300 hover:bg-dark-400 text-white rounded text-sm"
                  title="Oggi"
                >
                  Oggi
                </button>
                <button
                  onClick={() => setCurrentDate(new Date(currentDate.getTime() + (viewMode === 'day' ? 1 : viewMode === 'week' ? 7 : 30) * 24 * 60 * 60 * 1000))}
                  className="px-3 py-1 bg-dark-300 hover:bg-dark-400 text-white rounded"
                  title="Successivo"
                >
                  →
                </button>
                <input
                  type="date"
                  value={currentDate.toISOString().slice(0,10)}
                  onChange={(e) => setCurrentDate(new Date(e.target.value))}
                  className="px-2 py-1 bg-dark-300 border border-dark-400 rounded text-white text-sm"
                />
              </div>
            </div>

            {viewMode === 'day' && (
              <TimelineBar
                appointments={appointments}
                date={selectedDate || currentDate}
                onSelectAppointment={handleSelectAppointment}
              />
            )}
            {viewMode === 'day' && (
              <div className="mt-6">
                <AgendaView 
                  appointments={appointments}
                  onAddAppointment={handleAddAppointment}
                  onSelectAppointment={handleSelectAppointment}
                  baseDate={currentDate}
                  onNavigate={(d) => setCurrentDate(d)}
                  selectedDate={selectedDate || currentDate}
                  onSelectDay={(d) => { setSelectedDate(d); setCurrentDate(d); }}
                />
              </div>
            )}
            {viewMode === 'week' && (
              <AgendaView 
                appointments={appointments}
                onAddAppointment={handleAddAppointment}
                onSelectAppointment={handleSelectAppointment}
                baseDate={currentDate}
                onNavigate={(d) => setCurrentDate(d)}
              />
            )}
            {viewMode === 'month' && (
              <MonthView
                appointments={appointments}
                date={currentDate}
                onSelectDate={(d) => { setCurrentDate(d); setViewMode('day') }}
                onAddAppointment={handleAddAppointment}
                onNavigate={(d) => setCurrentDate(d)}
              />
            )}
          </div>
          </main>
        </div>
        {isModalOpen && (
          <AppointmentModal
            isOpen={isModalOpen}
            onClose={handleCloseModal}
            selectedDate={selectedDate}
          />
        )}
        {selectedAppointmentId && (
          <AppointmentDetail
            appointmentId={selectedAppointmentId}
            onClose={handleCloseDetail}
            onUpdate={handleCloseDetail}
            onDelete={handleDeleteAppointment}
          />
        )}
      </div>
    </AuthGuard>
  )
}




