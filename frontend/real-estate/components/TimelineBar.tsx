'use client'

import { useMemo, useRef, useState, useEffect } from 'react'
import { format, parseISO, isSameDay, addMinutes } from 'date-fns'
import { it } from 'date-fns/locale'

interface Contact {
  id: string
  first_name?: string
  last_name?: string
}

interface Appointment {
  id: string
  contact?: Contact
  title?: string
  start_time: string
  end_time?: string
  meeting_id?: string
}

interface TimelineBarProps {
  appointments: Appointment[]
  date?: Date
  onSelectAppointment?: (appointmentId: string) => void
}

const minutesFromMidnight = (d: Date) => d.getHours() * 60 + d.getMinutes()

export default function TimelineBar({ appointments, date = new Date(), onSelectAppointment }: TimelineBarProps) {
  const [pxPerMinute, setPxPerMinute] = useState<number>(1)
  const containerRef = useRef<HTMLDivElement | null>(null)
  const [openClusterIndex, setOpenClusterIndex] = useState<number | null>(null)

  const dayAppointments = useMemo(() => {
    return appointments
      .filter(a => isSameDay(parseISO(a.start_time), date))
      .sort((a, b) => parseISO(a.start_time).getTime() - parseISO(b.start_time).getTime())
  }, [appointments, date])

  useEffect(() => {
    const el = containerRef.current
    if (!el) return
    const width = 1440 * pxPerMinute
    const defaultMinute = dayAppointments.length > 0
      ? minutesFromMidnight(parseISO(dayAppointments[0].start_time))
      : 12 * 60
    const targetX = defaultMinute * pxPerMinute - el.clientWidth / 2
    el.scrollLeft = Math.max(0, Math.min(width - el.clientWidth, targetX))
  }, [pxPerMinute, dayAppointments])

  const majorTickMinutes = 60
  const minorTickMinutes = 5
  const totalMinutes = 24 * 60
  const totalWidth = totalMinutes * pxPerMinute
  const lineTop = 84 // baseline timeline line from top
  const barHeight = 40 // slot height
  const bottomPadding = 40 // space below baseline for ticks/labels

  // Working hours (09:00–18:00) background band
  const workStartMinute = 9 * 60
  const workEndMinute = 18 * 60
  const workX = workStartMinute * pxPerMinute
  const workW = (workEndMinute - workStartMinute) * pxPerMinute

  const zoomIn = () => setPxPerMinute(v => Math.min(3, Number((v + 0.25).toFixed(2))))
  const zoomOut = () => setPxPerMinute(v => Math.max(0.5, Number((v - 0.25).toFixed(2))))

  return (
    <div className="card mb-6">
      <div className="flex items-center justify-between px-4 py-3 border-b border-dark-400">
        <div className="text-white font-medium">
          {format(date, 'd MMM yyyy', { locale: it })}
        </div>
        <div className="flex items-center gap-2">
          <button onClick={zoomOut} className="btn-secondary px-2 py-1">−</button>
          <button onClick={zoomIn} className="btn-secondary px-2 py-1">+</button>
        </div>
      </div>

      <div ref={containerRef} className="overflow-x-auto whitespace-nowrap">
        <div className="relative min-w-full" style={{ width: `${totalWidth}px`, height: `${lineTop + bottomPadding}px` }}>
          {/* Working hours lighter background */}
          <div
            className="absolute inset-y-0 pointer-events-none bg-dark-300/25"
            style={{
              left: `${workX}px`,
              width: `${workW}px`,
              backgroundImage: `repeating-linear-gradient(315deg, rgba(255,255,255,0.08) 0px, rgba(255,255,255,0.08) 1px, transparent 1px, transparent 6px)`
            }}
          />
          <div className="absolute left-0 right-0" style={{ top: `${lineTop}px` }}>
            <div className="h-px bg-dark-400" />
          </div>

          {Array.from({ length: Math.floor(totalMinutes / minorTickMinutes) + 1 }, (_, i) => {
            const m = i * minorTickMinutes
            const x = m * pxPerMinute
            const isMajor = m % majorTickMinutes === 0
            return (
              <div key={`tick-${m}`} className="absolute" style={{ left: `${x}px`, top: isMajor ? `${lineTop + 4}px` : `${lineTop + 8}px` }}>
                <div className={`w-px ${isMajor ? 'h-4 bg-dark-300' : 'h-2 bg-dark-400'}`} />
                {isMajor && (
                  <div className="text-xs text-gray-300 mt-0.5 -translate-x-1/2">
                    {String(Math.floor(m / 60)).padStart(2, '0')}:{String(m % 60).padStart(2, '0')}
                  </div>
                )}
              </div>
            )
          })}

          {(() => {
            type TimedApt = Appointment & { startMinute: number; endMinute: number; start: Date; end: Date }
            const timed: TimedApt[] = dayAppointments.map((apt) => {
              const start = parseISO(apt.start_time)
              const end = apt.end_time ? parseISO(apt.end_time) : addMinutes(start, 30)
              const startMinute = minutesFromMidnight(start)
              const endMinute = Math.max(startMinute + 5, minutesFromMidnight(end))
              return { ...apt, startMinute, endMinute, start, end }
            }).sort((a, b) => a.startMinute - b.startMinute)

            const clusters: { startMinute: number; endMinute: number; appointments: TimedApt[] }[] = []
            for (const apt of timed) {
              const last = clusters[clusters.length - 1]
              if (last && apt.startMinute <= last.endMinute) {
                last.appointments.push(apt)
                last.endMinute = Math.max(last.endMinute, apt.endMinute)
              } else {
                clusters.push({ startMinute: apt.startMinute, endMinute: apt.endMinute, appointments: [apt] })
              }
            }

            return clusters.map((cluster, cIdx) => {
              const x = cluster.startMinute * pxPerMinute
              const w = Math.max(12, (cluster.endMinute - cluster.startMinute) * pxPerMinute)
              const isGroup = cluster.appointments.length > 1
              if (!isGroup) {
                const apt = cluster.appointments[0]
                const hasRecording = !!apt.meeting_id
                const timeLabel = `${format(apt.start, 'HH:mm')}–${format(apt.end, 'HH:mm')}`
                return (
                  <div
                    key={apt.id}
                    className="absolute group cursor-pointer"
                    style={{ left: `${x}px`, top: `${lineTop - barHeight}px`, width: `${w}px` }}
                    onClick={() => onSelectAppointment && onSelectAppointment(apt.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        onSelectAppointment && onSelectAppointment(apt.id)
                      }
                    }}
                    role="button"
                    tabIndex={0}
                    title={`${apt.title || 'Appuntamento'} • ${timeLabel}`}
                  >
                    {/* Time label above the slot */}
                    <div className="absolute -translate-x-1/2 z-10" style={{ left: '50%', top: `-${20 + 22}px` }}>
                      <span className="ml-auto text-[12px] text-white/80 pl-2">{timeLabel}</span>
                    </div>
                    <div className="absolute left-1/2 -translate-x-1/2 bg-primary-600" style={{ top: `-${20}px`, width: '1px', height: '20px' }} />
                    <div className="rounded-md bg-primary-600/80 group-hover:bg-primary-500 transition-colors shadow-sm border border-primary-500 flex items-center px-2" style={{ height: `${barHeight}px` }}>
                      <span className="text-[12px] text-white truncate">
                        {apt.title || 'Appuntamento'}
                      </span>
                      {hasRecording && <span className="ml-1 text-[10px] bg-white/20 px-1 rounded">🎙️</span>}
                    </div>
                  </div>
                )
              }
              // Grouped cluster rendering with count and popover
              const open = openClusterIndex === cIdx
              const start = cluster.appointments[0].start
              const end = new Date(Math.max(...cluster.appointments.map(a => a.end.getTime())))
              const timeLabel = `${format(start, 'HH:mm')}–${format(end, 'HH:mm')}`
              return (
                <div key={`cluster-${cIdx}`} className="absolute" style={{ left: `${x}px`, top: `${lineTop - barHeight}px`, width: `${w}px` }}>
                  {/* Time label above the grouped slot */}
                  <div className="absolute -translate-x-1/2 z-10" style={{ left: '50%', top: `-${20 + 22}px` }}>
                    <span className="ml-auto text-[12px] text-white/80 pl-2">{timeLabel}</span>
                  </div>
                  <div className="absolute left-1/2 -translate-x-1/2 bg-primary-600" style={{ top: `-${20}px`, width: '1px', height: '20px' }} />
                  <button
                    type="button"
                    className="w-full rounded-md bg-primary-700/80 hover:bg-primary-600 transition-colors shadow-sm border border-primary-600 text-white px-2 flex items-center"
                    style={{ height: `${barHeight}px` }}
                    onClick={() => setOpenClusterIndex(open ? null : cIdx)}
                    title={`${cluster.appointments.length} appuntamenti • ${timeLabel}`}
                  >
                    <span className="text-[12px] truncate">{cluster.appointments.length} appuntamenti</span>
                  </button>
                  {open && (
                    <div className="absolute z-50 mt-2 bg-dark-300 border border-dark-500 rounded-lg shadow-xl w-[280px] p-2">
                      <div className="text-xs text-gray-400 px-1 pb-1">Sovrapposti</div>
                      <div className="max-h-64 overflow-y-auto">
                        {cluster.appointments.map((apt) => (
                          <button
                            key={apt.id}
                            type="button"
                            className="w-full text-left px-2 py-1.5 rounded hover:bg-dark-400/50"
                            onClick={() => {
                              setOpenClusterIndex(null)
                              onSelectAppointment && onSelectAppointment(apt.id)
                            }}
                          >
                            <div className="flex items-center gap-2">
                              <span className="text-[11px] text-gray-300 min-w-[56px]">{format(apt.start, 'HH:mm')}–{format(apt.end, 'HH:mm')}</span>
                              <span className="text-[12px] text-white truncate">{apt.title || 'Appuntamento'}</span>
                            </div>
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )
            })
          })()}
        </div>
      </div>
    </div>
  )
}
