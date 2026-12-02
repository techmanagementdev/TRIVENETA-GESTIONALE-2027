'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { useEffect, useState } from 'react'
import { HomeIcon, BuildingOfficeIcon, UserGroupIcon, ArrowRightOnRectangleIcon, Bars3Icon, ChevronDoubleLeftIcon, XMarkIcon } from '@heroicons/react/24/outline'
import { logout } from '@/lib/api'
import { useSidebar } from './SidebarContext'

const navigation = [
  { name: 'HOME', href: '/', icon: HomeIcon },
  { name: 'IMMOBILI', href: '/properties', icon: BuildingOfficeIcon },
  { name: 'CLIENTI', href: '/clients', icon: UserGroupIcon },
]

export default function Sidebar() {
  const pathname = usePathname()
  const { isOpen, close } = useSidebar()
  const [collapsed, setCollapsed] = useState(false)

  useEffect(() => {
    try {
      const val = localStorage.getItem('sidebarCollapsed')
      setCollapsed(val === 'true')
    } catch {}
  }, [])

  const toggleCollapsed = () => {
    setCollapsed((c) => {
      try {
        localStorage.setItem('sidebarCollapsed', (!c).toString())
      } catch {}
      return !c
    })
  }

  const navContent = (
    <>
      <div className={`px-4 py-[14px] border-b-[0.5px] border-dark-400 flex items-center justify-between ${collapsed ? 'px-3' : ''}`}>
        {!collapsed ? (
          <div className="flex items-center justify-between w-full min-w-0">
            <div>
              <h2 className="text-base font-semibold text-white tracking-wide leading-tight">OSINT</h2>
              <p className="text-gray-400 text-[11px] leading-tight">Real Estate</p>
            </div>
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={close}
                className="lg:hidden p-2 rounded-md text-gray-400 hover:text-white hover:bg-dark-300 transition-colors"
                aria-label="Chiudi menu"
              >
                <XMarkIcon className="w-5 h-5" />
              </button>
              <button
                type="button"
                onClick={toggleCollapsed}
                className="hidden lg:block p-2 rounded-md text-gray-400 hover:text-white hover:bg-dark-300 transition-colors"
                aria-label={collapsed ? 'Espandi sidebar' : 'Riduci sidebar'}
                title={collapsed ? 'Espandi' : 'Riduci'}
              >
                <ChevronDoubleLeftIcon className="w-5 h-5" />
              </button>
            </div>
          </div>
        ) : (
          <div className="flex items-center justify-between w-full">
            <div className="w-5 h-5" aria-hidden />
            <button
              type="button"
              onClick={toggleCollapsed}
              className="p-2 rounded-md text-gray-400 hover:text-white hover:bg-dark-300 transition-colors"
              aria-label="Espandi sidebar"
            >
              <Bars3Icon className="w-5 h-5" />
            </button>
          </div>
        )}
      </div>
      <nav className="flex-1 px-0 py-2 space-y-1">
        {navigation.map((item) => {
          const isActive = pathname === item.href
          return (
            <Link
              key={item.name}
              href={item.href}
              onClick={close}
              className={`
                flex items-center ${collapsed ? 'justify-center px-0' : 'justify-start px-6'} gap-3 py-3 transition-colors
                ${isActive 
                  ? 'bg-primary-500/20 text-white' 
                  : 'text-gray-400 hover:bg-dark-300 hover:text-white'
                }
              `}
            >
              <item.icon className="w-6 h-6 flex-shrink-0" />
              <span className={`${collapsed ? 'sr-only' : 'font-medium'}`}>{item.name}</span>
            </Link>
          )
        })}
      </nav>
      <div className="px-4 py-4 border-t-[0.5px] border-dark-400">
        <button
          onClick={logout}
          className={`w-full flex items-center ${collapsed ? 'justify-center px-0' : 'justify-start px-6'} gap-3 py-3 text-gray-400 hover:text-white transition-colors`}
        >
          <ArrowRightOnRectangleIcon className="w-6 h-6 flex-shrink-0" />
          <span className={`${collapsed ? 'sr-only' : 'font-medium'}`}>Logout</span>
        </button>
      </div>
    </>
  )

  return (
    <>
      {/* Desktop: collapsible sidebar */}
      <div className={`hidden lg:flex lg:flex-shrink-0 lg:flex-col lg:bg-dark-100 lg:border-r-[0.5px] lg:border-dark-400 lg:relative lg:z-20 transition-all duration-200 ${collapsed ? 'lg:w-16' : 'lg:w-64'}`}>
        {navContent}
      </div>

      {/* Mobile: overlay drawer */}
      <div
        className={`
          fixed inset-0 z-50 lg:hidden
          transition-opacity duration-200
          ${isOpen ? 'opacity-100' : 'opacity-0 pointer-events-none'}
        `}
      >
        <div
          className="absolute inset-0 bg-black/60 backdrop-blur-sm"
          onClick={close}
          aria-hidden="true"
        />
        <div
          className={`
            absolute left-0 top-0 bottom-0 w-72 max-w-[85vw] 
            bg-dark-100 border-r border-dark-400 flex flex-col
            transform transition-transform duration-200 ease-out
            ${isOpen ? 'translate-x-0' : '-translate-x-full'}
          `}
        >
          <div className="flex-1 flex flex-col min-h-0">
            <div className="px-4 py-[14px] border-b-[0.5px] border-dark-400 flex items-center justify-between">
              <div>
                <h2 className="text-base font-semibold text-white tracking-wide leading-tight">OSINT</h2>
                <p className="text-gray-400 text-[11px] leading-tight">Real Estate</p>
              </div>
              <button
                type="button"
                onClick={close}
                className="p-2 rounded-md text-gray-400 hover:text-white hover:bg-dark-300 transition-colors"
                aria-label="Chiudi menu"
              >
                <XMarkIcon className="w-5 h-5" />
              </button>
            </div>
            <nav className="flex-1 px-0 py-2 space-y-1 overflow-y-auto">
              {navigation.map((item) => {
                const isActive = pathname === item.href
                return (
                  <Link
                    key={item.name}
                    href={item.href}
                    onClick={close}
                    className={`
                      flex items-center justify-start px-6 gap-3 py-3 transition-colors
                      ${isActive 
                        ? 'bg-primary-500/20 text-white' 
                        : 'text-gray-400 hover:bg-dark-300 hover:text-white'
                      }
                    `}
                  >
                    <item.icon className="w-6 h-6 flex-shrink-0" />
                    <span className="font-medium">{item.name}</span>
                  </Link>
                )
              })}
            </nav>
            <div className="px-4 py-4 border-t-[0.5px] border-dark-400">
              <button
                onClick={logout}
                className="w-full flex items-center justify-start px-6 gap-3 py-3 text-gray-400 hover:text-white transition-colors"
              >
                <ArrowRightOnRectangleIcon className="w-6 h-6 flex-shrink-0" />
                <span className="font-medium">Logout</span>
              </button>
            </div>
          </div>
        </div>
      </div>
    </>
  )
}
