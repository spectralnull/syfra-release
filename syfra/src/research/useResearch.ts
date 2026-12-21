import { useCallback, useEffect, useRef, useState } from 'react'
import { setDiagnosticCondition, recordClientDiagnostic } from '../diagnostics/client'
import { omexStructurePreset } from './contract'
import type { ResearchSubmission, ResearchTarget, SavedCampaign } from './contract'
import {
  applyRecord,
  canRetryResearch,
  exceedsResearchLimit,
  interpreting,
  isRecord,
  isSubmission,
  researchFinished,
  restoreTicket,
  type ResearchTicket,
} from './session'
import { confirmPost, forgetResearch, rememberPost, restoreResearch, researchTabKey, storeResearchTicket } from './storage'
import type { useWorkerControl } from '../strategies/control/useWorkerControl'
import type { StrategyFeed } from '../strategies/data'
import type { ExecutionFeed } from '../execution/useExecution'
import { campaignFetch, campaignScope, useCampaignScope, selectAccountMessage } from './campaignScope'
import { startImported } from './campaignCatalog'
import { submitResearch, type CpuWarning } from './submitResearch'
import { conflictingDestination, isResearchTarget, mssSimulationWallet, researchReceiptMessage, selectedResearchTarget } from './target'

const endpoint = '/api/strategies/research'
export type WorkerControls = ReturnType<typeof useWorkerControl>
export function useResearch(
  workers: WorkerControls,
  mode: StrategyFeed['mode'],
  execution: ExecutionFeed,
  switchAccount: (target: ResearchTarget, text: string) => void,
  transferredDraft?: string,
) {
  const scope = useCampaignScope()
  const tabKey = researchTabKey(scope ?? undefined)
  const selectedTarget = selectedResearchTarget(execution)
  const [ticket, setTicket] = useState<ResearchTicket | null>(() => {
    if (!scope) return null
    try {
      return restoreResearch(sessionStorage, localStorage, scope)
    } catch {
      try {
        return restoreTicket(sessionStorage.getItem(tabKey))
      } catch {
        return null
      }
    }
  })
  const current = useRef(ticket)
  const [error, setError] = useState('')
  const [sending, setSending] = useState(false)
  const alive = useRef(true)
  const post = useRef<AbortController | null>(null)
  const [editor, setEditor] = useState<'new' | 'request' | 'saved' | null>(transferredDraft ? 'new' : null)
  const [minimized, setMinimized] = useState(false)
  const minimize = useCallback(() => setMinimized(true), [])
  const draftKey = scope && 'syfra.research-draft.v1:' + scope
  const [draft, setDraft] = useState(() => {
    try { return transferredDraft ?? (draftKey && sessionStorage.getItem(draftKey)) ?? '' }
    catch { return transferredDraft ?? '' }
  })
  // A clarification belongs to the current ticket, never to the next thesis.
  const [reply, setReply] = useState('')
  useEffect(() => {
    if (!draftKey || editor !== 'new') return
    try {
      if (draft) sessionStorage.setItem(draftKey, draft)
      else sessionStorage.removeItem(draftKey)
    } catch { /* The current tab can continue in memory. */ }
  }, [draftKey, draft, editor])
  const [cpuWarning, setCpuWarning] = useState<CpuWarning | null>(null)
  const [redirectTarget, setRedirectTarget] = useState<ResearchTarget | null>(null)
  const waiting = useRef<((proceed: boolean) => void) | null>(null)
  const requestedReset = useRef<string>()
  const resetRevision = workers.status?.lastResetRevision ?? 0
  const lastCommand = workers.status?.lastCommand
  useEffect(() => {
    if (!resetRevision) return
    const old = current.current
    const ownSwitch = old?.submission.saved && lastCommand?.requestId === old.submission.saved.resetId
    const beforeReset = (old?.record?.receipt?.revision ?? old?.submission.expectedRevision ?? 0) < resetRevision
    const newerSelection = old?.submission.saved && lastCommand?.requestId === old.submission.requestId
    const stale = old && beforeReset && !ownSwitch && !newerSelection &&
      old.record?.profile?.preset !== omexStructurePreset
    if (stale) {
      waiting.current?.(false)
      current.current = null
      post.current?.abort()
      setTicket(null)
      setReply('')
      setError('')
      setEditor(view => view === 'request' ? 'new' : view)
      try {
        forgetResearch(sessionStorage, localStorage, old.submission.requestId, scope ?? undefined)
      } catch { /* In-memory state is already cleared. */ }
    }
    if (lastCommand?.action === 'reset' && requestedReset.current === lastCommand.requestId) {
      requestedReset.current = undefined
      setDraft('')
      setEditor('new')
      setMinimized(false)
      setError('')
    }
  }, [resetRevision, lastCommand?.requestId, lastCommand?.action, scope])
  const blocked =
    !scope ? selectAccountMessage : mode !== 'local'
      ? 'Modo replay. Selecione Local em Actions para iniciar uma pesquisa.'
      : workers.readError || !workers.status?.available
        ? workers.readError || 'Aguardando revisão do controlador local.'
        : workers.pending || workers.sending
          ? 'Há um comando do controlador aguardando confirmação.'
          : workers.status.factory.state === 'resetting'
            ? 'Encerrando a mineração anterior. O envio será liberado assim que o Factory estiver pronto.'
            : ''

  const save = useCallback((next: ResearchTicket) => {
    const previous = current.current
    if (!next.unconfirmed && previous?.unconfirmed && isSubmission(previous.submission)) {
      try {
        confirmPost(localStorage, previous.submission, scope ?? undefined)
      } catch {
        /* Storage is optional. */
      }
    }
    current.current = next
    setTicket(next)
    try {
      storeResearchTicket(sessionStorage, tabKey, next)
    } catch {
      /* Keep the in-memory receipt. */
    }
  }, [tabKey, scope])
  const id = ticket?.submission.requestId
  const finished = researchFinished(ticket?.record)
  const acceptedCampaign = ticket?.record?.status === 'accepted' && ticket.record.target &&
    ticket.record.target.venue !== 'paper' ? ticket.record.receipt?.campaignId : undefined
  const refreshWorkers = workers.refresh
  const refreshExecution = execution.refresh
  useEffect(() => {
    if (!acceptedCampaign) return
    void refreshWorkers()
    void refreshExecution()
  }, [id, acceptedCampaign, refreshWorkers, refreshExecution])

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      waiting.current?.(false)
      post.current?.abort()
    }
  }, [])

  useEffect(() => {
    if (!id) return
    const ctl = new AbortController()
    let timer: number | undefined
    let reading = false
    async function read() {
      window.clearTimeout(timer)
      if (document.hidden || ctl.signal.aborted || reading) return
      reading = true
      const timeout = AbortSignal.timeout(30_000)
      try {
        const before = current.current
        if (!before || before.submission.requestId !== id || post.current) return
        const res = await campaignFetch(scope, endpoint + '/' + id, {
          cache: 'no-store',
          credentials: 'same-origin',
          signal: AbortSignal.any([ctl.signal, timeout]),
        })
        if (ctl.signal.aborted || current.current !== before || post.current) return
        if (res.status === 404 && before.unconfirmed) {
          setError('O servidor ainda não confirmou o envio. Você pode repetir o mesmo pedido.')
          return
        }
        const payload: unknown = await res.json()
        if (ctl.signal.aborted || current.current !== before || post.current) return
        if (!res.ok && payload && typeof payload === 'object' && 'error' in payload &&
            typeof payload.error === 'string' && payload.error.trim()) {
          setDiagnosticCondition('research_status', true)
          setError(payload.error)
          return
        }
        if (!res.ok || !isRecord(payload)) throw Error()
        setDiagnosticCondition('research_status', null)
        const next = applyRecord(before, payload, false)
        save(next)
        if (!next.unconfirmed) setError('')
      } catch (failure) {
        if (!ctl.signal.aborted && !post.current) {
          setDiagnosticCondition('research_status', failure)
          setError(timeout.aborted ? 'A consulta ao pedido excedeu o tempo de espera. Tentando novamente.'
            : 'Não foi possível consultar o pedido. O último recibo foi preservado.')
        }
      } finally {
        reading = false
        if (!ctl.signal.aborted && !finished && !document.hidden)
          timer = window.setTimeout(read, 1600)
      }
    }
    void read()
    document.addEventListener('visibilitychange', read)
    return () => {
      ctl.abort()
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', read)
    }
  }, [id, finished, save, scope])

  async function dispatch(op: ResearchSubmission, newRequest = false) {
    if (!scope || blocked || post.current) return
    const accountScope = scope
    const before = current.current
    const priorEditor = editor
    const previousReply = reply
    setRedirectTarget(null)
    let undoPending: (() => void) | undefined
    const ctl = new AbortController()
    post.current = ctl
    const prior =
      current.current?.submission.requestId === op.requestId ? current.current.record : null
    function persistPending() {
      try {
        undoPending = rememberPost(localStorage, op, newRequest, accountScope)
      } catch { /* Tab-local recovery remains available. */ }
      save({ submission: op, record: prior, unconfirmed: true })
    }
    function restorePrevious() {
      try {
        undoPending?.()
        undoPending = undefined
        if (before) storeResearchTicket(sessionStorage, tabKey, before)
        else sessionStorage.removeItem(tabKey)
      } catch { /* In-memory restoration still works. */ }
    }
    persistPending()
    // An unconfirmed thesis is retried from its ticket using the same ID.
    if (priorEditor === 'new') setDraft('')
    setReply('')
    setEditor('request')
    setError('')
    setSending(true)
    try {
      const response = await submitResearch(scope, op, ctl.signal, campaigns => new Promise(resolve => {
        // The server has not queued this request. A tab closed while the
        // operator decides must reopen its last real ticket.
        restorePrevious()
        const decide = (proceed: boolean) => {
          if (proceed && !ctl.signal.aborted && alive.current) persistPending()
          waiting.current = null
          if (alive.current) setCpuWarning(null)
          resolve(proceed)
        }
        waiting.current = decide
        setCpuWarning({ campaigns, decide })
      }))
      if (!alive.current || current.current?.submission.requestId !== op.requestId) return
      const changed = response?.res.status === 409 && response.data?.code === 'campaign_scope_changed' &&
        isResearchTarget(response.data.target) && campaignScope(response.data.target) !== scope
      if (!response || changed) {
        restorePrevious()
        current.current = before
        setTicket(before)
        setEditor(view => view && priorEditor)
        if (priorEditor === 'new') setDraft(op.text)
        setReply(previousReply)
        if (response && changed) setRedirectTarget(response.data.target)
        return
      }
      const { res, data } = response
      if (isRecord(data)) {
        if (priorEditor === 'new' && draftKey) {
          try { sessionStorage.removeItem(draftKey) } catch { /* Storage is optional. */ }
        }
        save(applyRecord(current.current, data, true))
        if (!res.ok) void workers.refresh()
      } else {
        recordClientDiagnostic('research_submission', data?.error, res.status)
        if ([400, 413, 415].includes(res.status)) {
          if (prior) save({ ...current.current, record: prior, unconfirmed: false })
          else {
            current.current = null
            setTicket(null)
            try {
              confirmPost(localStorage, op, scope)
              sessionStorage.removeItem(tabKey)
            } catch {
              /* Session-only storage. */
            }
          }
          setEditor(view => view && (op.saved ? 'saved' : op.answer !== undefined ? 'request' : 'new'))
          if (op.answer !== undefined) setReply(op.answer)
          else if (!op.saved) setDraft(op.text)
        }
        setError(
          typeof data?.error === 'string'
            ? data.error
            : 'Envio sem recibo. Consulte o pedido antes de repetir.',
        )
      }
    } catch (failure) {
      if (alive.current && current.current?.submission.requestId === op.requestId) {
        recordClientDiagnostic('research_submission', failure)
        setError('Envio sem confirmação. A consulta e uma nova tentativa usam o mesmo ID.')
      }
    } finally {
      if (post.current === ctl) post.current = null
      if (alive.current) setSending(false)
    }
  }
  function open(text?: string) {
    setMinimized(false)
    if (text !== undefined) {
      setError('')
      if (text) {
        setRedirectTarget(null)
        setDraft(text)
      }
      setEditor('new')
      return
    }
    if (minimized && editor) return
    setError('')
    const job = current.current
    const pending =
      job &&
      (job.unconfirmed ||
        !job.record ||
        interpreting(job.record?.status) ||
        job.record?.status === 'clarification')
    setEditor(pending || job?.record?.status === 'blocked' ? 'request' : 'new')
  }
  function submit() {
    if (blocked || post.current || !workers.status) return
    if (editor === 'new' && exceedsResearchLimit(draft, false)) return
    if (
      editor === 'request' &&
      current.current?.record?.status === 'clarification' &&
      exceedsResearchLimit(reply, true)
    )
      return
    const job = current.current
    if (editor === 'new' && draft.trim()) {
      void dispatch(
        {
          requestId: crypto.randomUUID(),
          text: draft,
          expectedRevision: workers.status.revision,
          target: selectedTarget,
        },
        true,
      )
    } else if (editor === 'request' && job) {
      if (conflictingDestination(job.record)) return
      if (job.unconfirmed && isSubmission(job.submission)) void dispatch(job.submission)
      else if (
        job.record &&
        ((job.record.status === 'clarification' && reply.trim()) || canRetryResearch(job.record.status))
      ) {
        void dispatch({
          requestId: job.submission.requestId,
          text: job.submission.text,
          version: job.record.version,
          expectedRevision: workers.status.revision,
          ...(job.record.status === 'clarification' && { answer: reply }),
        })
      }
    }
  }
  return {
    ticket,
    receiptMessage: researchReceiptMessage(
      ticket?.record, workers.readError || !workers.status?.available ? null : workers.status.campaignId, execution,
    ),
    error,
    sending,
    blocked,
    selectedTarget,
    execution,
    activeCampaignId: workers.status?.campaignId,
    mssPaperWalletId: mssSimulationWallet(ticket?.record, workers.readError ? null : workers.status),
    editor,
    visible: !!editor && !minimized,
    minimize,
    draft: editor === 'request' ? reply : draft,
    setDraft: (text: string) => {
      setRedirectTarget(null)
      if (editor === 'request') setReply(text)
      else setDraft(text)
    },
    open,
    submit,
    cpuWarning,
    redirectTarget,
    reviewDestination: () => { if (redirectTarget && draft.trim()) switchAccount(redirectTarget, draft) },
    resetFactory: () => { requestedReset.current = workers.request('reset') },
    canReset: !blocked && !sending && workers.status?.lastCommand?.action !== 'reset',
    showSaved: () => {
      setMinimized(false)
      setEditor('saved')
      setError('')
    },
    startSaved: (item: SavedCampaign) => {
      if (!workers.status || blocked || post.current) return
      if (item.imported) {
        const controller = new AbortController()
        post.current = controller
        setSending(true)
        setError('')
        void startImported(item, scope, selectedTarget.accountId, workers.status.revision, controller.signal)
          .then(() => {
            if (controller.signal.aborted) return
            void refreshWorkers()
            void refreshExecution()
            setMinimized(true)
          }).catch(e => {
            if (!controller.signal.aborted) setError(e instanceof Error ? e.message : 'Confira o Monitor Paper.')
          }).finally(() => {
            if (post.current === controller) post.current = null
            if (alive.current) setSending(false)
          })
        return
      }
      void dispatch({ requestId: crypto.randomUUID(), expectedRevision: workers.status.revision,
        text: item.title, target: item.target, saved: { sourceId: item.sourceId, resetId: crypto.randomUUID() } }, true)
    },
    review: () => {
      setMinimized(false)
      setEditor('request')
    },
    close: () => {
      waiting.current?.(false)
      setRedirectTarget(null)
      setReply('')
      setEditor(null)
    },
  }
}
export type ResearchSession = ReturnType<typeof useResearch>
