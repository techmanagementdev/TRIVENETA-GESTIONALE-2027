'use client'

import { addDays, endOfMonth, endOfWeek, format, isSameDay, isSameMonth, parseISO, startOfMonth, startOfWeek } from 'date-fns'
import { it } from 'date-fns/locale'

interface Appointment {
  id: string
  title?: string
  start_time: string
  end_time?: string
}

interface MonthViewProps {
  appointments: Appointment[]
  date: Date
  onSelectDate: (day: Date) => void
  onAddAppointment: (date?: Date) => void
  onNavigate?: (date: Date) => void
}

export default function MonthView({ appointments, date, onSelectDate, onAddAppointment, onNavigate }: MonthViewProps) {
  const monthStart = startOfMonth(date)
  const monthEnd = endOfMonth(date)
  const gridStart = startOfWeek(monthStart, { weekStartsOn: 1 })
  const gridEnd = endOfWeek(monthEnd, { weekStartsOn: 1 })

  const days: Date[] = []
  for (let d = gridStart; d <= gridEnd; d = addDays(d, 1)) days.push(d)

  // Navigation handled by outer page controls; internal selectors removed

  const getDayAppointments = (day: Date) => appointments.filter(a => isSameDay(parseISO(a.start_time), day))

  return (
    <div className="card overflow-hidden">
      <div className="grid grid-cols-7 border-t border-dark-400">
        {['Lun','Mar','Mer','Gio','Ven','Sab','Dom'].map((label) => (
          <div key={label} className="p-2 text-xs font-semibold text-gray-300 bg-dark-300 border-r border-dark-400 text-center">
            {label}
          </div>
        ))}
      </div>
      <div className="grid grid-cols-7">
        {days.map((day, idx) => {
          const inMonth = isSameMonth(day, monthStart)
          const dayApts = getDayAppointments(day)
          return (
            <div
              key={idx}
              className={`border border-dark-400 p-2 min-h-[110px] ${inMonth ? 'bg-dark-200' : 'bg-dark-300/40'} hover:bg-dark-300/60 transition-colors cursor-pointer`}
              onClick={() => onSelectDate(day)}
            >
              <div className="flex items-center justify-between">
                <span className={`text-sm ${inMonth ? 'text-white' : 'text-gray-400'}`}>{format(day, 'd')}</span>
                <button
                  className="text-xs px-2 py-0.5 bg-primary-600 text-white rounded"
                  onClick={(e) => { e.stopPropagation(); onAddAppointment(new Date(day)) }}
                >
                  +
                </button>
              </div>
              {dayApts.slice(0, 2).map(a => (
                <div key={a.id} className="mt-2 text-[11px] text-white bg-primary-600/70 px-2 py-1 rounded truncate">
                  {format(parseISO(a.start_time), 'HH:mm')} · {a.title || 'App.'}
                </div>
              ))}
              {dayApts.length > 2 && (
                <div className="mt-1 text-[10px] text-gray-300">+{dayApts.length - 2} altro</div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
