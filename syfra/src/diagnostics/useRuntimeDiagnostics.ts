import { useEffect, useState } from 'react'
import { setDiagnosticCondition } from './client'
import type { DiagnosticEntry, RuntimeDiagnostics } from './types'

function isEntry(value: unknown): value is DiagnosticEntry {
  if (!value || typeof value !== 'object') return false
  const row = value as Partial<DiagnosticEntry>
  return (
    typeof row.id === 'string' &&
    typeof row.timestamp === 'string' &&
    Number.isFinite(Date.parse(row.timestamp)) &&
    (row.level === 'error' || row.level === 'warning' || row.level === 'info') &&
    typeof row.source === 'string' &&
    typeof row.message === 'string' &&
    [row.code, row.symbol, row.strategy, row.account, row.campaign].every(
      (field) => field === undefined || typeof field === 'string',
    ) &&
    (row.count === undefined || Number.isSafeInteger(row.count))
  )
}

function isJournal(value: unknown): value is RuntimeDiagnostics {
  if (!value || typeof value !== 'object') return false
  const journal = value as Partial<RuntimeDiagnostics>
  return (
    Array.isArray(journal.entries) &&
    journal.entries.every(isEntry) &&
    (journal.hasOlder === undefined || typeof journal.hasOlder === 'boolean') &&
    (journal.nextCursor === undefined || typeof journal.nextCursor === 'string') &&
    (journal.unavailableSources === undefined ||
      (Array.isArray(journal.unavailableSources) &&
        journal.unavailableSources.every((source) => typeof source === 'string')))
  )
}

export async function readJournalPage(path: string, history: boolean, signal: AbortSignal) {
  let response: Response | undefined
  try {
    response = await fetch(path, {
      cache: 'no-store',
      signal,
      headers: { Accept: 'application/json' },
    })
    if (!response.ok) throw Error('Operational journal request failed')
    const page: unknown = await response.json()
    if (!isJournal(page) || (history && page.hasOlder && !page.nextCursor))
      throw Error('Invalid operational journal response')
    if (!signal.aborted) {
      setDiagnosticCondition('diagnostics_transport', null)
      setDiagnosticCondition('diagnostics_service', null)
      // Individual source warnings are already recorded by the collector.
      const collectorDown = page.unavailableSources?.includes('Diagnostics collector')
      setDiagnosticCondition('diagnostics_collector', collectorDown ? true : null)
    }
    return page
  } catch (reason) {
    if (!signal.aborted) {
      if (response) {
        setDiagnosticCondition('diagnostics_transport', null)
        setDiagnosticCondition('diagnostics_service', response.ok ? reason : response.status)
      } else {
        setDiagnosticCondition('diagnostics_transport', true)
      }
    }
    throw reason
  }
}

interface ReadState {
  path: string
  journal: RuntimeDiagnostics | null
  status: 'loading' | 'ready' | 'unavailable'
}

export function useRuntimeDiagnostics(level: string, source: string, query: string) {
  const [result, setResult] = useState<ReadState>({ path: '', journal: null, status: 'loading' })
  const [sources, setSources] = useState<readonly string[]>([])
  const [attempt, setAttempt] = useState(0)
  // Keep page boundaries, not the payloads of earlier pages.
  const [cursors, setCursors] = useState<string[] | null>(null)
  const browsingHistory = cursors !== null
  const params = new URLSearchParams()
  if (browsingHistory) {
    params.set('history', '1')
    if (level !== 'all') params.set('level', level)
    if (source) params.set('source', source)
    if (query.trim()) params.set('q', query.trim())
    const cursor = cursors.at(-1)
    if (cursor) params.set('before', cursor)
  }
  const path = '/api/diagnostics' + (browsingHistory ? '?' + params.toString() : '')
  const current = result.path === path
  const journal = current ? result.journal : null
  const status = current ? result.status : 'loading'

  useEffect(() => {
    const controller = new AbortController()
    let timer: number
    async function read() {
      try {
        const page = await readJournalPage(path, browsingHistory, controller.signal)
        if (controller.signal.aborted) return
        setSources((known) => {
          const next = new Set(known)
          for (const entry of page.entries) next.add(entry.source)
          return next.size === known.length ? known : [...next].sort()
        })
        setResult({ path, journal: page, status: 'ready' })
      } catch {
        if (!controller.signal.aborted) {
          setResult((previous) => ({
            path,
            journal: previous.path === path ? previous.journal : null,
            status: 'unavailable',
          }))
        }
      } finally {
        if (!controller.signal.aborted && !browsingHistory) timer = window.setTimeout(read, 5000)
      }
    }
    if (browsingHistory) timer = window.setTimeout(read, 180)
    else void read()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [attempt, path, browsingHistory])

  return {
    journal,
    status,
    sources,
    browsingHistory,
    path,
    loadHistory: () => {
      if (!journal?.hasOlder || status !== 'ready') return
      // A filtered archive query starts at its newest match; an unfiltered one
      // continues immediately after the last entry in the visible server page.
      const filtered = level !== 'all' || Boolean(source || query.trim())
      const cursor = !browsingHistory && filtered ? '' : (journal.nextCursor ?? '')
      setCursors((previous) => [...(previous ?? []), cursor])
    },
    previousPage:
      cursors && cursors.length > 1 ? () => setCursors(cursors.slice(0, -1)) : undefined,
    latest: () => setCursors(null),
    resetPage: () => setCursors((previous) => previous && ['']),
    retry: () => {
      setResult((previous) => ({ ...previous, status: 'loading' }))
      setAttempt((current) => current + 1)
    },
  }
}
