import { useCallback, useEffect, useRef, useState } from 'react'
import { campaignFetch, useCampaignScope, selectAccountMessage } from '../../research/campaignScope'
import { recordClientDiagnostic, setDiagnosticCondition } from '../../diagnostics/client'
import {
  isMonitorAction,
  isPeriodCommand,
  isWorkerCommand,
  isWorkerControl,
  type Operation,
  type WorkerCommand,
  type WorkerControl,
} from './contract'

const endpoint = '/api/strategies/'
const pendingKey = (scope: string) => 'syfra.worker-command.v1:' + scope
const unavailable = 'Controlador indisponível.'

// The AlgoMaker receipt only covers its own workers. After uncertain delivery a live
// Start must reach the coordinator again to confirm the execution service as well.
export function confirmedByWorkerReceipt(operation: Operation, status: WorkerControl) {
  const receipt = status.lastCommand
  return !('executionTarget' in operation) && receipt?.requestId === operation.requestId &&
    receipt.action === ('action' in operation ? operation.action : 'period') &&
    receipt.revision === operation.expectedRevision + 1 && status.revision >= receipt.revision
}

function remember(operation: Operation | null, scope: string | null) {
  if (!scope) return
  try {
    if (operation) sessionStorage.setItem(pendingKey(scope), JSON.stringify(operation))
    else sessionStorage.removeItem(pendingKey(scope))
  } catch {
    /* Requests remain idempotent for this session in memory. */
  }
}
function restoreOperation(scope: string | null): Operation | null {
  if (!scope) return null
  try {
    const saved = JSON.parse(sessionStorage.getItem(pendingKey(scope)) ?? 'null')
    if (isPeriodCommand(saved) || isWorkerCommand(saved)) return saved
  } catch {
    /* Missing or incompatible session storage. */
  }
  return null
}
async function readJson(response: Response) {
  if (!response.headers.get('content-type')?.includes('application/json'))
    throw Error('Resposta inválida do controlador.')
  return response.json()
}

export function reportWorkerRead(
  result:
    | { status: Pick<WorkerControl, 'available' | 'error'> }
    | { httpStatus?: number; failure: unknown },
) {
  if ('failure' in result && result.httpStatus === undefined) {
    setDiagnosticCondition('worker_transport', true)
    return
  }
  setDiagnosticCondition('worker_transport', null)
  if ('failure' in result) {
    const { httpStatus, failure } = result
    const reason = httpStatus !== undefined && httpStatus >= 400 ? httpStatus : failure
    setDiagnosticCondition('worker_status', reason)
    return
  }
  const { available, error } = result.status
  setDiagnosticCondition('worker_status', available ? null : error || unavailable)
  if (available) setDiagnosticCondition('worker_supervisor', error || null)
}

export function useWorkerControl(enabled = true) {
  const scope = useCampaignScope()
  // The account workspace retains the feed across desks. Keep its display constraints
  // for the same lifetime, separately from the revision used to issue commands.
  const [{ status, displayStatus }, setControl] = useState<{
    status: WorkerControl | null
    displayStatus: WorkerControl | null
  }>({ status: null, displayStatus: null })
  const [readError, setReadError] = useState('')
  const [notice, setNotice] = useState('')
  const [pending, setPending] = useState(() => restoreOperation(scope))
  const outstanding = useRef(pending)
  const [sending, setSending] = useState(false)
  const inPost = useRef(false)
  const lifetime = useRef<AbortController | null>(null)
  const readId = useRef(0)
  const clearPending = useCallback(() => {
    outstanding.current = null
    setPending(null)
    remember(null, scope)
  }, [scope])

  const refresh = useCallback(async () => {
    const signal = lifetime.current?.signal
    if (!signal || signal.aborted || inPost.current) return
    const id = ++readId.current
    let response: Response | undefined
    try {
      response = await campaignFetch(scope, endpoint + 'control', {
        signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
        cache: 'no-store',
        credentials: 'same-origin',
      })
      const payload = await readJson(response)
      if (!response.ok || !isWorkerControl(payload))
        throw Error(payload?.error || 'Resposta inválida do controlador.')
      if (signal.aborted || id !== readId.current) return
      setControl(previous => ({
        status: payload,
        displayStatus: payload.available ? payload : previous.displayStatus,
      }))
      reportWorkerRead({ status: payload })
      setReadError(payload.available ? '' : payload.error || unavailable)
      if (outstanding.current && confirmedByWorkerReceipt(outstanding.current, payload)) {
        clearPending()
        setNotice('Comando confirmado pelo controlador.')
      }
    } catch (reason) {
      if (!signal.aborted && id === readId.current) {
        reportWorkerRead({ httpStatus: response?.status, failure: reason })
        setReadError(reason instanceof Error ? reason.message : unavailable)
      }
    }
  }, [clearPending, scope])

  useEffect(() => {
    if (!enabled || !scope) {
      // A new visit must read the current revision before offering any commands.
      setControl(previous => previous.status ? { ...previous, status: null } : previous)
      setReadError('')
      setSending(false)
      setNotice('')
      return
    }
    const controller = new AbortController()
    lifetime.current = controller
    let timer: number | undefined
    let polling = false
    async function poll() {
      window.clearTimeout(timer)
      if (document.hidden || polling || controller.signal.aborted) return
      polling = true
      await refresh()
      polling = false
      if (!document.hidden && !controller.signal.aborted) timer = window.setTimeout(poll, 3000)
    }
    void poll()
    document.addEventListener('visibilitychange', poll)
    return () => {
      controller.abort()
      inPost.current = false
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', poll)
    }
  }, [enabled, scope, refresh])

  async function submit(operation: Operation) {
    const signal = lifetime.current?.signal
    if (!signal || signal.aborted || inPost.current) return
    inPost.current = true
    ++readId.current
    outstanding.current = operation
    setPending(operation)
    remember(operation, scope)
    setNotice('')
    setSending(true)
    try {
      const response = await campaignFetch(scope, endpoint + ('periodEnd' in operation ? 'period' : 'control'), {
        method: 'POST',
        signal: AbortSignal.any([signal, AbortSignal.timeout(45_000)]),
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(operation),
      })
      const result = await readJson(response)
      if (signal.aborted) return
      const reason = typeof result?.error === 'string' ? result.error : ''
      if (response.status === 202 && isWorkerControl(result)) {
        if ('action' in operation && (operation.action === 'reset' || isMonitorAction(operation.action)) &&
            confirmedByWorkerReceipt(operation, result)) {
          setControl(previous => {
            if (previous.status && previous.status.revision > result.revision) return previous
            const next = { ...result, liveService: previous.status?.liveService }
            return { status: next, displayStatus: next }
          })
        }
        clearPending()
        setNotice('notice' in result && typeof result.notice === 'string' ? result.notice : 'Comando aceito.')
      } else if ([400, 403, 409, 413, 415].includes(response.status)) {
        recordClientDiagnostic('worker_declined', response.status)
        clearPending()
        setNotice(reason || 'Comando recusado. Confira o estado atual.')
      } else {
        recordClientDiagnostic('worker_unconfirmed', response.status)
        setNotice(reason || 'Envio sem confirmação.')
      }
    } catch (error) {
      if (!signal.aborted) {
        recordClientDiagnostic('worker_unconfirmed', error)
        setNotice('Envio sem confirmação.')
      }
    } finally {
      // An aborted POST still needs its original id for a safe retry. Its late
      // completion must not unlock a different submission on the next visit.
      if (!signal.aborted) {
        inPost.current = false
        await refresh()
        if (!signal.aborted) setSending(false)
      }
    }
  }

  function request(action: 'start' | 'pause' | 'reset' | Omit<WorkerCommand, 'requestId' | 'expectedRevision'> | { periodEnd: string }) {
    if (!enabled || !status?.available || readError || sending || outstanding.current || inPost.current) return
    const envelope = { expectedRevision: status.revision, requestId: crypto.randomUUID() }
    const operation = typeof action === 'string' ? { ...envelope, action } : { ...envelope, ...action }
    if ('action' in operation && isMonitorAction(operation.action) && scope === 'paper') {
      if (!status.paperWalletId) return
      void submit({ ...operation, paperWalletId: status.paperWalletId })
    } else void submit(operation)
    return envelope.requestId
  }
  return {
    status,
    displayStatus,
    readError: scope ? readError : selectAccountMessage,
    notice,
    pending,
    sending,
    request,
    refresh,
    dismissPending: () => {
      if (!inPost.current) {
        clearPending()
        setNotice('')
      }
    },
    retry: () => {
      if (enabled && !sending && outstanding.current) void submit(outstanding.current)
    },
  }
}
