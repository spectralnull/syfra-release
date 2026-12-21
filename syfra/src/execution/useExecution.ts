import { useCallback, useEffect, useRef, useState } from 'react'
import { recordClientDiagnostic, setDiagnosticCondition } from '../diagnostics/client'
import { ExecutionReadError, readExecutionStatus } from './readStatus'
import { accountFreshness, accountHeartbeat, accountSnapshotCurrent, heartbeatLimitMs, needsStatusFollowUp, reconciliationLimitMs } from './accountFreshness'
import { requiresExecutionAuthorization } from './contracts'
import type {
  ExecutionAction,
  ExecutionCommand,
  ExecutionStatus,
  ExecutionVenue,
  LiveAccount,
  ManualOrderAction,
  NetCloseAction,
  PaperCloseAction,
} from './contracts'

export type ExecutionView = { venue: 'paper' | ExecutionVenue; accountId: string }
const key = 'syfra.execution-view.v1'
export function currentPositionSnapshot(account: LiveAccount | undefined, feed: Pick<ExecutionFeed, 'readError' | 'status'>) {
  const age = Date.now() - (account?.positionSnapshotMs ?? 0)
  return Boolean(account?.positionCloseSupported && account.entryHold !== 'fill-history-pending'
    && account.connected && !feed.readError && !feed.status?.liveError
    && age >= 0 && age <= reconciliationLimitMs)
}
const commandEvent = {
  'manual-open': 'manual_ticket',
  'manual-close': 'manual_ticket',
  'manual-chase': 'manual_ticket',
  'manual-stop-chase': 'manual_ticket',
  'manual-cancel': 'manual_ticket',
  'save-allocation': 'execution_allocation',
  'paper-create': 'paper_wallet',
  'paper-resume': 'paper_wallet',
  'paper-close': 'paper_wallet',
  'paper-close-all': 'paper_wallet',
  'refresh-catalog': 'catalog_refresh',
  connect: 'account_connect',
  watch: 'execution_authorization',
  arm: 'execution_authorization',
  'arm-research': 'execution_authorization',
  disarm: 'execution_authorization',
  'reconcile-entry': 'execution_authorization',
} as const satisfies Record<ExecutionAction['action'], string>
export function reportExecutionRead(data: ExecutionStatus, includePaper: boolean) {
  setDiagnosticCondition('execution_transport', null)
  setDiagnosticCondition('execution_status', null)
  setDiagnosticCondition('live_status', data.liveError || null)
  if (includePaper) setDiagnosticCondition('paper_status', data.paperError || null)
  if (!data.live || data.liveError || !Array.isArray(data.live.accounts)) return
  const active = data.live.accounts.filter(managesLiveOrders)
  const now = Date.now()
  const sharedHeartbeat = data.live.workerHeartbeatMs
  const lateHeartbeat = active.some(a => {
    const heartbeat = accountHeartbeat(a, sharedHeartbeat)
    return a.workerHeartbeatMs === null || (heartbeat != null && heartbeat > 0 && now - heartbeat > heartbeatLimitMs)
  })
  setDiagnosticCondition('live_heartbeat', lateHeartbeat ? true : null)
  const lateReconciliation = active.some(a => {
    const heartbeat = accountHeartbeat(a, sharedHeartbeat)
    return heartbeat != null && heartbeat > 0 && now - heartbeat <= heartbeatLimitMs &&
      a.connected && !a.error && a.lastReconciledMs != null && a.lastReconciledMs > 0 &&
      now - a.lastReconciledMs > reconciliationLimitMs
  })
  setDiagnosticCondition('reconciliation_late', lateReconciliation ? true : null)
}
function managesLiveOrders(account: LiveAccount) {
  return account.registered !== false && (account.mode === 'live' || account.mode === 'draining')
}
function retainLiveSnapshot(
  next: ExecutionStatus,
  previous: ExecutionStatus | null,
): ExecutionStatus {
  return next.liveError && !next.live && previous?.live ? { ...next, live: previous.live } : next
}
function savedView(): ExecutionView {
  try {
    const v = JSON.parse(localStorage.getItem(key) ?? 'null')
    if ((v?.venue === 'bingx' || v?.venue === 'bybit') && typeof v.accountId === 'string') return v
  } catch {
    /* Storage may be unavailable in a private session. */
  }
  return { venue: 'paper', accountId: '' }
}
export function useExecution() {
  const [view, setView] = useState(savedView)
  const currentView = useRef(view)
  const [status, setStatus] = useState<ExecutionStatus | null>(null)
  const [readError, setReadError] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const outstanding = useRef<ExecutionCommand | null>(null)
  const reading = useRef<AbortController | null>(null)
  const writing = useRef<AbortController | null>(null)
  const paperRequested = useRef(view.venue === 'paper')
  const read = useCallback(async () => {
    if (reading.current || writing.current || document.hidden) return
    const ctl = new AbortController()
    const includePaper = paperRequested.current
    reading.current = ctl
    let retryReason: ExecutionReadError['detail'] | undefined
    try {
      const data = await readExecutionStatus(includePaper, ctl.signal, (error) => {
        retryReason = error.detail
        setReadError('Retrying execution status. Showing the last received state.')
      })
      if (!ctl.signal.aborted) {
        reportExecutionRead(data, includePaper)
        if (retryReason !== undefined) recordClientDiagnostic('execution_read_recovered', retryReason)
        setStatus((previous) => retainLiveSnapshot(data, previous))
        setReadError('')
      }
    } catch (error) {
      if (!ctl.signal.aborted) {
        const failure = error instanceof ExecutionReadError ? error : null
        setDiagnosticCondition(failure?.diagnostic === 'execution_transport' ? 'execution_status' : 'execution_transport', null)
        setDiagnosticCondition(failure?.diagnostic ?? 'execution_status', failure?.detail ?? error)
        setReadError((failure?.message ?? 'Execution status unavailable.') + ' Showing the last received state.')
      }
    } finally {
      if (reading.current === ctl) reading.current = null
    }
  }, [])
  const poll = useCallback((includePaper: boolean) => {
    paperRequested.current = includePaper
    void read()
    const timer = window.setInterval(read, 5000)
    document.addEventListener('visibilitychange', read)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', read)
      reading.current?.abort()
      reading.current = null
    }
  }, [read])
  useEffect(() => () => writing.current?.abort(), [])
  function select(venue: ExecutionView['venue'], accountId = '', expectedView?: ExecutionView) {
    if (expectedView && currentView.current !== expectedView) return
    const next = { venue, accountId }
    currentView.current = next
    setView(next)
    setMessage('')
    try {
      localStorage.setItem(key, JSON.stringify(next))
    } catch {
      /* In-memory view remains usable. */
    }
  }
  async function send(action: ExecutionAction, token: string | null, net?: { id: string; uncertain: boolean }) {
    if (writing.current) return false
    const submittedView = currentView.current
    const revision = action.action.startsWith('paper-')
      ? status?.paper?.revision
      : status?.live?.revision
    if (revision === undefined || (readError && !['disarm', 'manual-cancel', 'manual-stop-chase'].includes(action.action))) return false
    const candidate = { ...action, expectedRevision: revision }
    const prior = outstanding.current
    // Reuse the full request after an uncertain response, even if polling has
    // since observed the revision produced by that same server-side command.
    const repeated = prior && JSON.stringify(prior) === JSON.stringify({
      ...action, expectedRevision: prior.expectedRevision, requestId: prior.requestId,
    })
    const command: ExecutionCommand = repeated && !net ? prior : { ...candidate, requestId: net?.id ?? crypto.randomUUID() }
    outstanding.current = command
    const ctl = new AbortController()
    writing.current = ctl
    reading.current?.abort()
    setBusy(true)
    setMessage('')
    let httpStatus: number | undefined
    const timeout = net && window.setTimeout(() => ctl.abort(), 15_000)
    if (net) net.uncertain = true
    const includePaper = paperRequested.current || action.action.startsWith('paper-')
    try {
      const response = await fetch(includePaper ? '/api/execution' : '/api/execution?scope=live', {
        credentials: 'same-origin',
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token === null ? { 'X-Syfra-Confirm': command.requestId }
            : requiresExecutionAuthorization(action.action) ? { 'X-Syfra-Authorization': token } : {}),
        },
        body: JSON.stringify(command),
        signal: ctl.signal,
      })
      httpStatus = response.status
      const data = await response.json()
      if (!response.ok) {
        if (response.status < 500 && response.status !== 408) {
          outstanding.current = null
          if (net) net.uncertain = false
        }
        throw Error(data.error || 'Execution command failed.')
      }
      if (!data || !Object.hasOwn(data, 'paper') || !Object.hasOwn(data, 'live'))
        throw Error('Invalid execution response.')
      if (ctl.signal.aborted) return false
      reportExecutionRead(data, includePaper)
      outstanding.current = null
      setStatus((previous) => retainLiveSnapshot(data, previous))
      return true
    } catch (err) {
      if (!ctl.signal.aborted) {
        recordClientDiagnostic(commandEvent[action.action], err, httpStatus)
        if (currentView.current === submittedView) setMessage(err instanceof Error ? err.message : 'Request failed.')
      }
      return false
    } finally {
      if (timeout) window.clearTimeout(timeout)
      writing.current = null
      if (!ctl.signal.aborted || net) {
        setBusy(false)
        void read()
      }
    }
  }
  const accounts = status?.live?.accounts.filter((a) => a.registered !== false && a.venue === view.venue) ?? []
  const account = view.accountId
    ? accounts.find((a) => a.id === view.accountId)
    : accounts.length === 1
      ? accounts[0]
      : undefined
  const heartbeat = accountHeartbeat(account, status?.live?.workerHeartbeatMs)
  const unavailable = Boolean(readError || status?.liveError)
  const followUp = !unavailable && needsStatusFollowUp(account)
  useEffect(() => {
    if (!followUp) return
    // Only read the local ledger. Unchanged pending snapshots must not restart the burst.
    const timers = [1000, 2000, 3000].map(delay => window.setTimeout(read, delay))
    return () => timers.forEach(timer => window.clearTimeout(timer))
  }, [followUp, account?.id, account?.venue, account?.accountTag, read])
  const liveStale = unavailable || accountFreshness(heartbeat, account) !== 'current'
  const snapshotStale = unavailable || !accountSnapshotCurrent(heartbeat, account)
  return {
    view,
    select,
    status,
    readError,
    message,
    busy,
    submit: (action: Exclude<ExecutionAction, ManualOrderAction | PaperCloseAction>, token = '') => send(action, token),
    async submitNetClose(action: NetCloseAction, id: string): Promise<'accepted' | 'rejected' | 'uncertain'> {
      if (currentView.current !== view || (action.action === 'paper-close'
        ? view.venue !== 'paper' || action.walletId !== status?.paper?.activeWalletId
        : !account || account.id !== action.accountId || view.venue !== account.venue ||
          !currentPositionSnapshot(account, { readError, status }))) return 'rejected'
      const request = { id, uncertain: false }
      const ok = await send(action, null, request)
      return ok ? 'accepted' : request.uncertain ? 'uncertain' : 'rejected'
    },
    submitManual: (action: ManualOrderAction) => send(action, null),
    submitPaperClose: (action: PaperCloseAction) => currentView.current.venue === 'paper'
      && status?.paper?.activeWalletId === action.walletId ? send(action, null) : Promise.resolve(false),
    accounts,
    account,
    liveStale,
    snapshotStale,
    activeAccounts: status?.live?.accounts.filter(managesLiveOrders) ?? [],
    refresh: read,
    poll,
  }
}
export type ExecutionFeed = ReturnType<typeof useExecution>
