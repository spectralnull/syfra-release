import { describe, expect, it } from 'vitest'
import { closedPosition, openPosition } from './testFixtures'
import { duration, elapsed, signedPnl, timestamp } from './display'
import { defaultSort, displayCell, registryRows } from './registry'

const first = { ...openPosition, id: 'A', strategyId: 'sweep A', unrealizedPnl: 1 }
const second = { ...first, id: 'B', strategyId: 'sweep B', unrealizedPnl: -2 }
const net = { ...first, id: 'C', kind: 'exchange' as const, strategyId: null, strategyName: null, unrealizedPnl: null }
const book = [net, first, second, closedPosition]

describe('execution field registry', () => {
  it('keeps same-contract strategies distinct and sorts null metrics last in either direction', () => {
    for (const descending of [true, false]) {
      const rows = registryRows(
        book,
        'open',
        'BTCusdt',
        { column: 'unrealizedPnl', descending },
        null,
      )
      expect(rows.map((row) => row.id)).toEqual(descending ? ['A', 'B', 'C'] : ['B', 'A', 'C'])
    }
    expect(book.map((p) => p.id)).toEqual(['C', 'A', 'B', closedPosition.id])
    expect(registryRows(book, 'open', 'sweep b', defaultSort.open, null)).toEqual([second])
    expect(displayCell(net, 'strategyId', null)).toBe('Exchange net')
    expect(registryRows(book, 'open', 'ETH', defaultSort.open, null)).toEqual([])
  })

  it('shows open duration at snapshot time and finalized duration at the confirmed close', () => {
    expect(duration(elapsed(first, first.openedAt! + 75_000))).toBe('1m 15s')
    expect(elapsed(first, null)).toBeNull()
    expect(elapsed(first, first.openedAt! - 1)).toBeNull()
    const closed = book[3]
    expect(elapsed(closed, null)).toBe(closed.closedAt! - closed.openedAt!)
    expect(registryRows(book, 'closed', '', defaultSort.closed, null)).toEqual([closed])
    expect(displayCell(closed, 'closedAt', null)).toBe(timestamp(closed.closedAt))
  })

  it('filters both the strategy name and its stable ID and sorts ROI independently of PnL', () => {
    const monitor = { ...first, strategyName: 'Liquidity Sweep', roiPct: -3 }
    const manual = { ...second, origin: 'manual' as const, strategyId: null, strategyName: null, roiPct: 1 }
    const positions = [monitor, manual, net]
    expect(displayCell(monitor, 'strategyId', null)).toBe('Liquidity Sweep')
    for (const search of ['liquidity', 'sweep A']) {
      expect(registryRows(positions, 'open', search, defaultSort.open, null)).toEqual([monitor])
    }
    expect(registryRows(positions, 'open', 'MANUAL', defaultSort.open, null)).toEqual([manual])
    expect(registryRows(positions, 'open', '', { column: 'roiPct', descending: true }, null))
      .toEqual([manual, monitor, net])
    expect(displayCell(net, 'roiPct', null)).toBe('N/A')
  })

  it('preserves an unknown, a zero and signed gains/losses as distinct values', () => {
    expect(signedPnl(null)).toBe('N/A')
    expect(signedPnl(0)).toBe('0.00')
    expect(signedPnl(0.00000002)).toBe('+0.00000002')
    expect(signedPnl(-2.29)).toBe('-2.29')
    expect(displayCell(net, 'currentR', null)).toBe('N/A')
  })
})
