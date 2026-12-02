'use client'

import { useState } from 'react'
import ColumnMappingWizard from './ColumnMappingWizard'
import { importClients, importClientsBatch, geocodeClients } from '@/lib/api'

interface ClientImportModalProps {
  isOpen: boolean
  onClose: () => void
}

const CLIENT_FIELDS = [
  {
    key: 'first_name',
    label: 'Nome Cliente (Nome e Cognome)',
    required: true,
    keywords: ['dispari', 'nome', 'name', 'firstname', 'first_name', 'nome_contatto', 'cliente']
  },
  {
    key: 'last_name',
    label: 'Cognome',
    required: false,
    keywords: ['cognome', 'surname', 'lastname', 'last_name', 'cognome_contatto']
  },
  {
    key: 'phone',
    label: 'Telefono',
    required: true,
    keywords: ['dispari2', 'dispari 2', 'telefono', 'phone', 'tel', 'cellulare', 'mobile', 'numero']
  },
  {
    key: 'email',
    label: 'Email',
    required: false,
    keywords: ['email', 'e-mail', 'mail', 'posta', 'indirizzo_email']
  },
  {
    key: 'area_of_interest',
    label: 'Zona',
    required: false,
    keywords: ['tdtitleelenco', 'tdtitle elenco', 'zona', 'area', 'location', 'località', 'zona_interesse']
  },
  {
    key: 'budget',
    label: 'Budget',
    required: false,
    keywords: ['destro', 'budget', 'prezzo', 'price', 'importo', 'valore']
  }
  ,{
    key: 'transaction_type',
    label: 'Operazione (Acquisto/Affitto)',
    required: false,
    keywords: ['operazione', 'acquisto', 'affitto', 'buy', 'rent', 'tipo_transazione', 'tipo operazione']
  }
]

export default function ClientImportModal({ isOpen, onClose }: ClientImportModalProps) {
  const handleImport = async (fileOrFiles: File | File[], columnMapping: Record<string, string>, preview: any[]) => {
    if (Array.isArray(fileOrFiles)) {
      return await importClientsBatch(fileOrFiles, columnMapping)
    } else {
      return await importClients(fileOrFiles, columnMapping)
    }
  }

  const handleGeocode = async (ids: string[]) => {
    return await geocodeClients(ids)
  }

  return (
    <ColumnMappingWizard
      isOpen={isOpen}
      onClose={onClose}
      onImport={handleImport}
      fields={CLIENT_FIELDS}
      title="Importa Clienti"
      description="Carica un file CSV o XLSX e mappa le colonne ai campi del database"
      geocodeFunction={handleGeocode}
      addressField="area_of_interest"
    />
  )
}

