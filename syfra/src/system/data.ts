import { useEffect, useRef, useState } from 'react'
import { indicators } from './analytics'
import { campaignFetch } from '../research/campaignScope'
import { day, type Book, type Candle, type Source } from './model'

export type Query = Record<string, string | number>
export async function read<T>(s: Source, query: Query, signal: AbortSignal): Promise<T> {
  const params = new URLSearchParams({ wallet: s.wallet, at: String(s.at), replay: s.replay ? '1' : '0' })
  for (const [key, value] of Object.entries(query)) params.set(key, String(value))
  const stocks = s.paper?.stockUniverse
  if (stocks && (query.view === 'bars' || query.view === 'quotes' || query.view === 'oi')) {
    if (s.scope !== 'paper' || stocks.mode !== 'paper' || s.wallet !== s.paper?.walletId ||
        stocks.accountId !== s.wallet || !stocks.revision) throw Error('A seleção TradFi pertence a outra carteira.')
    params.set('source', stocks.source)
    params.set('stockRevision', stocks.revision)
  }
  const r = await campaignFetch(s.scope, '/api/strategies/system?' + params, { signal, cache: 'no-store' })
  if (!r.ok) throw Error('Source unavailable · HTTP ' + r.status)
  const result = await r.json()
  signal.throwIfAborted()
  return result
}

export function useBook(source: Source | undefined, enabled: boolean, period: number) {
  const [state, set] = useState<{ period: number; book?: Book; error?: string }>({ period })
  const latest = useRef(source)
  latest.current = source
  useEffect(() => {
    if (!enabled) return
    let timer: number,
      digest = '',
      tradesId = ''
    const controller = new AbortController()
    async function refresh() {
      const s = latest.current
      if (!s) return
      try {
        const data = await read<Book & { digest: string; tradesId: string; unchanged?: boolean }>(
          s,
          { view: 'book', since: s.since, today: new Date(s.at).setHours(0, 0, 0, 0), digest, tradesId },
          controller.signal,
        )
        if (controller.signal.aborted) return
        if (!data.unchanged) {
          if (!data.version || (!data.trades && !tradesId)) throw Error('Invalid ledger')
          digest = data.digest
          tradesId = data.tradesId ?? ''
          set((old) => ({
            period,
            book: { ...data, trades: data.trades ?? old.book!.trades, refs: data.refs ?? old.book!.refs },
          }))
        } else set((old) => (old.error ? { ...old, error: undefined } : old))
      } catch {
        if (!controller.signal.aborted)
          set((old) => ({
            period,
            book: old.period === period ? old.book : undefined,
            error: 'Ledger unavailable',
          }))
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(refresh, 5000)
      }
    }
    void refresh()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [enabled, period])
  return state.period === period ? state : { period }
}

export type Bars = { source?: string; bars: Candle[]; issue: boolean }
export function bars(
  s: Source,
  symbol: string,
  minutes: number,
  since: number,
  end: number,
  signal: AbortSignal,
) {
  return read<Bars>(s, { view: 'bars', symbol, minutes, since, end }, signal)
}
type DailyMetrics = Record<string, ReturnType<typeof indicators>>

// One queue per mounted desk and UTC close. Reconciliation can change the
// universe while either worker is still waiting for a response.
export function dailyQueue(end: number, source: () => Source, publish: (rows: DailyMetrics) => void) {
  const completed = new Map<string, ReturnType<typeof indicators>>()
  const running = new Map<string, AbortController>()
  const retrying = new Set<string>()
  const timers = new Set<ReturnType<typeof setTimeout>>()
  let pending: string[] = []
  let index = 0

  function pump() {
    while (running.size + timers.size < 2 && index < pending.length) {
      const symbol = pending[index++]
      const controller = new AbortController()
      running.set(symbol, controller)
      void load(symbol, controller.signal)
    }
  }

  async function load(symbol: string, signal: AbortSignal) {
    const data = await bars(source(), symbol, 1440, Math.max(0, end - 400 * day), end, signal)
      .catch(() => null)
    if (signal.aborted) return
    running.delete(symbol)
    retrying.delete(symbol)
    const candles = data?.bars ?? []
    completed.set(symbol, indicators(candles.at(-1)?.[0] === end - day ? candles : []))
    publish(Object.fromEntries(completed))
    const timer = setTimeout(() => {
      timers.delete(timer)
      pump()
    }, !data || data.issue ? 1000 : 150)
    timers.add(timer)
  }

  return {
    retryMissing() {
      // Wait out the server's candle TTL. Keep published rows in place and
      // reuse the same two slots, even when the initial batch is still busy.
      if (source().replay || running.size || index < pending.length) return
      pending = [...completed].filter(([, metrics]) => !metrics.n).map(([symbol]) => symbol)
      for (const symbol of pending) retrying.add(symbol)
      index = 0
      pump()
    },
    update(symbols: string[]) {
      const wanted = new Set(symbols)
      for (const [symbol, controller] of running) {
        if (wanted.has(symbol)) continue
        controller.abort()
        running.delete(symbol)
      }
      const count = completed.size
      for (const symbol of completed.keys()) if (!wanted.has(symbol)) {
        completed.delete(symbol)
        retrying.delete(symbol)
      }
      if (completed.size !== count) publish(Object.fromEntries(completed))
      pending = [...wanted].filter((symbol) =>
        (!completed.has(symbol) || retrying.has(symbol)) && !running.has(symbol))
      index = 0
      pump()
    },
    dispose() {
      for (const controller of running.values()) controller.abort()
      timers.forEach((timer) => clearTimeout(timer))
    },
  }
}

export function useDaily(source: Source, symbols: string[]) {
  const end = Math.floor(source.at / day) * day
  const [daily, set] = useState<{ end: number; rows: DailyMetrics }>({ end, rows: {} })
  const [quotes, quote] = useState<Record<string, [number | null, number | null, number | null]>>({})
  const [error, fail] = useState(false)
  const latest = useRef(source)
  latest.current = source
  const queue = useRef<ReturnType<typeof dailyQueue>>()
  // Desk is keyed by account, wallet, campaign and replay mode. The UTC
  // boundary also invalidates the rows synchronously, before effects run.
  useEffect(() => {
    const loader = dailyQueue(end, () => latest.current, (rows) => set({ end, rows }))
    queue.current = loader
    const retry = window.setInterval(loader.retryMissing, 300_000)
    return () => {
      window.clearInterval(retry)
      loader.dispose()
    }
  }, [end])
  useEffect(() => {
    queue.current?.update(symbols)
  }, [symbols, end])
  useEffect(() => {
    if (source.replay) return
    let timer: number
    const controller = new AbortController()
    async function refresh() {
      try {
        const result = await read<typeof quotes>(latest.current, { view: 'quotes' }, controller.signal)
        if (!controller.signal.aborted) {
          quote(result)
          fail(false)
        }
      } catch {
        if (!controller.signal.aborted) {
          quote({})
          fail(true)
        }
      }
      if (!controller.signal.aborted) timer = window.setTimeout(refresh, 60000)
    }
    void refresh()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [source.replay])
  return { state: daily.end === end ? daily.rows : {}, quotes, error }
}
