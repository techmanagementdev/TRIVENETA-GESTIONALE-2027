'use client'

import { useState, useEffect } from 'react'
import { XMarkIcon, SparklesIcon, CheckCircleIcon, ExclamationTriangleIcon } from '@heroicons/react/24/outline'

// Dynamic import for XLSX (optional dependency)
let XLSX: any = null
if (typeof window !== 'undefined') {
  import('xlsx').then(module => {
    XLSX = module
  }).catch(() => {
    console.warn('XLSX library not available. Excel files will not be supported.')
  })
}

interface FieldDefinition {
  key: string
  label: string
  required: boolean
  keywords: string[]
}

interface ColumnMappingWizardProps {
  isOpen: boolean
  onClose: () => void
  onImport: (fileOrFiles: File | File[], columnMapping: Record<string, string>, preview: any[]) => Promise<any>
  fields: FieldDefinition[]
  title: string
  description: string
  geocodeFunction?: (ids: string[]) => Promise<any>
  addressField?: 'address' | 'area_of_interest'
}

export default function ColumnMappingWizard({
  isOpen,
  onClose,
  onImport,
  fields,
  title,
  description,
  geocodeFunction,
  addressField = 'address'
}: ColumnMappingWizardProps) {
  const [step, setStep] = useState(1)
  const [file, setFile] = useState<File | null>(null)
  const [files, setFiles] = useState<File[]>([])
  const [columns, setColumns] = useState<string[]>([])
  const [columnMapping, setColumnMapping] = useState<Record<string, string>>({})
  const [preview, setPreview] = useState<any[]>([])
  const [filePreviews, setFilePreviews] = useState<Array<{ file: File; name: string; size: number; rows: number; columns: string[]; preview: any[]; type: 'csv' | 'xlsx' | 'xls' }>>([])
  const [loading, setLoading] = useState(false)
  const [usingAI, setUsingAI] = useState(false)
  const [fileInfo, setFileInfo] = useState<{ name: string; size: number; rows: number } | null>(null)
  const [isDragging, setIsDragging] = useState(false)
  const [importResult, setImportResult] = useState<any>(null)
  const [geocodingProgress, setGeocodingProgress] = useState<Record<string, { status: 'pending' | 'loading' | 'success' | 'error', message?: string }>>({})
  const [geocodingComplete, setGeocodingComplete] = useState(false)

  useEffect(() => {
    if (!isOpen) {
      // Reset state when modal closes
      setStep(1)
      setFile(null)
      setColumns([])
      setColumnMapping({})
      setPreview([])
      setFileInfo(null)
      setIsDragging(false)
      setImportResult(null)
      setGeocodingProgress({})
      setGeocodingComplete(false)
    }
  }, [isOpen])

  const processFile = async (selectedFile: File) => {
    setFile(selectedFile)
    
    try {
      setLoading(true)
      const detectedColumns: string[] = []
      const previewData: any[] = []
      
      if (selectedFile.name.endsWith('.csv')) {
        const text = await selectedFile.text()
        const lines = text.split('\n').filter(line => line.trim())
        
        if (lines.length > 0) {
          // Parse CSV header
          const headerLine = lines[0]
          const detected = headerLine.split(',').map(c => c.trim().replace(/^"|"$/g, ''))
          detectedColumns.push(...detected)
          
          // Get preview (first up to 10 data rows)
          const maxRows = Math.min(lines.length - 1, 10)
          for (let i = 1; i <= maxRows; i++) {
            const dataLine = lines[i]
            const dataValues = dataLine.split(',').map(c => c.trim().replace(/^"|"$/g, ''))
            const previewRow: any = {}
            detected.forEach((col, idx) => {
              previewRow[col] = dataValues[idx] || ''
            })
            previewData.push(previewRow)
          }
        }
      } else if (selectedFile.name.endsWith('.xlsx') || selectedFile.name.endsWith('.xls')) {
        if (!XLSX) {
          // Try to load XLSX dynamically
          const xlsxModule = await import('xlsx')
          XLSX = xlsxModule
        }
        
        if (XLSX) {
          const arrayBuffer = await selectedFile.arrayBuffer()
          const workbook = XLSX.read(arrayBuffer, { type: 'array' })
          const firstSheet = workbook.Sheets[workbook.SheetNames[0]]
          const jsonData = XLSX.utils.sheet_to_json(firstSheet, { header: 1 }) as any[][]
          
          if (jsonData.length > 0) {
            // First row is header
            detectedColumns.push(...(jsonData[0] || []).map(c => String(c || '').trim()))
            
            // Get preview (first up to 10 data rows)
            const maxRows = Math.min(jsonData.length - 1, 10)
            for (let r = 1; r <= maxRows; r++) {
              const previewRow: any = {}
              detectedColumns.forEach((col, idx) => {
                previewRow[col] = String(jsonData[r]?.[idx] || '').trim()
              })
              previewData.push(previewRow)
            }
          }
        } else {
          throw new Error('XLSX library not available. Please install xlsx package.')
        }
      }
      
      setColumns(detectedColumns)
      setPreview(previewData)
      setFileInfo({
        name: selectedFile.name,
        size: selectedFile.size,
        rows: selectedFile.name.endsWith('.csv') 
          ? (await selectedFile.text()).split('\n').filter(l => l.trim()).length - 1
          : 0 // Excel row count would need full parsing
      })
      
      await suggestMappings(detectedColumns)
      setStep(2)
    } catch (error) {
      console.error('Error parsing file:', error)
      alert('Errore durante la lettura del file')
    } finally {
      setLoading(false)
    }
  }

  const extractPreview = async (selectedFile: File): Promise<{ file: File; name: string; size: number; rows: number; columns: string[]; preview: any[]; type: 'csv' | 'xlsx' | 'xls' }> => {
    const detectedColumns: string[] = []
    const previewData: any[] = []
    let rows = 0
    let type: 'csv' | 'xlsx' | 'xls' = 'csv'

    if (selectedFile.name.endsWith('.csv')) {
      type = 'csv'
      const text = await selectedFile.text()
      const lines = text.split('\n').filter(line => line.trim())
      if (lines.length > 0) {
        const headerLine = lines[0]
        const detected = headerLine.split(',').map(c => c.trim().replace(/^"|"$/g, ''))
        detectedColumns.push(...detected)
        const maxRows = Math.min(lines.length - 1, 10)
        for (let i = 1; i <= maxRows; i++) {
          const dataLine = lines[i]
          const dataValues = dataLine.split(',').map(c => c.trim().replace(/^"|"$/g, ''))
          const previewRow: any = {}
          detected.forEach((col, idx) => {
            previewRow[col] = dataValues[idx] || ''
          })
          previewData.push(previewRow)
        }
        rows = Math.max(lines.length - 1, 0)
      }
    } else if (selectedFile.name.endsWith('.xlsx') || selectedFile.name.endsWith('.xls')) {
      type = selectedFile.name.endsWith('.xls') ? 'xls' : 'xlsx'
      if (!XLSX) {
        const xlsxModule = await import('xlsx')
        XLSX = xlsxModule
      }
      if (XLSX) {
        const arrayBuffer = await selectedFile.arrayBuffer()
        const workbook = XLSX.read(arrayBuffer, { type: 'array' })
        const firstSheet = workbook.Sheets[workbook.SheetNames[0]]
        const jsonData = XLSX.utils.sheet_to_json(firstSheet, { header: 1 }) as any[][]
        if (jsonData.length > 0) {
          detectedColumns.push(...(jsonData[0] || []).map((c: any) => String(c || '').trim()))
          const maxRows = Math.min(jsonData.length - 1, 10)
          for (let r = 1; r <= maxRows; r++) {
            const previewRow: any = {}
            detectedColumns.forEach((col, idx) => {
              previewRow[col] = String(jsonData[r]?.[idx] || '').trim()
            })
            previewData.push(previewRow)
          }
          rows = Math.max(jsonData.length - 1, 0)
        }
      }
    }
    return { file: selectedFile, name: selectedFile.name, size: selectedFile.size, rows, columns: detectedColumns, preview: previewData, type }
  }

  const processFiles = async (list: File[]) => {
    setFiles(list)
    if (!list || list.length === 0) return
    setLoading(true)
    try {
      const previews: Array<{ file: File; name: string; size: number; rows: number; columns: string[]; preview: any[]; type: 'csv' | 'xlsx' | 'xls' }> = []
      for (const f of list) {
        const p = await extractPreview(f)
        previews.push(p)
      }
      setFilePreviews(previews)
      // Use the first file as primary for the existing preview variable and fileInfo
      const first = previews[0]
      setFile(list[0])
      setPreview(first.preview)
      setFileInfo({ name: first.name, size: first.size, rows: first.rows })
      // Build union of columns across all files for mapping options
      const allColumns = Array.from(new Set(previews.flatMap(p => p.columns)))
      setColumns(allColumns)
      await suggestMappings(allColumns)
      setStep(2)
    } catch (e) {
      console.error('Error processing files:', e)
      alert('Errore durante la lettura dei file selezionati')
    } finally {
      setLoading(false)
    }
  }

  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files.length > 0) {
      const list = Array.from(e.target.files)
      await processFiles(list)
    }
  }

  const handleDragOver = (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(true)
  }

  const handleDragLeave = (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(false)
  }

  const handleDrop = async (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(false)

    const filesList = e.dataTransfer.files
    if (filesList && filesList.length > 0) {
      const arr = Array.from(filesList)
      const valid = arr.filter(f => f.name.endsWith('.csv') || f.name.endsWith('.xlsx') || f.name.endsWith('.xls'))
      if (valid.length === 0) {
        alert('Per favore, carica file CSV o Excel (.csv, .xlsx, .xls)')
        return
      }
      await processFiles(valid)
    }
  }

  const handleRemoveFile = async (index: number) => {
    const updated = files.filter((_, i) => i !== index)
    if (updated.length === 0) {
      // Reset to step 1 if no files left
      setFiles([])
      setFile(null)
      setColumns([])
      setColumnMapping({})
      setPreview([])
      setFileInfo(null)
      setFilePreviews([])
      setStep(1)
      return
    }
    await processFiles(updated)
  }

  const suggestMappings = async (detectedColumns: string[]) => {
    setUsingAI(true)
    
    // Semantic mapping using keyword matching
    // First pass: exact matches (case-insensitive)
    const mappings: Record<string, string> = {}
    const exactMatches: Record<string, string> = {}
    
    // Check for exact matches first (highest priority)
    detectedColumns.forEach(col => {
      const colLower = col.toLowerCase().trim()
      
      for (const field of fields) {
        if (exactMatches[field.key]) continue // Already mapped
        
        // Check for exact keyword match (case-insensitive)
        if (field.keywords.some(keyword => colLower === keyword.toLowerCase())) {
          exactMatches[field.key] = col
          mappings[field.key] = col
          break
        }
      }
    })
    
    // Second pass: partial matches (for columns not yet mapped)
    detectedColumns.forEach(col => {
      const colLower = col.toLowerCase().trim()
      
      for (const field of fields) {
        if (mappings[field.key]) continue // Already mapped
        
        // Check for partial keyword match
        if (field.keywords.some(keyword => colLower.includes(keyword.toLowerCase()))) {
          mappings[field.key] = col
          break
        }
      }
    })
    
    setColumnMapping(mappings)
    setUsingAI(false)
  }

  const getMappingStatus = (fieldKey: string) => {
    if (!columnMapping[fieldKey]) return 'not_mapped'
    return 'auto_matched'
  }

  const validateMapping = () => {
    // Check if at least one required field is mapped
    const requiredFields = fields.filter(f => f.required)
    const mappedRequired = requiredFields.some(f => columnMapping[f.key])
    return mappedRequired
  }

  const handleImport = async () => {
    if (!file || !validateMapping()) {
      alert('Si prega di mappare almeno uno dei campi obbligatori')
      return
    }
    
    setLoading(true)
    try {
      const payload = files.length > 1 ? files : file
      const result = await onImport(payload, columnMapping, preview)
      setImportResult(result)
      
      // If geocoding function is provided and we have imported items with addresses, proceed to geocoding step
      if (geocodeFunction && result) {
        const items = result.properties || result.clients || []
        const itemsWithAddress = items.filter((item: any) => item[addressField] && item[addressField] !== "Indirizzo non specificato")
        
        if (itemsWithAddress.length > 0) {
          // Initialize geocoding progress
          const progress: Record<string, { status: 'pending' | 'loading' | 'success' | 'error', message?: string }> = {}
          itemsWithAddress.forEach((item: any) => {
            progress[item.id] = { status: 'pending' }
          })
          setGeocodingProgress(progress)
          setStep(3) // Go to geocoding step
          
          // Start geocoding
          const ids = itemsWithAddress.map((item: any) => item.id)
          await handleGeocoding(ids)
        } else {
          // No addresses to geocode, go directly to success
          setStep(4)
        }
      } else {
        // No geocoding function, go directly to success
        setStep(4)
      }
    } catch (error: any) {
      console.error('Import failed:', error)
      alert(error.response?.data?.detail || error.message || 'Errore durante l\'importazione')
    } finally {
      setLoading(false)
    }
  }

  const handleGeocoding = async (ids: string[]) => {
    if (!geocodeFunction) return
    
    // Process items one by one with delays (like the map icon does)
    for (let i = 0; i < ids.length; i++) {
      const id = ids[i]
      
      // Update current item to loading
      setGeocodingProgress(prev => {
        const updated = { ...prev }
        if (updated[id]) {
          updated[id] = { status: 'loading' }
        }
        return updated
      })
      
      try {
        // Call geocoding for single item (pass array with one ID to match the API)
        const result = await geocodeFunction([id])
        
        // Update progress based on result
        if (result.results && result.results.length > 0) {
          const item = result.results[0]
          setGeocodingProgress(prev => {
            const updated = { ...prev }
            if (updated[item.id]) {
              updated[item.id] = {
                status: item.success ? 'success' : 'error',
                message: item.message
              }
            }
            return updated
          })
        } else {
          // If no result, mark as error
          setGeocodingProgress(prev => {
            const updated = { ...prev }
            if (updated[id]) {
              updated[id] = { status: 'error', message: 'Nessun risultato dalla geocodifica' }
            }
            return updated
          })
        }
      } catch (error: any) {
        console.error(`Geocoding failed for ${id}:`, error)
        // Mark as error
        setGeocodingProgress(prev => {
          const updated = { ...prev }
          if (updated[id]) {
            updated[id] = { 
              status: 'error', 
              message: error.response?.data?.detail || error.message || 'Errore durante la geocodifica' 
            }
          }
          return updated
        })
      }
      
      // Add random delay between requests (0.3-0.7 seconds) to avoid blocking
      if (i < ids.length - 1) {
        const delay = Math.random() * 400 + 300 // 300-700ms
        await new Promise(resolve => setTimeout(resolve, delay))
      }
    }
    
    setGeocodingComplete(true)
    
    // Auto-advance to success after a short delay
    setTimeout(() => {
      setStep(4)
    }, 1500)
  }

  if (!isOpen) return null

  return (
    <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50 p-4">
      <div className="bg-dark-200/40 backdrop-blur-2xl rounded-xl shadow-2xl w-full max-w-4xl max-h-[90vh] overflow-y-auto border border-dark-400/30">
        {/* Header */}
        <div className="flex justify-between items-center p-6 border-b border-dark-400/20 bg-dark-200/30 backdrop-blur-md">
          <div>
            <h2 className="text-2xl font-bold text-white">{title}</h2>
            <p className="text-sm text-gray-400 mt-1">{description}</p>
          </div>
          <button
            onClick={onClose}
            className="text-gray-400 hover:text-white transition-colors"
          >
            <XMarkIcon className="w-6 h-6" />
          </button>
        </div>

        {/* Ant Design Style Step Bar */}
        <div className="px-6 py-6 border-b border-dark-400/20 bg-dark-200/30 backdrop-blur-md">
          <div className="flex items-center justify-between relative">
            {/* Step indicators */}
            {[
              { num: 1, label: 'Carica file' },
              { num: 2, label: 'Mappatura' },
              { num: 3, label: 'Geocodifica' },
              { num: 4, label: 'Successo' }
            ].map((stepInfo, index) => {
              const isCompleted = step > stepInfo.num
              const isCurrent = step === stepInfo.num
              const isPending = step < stepInfo.num
              
              return (
                <div key={stepInfo.num} className="flex flex-col items-center flex-1 relative z-10">
                  {/* Step circle and connecting line container */}
                  <div className="flex items-center justify-center w-full relative mb-3">
                    {/* Step circle - smaller */}
                    <div className={`relative flex items-center justify-center w-8 h-8 rounded-full border-2 transition-all duration-300 flex-shrink-0 z-10 ${
                      isCompleted 
                        ? 'bg-primary-500 border-primary-500 text-white shadow-lg shadow-primary-500/30' 
                        : isCurrent
                        ? 'bg-primary-500/20 border-primary-500 text-primary-400 ring-4 ring-primary-500/20'
                        : 'bg-dark-400/50 border-dark-500 text-gray-500'
                    }`}>
                      {isCompleted ? (
                        <CheckCircleIcon className="w-5 h-5 text-white" />
                      ) : (
                        <span className={`text-xs font-semibold ${isCurrent ? 'text-primary-400' : ''}`}>
                          {stepInfo.num}
                        </span>
                      )}
                    </div>
                    
                    {/* Connecting line - spans from right edge of current circle to left edge of next circle */}
                    {index < 3 && (
                      <div 
                        className={`absolute left-[calc(50%+1rem)] top-1/2 h-0.5 -translate-y-1/2 transition-all duration-500 ${
                          step > stepInfo.num 
                            ? 'bg-primary-500' 
                            : 'bg-dark-500'
                        }`}
                        style={{
                          width: 'calc(100% - 2rem)'
                        }}
                      />
                    )}
                  </div>
                  
                  {/* Step label - centered */}
                  <div className="w-full text-center">
                    <div className={`text-xs font-medium transition-colors ${
                      isCurrent 
                        ? 'text-primary-400 font-semibold' 
                        : isCompleted
                        ? 'text-gray-300'
                        : 'text-gray-500'
                    }`}>
                      {stepInfo.label}
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        </div>

        {/* Step 1: Upload */}
        {step === 1 && (
          <div className="p-6 space-y-6 bg-dark-200/20 backdrop-blur-sm">
            <div>
              <label className="block text-sm font-medium text-gray-300 mb-2">
                Seleziona file (CSV o XLSX)
              </label>
              
              {/* Drag and Drop Zone */}
              <div
                onDragOver={handleDragOver}
                onDragLeave={handleDragLeave}
                onDrop={handleDrop}
                className={`border-2 border-dashed rounded-xl p-12 text-center transition-colors ${
                  isDragging
                    ? 'border-primary-500 bg-primary-500/10'
                    : 'border-dark-400 bg-dark-300/50 hover:border-primary-400 hover:bg-dark-300'
                }`}
              >
                <div className="flex flex-col items-center gap-4">
                  <div className={`w-16 h-16 rounded-full flex items-center justify-center transition-colors ${
                    isDragging ? 'bg-primary-500/20' : 'bg-dark-400'
                  }`}>
                    <svg className="w-8 h-8 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12" />
                    </svg>
                  </div>
                  <div>
                    <p className="text-white font-medium mb-1">
                      {isDragging ? 'Rilascia il file qui' : 'Trascina e rilascia il file qui'}
                    </p>
                    <p className="text-sm text-gray-400">oppure</p>
                  </div>
                  <label className="cursor-pointer inline-flex items-center gap-2 px-6 py-3 bg-primary-500 hover:bg-primary-600 text-white rounded-lg transition-colors">
                    <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
                    </svg>
                    <span className="font-medium">Sfoglia file</span>
                    <input
                      type="file"
                      accept=".csv,.xlsx,.xls"
                      multiple
                      onChange={handleFileUpload}
                      className="hidden"
                    />
                  </label>
                  <p className="text-xs text-gray-500 mt-2">Formati supportati: CSV, XLSX, XLS</p>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* Step 2: Column Mapping */}
        {step === 2 && file && (
          <div className="p-6 space-y-6 bg-dark-200/20 backdrop-blur-sm">
            {/* File Info */}
            {fileInfo && (
              <div className="bg-dark-300 rounded-lg p-4 flex items-center justify-between">
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 bg-primary-500/20 rounded-lg flex items-center justify-center">
                    <span className="text-primary-400 font-medium text-xs">
                      {file.name.endsWith('.csv') ? 'CSV' : 'XLSX'}
                    </span>
                  </div>
                  <div>
                    <p className="text-sm font-medium text-white">{fileInfo.name}</p>
                    <p className="text-xs text-gray-400">
                      {fileInfo.name.endsWith('.csv') ? 'csv' : 'xlsx'} | {(fileInfo.size / 1024).toFixed(2)} KB | {fileInfo.rows} righe trovate
                    </p>
                    {files.length > 1 && (
                      <div className="mt-2">
                        <p className="text-xs text-gray-300 mb-1">Altri file selezionati:</p>
                        <div className="max-h-24 overflow-y-auto flex flex-wrap gap-2">
                          {files.map((f, idx) => (
                            <span key={idx} className="text-xs text-gray-200 bg-dark-400 border border-dark-500 rounded px-2 py-1">
                              {f.name}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
                <button
                  onClick={() => {
                    setFile(null)
                    setStep(1)
                  }}
                  className="text-gray-400 hover:text-white"
                >
                  <XMarkIcon className="w-5 h-5" />
                </button>
              </div>
            )}

            {/* AI Analysis Indicator */}
            {usingAI && (
              <div className="flex items-center gap-2 text-primary-400">
                <SparklesIcon className="w-5 h-5 animate-pulse" />
                <span className="text-sm">Analisi semantica in corso...</span>
              </div>
            )}

            {/* Warning for required fields */}
            {!validateMapping() && (
              <div className="bg-yellow-500/20 border border-yellow-500/50 rounded-lg p-4 flex items-start gap-3">
                <ExclamationTriangleIcon className="w-5 h-5 text-yellow-400 flex-shrink-0 mt-0.5" />
                <p className="text-sm text-yellow-200">
                  Si prega di mappare almeno uno dei seguenti: {fields.filter(f => f.required).map(f => f.label).join(', ')}
                </p>
              </div>
            )}

            {/* Field Mapping */}
            <div>
              <h3 className="text-lg font-semibold text-white mb-2">Mappatura del campo</h3>
              <div className="mb-3">
                <p className="text-xs text-white font-sans">
                  Istruzioni generali: per ogni campo (obbligatorio o opzionale) seleziona la colonna del file importato
                  che contiene il dato corrispondente. I campi obbligatori richiedono almeno una mappatura per procedere.
                </p>
              </div>
              
              {/* Required Fields */}
              <div className="space-y-3 mb-6">
                <h4 className="text-sm font-medium text-gray-400 uppercase tracking-wide">Campi Obbligatori</h4>
                {fields.filter(f => f.required).map((field) => (
                  <div key={field.key} className="bg-dark-300 rounded-lg p-4">
                    <div className="flex items-center justify-between mb-2">
                      <label className="text-sm font-medium text-white">
                        {field.label}
                        <span className="text-red-400 ml-1">*</span>
                      </label>
                      {getMappingStatus(field.key) === 'auto_matched' && (
                        <span className="inline-flex items-center gap-1 px-2 py-1 bg-green-500/20 text-green-400 rounded text-xs">
                          <CheckCircleIcon className="w-3 h-3" />
                          Abbinato automaticamente
                        </span>
                      )}
                      {getMappingStatus(field.key) === 'not_mapped' && (
                        <span className="inline-flex items-center gap-1 px-2 py-1 bg-gray-500/20 text-gray-400 rounded text-xs">
                          Non mappato
                        </span>
                      )}
                    </div>
                    <select
                      value={columnMapping[field.key] || ''}
                      onChange={(e) => setColumnMapping({ ...columnMapping, [field.key]: e.target.value })}
                      className="w-full px-3 py-2 bg-dark-400 border border-dark-500 rounded-lg text-white text-sm focus:ring-2 focus:ring-primary-500 focus:border-transparent"
                    >
                      <option value="">Seleziona colonna sorgente...</option>
                      {columns.map(col => (
                        <option key={col} value={col} className="bg-dark-400">
                          {col}
                        </option>
                      ))}
                    </select>
                  </div>
                ))}
              </div>

              {/* Optional Fields */}
              {fields.filter(f => !f.required).length > 0 && (
                <div className="space-y-3">
                  <h4 className="text-sm font-medium text-gray-400 uppercase tracking-wide">Campi Opzionali</h4>
                  {fields.filter(f => !f.required).map((field) => (
                    <div key={field.key} className="bg-dark-300 rounded-lg p-4">
                      <div className="flex items-center justify-between mb-2">
                        <label className="text-sm font-medium text-white">
                          {field.label}
                        </label>
                        {getMappingStatus(field.key) === 'auto_matched' && (
                          <span className="inline-flex items-center gap-1 px-2 py-1 bg-green-500/20 text-green-400 rounded text-xs">
                            <CheckCircleIcon className="w-3 h-3" />
                            Abbinato automaticamente
                          </span>
                        )}
                        {getMappingStatus(field.key) === 'not_mapped' && (
                          <span className="inline-flex items-center gap-1 px-2 py-1 bg-gray-500/20 text-gray-400 rounded text-xs">
                            Non mappato
                          </span>
                        )}
                      </div>
                      <select
                        value={columnMapping[field.key] || ''}
                        onChange={(e) => setColumnMapping({ ...columnMapping, [field.key]: e.target.value })}
                        className="w-full px-3 py-2 bg-dark-400 border border-dark-500 rounded-lg text-white text-sm focus:ring-2 focus:ring-primary-500 focus:border-transparent"
                      >
                        <option value="">Seleziona colonna sorgente...</option>
                        {columns.map(col => (
                          <option key={col} value={col} className="bg-dark-400">
                            {col}
                          </option>
                        ))}
                      </select>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Mapped Examples per file */}
            {filePreviews.length > 0 && Object.keys(columnMapping).some((k) => columnMapping[k]) && (
              <div className="mt-6 space-y-4">
                <h3 className="text-lg font-semibold text-white">Esempio mappato (prima riga completa)</h3>
                {filePreviews.map((fp, idx) => {
                  const mappedFields = fields.filter((f) => columnMapping[f.key])
                  const mappedSources = mappedFields
                    .map((f) => ({ field: f, source: columnMapping[f.key] }))
                    .filter(({ source }) => fp.columns.includes(source))
                  const isComplete = (row: any) => mappedSources.every(({ source }) => String((row || {})[source] ?? '').trim() !== '')
                  const selectedRow = (fp.preview || []).find(isComplete) || (fp.preview || [])[0] || {}
                  return (
                    <div key={fp.name + idx} className="bg-dark-300 rounded-lg overflow-hidden border border-dark-500/50">
                      <div className="flex items-center justify-between px-4 py-2 bg-dark-400/60">
                        <div className="text-sm text-gray-200 truncate">{fp.name}</div>
                        <button
                          onClick={() => handleRemoveFile(idx)}
                          className="text-xs text-gray-300 hover:text-white flex items-center gap-1"
                          title="Rimuovi questo file dalla selezione"
                        >
                          <span>Rimuovi</span>
                        </button>
                      </div>
                      <div className="overflow-x-auto">
                        <table className="w-full text-sm">
                          <thead className="bg-dark-400">
                            <tr>
                              {mappedSources.map(({ field }) => (
                                <th key={field.key} className="px-4 py-2 text-left text-gray-300 font-medium">{field.label}</th>
                              ))}
                            </tr>
                          </thead>
                          <tbody>
                            <tr>
                              {mappedSources.map(({ field, source }) => (
                                <td key={field.key} className="px-4 py-2 text-gray-400 border-t border-dark-500">{String((selectedRow || {})[source] ?? '')}</td>
                              ))}
                            </tr>
                          </tbody>
                        </table>
                        {mappedSources.length === 0 && (
                          <div className="px-4 py-2 text-xs text-gray-400">Nessun campo mappato presente in questo file.</div>
                        )}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}

            {/* Preview */}
            {preview.length > 0 && (
              <div>
                <h3 className="text-lg font-semibold text-white mb-4">Anteprima (prima riga)</h3>
                <div className="bg-dark-300 rounded-lg overflow-hidden">
                  <div className="overflow-x-auto">
                    <table className="w-full text-sm">
                      <thead className="bg-dark-400">
                        <tr>
                          {Object.keys(preview[0] || {}).map((key) => (
                            <th key={key} className="px-4 py-2 text-left text-gray-300 font-medium">
                              {key}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        <tr>
                          {Object.values(preview[0] || {}).map((value: any, idx) => (
                            <td key={idx} className="px-4 py-2 text-gray-400 border-t border-dark-500">
                              {String(value || '')}
                            </td>
                          ))}
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            )}

            {/* Actions */}
            <div className="flex justify-end gap-4 pt-4 border-t border-dark-400">
              <button
                onClick={() => setStep(1)}
                className="px-4 py-2 text-gray-300 bg-dark-400 hover:bg-dark-500 rounded-lg transition-colors"
              >
                Indietro
              </button>
              <button
                onClick={handleImport}
                disabled={!validateMapping() || loading}
                className="px-6 py-2 bg-primary-500 hover:bg-primary-600 text-white rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {loading ? 'Importazione...' : 'Avanti'}
              </button>
            </div>
          </div>
        )}

        {/* Step 3: Geocoding */}
        {step === 3 && importResult && (
          <div className="p-6 space-y-6 bg-dark-200/20 backdrop-blur-sm">
            <div className="text-center mb-6">
              <h3 className="text-xl font-semibold text-white mb-2">Geocodifica indirizzi</h3>
              <p className="text-gray-400">Identificazione delle coordinate per ogni indirizzo...</p>
              <p className="text-xs text-gray-500 mt-1">
                Se inserisci manualmente un indirizzo, geocodificalo per visualizzarlo sulla mappa.
              </p>
            </div>
            
            <div className="space-y-2 max-h-96 overflow-y-auto">
              {Object.entries(geocodingProgress).map(([id, progress]) => {
                const item = (importResult.properties || importResult.clients || []).find((i: any) => i.id === id)
                if (!item) return null
                
                const address = item[addressField] || item.address || item.area_of_interest || 'N/A'
                const displayName = item.code || item.name || `ID: ${id.substring(0, 8)}`
                
                return (
                  <div key={id} className="bg-dark-300 rounded-lg p-4 flex items-center justify-between">
                    <div className="flex-1 min-w-0">
                      <p className="text-sm font-medium text-white truncate">{displayName}</p>
                      <p className="text-xs text-gray-400 truncate">{address}</p>
                    </div>
                    <div className="ml-4 flex items-center">
                      {progress.status === 'pending' && (
                        <span className="text-xs text-gray-500">In attesa...</span>
                      )}
                      {progress.status === 'loading' && (
                        <div className="flex items-center gap-2">
                          <span className="text-xs text-primary-400">Geocodifica...</span>
                        </div>
                      )}
                      {progress.status === 'success' && (
                        <div className="flex items-center gap-2">
                          <CheckCircleIcon className="w-5 h-5 text-green-400" />
                          <span className="text-xs text-green-400">Completato</span>
                        </div>
                      )}
                      {progress.status === 'error' && (
                        <div className="flex items-center gap-2">
                          <ExclamationTriangleIcon className="w-5 h-5 text-yellow-400" />
                          <span className="text-xs text-yellow-400">{progress.message || 'Errore'}</span>
                        </div>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
            
            {geocodingComplete && (
              <div className="flex justify-end pt-4 border-t border-dark-400">
                <button
                  onClick={() => setStep(4)}
                  className="px-6 py-2 bg-primary-500 hover:bg-primary-600 text-white rounded-lg transition-colors"
                >
                  Continua
                </button>
              </div>
            )}
          </div>
        )}

        {/* Step 4: Success */}
        {step === 4 && (
          <div className="p-6 space-y-6 text-center bg-dark-200/20 backdrop-blur-sm">
            <div className="flex flex-col items-center">
              <CheckCircleIcon className="w-16 h-16 text-green-400 mb-4" />
              <h3 className="text-xl font-semibold text-white mb-2">Importazione completata!</h3>
              <p className="text-gray-400">
                {importResult && (
                  <>
                    {importResult.imported || 0} {title.includes('Immobili') ? 'immobili' : 'clienti'} importati con successo.
                    {geocodingComplete && ' Le coordinate sono state identificate.'}
                  </>
                )}
              </p>
            </div>
            <div className="flex justify-end">
              <button
                onClick={onClose}
                className="px-6 py-2 bg-primary-500 hover:bg-primary-600 text-white rounded-lg transition-colors"
              >
                Chiudi
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
