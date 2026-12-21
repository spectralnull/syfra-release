export interface DiagnosticEntry {
  id: string
  timestamp: string
  level: 'error' | 'warning' | 'info'
  source: string
  message: string
  code?: string
  symbol?: string
  strategy?: string
  account?: string
  campaign?: string
  count?: number
}

export interface RuntimeDiagnostics {
  entries: DiagnosticEntry[]
  unavailableSources?: string[]
  hasOlder?: boolean
  nextCursor?: string
}
