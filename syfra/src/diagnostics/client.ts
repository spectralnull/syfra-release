import { useSyncExternalStore } from 'react'
import type { DiagnosticEntry } from './types'

const events = {
  runtime_error: ['Browser', 'error', 'Unhandled JavaScript exception.'],
  promise_rejected: ['Browser', 'error', 'Unhandled asynchronous failure.'],
  resource_failed: ['Browser', 'warning', 'An application asset could not be loaded.'],
  diagnostics_transport: [
    'Diagnostics',
    'error',
    'The browser received no HTTP response from the operational journal endpoint.',
  ],
  diagnostics_service: ['Diagnostics', 'error', 'Could not read the operational journal.'],
  diagnostics_collector: [
    'Diagnostics',
    'warning',
    'The diagnostics collector is unavailable. The journal may be out of date.',
  ],
  execution_status: ['Execution', 'error', 'Could not read the execution service.'],
  execution_transport: ['Execution', 'error', 'The browser could not complete a status read from the local execution endpoint after retry.'],
  execution_read_recovered: ['Execution', 'warning', 'The local execution status read recovered on retry.'],
  live_status: ['Execution', 'error', 'Live execution status is unavailable.'],
  live_heartbeat: [
    'Execution',
    'warning',
    'The live worker heartbeat is late while managing an active account.',
  ],
  reconciliation_late: [
    'Execution',
    'warning',
    'Account reconciliation is late while managing a live position or authorization.',
  ],
  paper_status: ['Paper', 'error', 'Paper wallet status is unavailable.'],
  signal_tape: ['Signals', 'warning', 'Could not read strategy events from the Monitor.'],
  signal_detail: ['Signals', 'warning', 'Could not read the selected signal and execution records.'],
  account_connect: ['Execution', 'error', 'The execution account check failed.'],
  manual_ticket: ['Execution', 'error', 'The manual trading request failed.'],
  execution_allocation: ['Execution', 'error', 'Could not save the account allocation.'],
  execution_authorization: ['Execution', 'error', 'The execution authorization command failed.'],
  catalog_refresh: ['Execution', 'error', 'Could not refresh venue contract coverage.'],
  paper_wallet: ['Paper', 'error', 'The paper wallet command failed.'],
  bybit_reader: ['Bybit', 'error', 'The wallet reader request failed.'],
  paper_portfolio: ['Monitor', 'error', 'Could not read the paper portfolio.'],
  monitor_heartbeat: ['Monitor', 'warning', 'The active paper Monitor heartbeat is late.'],
  factory_heartbeat: ['Factory', 'warning', 'The active Factory heartbeat is late.'],
  strategy_snapshot: ['Factory', 'error', 'Could not read the campaign snapshot.'],
  strategy_replay: ['Factory', 'error', 'Could not load the campaign recording.'],
  worker_status: ['Controller', 'error', 'Could not read the worker controller.'],
  worker_transport: [
    'Controller',
    'error',
    'The browser received no HTTP response from the local controller endpoint.',
  ],
  worker_supervisor: [
    'Supervisor',
    'error',
    'The controller reported a problem with the worker supervisor.',
  ],
  worker_declined: ['Controller', 'warning', 'The controller declined the command.'],
  worker_unconfirmed: ['Controller', 'error', 'Worker command delivery is unconfirmed.'],
  research_status: ['Research', 'error', 'Could not read the research receipt.'],
  research_submission: ['Research', 'error', 'The research request was not confirmed.'],
  market_series: ['Market', 'error', 'Could not read the selected market series.'],
} as const

type EventCode = keyof typeof events
const maxEntries = 200
const entryPrefix = 'syfra.diagnostics.client.v1.'
const conditionPrefix = 'syfra.diagnostics.condition.v1.'
const uuid = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i
const listeners = new Set<() => void>()
const lastWritten = new Map<EventCode, string>()
// Used only if a browser refuses a condition write.
const memoryConditions = new Map<EventCode, string | null>()

// Published by the local paper reader. Raw SQLite, filesystem and process messages are private.
const paperReadReasons = new Set([
  'Paper wallet database remained busy after retry.',
  'Paper wallet database could not be read.',
  'Paper wallet ledger contains invalid data.',
  'Paper wallet status reader is unavailable.',
  'Paper wallet status reader timed out.',
  'Selected paper ledger is missing.',
  'Paper ledger cannot be verified.',
  'Missing paper wallet capital.',
  'Paper ledger has no balance record.',
  'Invalid paper wallet ID.',
])

// Only these canonical explanations can be persisted. Unknown text can include API keys,
// account data, research prompts or a complete venue response.
const reasons: [RegExp, string][] = [
  [/^Supervisor heartbeat unavailable\.$/, 'Supervisor heartbeat unavailable.'],
  [/valid local execution authorization token/i, 'Local authorization was declined.'],
  [
    /credentials unavailable|missing credentials/i,
    'Account credentials are unavailable on the worker host.',
  ],
  [/API code invalid|invalid API key/i, 'The exchange rejected the API credentials.'],
  [/wallet permissions|trading permission/i, 'Check the account permissions and environment.'],
  [/check the local clock/i, 'The exchange rejected the timestamp.'],
  [
    /settings changed|revision|campaign changed/i,
    'The controller state changed. Refresh its status.',
  ],
  [
    /insufficient (?:funds|margin|budget|balance)|budget exceeds available|margem disponível/i,
    'The available funds do not meet the requirement.',
  ],
  [
    /stale (?:market|quote)|(?:worker|executor|quote|publisher|receipt).*(?:stale|expired)/i,
    'The required state or quote is stale.',
  ],
  [/invalid.*(?:response|snapshot)|unreadable|JSON/i, 'The response format is invalid.'],
  [/failed to fetch|networkerror|did not respond|timed out/i, 'The service did not respond.'],
  [/reconcil/i, 'Reconciliation is required.'],
]

function safeReason(detail: unknown): string {
  if (typeof detail === 'number' && Number.isInteger(detail) && detail >= 400 && detail < 600)
    return 'HTTP ' + detail + '.'
  const candidate = detail instanceof Error ? detail.message : detail
  if (typeof candidate === 'string' && paperReadReasons.has(candidate)) return candidate
  const message = typeof candidate === 'string' ? candidate.slice(0, 1024) : ''
  const match = reasons.find(([pattern]) => pattern.test(message))
  if (match) return match[1]
  if (detail instanceof Error) {
    if (detail instanceof SyntaxError) return 'SyntaxError.'
    if (detail instanceof TypeError) return 'TypeError.'
    if (detail instanceof RangeError) return 'RangeError.'
    if (detail instanceof ReferenceError) return 'ReferenceError.'
  }
  return ''
}

interface RecordData {
  kind: EventCode
  reason: string
  time: number
  count: number
}
const records = new Map<string, RecordData>()
let snapshot: readonly DiagnosticEntry[] = []

function decode(raw: string): RecordData | null {
  try {
    const r = JSON.parse(raw)
    if (
      !r ||
      typeof r.kind !== 'string' ||
      !Object.hasOwn(events, r.kind) ||
      typeof r.reason !== 'string' ||
      !Number.isSafeInteger(r.time) ||
      r.time < 0 ||
      r.time > 8.64e15 ||
      !Number.isSafeInteger(r.count) ||
      r.count < 1
    )
      return null
    const known =
      !r.reason ||
      paperReadReasons.has(r.reason) ||
      /^HTTP [45]\d\d\.$/.test(r.reason) ||
      /^(Syntax|Type|Range|Reference)Error\.$/.test(r.reason) ||
      reasons.some(([, text]) => text === r.reason)
    return known ? { kind: r.kind, reason: r.reason, time: r.time, count: r.count } : null
  } catch {
    return null
  }
}

function updateSnapshot() {
  const sorted = [...records].sort(
    ([idA, a], [idB, b]) => b.time - a.time || idB.localeCompare(idA),
  )
  for (const [id] of sorted.slice(maxEntries)) {
    records.delete(id)
    try {
      window.localStorage.removeItem(entryPrefix + id)
    } catch {
      /* Memory-only sessions keep the same bound. */
    }
  }
  snapshot = sorted.slice(0, maxEntries).map(([id, r]) => ({
    id: 'client:' + id,
    timestamp: new Date(r.time).toISOString(),
    level: events[r.kind][1],
    source: events[r.kind][0],
    code: r.kind,
    message: [events[r.kind][2], r.reason].filter(Boolean).join(' '),
    count: r.count,
  }))
  for (const callback of listeners) callback()
}

function append(kind: EventCode, reason: string, merge: boolean) {
  const now = Date.now()
  const priorId = lastWritten.get(kind)
  const prior = priorId ? records.get(priorId) : undefined
  // Only the originating tab updates its own row. Independent actions in other tabs
  // cannot overwrite this occurrence in a shared localStorage array.
  const repeat = merge && prior && prior.reason === reason && now - prior.time < 30000
  const id = repeat ? priorId! : crypto.randomUUID()
  const row = { kind, reason, time: now, count: repeat ? prior.count + 1 : 1 }
  records.set(id, row)
  lastWritten.set(kind, id)
  try {
    window.localStorage.setItem(entryPrefix + id, JSON.stringify(row))
  } catch {
    /* Keep the journal accessible when browser storage is unavailable. */
  }
  updateSnapshot()
  return id
}

export function recordClientDiagnostic(kind: EventCode, detail?: unknown, httpStatus?: number) {
  return append(kind, safeReason(detail) || safeReason(httpStatus), true)
}

// A failed poll is one incident until its cause changes or a successful read resolves it.
// Sharing the incident ID across tabs/reloads avoids counting retries as new failures.
export function setDiagnosticCondition(kind: EventCode, failure: unknown) {
  const key = conditionPrefix + kind
  let previous = memoryConditions.get(kind)
  if (previous === undefined) {
    try {
      previous = window.localStorage.getItem(key)
    } catch {
      /* No stored condition is available. */
    }
  }
  if (failure == null) {
    if (!previous) return
    try {
      window.localStorage.removeItem(key)
      memoryConditions.delete(kind)
    } catch {
      memoryConditions.set(kind, null)
    }
    return
  }
  const reason = safeReason(failure)
  if (previous && uuid.test(previous)) {
    let prior = records.get(previous)
    if (!prior) {
      // A new incident in another tab can precede its asynchronous storage event.
      try {
        prior = decode(window.localStorage.getItem(entryPrefix + previous) ?? '') ?? undefined
      } catch {
        /* The entry may still exist only in another tab's memory. */
      }
    }
    if (prior?.kind === kind && prior.reason === reason) return
  }
  const id = append(kind, reason, false)
  try {
    window.localStorage.setItem(key, id)
    memoryConditions.delete(kind)
  } catch {
    memoryConditions.set(kind, id)
  }
}

export function getClientDiagnostics() {
  return snapshot
}

export function subscribeClientDiagnostics(callback: () => void) {
  listeners.add(callback)
  return () => {
    listeners.delete(callback)
  }
}

export function useClientDiagnostics() {
  return useSyncExternalStore(
    subscribeClientDiagnostics,
    getClientDiagnostics,
    getClientDiagnostics,
  )
}

export function installClientDiagnostics() {
  function restore() {
    try {
      const storage = window.localStorage
      for (let i = 0; i < storage.length; i++) {
        const key = storage.key(i)
        if (!key?.startsWith(entryPrefix)) continue
        const id = key.slice(entryPrefix.length)
        const row = uuid.test(id) && decode(storage.getItem(key) ?? '')
        if (row) records.set(id, row)
      }
    } catch {
      /* The listener also works without local storage. */
    }
    updateSnapshot()
  }
  function storage(event: StorageEvent) {
    if (event.key === null) {
      records.clear()
      memoryConditions.clear()
      restore()
      return
    }
    if (!event.key.startsWith(entryPrefix)) return
    const id = event.key.slice(entryPrefix.length)
    if (!uuid.test(id)) return
    const row = event.newValue && decode(event.newValue)
    if (row) records.set(id, row)
    else records.delete(id)
    updateSnapshot()
  }
  function onError(event: Event) {
    if (event instanceof ErrorEvent) {
      recordClientDiagnostic('runtime_error', event.error)
    } else if (
      event.target instanceof HTMLScriptElement ||
      event.target instanceof HTMLLinkElement ||
      event.target instanceof HTMLImageElement
    ) {
      recordClientDiagnostic('resource_failed')
    }
  }
  function onRejection(event: PromiseRejectionEvent) {
    if (event.reason instanceof DOMException && event.reason.name === 'AbortError') return
    recordClientDiagnostic('promise_rejected', event.reason)
  }
  restore()
  window.addEventListener('storage', storage)
  window.addEventListener('error', onError, true)
  window.addEventListener('unhandledrejection', onRejection)
  return () => {
    window.removeEventListener('storage', storage)
    window.removeEventListener('error', onError, true)
    window.removeEventListener('unhandledrejection', onRejection)
  }
}
