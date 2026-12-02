import type { Metadata } from 'next'
import { Inter } from 'next/font/google'
import './globals.css'
import { DataProvider } from '@/contexts/DataContext'
import { SidebarProvider } from '@/components/SidebarContext'
import SessionActivityKeepAlive from '@/components/SessionActivityKeepAlive'

const inter = Inter({ subsets: ['latin'] })

export const metadata: Metadata = {
  title: 'Real Estate Management - OSINT DB',
  description: 'Property and client management system',
}

export const viewport = {
  width: 'device-width',
  initialScale: 1,
  maximumScale: 5,
}

export default function RootLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className={inter.className} suppressHydrationWarning>
        <DataProvider>
          <SidebarProvider>
            {children}
            <SessionActivityKeepAlive />
          </SidebarProvider>
        </DataProvider>
      </body>
    </html>
  )
}




