import { describe, expect, it, vi } from 'vitest'
import { classifyRoi, layoutConstellation, positionAt, type ConstellationPosition } from './constellation'
import { FilamentBody } from './filaments'

const position = (id: string, notional: number | null, roi: number | null): ConstellationPosition =>
  ({ id, symbol: 'BTC-USDT', side: 'short', notional, roi, unrealizedPnl: null })

describe('constellation geometry', () => {
  const ledger = [position('monitor', -320, 10), position('manual', 80, -5), position('unknown', null, null)]
  it.each([[220, 140], [718, 236], [1100, 580], [1, 1]])('fits at %i × %i and selects by ID including repeated contracts', (w, h) => {
    const cells = layoutConstellation(ledger, w, h)
    expect(cells).toHaveLength(ledger.length)
    for (const cell of cells) {
      const r = cell.radius ?? 0
      expect(cell.x - r).toBeGreaterThanOrEqual(0)
      expect(cell.y - r).toBeGreaterThanOrEqual(0)
      expect(cell.x + r).toBeLessThanOrEqual(w)
      expect(cell.y + r).toBeLessThanOrEqual(h)
      expect(positionAt(cells, cell.x, cell.y)).toBe(cell.id)
      if (cell.labelLines) {
        expect(positionAt(cells, cell.x, cell.labelY)).toBe(cell.id)
        expect(cell.labelY + (cell.labelLines - 1) * 13).toBeLessThan(h)
      }
    }
    expect(positionAt(cells, -200, -200)).toBeNull()
  })
  it('uses a single absolute notional scale independent of ROI and distinguishes missing from zero', () => {
    const bodies = [...ledger, position('zero', 0, 113)]
    const get = (p: ConstellationPosition[]) => layoutConstellation(p, 770, 330).map(c => c.radius)
    const [large, small, unknown, zero] = get(bodies)
    expect(large! ** 2 / small! ** 2).toBeCloseTo(4, 12)
    expect(unknown).toBeNull()
    expect(zero).toBe(0)
    expect(get(bodies.map(p => ({ ...p, roi: -99 })))).toEqual(get(bodies))
  })
  it('returns the whole book after a resize and handles empty or hidden fields', () => {
    for (const [width, height] of [[616, 290], [380, 200]]) {
      const cells = layoutConstellation(ledger, width, height)
      expect(cells.map(cell => cell.id)).toEqual(ledger.map(p => p.id))
    }
    expect(layoutConstellation([], 380, 200)).toEqual([])
    expect(layoutConstellation(ledger, 0, 200)).toEqual([])
    expect(layoutConstellation(ledger, 380, 0)).toEqual([])
  })
})

describe('ROI states', () => {
  it.each([[.00025, '+0.00025%'], [-.00025, '-0.00025%'], [0, '0.0%'], [null, 'ROI N/A']] as const)(
    'distinguishes small signed returns, flat and unavailable (%s)', (roi, text) => {
      const body = new FilamentBody(position('lot', 10, roi))
      expect(body.roiLabel).toContain(text)
    })

  it('enters beyond each fixed threshold and resists jitter on either side', () => {
    expect(classifyRoi(null, 'gain')).toBe('unknown')
    expect(classifyRoi(50, 'gain')).toBe('gain')
    expect(classifyRoi(50.01, 'gain')).toBe('surge')
    expect(classifyRoi(49.99, 'surge')).toBe('surge')
    expect(classifyRoi(48, 'surge')).toBe('gain')
    expect(classifyRoi(-30, 'neutral')).toBe('loss')
    expect(classifyRoi(-30.01, 'loss')).toBe('severe')
    expect(classifyRoi(-29.99, 'severe')).toBe('severe')
    expect(classifyRoi(-28, 'severe')).toBe('loss')
    expect(classifyRoi(.7, 'gain')).toBe('gain')
    expect(classifyRoi(.5, 'gain')).toBe('neutral')
    expect(classifyRoi(-.7, 'loss')).toBe('loss')
    expect(classifyRoi(0, 'loss')).toBe('neutral')
    expect(classifyRoi(1, 'neutral')).toBe('gain')
    expect(classifyRoi(-1, 'neutral')).toBe('loss')
    expect(classifyRoi(.65, 'gain')).toBe('neutral')
    expect(classifyRoi(-.65, 'loss')).toBe('neutral')
    expect(classifyRoi(NaN, 'gain')).toBe('unknown')
    expect(classifyRoi(Infinity, 'severe')).toBe('unknown')
  })
  it('blends visual tint and renders severe pressure rings inside the same notional contour', () => {
    const start = position('monitor', 400, 1)
    const body = new FilamentBody(start)
    const [cell] = layoutConstellation([start], 400, 210)
    const ctx = { arc: vi.fn(), beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn(),
      createRadialGradient: () => ({ addColorStop: vi.fn() }),
      fillRect: vi.fn(), fillText: vi.fn(), fillStyle: '' }
    const draw = (mix: number) => body.draw(ctx as unknown as CanvasRenderingContext2D, cell, false, 1, 0, 0, mix, false)
    draw(1)
    const original = ctx.fillStyle
    body.update({ ...start, roi: -32 })
    draw(.2)
    const blended = ctx.fillStyle
    ctx.arc.mockClear()
    draw(1)
    expect(new Set([original, blended, ctx.fillStyle]).size).toBe(3)
    const [outline, ...pulses] = ctx.arc.mock.calls.map(args => args[2])
    expect(outline).toBe(cell.radius)
    expect(pulses).toHaveLength(2)
    expect(pulses.every(r => r > 0 && r < outline)).toBe(true)
    body.update({ ...start, roi: 75 })
    ctx.lineTo.mockClear()
    draw(1)
    const corona = ctx.lineTo.mock.calls.slice(-3 * 72)
    expect(corona).toHaveLength(3 * 72)
    expect(corona.every(([x, y]) => Math.hypot(x - cell.x, y - cell.y) > outline)).toBe(true)
  })
})
