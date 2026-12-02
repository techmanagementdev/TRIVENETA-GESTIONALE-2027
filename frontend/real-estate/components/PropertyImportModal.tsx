'use client'

import ColumnMappingWizard from './ColumnMappingWizard'
import { importProperties, importPropertiesBatch, geocodeProperties } from '@/lib/api'

interface PropertyImportModalProps {
  isOpen: boolean
  onClose: () => void
}

const PROPERTY_FIELDS = [
  {
    key: 'code',
    label: 'Codice',
    required: true,
    keywords: ['dispari', 'codice', 'code', 'id', 'ref', 'reference', 'riferimento']
  },
  {
    key: 'address',
    label: 'Indirizzo',
    required: true,
    keywords: ['hoverbox', 'indirizzo', 'address', 'via', 'street', 'residenza', 'location']
  },
  {
    key: 'owner',
    label: 'Nome Proprietario',
    required: false,
    keywords: ['cliente', 'proprietario', 'owner', 'nome', 'name']
  },
  {
    key: 'phone',
    label: 'Telefono',
    required: false,
    keywords: ['telefono', 'phone', 'tel', 'cellulare', 'mobile']
  },
  {
    key: 'zone',
    label: 'Zona',
    required: false,
    keywords: ['tdtitleelenco', 'tdtitle elenco', 'zona', 'zone', 'area', 'località', 'location']
  },
  {
    key: 'price',
    label: 'Prezzo',
    required: false,
    keywords: ['destro', 'prezzo', 'price', 'importo', 'valore', 'budget']
  },
  {
    key: 'status',
    label: 'Stato',
    required: false,
    keywords: ['stato', 'status', 'stato_immobile', 'actionstatus']
  },
  {
    key: 'property_type',
    label: 'Tipo Immobile',
    required: false,
    keywords: ['centro', 'tipo', 'type', 'tipo_immobile', 'immobile']
  },
  {
    key: 'rooms',
    label: 'Stanze',
    required: false,
    keywords: ['centro 2', 'stanze', 'rooms', 'num_stanze', 'camere']
  }
]

export default function PropertyImportModal({ isOpen, onClose }: PropertyImportModalProps) {
  const handleImport = async (fileOrFiles: File | File[], columnMapping: Record<string, string>, preview: any[]) => {
    if (Array.isArray(fileOrFiles)) {
      return await importPropertiesBatch(fileOrFiles, columnMapping)
    } else {
      return await importProperties(fileOrFiles, columnMapping)
    }
  }

  const handleGeocode = async (ids: string[]) => {
    return await geocodeProperties(ids)
  }

  return (
    <ColumnMappingWizard
      isOpen={isOpen}
      onClose={onClose}
      onImport={handleImport}
      fields={PROPERTY_FIELDS}
      title="Importa Immobili"
      description="Carica un file CSV o XLSX e mappa le colonne ai campi del database"
      geocodeFunction={handleGeocode}
      addressField="address"
    />
  )
}

