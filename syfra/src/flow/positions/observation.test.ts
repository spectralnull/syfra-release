import { describe, expect, it } from 'vitest'
import { beginObservation, observePositions } from './observation'
import { openPosition } from './testFixtures'
import type { FieldPosition, PositionEvent, PositionProjection } from './types'

const position = { ...openPosition, id: 'acct1/strategy1/entry1' }
const closed = { ...position, status: 'closed' as const }
function event(id: string, time: number, kind: PositionEvent['kind'], positionId = position.id) {
  return { id, time, kind, positionId }
}
function report(
  asOf: number,
  positions: FieldPosition[],
  events: PositionEvent[],
  patch?: Partial<PositionProjection>,
): PositionProjection {
  return {
    scope: 'acct1',
    mode: 'paper',
    account: 'acct1',
    venue: 'Bybit',
    environment: 'paper',
    sync: 'ready',
    message: null,
    closedAvailable: true,
    portfolioOpenPnl: null,
    asOf,
    positions,
    events,
    ...patch,
  }
}

describe('confirmed position observation', () => {
  it('updates venue exposure while admission is suspended and ignores older position snapshots', () => {
    const initial = beginObservation(report(1000, [], []))
    const received = report(1030, [position], [], { mode: 'live', sync: 'stale', currentPositionSnapshot: true })
    const current = observePositions(initial, received)
    expect(current.projection.positions).toEqual([position])
    expect(current.notices).toEqual([])
    const older = report(1020, [], [], { mode: 'live', sync: 'stale', currentPositionSnapshot: true })
    expect(observePositions(current, older).projection.positions).toEqual([position])
    expect(observePositions(current, { ...received, asOf: 1040, positions: [] }).projection.positions).toEqual([])
  })
  it('baselines restored positions and requires a fill for each notification', () => {
    const initial = beginObservation(report(1000, [position], [event('existing', 900, 'open')]))
    expect(initial.notices).toEqual([])
    const a = observePositions(initial, report(1010, [], []))
    expect(a.notices).toEqual([])
    const b = observePositions(a, report(1015, [closed], []))
    expect(b.notices).toEqual([])
  })
  it('notifies once on entry and on confirmed close and keeps partial fills silent', () => {
    let state = beginObservation(report(1000, [], []))
    const first = event('trade1', 1001, 'open'),
      partial = event('trade2', 1010, 'adjust')
    state = observePositions(state, report(1005, [position], [first, first]))
    expect(state.notices.map(n => n.event)).toEqual([first])
    state = observePositions(
      state,
      report(1012, [{ ...position, quantity: 0.005 }], [first, partial]),
    )
    expect(state.notices.map((n) => n.event.kind)).toEqual(['open'])
    const last = event('trade3', 1020, 'close')
    state = observePositions(state, report(1021, [position], [last]))
    expect(state.notices.map(n => n.event)).toEqual([first])
    state = observePositions(state, report(1025, [closed], [last]))
    expect(state.notices.map((n) => n.event.kind)).toEqual(['open', 'close'])
  })
  it('drops duplicates, old backfills and regressing snapshots across incomplete responses', () => {
    const adjustment = event('partial', 1010, 'adjust')
    let state = beginObservation(report(1000, [position], []))
    state = observePositions(state, report(1012, [position], [adjustment]))
    for (const stamp of [1013, 1014])
      state = observePositions(state, report(stamp, [position], []))
    state = observePositions(
      state,
      report(1015, [position], [adjustment, event('old', 1009, 'adjust')]),
    )
    expect(state.notices).toEqual([])
    expect(observePositions(state, report(1001, [], []))).toBe(state)
  })
  it('freezes on disconnect, baselines recovery and isolates account changes', () => {
    let state = beginObservation(report(1000, [position], []))
    state = observePositions(state, report(1100, [], [], { sync: 'disconnected' }))
    expect(state.projection.positions).toEqual([position])
    state = observePositions(
      state,
      report(1200, [closed], [event('backfill', 1050, 'close')]),
    )
    expect(state.notices).toEqual([])
    state = observePositions(state, report(1300, [], [], { scope: 'other' }))
    expect(state.projection.positions).toEqual([])
    expect(state.notices).toEqual([])
  })
  it('notifies separate closing and opening lifetimes in one poll', () => {
    const reverse: FieldPosition = { ...position, id: 'acct1/strategy2/entry2', side: 'short' }
    const events = [event('exit', 1100, 'close'), event('entry', 1100, 'open', reverse.id)]
    const state = observePositions(
      beginObservation(report(1000, [position], [])),
      report(1200, [closed, reverse], events),
    )
    expect(state.notices.map((n) => n.event.positionId)).toEqual([position.id, reverse.id])
  })
})
