import { useEffect, useMemo, useReducer } from 'react'
import { campaignFetch, useCampaignScope, selectAccountMessage } from '../../research/campaignScope'
import { replayAt } from './replay'
import { setDiagnosticCondition, recordClientDiagnostic } from '../../diagnostics/client'
import type { CampaignRecording, StrategyFeed, StrategySnapshot } from './types'

interface FeedState {
  mode: StrategyFeed['mode']
  session: number
  live: StrategySnapshot | null
  incremental: boolean
  recording: CampaignRecording | null
  cursor: number
  playing: boolean
  loading: boolean
  error: string | null
}

const initial: FeedState = {
  mode: 'local',
  session: 0,
  live: null,
  incremental: false,
  recording: null,
  cursor: 0,
  playing: false,
  loading: true,
  error: null,
}

type Action =
  | { type: 'snapshot'; value: StrategySnapshot; session: number; incremental: boolean }
  | { type: 'recording'; value: CampaignRecording; session: number }
  | { type: 'error'; message: string; session: number }
  | { type: 'local' | 'replay' | 'play' | 'pause' | 'tick' | 'step' | 'nextApproval' | 'restart' }

function reduce(state: FeedState, action: Action): FeedState {
  if ('session' in action && action.session !== state.session) return state
  switch (action.type) {
    case 'snapshot': {
      const live = action.value
      if (state.live?.campaignId !== live.campaignId)
        return { ...state, live, incremental: false, loading: false, error: null }
      const prev = new Map(state.live.approved.map((row, index) => [row.id, index]))
      // New approvals stay at the head across subsequent polling snapshots.
      const approved = [...live.approved].sort(
        (a, b) => (prev.get(a.id) ?? -1) - (prev.get(b.id) ?? -1),
      )
      return { ...state, live: { ...live, approved }, incremental: action.incremental, loading: false, error: null }
    }
    case 'recording':
      if (state.live?.campaignId !== action.value.initial.campaignId)
        return { ...state, loading: false, error: 'A campanha mudou. Volte ao local para atualizar a seleção.' }
      return {
        ...state,
        recording: action.value,
        cursor: 0,
        playing: action.value.events.length > 0,
        loading: false,
        error: null,
      }
    case 'error':
      return { ...state, loading: false, playing: false, error: action.message }
    case 'local':
      return { ...initial, live: state.live, session: state.session + 1 }
    case 'replay':
      if (!state.live) return state
      return {
        ...state,
        mode: 'replay',
        recording: null,
        cursor: 0,
        loading: true,
        playing: false,
        error: null,
        session: state.session + 1,
      }
    case 'play':
      return state.recording && state.cursor < state.recording.events.length
        ? { ...state, playing: true }
        : state
    case 'pause':
      return { ...state, playing: false }
    case 'tick':
    case 'nextApproval':
    case 'step': {
      if (!state.recording || state.cursor >= state.recording.events.length) return state
      if (action.type === 'tick' && !state.playing) return state
      const next =
        action.type !== 'nextApproval'
          ? state.cursor
          : state.recording.events.findIndex(
              (event, index) => index >= state.cursor && event.outcome === 'PASS',
            )
      if (next < 0) return state
      const cursor = next + 1
      return { ...state, cursor, playing: action.type === 'tick' && cursor < state.recording.events.length }
    }
    case 'restart':
      return state.recording?.events.length
        ? { ...state, cursor: 0, session: state.session + 1, playing: true }
        : state
  }
}

async function fetchSource(scope: string | null, path: string, signal: AbortSignal): Promise<unknown> {
  const response = await campaignFetch(scope, '/api/strategies/' + path, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(30_000)]),
    cache: 'no-store',
    credentials: 'same-origin',
  })
  if (!response.ok || !response.headers.get('Content-Type')?.includes('application/json')) {
    throw Error('Fonte local de estratégias indisponível.')
  }
  const payload = await response.json()
  if (!payload || typeof payload !== 'object' || payload.unavailable) {
    throw Error(payload?.error || 'Fonte local de estratégias indisponível.')
  }
  if (
    path === 'status'
      ? typeof payload.campaignId !== 'string' ||
        !Array.isArray(payload.approved) ||
        !Array.isArray(payload.testing)
      : typeof payload.initial?.campaignId !== 'string' || !payload.initial.campaignId ||
        !Array.isArray(payload.initial.conditions) || !Number.isSafeInteger(payload.workers) ||
        payload.workers < 1 || !Array.isArray(payload.events) ||
        !payload.events.every((event: CampaignRecording['events'][number]) =>
          typeof event?.outcome === 'string' && typeof event.at === 'string' &&
          typeof event.strategy?.id === 'string' && typeof event.strategy.symbol === 'string' &&
          typeof event.strategy.name === 'string' && Array.isArray(event.strategy.conditions))
  )
    throw Error('Dados da campanha inválidos.')
  return payload
}

export function useStrategyFeed(enabled = true): StrategyFeed {
  const scope = useCampaignScope()
  const [state, dispatch] = useReducer(reduce, initial)
  const { mode, session, recording, cursor, playing, loading, error, live } = state
  const needsRecording = mode === 'replay' && !recording && loading

  useEffect(() => {
    if (!scope || !enabled || (mode !== 'local' && !needsRecording)) return
    const controller = new AbortController()
    let timer: number | undefined
    let pending = false
    let incremental = false
    async function read() {
      window.clearTimeout(timer)
      if (pending || document.hidden || controller.signal.aborted) return
      pending = true
      try {
        const value = await fetchSource(scope, needsRecording ? 'replay' : 'status', controller.signal)
        if (!controller.signal.aborted) {
          if (needsRecording) {
            dispatch({ type: 'recording', value: value as CampaignRecording, session })
          } else {
            const snapshot = value as StrategySnapshot
            setDiagnosticCondition('strategy_snapshot', null)
            setDiagnosticCondition(
              'factory_heartbeat',
              snapshot.factoryStatus === 'stale' ? true : null,
            )
            dispatch({ type: 'snapshot', value: snapshot, session, incremental })
            incremental = !document.hidden
          }
        }
      } catch (reason) {
        incremental = false
        if (!controller.signal.aborted) {
          if (needsRecording) recordClientDiagnostic('strategy_replay', reason)
          else setDiagnosticCondition('strategy_snapshot', reason)
          dispatch({
            type: 'error',
            message:
              reason instanceof Error ? reason.message : 'Fonte local de estratégias indisponível.',
            session,
          })
        }
      } finally {
        pending = false
        if (!controller.signal.aborted && mode === 'local' && !document.hidden)
          timer = window.setTimeout(read, 5000)
      }
    }
    void read()
    function resume() {
      incremental = false
      void read()
    }
    document.addEventListener('visibilitychange', resume)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', resume)
    }
  }, [enabled, scope, mode, session, needsRecording])

  useEffect(() => {
    if (!enabled || !playing || !recording) return
    let timer: number | undefined
    function schedule() {
      window.clearInterval(timer)
      if (!document.hidden) timer = window.setInterval(() => dispatch({ type: 'tick' }), 1900)
    }
    schedule()
    document.addEventListener('visibilitychange', schedule)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', schedule)
    }
  }, [enabled, playing, recording, session])

  const snapshot = useMemo(
    () => (mode === 'local' ? live : recording ? replayAt(recording, cursor) : null),
    [mode, live, recording, cursor],
  )
  return {
    mode,
    session,
    snapshot,
    incremental: mode !== 'local' || state.incremental,
    loading: !scope && mode === 'local' ? false : loading,
    error: !scope && mode === 'local' ? selectAccountMessage : error,
    playing,
    hasNextApproval: Boolean(
      recording?.events.some((event, index) => index >= cursor && event.outcome === 'PASS'),
    ),
    nextApproval: () => dispatch({ type: 'nextApproval' }),
    canReplay: Boolean(live?.recordingAvailable && (live.tested ?? 0) > 0),
    eventCount: recording?.events.length,
    finished: Boolean(recording && cursor >= recording.events.length),
    play: () => dispatch({ type: 'play' }),
    pause: () => dispatch({ type: 'pause' }),
    step: () => dispatch({ type: 'step' }),
    restart: () => dispatch({ type: 'restart' }),
    watchLocal: () => dispatch({ type: 'local' }),
    startReplay: () => dispatch({ type: 'replay' }),
  }
}
