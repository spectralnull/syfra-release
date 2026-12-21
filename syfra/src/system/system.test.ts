import { describe, it, expect, vi } from 'vitest'
import { cumulative, drawdown, exposure, indicators, performance, ranking } from './analytics'
import { day, matches, strategyKey, type Candle, type Source, type Trade } from './model'
import { defaultSystem } from './layout'
import { tileGeometry } from '../workspace/geometry'
import { dailyQueue, read } from './data'
import { marketSymbols } from './Market'
import { references, systemReader } from './server'

const sample = (n: number, net: number | null, closed = true): Trade => ({
  id: 'trade' + n,
  strategy: 'strategy',
  campaign: 'version1',
  symbol: 'XUSDT',
  side: 'long',
  origin: 'monitor',
  opened: n * 1000,
  closed: closed ? n * 1000 + 200 : null,
  entry: 1,
  exit: 2,
  qty: 1,
  fee: 0,
  funding: 0,
  net,
  reason: null,
  risk: null,
})
describe('System', () => {
  it('tiles four domains with a dormant independent chart', () => {
    const d = defaultSystem()
    const layout = tileGeometry(
      d.order.filter((id) => d.windows[id].open),
      1200,
      800,
      d.splitX,
      d.splitY,
    )
    expect(d.windows['strategy-chart']).toMatchObject({ open: false, floating: true })
    expect(layout.tiles.financial?.x).toBe(layout.tiles.strategy?.x)
    expect(layout.tiles.risk?.x).toBe(layout.tiles.regime?.x)
    expect(layout.tiles.financial?.y).toBe(layout.tiles.risk?.y)
  })
  it('reconciles selected closed net by stable identity, including zero and excluding open lots', () => {
    const trades = [
      sample(1, 3),
      sample(2, -2),
      sample(3, 0),
      sample(4, null, false),
      { ...sample(5, 7), campaign: 'version2' },
      { ...sample(6, 20), symbol: 'YUSDT' },
      { ...sample(7, 2), strategy: null, origin: 'manual' },
    ]
    const rows = trades.filter((t) =>
      matches(t, { symbol: 'XUSDT', origin: 'monitor', key: strategyKey(trades[0]) }),
    )
    const ranks = ranking({ refs: [], trades }, '[]')
    expect(ranks).toHaveLength(3)
    expect(ranks[0].stats).toEqual(performance(rows))
    expect(cumulative(rows).at(-1)?.[1]).toBe(1)
    expect(ranks[0].stats).toMatchObject({ count: 3, known: 3, dd: 2, pf: 1.5 })
    expect(ranks[0].open).toBeNull()
  })
  it('does not zero missing settlements or bridge a gap in the cumulative series', () => {
    const rows = [sample(1, 2), sample(2, null), sample(3, 3)]
    expect(performance(rows)).toMatchObject({ known: 2, count: 3, net: null, win: null, pf: null })
    expect(cumulative(rows).at(-1)?.[1]).toBeNull()
  })
  it('separates venue exposure from logical lots', () => {
    const source = {
      projection: {
        positions: Array(2).fill({ status: 'open', kind: 'strategy', symbol: 'X', notional: 50 }),
      },
      live: {
        positions: [
          { symbol: 'X', side: 'long', quantity: '5', markPrice: '20', initialMargin: '10' },
          { symbol: 'X', side: 'short', quantity: '1', markPrice: '20', initialMargin: '2' },
        ],
      },
    } as unknown as Source
    expect(exposure(source)).toMatchObject({ gross: 120, net: 80, margin: 12, hhi: 1, top: 100, netCount: 2 })
  })
  it('values a profitable short at mark independently of equity, margin and entry price', () => {
    const position = {
      symbol: 'X-USDT',
      side: 'short',
      quantity: '20000',
      avgEntryPrice: '0.0121',
      markPrice: '0.012',
      initialMargin: '24.2',
      unrealizedPnl: '2',
    }
    const source = {
      projection: { positions: [] },
      live: { equity: '120', positions: [position] },
    } as unknown as Source
    expect(exposure(source)).toMatchObject({
      gross: 240,
      net: -240,
      margin: 24.2,
      rows: [{ long: 0, short: 240, net: -240 }],
    })
    position.markPrice = ''
    expect(exposure(source)).toMatchObject({ gross: null, net: null, margin: 24.2 })
  })
  it('requires sufficient history for tail estimates and ignores missing daily closes', () => {
    const d = drawdown(
      [
        [day, 10],
        [2 * day, 8],
        [3 * day, null],
        [4 * day, 9],
      ],
      5 * day,
    )
    expect(d.max).toBeCloseTo(-20)
    expect(d.current).toBeCloseTo(-10)
    expect(d.n).toBe(1)
    expect(d.var95).toBeNull()
    expect(d.sharpe).toBeNull()
  })
  it('computes only from uninterrupted daily bars', () => {
    const rows: Candle[] = Array.from({ length: 201 }, (_, i) => [i * day, 1 + i, 3 + i, 1 + i, 2 + i])
    expect(indicators(rows)).toMatchObject({ sma50: 177.5, sma200: 102.5, rsi: 100, adx: 100, streak: 200 })
    rows.splice(190, 1)
    expect(indicators(rows)).toMatchObject({ n: 10, sma50: null, r20: null })
  })
  it('bridges only a current campaign roster within the checkpoint age, outside replay', () => {
    const roster = { campaign: 'v1', at: 100, expires: 130, symbols: ['ZUSDT', 'ZUSDT'] }
    const current = ['AUSDT', 'BTCUSDT', 'AUSDT']
    const symbols = (at: number, campaignId = 'v1', replay = false) =>
      marketSymbols({ at, paper: { campaignId }, replay } as Source, current, roster)
    expect(symbols(100)).toEqual({ symbols: ['BTCUSDT', 'AUSDT', 'ZUSDT'], retained: 1 })
    expect(symbols(130)).toEqual(symbols(100))
    for (const result of [symbols(99), symbols(131), symbols(105, 'v2'), symbols(105, 'v1', true)])
      expect(result).toEqual({ symbols: ['BTCUSDT', 'AUSDT'], retained: 0 })
    expect(marketSymbols({ live: { venue: 'bingx' } } as Source, ['X-USDT', 'BTC-USDT']).symbols)
      .toEqual(['BTC-USDT', 'X-USDT'])
  })
  it('preserves in-flight daily reads and discards removed, late or incomplete candles', async () => {
    vi.useFakeTimers()
    const end = 500 * day
    const requests: { symbol: string | null; signal: AbortSignal; finish: (response: Response) => void }[] = []
    const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation((url, init) =>
      new Promise<Response>((finish) => {
        const query = new URL(String(url), 'http://localhost').searchParams
        requests.push({ symbol: query.get('symbol'), signal: init!.signal!, finish })
      }))
    const source = { scope: 'bybit/testnet/a', at: end, wallet: '' } as Source
    const publish = vi.fn()
    const queue = dailyQueue(end, () => source, publish)
    const candle = (time: number) => Response.json({ bars: [[time, 12, 13, 11, 12]] })
    try {
      queue.update(['BTCUSDT', 'AUSDT', 'BUSDT'])
      queue.update(['BUSDT', 'AUSDT', 'BTCUSDT', 'AUSDT'])
      expect(requests.map((r) => r.symbol)).toEqual(['BTCUSDT', 'AUSDT'])
      queue.update(['BTCUSDT', 'BUSDT', 'CUSDT'])
      expect(requests[1].signal.aborted).toBe(true)
      expect(requests[0].signal.aborted).toBe(false)
      expect(requests[2].symbol).toBe('BUSDT')
      requests[1].finish(candle(end - day))
      requests[0].finish(candle(end - day))
      requests[2].finish(candle(end - 2 * day))
      await vi.advanceTimersByTimeAsync(149)
      expect(publish).toHaveBeenCalledTimes(2)
      const rows = publish.mock.lastCall![0]
      expect(rows).toMatchObject({ BTCUSDT: { n: 1, last: 12 }, BUSDT: { n: 0, last: null } })
      expect(rows.AUSDT).toBeUndefined()
      expect(requests).toHaveLength(3)
      await vi.advanceTimersByTimeAsync(1)
      expect(requests[3].symbol).toBe('CUSDT')
      queue.update(['BUSDT', 'CUSDT'])
      expect(Object.keys(publish.mock.lastCall![0])).toEqual(['BUSDT'])
      queue.dispose()
      requests[3].finish(candle(end - day))
      await vi.runAllTimersAsync()
      expect(requests[3].signal.aborted).toBe(true)
      expect(publish).toHaveBeenCalledTimes(3)
    } finally {
      queue.dispose()
      fetch.mockRestore()
      vi.useRealTimers()
    }
  })
  it('ignores unapproved records and references from a different run', () => {
    const item = {
      symbol: 'XUSDT',
      campaign_id: 'run',
      strategy_id: 'abc',
      outcome: 'PASS',
      profit_factor: 2,
    }
    const refs = references({
      campaign_id: 'run',
      updated_at: '2026-01-01',
      profile: { sweep_minutes: 120 },
      approved: [
        item,
        { ...item, campaign_id: 'other', strategy_id: 'def' },
        { ...item, outcome: 'FAIL', strategy_id: 'ghi' },
      ],
    })
    expect(refs).toHaveLength(1)
    expect(refs[0]).toMatchObject({ minutes: 120, pf: 2, campaign: 'run' })
  })
  it('rejects invalid market intervals and mismatched context before spawning a reader', async () => {
    const server = systemReader('', '', 'bybit/testnet/a')
    for (const query of [
      'view=book&wallet=default',
      'view=bars&minutes=9&symbol=XUSDT&end=100',
      'view=quotes&replay=1',
    ]) {
      expect(
        (await server(new URLSearchParams(query + '&at=100'), new AbortController().signal)).status,
      ).toBe(400)
    }
  })
  it('drops a late response even when the transport ignores cancellation during A → B → A', async () => {
    const old = new AbortController()
    let release!: (r: Response) => void
    const delayed = new Promise<Response>((done) => {
      release = done
    })
    const fetch = vi
      .spyOn(globalThis, 'fetch')
      .mockReturnValueOnce(delayed)
      .mockResolvedValueOnce(Response.json('B'))
      .mockResolvedValueOnce(Response.json('new A'))
    try {
      const query = (scope: string, ctl = new AbortController()) =>
        read({ scope, wallet: '', at: 1 } as Source, { view: 'book' }, ctl.signal)
      const a = query('bybit/mainnet/a', old)
      old.abort()
      expect(await query('bingx/mainnet/b')).toBe('B')
      expect(await query('bybit/mainnet/a')).toBe('new A')
      release(Response.json('old A'))
      await expect(a).rejects.toMatchObject({ name: 'AbortError' })
      expect(new Headers(fetch.mock.calls[1][1]?.headers).get('x-syfra-campaign-scope')).toBe(
        'bingx/mainnet/b',
      )
    } finally {
      fetch.mockRestore()
    }
  })
})

describe('System reconciliation', () => {
  it('does not turn invalid positions or unknown pricing into flat exposure', () => {
    const source = {
      projection: { positions: [] },
      live: { positions: [{ symbol: 'X', side: 'unknown', quantity: '4', markPrice: '5' }] },
    } as unknown as Source
    expect(exposure(source)).toMatchObject({ gross: null, net: null })
    source.live!.positions[0].side = 'long'
    source.live!.positions[0].markPrice = '0'
    expect(exposure(source)).toMatchObject({ gross: null, net: null })
    source.live!.positions = []
    expect(exposure(source)).toMatchObject({ gross: 0, net: 0 })
  })

  it('filters source-only symbols from both current and retained exchange instruments', () => {
    const source = { at: 100, live: { venue: 'bingx', campaignId: 'v1' } } as Source
    const roster = { campaign: 'v1', at: 100, expires: 101, symbols: ['1000XUSDT', 'X-USDT'] }
    const list = ['X-USDT', '10000SATSUSDT', '1INCH-USDT']
    expect(marketSymbols(source, list, roster)).toEqual({
      symbols: ['BTC-USDT', '1INCH-USDT', 'X-USDT'], retained: 0,
    })
    expect(marketSymbols({ at: 100 } as Source, ['10000SATSUSDT']).symbols)
      .toEqual(['BTCUSDT', '10000SATSUSDT'])
  })

  it('retries only uncovered contracts, with no background recovery from public data in replay', async () => {
    vi.useFakeTimers()
    const end = 500 * day
    const source = { at: end, scope: 'paper', wallet: 'x', replay: false } as Source
    const bars = { bars: [[end - day, 10, 12, 9, 11]] }
    const fetch = vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(Response.json(bars))
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(Response.json(bars))
    const publish = vi.fn()
    const queue = dailyQueue(end, () => source, publish)
    try {
      queue.update(['BTCUSDT', 'XUSDT'])
      await vi.advanceTimersByTimeAsync(1100)
      expect(publish.mock.lastCall![0]).toMatchObject({ BTCUSDT: { n: 1 }, XUSDT: { n: 0 } })
      source.replay = true
      queue.retryMissing()
      expect(fetch).toHaveBeenCalledTimes(2)
      source.replay = false
      queue.retryMissing()
      queue.retryMissing()
      await vi.advanceTimersByTimeAsync(500)
      expect(fetch).toHaveBeenCalledTimes(3)
      expect(String(fetch.mock.calls[2][0])).toContain('symbol=XUSDT')
      expect(publish.mock.lastCall![0]).toMatchObject({ BTCUSDT: { n: 1 }, XUSDT: { n: 1 } })
    } finally {
      queue.dispose()
      vi.useRealTimers()
      fetch.mockRestore()
    }
  })
})
