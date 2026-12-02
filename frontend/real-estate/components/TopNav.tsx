'use client'

import Link from 'next/link'
import { ArrowRightOnRectangleIcon, Bars3Icon } from '@heroicons/react/24/outline'
import { logout } from '@/lib/api'
import { useSidebar } from './SidebarContext'

export default function TopNav() {
  const { open } = useSidebar()

  return (
    <div className="h-14 sm:h-16 bg-dark-200 border-b border-dark-400 flex items-center justify-between px-3 sm:px-6 gap-2 min-w-0">
      <div className="flex items-center gap-2 min-w-0">
        {/* Hamburger - mobile only */}
        <button
          onClick={open}
          className="lg:hidden p-2 -ml-1 text-gray-400 hover:text-white flex-shrink-0"
          aria-label="Apri menu"
        >
          <Bars3Icon className="w-6 h-6" />
        </button>
      </div>
      <div className="flex items-center gap-2 sm:gap-3 flex-shrink-0">
        <Link
          href="/account"
          className="text-sm font-medium text-gray-400 hover:text-white transition-colors px-2 py-1 rounded-lg hover:bg-dark-300"
        >
          Denominare
        </Link>
        <button
          onClick={logout}
          className="flex items-center gap-1.5 sm:gap-2 text-sm font-medium text-gray-400 hover:text-white transition-colors"
        >
          <ArrowRightOnRectangleIcon className="w-4 h-4 sm:w-5 sm:h-5" />
          <span className="hidden sm:inline">Sign out</span>
        </button>
      </div>
    </div>
  )
}
