"use client"

import React, { useRef } from 'react'
import { ArrowUpTrayIcon } from '@heroicons/react/24/outline'

interface DocumentUploadProps {
  onSelect: (fileOrFiles: File | File[]) => void
  disabled?: boolean
}

export default function DocumentUpload({ onSelect, disabled = false }: DocumentUploadProps) {
  const inputRef = useRef<HTMLInputElement>(null)

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files
    if (files && files.length > 0) {
      const list = Array.from(files)
      onSelect(list.length === 1 ? list[0] : list)
      e.target.value = ''
    }
  }

  const pick = () => {
    if (disabled) return
    inputRef.current?.click()
  }

  return (
    <div className="flex flex-col items-center justify-center w-full">
      <input
        ref={inputRef}
        type="file"
        accept=".pdf,.doc,.docx,.xls,.xlsx,.csv,.txt,.rtf,.odt"
        multiple
        onChange={handleChange}
        className="hidden"
        disabled={disabled}
      />
      <div
        role="button"
        tabIndex={0}
        onClick={pick}
        onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') pick() }}
        className="w-full h-32 md:h-40 border border-dashed border-[#007AFF] bg-[#007AFF0D] rounded-2xl flex flex-col items-center justify-center cursor-pointer hover:bg-[#007AFF1A] p-3 md:p-4"
        aria-disabled={disabled}
      >
        <ArrowUpTrayIcon className="w-7 h-7 md:w-10 md:h-10 text-[#007BFF] mb-2" />
        <span className="text-[#007BFF] font-medium text-sm">Carica Documento</span>
        <span className="text-xs text-[#007BFF] mt-1 opacity-80">PDF, Office (Word/Excel), testo</span>
      </div>
    </div>
  )
}
