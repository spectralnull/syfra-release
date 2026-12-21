import { describe, expect, it } from 'vitest'
import { replayAt } from '../data/replay'
import { normalizeSnapshot } from '../data/normalize'
import { factorWeight } from './orbitModel'
import { makeDischarge, pulseTime, envelope, duration, hitAt } from './discharge'
import { ApprovalHistory, campaignMotion, pfText, shortSample, tradeText, orderByPF } from './registry'

const initial = normalizeSnapshot({ campaign_id: 'c', approved: [], updated_at: '2026-01-01T00:00:00Z' }, null)
const sample = {
  id: 'a', symbol: 'A', name: 'test', holdBars: null, profitFactor: null, drawdownPct: null,
  trades: null, zoneSource: null, conditions: [], approvedAt: null, monitor: null,
}
const recording = {
  initial, workers: 1,
  events: ['a', 'b', 'c'].map((id, i) => ({
    strategy: { ...sample, id }, outcome: 'PASS',
    at: new Date(Date.parse(initial.updatedAt) + (i + 1) * 60_000).toISOString(),
  })),
}
describe('OOS display', () => {
  it('uses net PF on the strand, saturates at four and keeps the actual value', () => {
    const palette = [0, 1.2, 1.6, 3, 4].map(factorWeight)
    for (let i = 1; i < palette.length; i++) expect(palette[i]).toBeGreaterThan(palette[i - 1]!)
    expect(factorWeight(4)).toBe(1)
    expect(factorWeight(23)).toBe(1)
    expect(pfText({ ...sample, profitFactor: 23 })).toBe('23.00')
    for (const profitFactor of [null, NaN, Infinity, -1]) {
      expect(factorWeight(profitFactor)).toBeNull()
      expect(pfText({ ...sample, profitFactor })).toBe(profitFactor === Infinity ? '∞' : 'N/D')
    }
  })
  it('reports short samples without dropping or reranking rows', () => {
    const rows = [null, 0, 9, 10].map((trades, i) => ({ ...sample, trades, profitFactor: [null, 0, 1.3, 1.2][i] }))
    expect(rows.map(shortSample)).toEqual([false, true, true, false])
    expect(rows.map(tradeText)).toEqual(['N/D', '0', '9', '10'])
    expect(orderByPF(rows, -1).map(tradeText)).toEqual(['9', '10', '0', 'N/D'])
    expect(orderByPF(rows, 1).map(tradeText)).toEqual(['0', '10', '9', 'N/D'])
    expect(rows.map(tradeText)).toEqual(['N/D', '0', '9', '10'])
  })
  it('carries the published period and explicitly distinguishes infinite PF from unavailable', () => {
    const state = normalizeSnapshot(
      {
        campaign_id: 'c',
        updated_at: recording.initial.updatedAt,
        profile: { sweep_minutes: 120, oos_days: 17 },
        approved: [
          { campaign_id: 'c', strategy_id: 'a', symbol: 'A', outcome: 'PASS', profit_factor: 'Infinity' },
        ],
      },
      null,
    )
    expect(state).toMatchObject({ timeframe: '2h', oosDays: 17 })
    expect(pfText(state.approved[0])).toBe('∞')
    expect(state.approved[0].profitFactor).toBeNull()
  })
})
describe('Factory → Monitor', () => {
  it('prioritizes mining, respects a paused monitor and keeps replay inspectable', () => {
    const feed = {
      mode: 'local' as const,
      playing: false,
      finished: false,
      error: null,
      loading: false,
      snapshot: { ...recording.initial, monitorStatus: 'running', factoryStatus: 'running' },
    }
    expect(campaignMotion(feed, true)).toBe('mining')
    feed.snapshot.factoryStatus = 'completed'
    expect(campaignMotion(feed)).toBe('coasting')
    expect(campaignMotion(feed, true)).toBe('still')
    feed.snapshot.monitorStatus = 'stale'
    expect(campaignMotion(feed)).toBe('still')
    expect(campaignMotion({ ...feed, mode: 'replay', finished: true })).toBe('coasting')
  })
  it('suppresses hydration, reconnection, duplicate IDs, reordering and changes of account', () => {
    const h = new ApprovalHistory()
    const first = replayAt(recording, 1),
      pair = replayAt(recording, 2)
    expect(h.read('a', first, true, true)).toEqual([])
    expect(h.read('a', pair, true, true).map((e) => e.strategyId)).toEqual([pair.approved[0].id])
    expect(h.read('a', first, true, true)).toEqual([])
    expect(h.read('a', { ...pair, approved: [...pair.approved].reverse() }, true, true)).toEqual([])
    expect(h.read('a', replayAt(recording, 3), false, true)).toEqual([])
    expect(h.read('a', replayAt(recording, 3), true, true)).toEqual([])
    expect(h.read('b', pair, true, true)).toEqual([])
    expect(h.read('b/replay', recording.initial, true, false)).toEqual([])
    expect(h.read('b/replay', pair, true, false)).toHaveLength(2)
  })
  it('requires recent dated confirmation and forward progress in the current snapshot', () => {
    const h = new ApprovalHistory()
    const first = replayAt(recording, 1),
      pair = replayAt(recording, 2)
    h.read('a', first, true, true)
    const invalid = [null, recording.initial.updatedAt, 'bad', recording.events[2].at].map((approvedAt, i) => ({
      ...sample,
      id: 'late' + i,
      approvedAt,
    }))
    expect(h.read('a', { ...pair, approved: invalid }, true, true)).toEqual([])
    expect(h.read('a', pair, true, true)).toEqual([])
    expect(h.read('a', { ...first, tested: 10, approved: [{ ...sample, id: 'new' }] }, true, true)).toEqual([])
  })
  it('has a fixed channel per event with exact endpoints and lower Eco complexity', () => {
    const a = makeDischarge('PASS', 234, 1)
    const eco = makeDischarge('PASS', 234, 1, true)
    expect(a).toEqual(makeDischarge('PASS', 234, 1))
    expect(a).not.toEqual(makeDischarge('other', 234, 1))
    expect(a.limbs.length).toBeGreaterThan(0)
    expect(eco.limbs).toHaveLength(0)
    expect(eco.cols * 2).toBe(a.cols)
    for (const bolt of [a, eco]) {
      expect(bolt.points[0]).toEqual([0, 0])
      expect(bolt.points.at(-1)![0]).toBe(234)
      expect(bolt.points.at(-1)![1]).toBeCloseTo(0)
    }
  })
  it('separates contact from the end of the slot and caps the shared reflection', () => {
    expect(pulseTime.spacing).toBe(170)
    expect(envelope(110).advance).toBe(0)
    expect(envelope(319).land).toBe(0)
    expect(hitAt).toBe(320)
    expect(envelope(320)).toMatchObject({ land: 1, advance: 1 })
    expect(envelope(695).alpha).toBe(0)
    expect(duration).toBe(1200)
    expect(envelope(duration).land).toBe(0)
  })
})
