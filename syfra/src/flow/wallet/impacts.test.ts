import { expect, it } from 'vitest'
import { beginObservation, observePositions } from '../positions/observation'
import { openPosition } from '../positions/testFixtures'
import type { PositionProjection } from '../positions/types'
import { newWalletClosures as collect, type ImpactEvent, timing } from './impacts'
import { ImpactQueue, restingColor } from './WalletTransfers'

const generation = Symbol('A')
const newWalletClosures = (a: Parameters<typeof collect>[0], b: Parameters<typeof collect>[1]) =>
  collect(a, b, generation)

const start: PositionProjection = {
  mode: 'live', venue: 'Bybit', account: 'desk', environment: 'testnet', scope: 'desk/testnet',
  sync: 'ready', message: null, asOf: 1000, closedAvailable: true, portfolioOpenPnl: 0,
  positions: [openPosition, { ...openPosition, id: 'manual', origin: 'manual' }], events: [],
}
const initial = beginObservation(start)
const partial = observePositions(initial, { ...start, asOf: 1002,
  positions: [{ ...openPosition, quantity: .003 }, start.positions[1]],
  events: [{ id: 'first-fill', positionId: openPosition.id, kind: 'adjust', time: 1001 }] })
const settled: PositionProjection = { ...start, asOf: 1004,
  positions: partial.projection.positions.map((p, i) => ({ ...p, status: 'closed', closedAt: 1003,
    realizedPnl: i ? -1 : 5, netPnl: i ? null : 4 })),
  events: start.positions.map(p => ({ id: p.id + '/close', positionId: p.id, kind: 'close', time: 1003 })) }

it('uses the fill and closed lifetime for each origin, including two lots on the same contract', () => {
  expect(newWalletClosures(initial, partial)).toEqual([])
  const next = observePositions(partial, settled)
  expect(newWalletClosures(partial, next).map(e => [e.origin, e.pnl, e.before, e.after]))
    .toEqual([['monitor', 4, .003, 0], ['manual', null, .01, 0]])
  expect(newWalletClosures(next, observePositions(next, { ...settled, asOf: 1008 }))).toEqual([])
  expect(newWalletClosures(null, next)).toEqual([])
})

it('does not transfer on missing rows, unknown historical lots, reconnect or account switch', () => {
  const missing = observePositions(initial, { ...start, positions: [], asOf: 1002 })
  expect(newWalletClosures(initial, missing)).toEqual([])
  expect(newWalletClosures(missing, observePositions(missing, settled))).toEqual([])
  const stale = observePositions(partial, { ...partial.projection, sync: 'stale' })
  expect(newWalletClosures(stale, observePositions(stale, settled))).toEqual([])
  expect(newWalletClosures(initial, observePositions(initial, { ...settled, asOf: 240_000 }))).toEqual([])
  expect(newWalletClosures(initial, beginObservation({ ...settled, scope: 'desk-2' }))).toEqual([])
})

it('receives all confirmed closures even when the footer only retains the latest 30 notices', () => {
  const lots = Array.from({ length: 32 }, (_, i) => ({ ...openPosition, id: 'lot-' + i }))
  const before = beginObservation({ ...start, positions: lots })
  const current = observePositions(before, { ...settled,
    positions: lots.map(p => ({ ...p, status: 'closed', closedAt: 1003 })),
    events: lots.map(p => ({ id: p.id + '/fill', positionId: p.id, kind: 'close', time: 1003 })) })
  expect(current.notices).toHaveLength(30)
  expect(newWalletClosures(before, current)).toHaveLength(32)
})

it('accepts a complete lifetime published within one poll and keeps unconfirmed PnL neutral', () => {
  const before = beginObservation({ ...start, positions: [] })
  const p = settled.positions[0]
  const current = observePositions(before, { ...settled, positions: [{ ...p, netPnl: null, realizedPnl: null }],
    events: [{ kind: 'open', id: 'new', positionId: p.id, time: 1001 }, settled.events[0]] })
  expect(newWalletClosures(before, current)).toEqual([expect.objectContaining({ positionId: p.id, pnl: null })])
})

it('requires a matching known positive lifetime and the final close fill, even in Paper', () => {
  const paper = { ...start, mode: 'paper' as const }
  const before = beginObservation(paper)
  const close = { ...settled, mode: 'paper' as const, events: [settled.events[0]] }
  const after = observePositions(before, close)
  expect(newWalletClosures(before, after)).toMatchObject([{ stream: 'live-event', kind: 'full-close', after: 0 }])
  expect(newWalletClosures(before, observePositions(before, { ...close, replay: true }))).toEqual([])
  for (const quantity of [null, 0, -1, NaN, Infinity]) {
    const invalid = beginObservation({ ...paper, positions: [{ ...openPosition, quantity }] })
    expect(newWalletClosures(invalid, after)).toEqual([])
  }
  for (const patch of [{ side: 'short' as const }, { openedAt: 101 }, { closedAt: 1001 }]) {
    expect(newWalletClosures(before, observePositions(before, { ...close,
      positions: [{ ...close.positions[0], ...patch }] }))).toEqual([])
  }
  const backfill = beginObservation({ ...paper, asOf: 1003.5 })
  expect(newWalletClosures(backfill, observePositions(backfill, close))).toEqual([])
})

it('separates hedged lifetimes and handles repeated fills only once', () => {
  const positions = start.positions.map((p, i) => i ? { ...p, side: 'short' as const } : p)
  const before = beginObservation({ ...start, positions })
  const events = [...settled.events, settled.events[0], { ...settled.events[1], id: 'another' }]
  const after = observePositions(before, { ...settled, events,
    positions: settled.positions.map((p, i) => ({ ...p, side: positions[i].side })) })
  expect(newWalletClosures(before, after).map(c => c.side)).toEqual(['long', 'short'])
})

const anchor = { x: 18, y: 24, r: 12 }
const event: ImpactEvent = { generation, stream: 'live-event', kind: 'full-close', confirmed: true,
  positionId: 'p', id: 'c', before: .004, after: 0, pnl: 1 }

it('discards invalid transitions, historical sources and old A → B → A subscriptions', () => {
  const q = new ImpactQueue(generation)
  const invalid: Partial<ImpactEvent>[] = [
    { id: '' }, { positionId: '' }, { generation: Symbol('A') }, { generation: Symbol('B') },
    { confirmed: false }, { stream: 'snapshot' }, { stream: 'reconnect' }, { stream: 'backfill' },
    { kind: 'partial-close' }, { before: 0 }, { before: NaN }, { after: .0000001 },
  ]
  for (const change of invalid) expect(q.push({ ...event, ...change }, 0, anchor)).toBe('ignored')
  expect(q.active).toHaveLength(0)
  expect(q.push(event, 0, anchor)).toBe('flight')
  q.clear()
  expect(q.push(event, 44, anchor)).toBe('duplicate')
  expect(new ImpactQueue(Symbol('A')).push(event, 45, anchor)).toBe('ignored')
})

it('consumes hidden and reduced events and falls back to a local pulse with no visible source', () => {
  for (const [visible, reduced] of [[false, false], [true, true], [false, true]]) {
    const q = new ImpactQueue(generation)
    expect(q.push(event, 10, anchor, visible, reduced)).toBe('instant')
    expect(q.push(event, 20, anchor)).toBe('duplicate')
    expect(q.active).toHaveLength(0)
  }
  for (const source of [null, { ...anchor, x: Infinity }, { ...anchor, y: NaN }, { ...anchor, r: 0 }]) {
    const q = new ImpactQueue(generation)
    expect(q.push(event, 1, source)).toBe('local')
    expect(q.latest(1)).toMatchObject({ from: null, arrive: 1 })
    expect(q.latest(1 + timing.hit)).toBeNull()
  }
})

it('copies anchors, orders a double impact, and never catches up dropped work', () => {
  const q = new ImpactQueue(generation)
  const source = { ...anchor }
  expect(q.push(event, 1, source)).toBe('flight')
  source.x = 1000
  expect(q.active[0].from).toEqual(anchor)
  expect(q.push({ ...event, positionId: 'other', pnl: -1 }, 1, anchor)).toBe('flight')
  const overflow = { ...event, id: 'overflow' }
  expect(q.push(overflow, 1, anchor)).toBe('instant')
  const [first, last] = q.active
  expect(first.arrive).toBe(1 + timing.gather + timing.flight)
  expect(last.arrive - first.arrive).toBe(350)
  expect(q.latest(first.arrive - .01)).toBeNull()
  expect(q.latest(last.arrive - 1)).toBe(first)
  expect(q.latest(last.arrive)).toBe(last)
  q.prune(last.arrive + timing.hit)
  expect(q.active).toHaveLength(0)
  expect(q.push(overflow, 5000, anchor)).toBe('duplicate')
})

it('bounds visual history, work in progress and arrival rate under a sustained burst', () => {
  const q = new ImpactQueue(generation)
  let last = -Infinity
  for (let i = 0; i < 1600; i++) {
    const now = i * 17
    const path = q.push({ ...event, id: String(i) }, now, i % 3 ? anchor : null)
    expect(q.active.length).toBeLessThanOrEqual(4)
    expect(q.active.filter(e => e.arrive > now).length).toBeLessThanOrEqual(2)
    if (path !== 'instant') {
      expect(q.active.at(-1)!.arrive).toBeGreaterThanOrEqual(last + timing.spacing)
      last = q.active.at(-1)!.arrive
    }
  }
  expect(q.push({ ...event, id: '1088' }, 30000, anchor)).toBe('duplicate')
  expect(q.push({ ...event, id: '1087' }, 30000, anchor)).toBe('flight')
})

it('uses the net result during impact and 24h PnL at rest, distinguishing zero and unknown', () => {
  const palette = (pnl: number | null) => {
    const q = new ImpactQueue(generation)
    q.push({ ...event, pnl }, 0, null)
    return q.latest(0)!.color
  }
  for (const color of [restingColor(.0001), palette(1)]) expect(color[1]).toBe(Math.max(...color))
  for (const color of [restingColor(-1), palette(-1)]) expect(color[0]).toBe(Math.max(...color))
  expect(restingColor(-0)).toEqual(palette(0))
  expect(palette(0)).not.toEqual(palette(null))
  for (const invalid of [null, NaN, Infinity]) expect(restingColor(invalid)).toEqual(palette(null))
})
