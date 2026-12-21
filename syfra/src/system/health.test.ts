import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ShadowPortfolio } from './Health'
import { expect, it, vi } from 'vitest'
import { correlation, SignalMarket } from './Market'
import { Trace } from './ui'
import { Strategy } from './Strategy'
import { paint } from './Price'
import { indicators } from './analytics'
import { day, type Candle, type Trade, type Fill, type Point, type Source } from './model'
import { readEvidence } from '../validation/Evidence'

it('requires thirty aligned daily returns, no interpolation or constant denominator', () => {
  const bars = Array.from({ length: 31 }, (_, i) => [i * day, 10, 20, 5, 10 + (i % 4)] as Candle)
  const a = indicators(bars).returns30
  expect(correlation(a, a)).toBeCloseTo(1)
  expect(
    correlation(
      a,
      a.map((v) => -v),
    ),
  ).toBeCloseTo(-1)
  expect(correlation(a, Array(30).fill(0))).toBeNull()
  bars.splice(3, 1)
  expect(correlation(a, indicators(bars).returns30)).toBeNull()
})
it('reads sanitized health evidence without conferring authority', () => {
  const data = {
    schema: 'health.v1',
    risk: { revision: 'a'.repeat(64), at: 1 },
    authorization: 'none',
    items: [],
    signals: [],
    events: [],
  }
  expect(readEvidence(JSON.stringify(data)).verdict.authorization).toBe('none')
  expect(() => readEvidence(JSON.stringify({ ...data, authorization: 'live' }))).toThrow()
})

it('distinguishes a missing destination from zero P&L and shows size-sensitive refusals', () => {
  const html = renderToStaticMarkup(
    createElement(ShadowPortfolio, {
      data: {
        matched: 1,
        signals: 2,
        mode: 'replay',
        refused: { spread: 1, depth: 1 },
        issue: 'Destination execution evidence incomplete',
      },
    }),
  )
  expect(html).toContain('1/2 matched')
  expect(html).toContain('N/A')
  expect(html).toContain('depth 1')
  expect(html).not.toContain('Δ equity')
})

it('shows paired equity and percentage-point drawdown as simulations', () => {
  const balance = {
    equity: 100,
    cash: 100,
    peakMargin: 0,
    margin: 0,
    free: 100,
    dd: 0,
    ddPct: 0,
    fees: 0,
    funding: 0,
    trades: 0,
    entries: 0,
    open: 0,
    pf: null,
    expectancy: null,
  }
  const html = renderToStaticMarkup(
    createElement(ShadowPortfolio, {
      data: {
        matched: 2,
        signals: 2,
        mode: 'observed',
        initial: 100,
        slots: 2,
        original: balance,
        shadow: { ...balance, equity: 112 },
        delta: { ...balance, equity: 12, ddPct: -3 },
      },
    }),
  )
  expect(html).toContain('simulated')
  expect(html).toContain('Δ equity 12 USDT')
  expect(html).toContain('Δ DD -3 p.p.')
  expect(html).toContain('Strategy Health')
})

it('keeps collection and economic coverage separate in exported evidence', () => {
  const record = readEvidence(
    JSON.stringify({
      schema: 'health.v1',
      authorization: 'none',
      risk: { revision: 'a'.repeat(64), at: 1 },
      items: [],
      events: [],
      signals: [],
      prospective: {
        mode: 'prospective',
        matched: 0,
        signals: 2,
        coverage: { expected: 2, received: 2, missing: 0 },
        service: { state: 'observing' },
      },
    }),
  )
  const output = JSON.stringify(record.checks)
  expect(output).toContain('Recibos 2 / 2')
  expect(output).toContain('comparados 0 / 2')
  expect(record.verdict.authorization).toBe('none')
})

it('distinguishes missing amounts from flat returns in bars and in the strategy distribution', () => {
  const graph = renderToStaticMarkup(createElement(Trace, { points: [[100, null]], bars: true }))
  expect(graph).toContain('missing values')
  const html = renderToStaticMarkup(createElement(Strategy, {
    tab: 1, source: {} as Source, trades: [{ closed: 100, net: null } as Trade],
    ranks: [], selected: [], toggle() {}, open() {}, inspectHealth() {},
  }))
  expect(html).toContain('0 / 1')
  expect(html).not.toContain('sys-mix')
})

it('keeps missing samples disconnected even inside a compressed bucket', () => {
  const points: Point[] = Array.from({ length: 502 }, (_, i) => [i, i === 3 ? null : i])
  const html = renderToStaticMarkup(createElement(Trace, { points }))
  const path = html.match(/<path d="([^"]+)" fill="none"/)![1]
  expect(path.match(/M/g)).toHaveLength(3)
})

it('anchors the selected fill at its own price, candle and hit target in a dense cluster', () => {
  vi.stubGlobal('devicePixelRatio', 1)
  const ctx = new Proxy({}, { get: () => () => undefined })
  const canvas = { clientWidth: 186, clientHeight: 164, getContext: () => ctx } as unknown as HTMLCanvasElement
  const trades = ['a', 'b'].map((id) => ({ id, side: 'long' } as Trade))
  const fills = trades.map((t, index) => ({
    trade: t.id, kind: 'open', time: index * 100, price: 50 + index,
  } as Fill))
  try {
    const marks = paint(canvas, { start: 0, end: 1000, step: 100 },
      [[0, 10, 100, 0, 10]], fills, new Map(trades.map((t) => [t.id, t])), new Map(), 'b')
    expect(marks).toHaveLength(1)
    expect(marks[0]).toMatchObject({ x: 23, y: 75, fills: [fills[1], fills[0]] })
    expect(fills[0].trade).toBe('a')
  } finally {
    vi.unstubAllGlobals()
  }
})

it('reports the selected signal coverage separately from the global roster', () => {
  const data = { total: 2, state: 'partial', rows: [
    { symbol: 'BTCUSDT', closes: [120], through: 100, funding: 0, event: 100, received: 102 },
  ] }
  const html = renderToStaticMarkup(createElement(SignalMarket, { data, symbols: new Set(['BTCUSDT']) }))
  expect(html).toContain('ready · 1/1 daily · 1/1 settled funding')
  expect(renderToStaticMarkup(createElement(SignalMarket, { data }))).toContain('partial · 1/2 daily')
  expect(renderToStaticMarkup(createElement(SignalMarket, { data, symbols: new Set<string>() }))).toBe('')
})
