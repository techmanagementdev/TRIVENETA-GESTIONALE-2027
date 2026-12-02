'use client'

import { useState } from 'react'
import { format, startOfWeek, addDays, isSameDay, parseISO } from 'date-fns'
import { it } from 'date-fns/locale'

interface Appointment {
  id: string
  property_id?: string
  client_id?: string
  title?: string
  start_time: string
  end_time?: string
  notes?: string
}

interface AgendaViewProps {
  appointments: Appointment[]
  onAddAppointment: (date?: Date) => void
  onSelectAppointment?: (appointmentId: string) => void
  baseDate?: Date
  onNavigate?: (date: Date) => void
  selectedDate?: Date
  onSelectDay?: (date: Date) => void
}

// Generate time slots for full 24 hours (00:00 to 23:30) with 30-minute intervals
const timeSlots = Array.from({ length: 48 }, (_, i) => {
  const hours = Math.floor(i / 2)
  const minutes = (i % 2) * 30
  return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}`
})

const daysOfWeek = ['Lunedì', 'Martedì', 'Mercoledì', 'Giovedì', 'Venerdì', 'Sabato', 'Domenica']

export default function AgendaView({ appointments, onAddAppointment, onSelectAppointment, baseDate, onNavigate, selectedDate, onSelectDay }: AgendaViewProps) {
  const [currentWeek, setCurrentWeek] = useState(baseDate || new Date())
  const weekStart = startOfWeek(currentWeek, { weekStartsOn: 1 })
  const weekDays = Array.from({ length: 7 }, (_, i) => addDays(weekStart, i))

  const isWorkingHourSlot = (timeSlot: string) => {
    const [hStr, mStr] = timeSlot.split(':')
    const h = parseInt(hStr, 10)
    const m = parseInt(mStr, 10)
    const minutes = h * 60 + m
    const start = 9 * 60 // 09:00
    const end = 18 * 60 // 18:00
    return minutes >= start && minutes < end
  }

  const getAppointmentsForSlot = (day: Date, timeSlot: string) => {
    const [hours, minutes] = timeSlot.split(':')
    const slotTime = new Date(day)
    slotTime.setHours(parseInt(hours), parseInt(minutes), 0, 0)
    
    // Only show appointments that START at this exact time slot
    // This prevents duplicates - each appointment appears only once at its start time
    return appointments.filter(apt => {
      const aptDate = parseISO(apt.start_time)
      
      // Check if appointment is on the same day
      if (!isSameDay(aptDate, day)) return false
      
      // Only show if appointment starts at this exact time slot
      return aptDate.getHours() === parseInt(hours) && aptDate.getMinutes() === parseInt(minutes)
    })
  }

  const goPrevWeek = () => {
    const d = new Date(currentWeek.getTime() - 7 * 24 * 60 * 60 * 1000)
    setCurrentWeek(d)
    onNavigate && onNavigate(d)
  }
  const goNextWeek = () => {
    const d = new Date(currentWeek.getTime() + 7 * 24 * 60 * 60 * 1000)
    setCurrentWeek(d)
    onNavigate && onNavigate(d)
  }
  const goToday = () => {
    const d = new Date()
    setCurrentWeek(d)
    onNavigate && onNavigate(d)
  }

  return (
    <div className="card overflow-hidden">
      {/* Removed inner navigation (Oggi/date) from weekly view to avoid duplication; use outer page controls */}
      <div className="grid grid-cols-8 border-b border-dark-400 bg-dark-300">
        <div className="p-4 font-semibold text-gray-300"></div>
        {weekDays.map((day, idx) => {
          const isSelected = selectedDate ? isSameDay(day, selectedDate) : (baseDate ? isSameDay(day, baseDate) : false)
          return (
            <button
              key={idx}
              type="button"
              onClick={() => onSelectDay && onSelectDay(day)}
              className={`p-4 text-center font-semibold transition-colors ${isSelected ? 'bg-primary-600 text-white' : 'text-white bg-primary-500/20 hover:bg-primary-500/30'}`}
              aria-selected={isSelected}
            >
              <div className="text-sm font-medium">{daysOfWeek[idx]}</div>
              <div className={`text-xs mt-1 ${isSelected ? 'text-white/90' : 'text-gray-400'}`}>{format(day, 'd MMM', { locale: it })}</div>
            </button>
          )
        })}
      </div>
      
      <div className="overflow-y-auto max-h-[800px]">
        {timeSlots.map((timeSlot) => (
          <div key={timeSlot} className="grid grid-cols-8 border-b border-dark-400 hover:bg-dark-300 transition-colors">
            <div className="p-2 text-sm text-gray-400 bg-dark-300 border-r border-dark-400">
              {timeSlot}
            </div>
            {weekDays.map((day, dayIdx) => {
              const slotAppointments = getAppointmentsForSlot(day, timeSlot)
              const isSelectedColumn = selectedDate ? isSameDay(day, selectedDate) : (baseDate ? isSameDay(day, baseDate) : false)
              return (
                <div
                  key={dayIdx}
                  className={`p-1 border-l border-r min-h-[60px] cursor-pointer hover:bg-dark-300/50 transition-colors ${isWorkingHourSlot(timeSlot) ? 'bg-dark-300/20' : ''} ${isSelectedColumn ? 'bg-primary-600/10 border-primary-500' : 'border-dark-400'}`}
                  style={isWorkingHourSlot(timeSlot) ? {
                    backgroundImage: 'repeating-linear-gradient(315deg, rgba(255,255,255,0.08) 0px, rgba(255,255,255,0.08) 1px, transparent 1px, transparent 6px)'
                  } : undefined}
                  onClick={() => {
                    const [hours, minutes] = timeSlot.split(':')
                    const date = new Date(day)
                    date.setHours(parseInt(hours), parseInt(minutes), 0, 0)
                    onAddAppointment(date)
                  }}
                >
                  {slotAppointments.map((apt) => {
                    const startTime = format(parseISO(apt.start_time), 'HH:mm')
                    const endTime = apt.end_time ? format(parseISO(apt.end_time), 'HH:mm') : null
                    const timeDisplay = endTime ? `${startTime} - ${endTime}` : startTime
                    
                    return (
                      <div
                        key={apt.id}
                        className={`text-white text-xs p-2 rounded-lg mb-1 shadow-md transition-colors cursor-pointer ${isSelectedColumn ? 'bg-primary-600 hover:bg-primary-500' : 'bg-primary-500 hover:bg-primary-600'}`}
                        onClick={(e) => {
                          e.stopPropagation()
                          if (onSelectAppointment) {
                            onSelectAppointment(apt.id)
                          }
                        }}
                      >
                        <div className="font-medium">{apt.title || 'Appuntamento'}</div>
                        <div className="text-xs opacity-90 mt-0.5">{timeDisplay}</div>
                        {apt.notes && (
                          <div className="text-xs opacity-75 mt-1 truncate">{apt.notes}</div>
                        )}
                      </div>
                    )
                  })}
                </div>
              )
            })}
          </div>
        ))}
      </div>
    </div>
  )
}



