import { useEffect, useState } from 'react'
import { campaignFetch, useCampaignScope, selectAccountMessage } from '../../research/campaignScope'
import { setDiagnosticCondition } from '../../diagnostics/client'
import type {
  SignalDestination, SignalDetail, SignalEvent, SignalListView, SignalTapeFeed, SignalTapeSnapshot,
} from './types'
import { isSignalDetail, isSignalPage } from './validate'

const endpoint = '/api/strategies/signals'
const unreadable = 'Não foi possível ler as avaliações do Monitor.'
const initial: SignalTapeFeed = { snapshot: null, loading: true, error: null }

type ReadResult = { status: number; body: unknown; failure: unknown }

const inFlight = new Map<string, Promise<ReadResult>>()

async function fetchSignalData(path: string, scope: string): Promise<ReadResult> {
  let status = 0
  try {
    const response = await campaignFetch(scope, path, { cache: 'no-store', signal: AbortSignal.timeout(15_000) })
    status = response.status
    return { status, body: await response.json(), failure: response.ok ? null : status }
  } catch (reason) {
    return { status, body: null, failure: status >= 400 ? status : reason }
  }
}

// A reopened window can join the same GET until its body has finished loading.
function readSignalData(path: string, scope: string) {
  const key = scope + ':' + path
  const existing = inFlight.get(key)
  if (existing) return existing
  const request = fetchSignalData(path, scope).finally(() => inFlight.delete(key))
  inFlight.set(key, request)
  return request
}

export function pollSignals(path: string, receive: (result: ReadResult) => void, scope = 'paper') {
  let subscribed = true
  let timer: number | undefined
  let pending = false

  async function read() {
    window.clearTimeout(timer)
    if (pending || document.hidden || !subscribed) return
    pending = true
    const result = await readSignalData(path, scope)
    pending = false
    if (!subscribed) return
    receive(result)
    if (subscribed && !document.hidden) timer = window.setTimeout(read, 3000)
  }

  void read()
  document.addEventListener('visibilitychange', read)
  return () => {
    subscribed = false
    window.clearTimeout(timer)
    document.removeEventListener('visibilitychange', read)
  }
}

export function applySignalSnapshot(previous: SignalTapeFeed, page: SignalTapeSnapshot | null): SignalTapeFeed {
  if (!page) return { snapshot: previous.snapshot, loading: false, error: unreadable }
  if (page.status === 'unavailable') {
    const known = page.campaignId && previous.snapshot?.campaignId === page.campaignId ? previous.snapshot : null
    return {
      snapshot: { ...page, events: known?.events ?? [], nextCursor: known?.nextCursor ?? null },
      loading: false, error: unreadable,
    }
  }
  return { snapshot: page, loading: false, error: null }
}

export function useSignalTape(
  visible = true,
  view: SignalListView = 'detected',
  cursor: string | null = null,
  campaignId: string | null = null,
): SignalTapeFeed {
  const scope = useCampaignScope()
  const params = new URLSearchParams({ view })
  if (cursor) {
    params.set('cursor', cursor)
    if (campaignId) params.set('campaign', campaignId)
  }
  const path = endpoint + '?' + params
  const [state, setState] = useState({ path: '', feed: initial })
  useEffect(() => {
    if (!visible || !scope) return
    return pollSignals(path, ({ body, failure }) => {
      const page = isSignalPage(body) && (!failure || body.status === 'unavailable') ? body : null
      setDiagnosticCondition('signal_tape', !page || page.status === 'unavailable' ? failure ?? true : null)
      setState((old) => ({
        path,
        feed: applySignalSnapshot(old.path === path ? old.feed : initial, page),
      }))
    }, scope)
  }, [visible, path, scope])
  if (!scope) return { snapshot: null, loading: false, error: selectAccountMessage }
  return state.path === path ? state.feed : initial
}

interface DetailFeed {
  detail: SignalDetail | null
  loading: boolean
  error: string | null
}

const initialDetail: DetailFeed = { detail: null, loading: true, error: null }

export function useSignalDetail(
  visible: boolean,
  campaignId: string | null,
  row: SignalEvent | null,
  destination: SignalDestination,
): DetailFeed {
  const scope = useCampaignScope()
  const params = row && campaignId && destination.id ? new URLSearchParams({
    campaign: campaignId, symbol: row.symbol, barEnd: String(row.barEnd), entryKey: row.entryKey,
    id: row.id, venue: destination.venue, account: destination.id,
  }) : null
  const receipt = row?.entryReceiptId ?? null
  const id = row?.id
  if (receipt) params?.set('receipt', receipt)
  const path = params ? endpoint + '/detail?' + params : null
  const [state, setState] = useState<{ path: string | null; feed: DetailFeed }>({ path: null, feed: initialDetail })

  useEffect(() => {
    if (!visible || !path || !scope) return
    return pollSignals(path, ({ status, body, failure }) => {
      const valid = !failure && isSignalDetail(body)
      const matches = valid && body.campaignId === campaignId &&
        body.id === id && body.entryReceiptId === receipt
      // A campaign or receipt can be replaced while the operator is inspecting it.
      const missing = status === 404 || status === 409 || (valid && !matches)
      setDiagnosticCondition('signal_detail', matches || missing ? null : failure ?? true)
      setState((old) => ({
        path,
        feed: matches
          ? { detail: body, loading: false, error: null }
          : {
              detail: !missing && old.path === path ? old.feed.detail : null,
              loading: false,
              error: missing ? 'A avaliação já não está disponível nesta campanha.' : 'Falha ao consultar o resultado da execução.',
            },
      }))
    }, scope)
  }, [visible, path, scope, campaignId, receipt, id])

  if (!scope || !path) return { detail: null, loading: false, error: null }
  return state.path === path ? state.feed : initialDetail
}
