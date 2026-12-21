import { describe, expect, it, vi } from 'vitest'
import { attachedAt, drawFilament, filament, subtractRect, windowGap, type Bounds } from './magneticField'

const panel = { left: 10, right: 110, top: 20, bottom: 120 }
const net = { x: 500, y: 180, radius: 40 }
const node = { id: 'entry-one', x: 20, y: 180, radius: 20, origin: 'monitor' as const, unrealizedPnl: -.0041 }
const size = (r: Bounds) => (r.right - r.left) * (r.bottom - r.top)

describe('magnetic coupling between desktop windows', () => {
  it('measures the closest edges, including a diagonal approach and overlapping windows', () => {
    expect(windowGap(panel, { left: 122, right: 550, top: 10, bottom: 180 })).toBe(12)
    expect(windowGap(panel, { left: 113, right: 160, top: 124, bottom: 180 })).toBe(5)
    expect(windowGap(panel, { left: 12, right: 70, top: 23, bottom: 43 })).toBe(0)
  })
  it('keeps the field attached through small movements near the activation boundary', () => {
    expect(attachedAt(112, false)).toBe(true)
    expect(attachedAt(130, true)).toBe(true)
    expect(attachedAt(130, false)).toBe(false)
    expect(attachedAt(148, true)).toBe(false)
  })
  it('masks only exposed parts of an unrelated window behind a connected float', () => {
    const float = { left: 20, right: 100, top: 40, bottom: 100 }
    const visible = subtractRect(panel, float)
    expect(subtractRect(Object.create(panel), float)).toEqual(visible)
    expect(visible.reduce((a, r) => a + size(r), 0)).toBe(size(panel) - size(float))
    expect(subtractRect(float, panel)).toEqual([])
    expect(subtractRect(panel, { ...float, left: 200, right: 280 })).toEqual([panel])
  })
  it('attaches to the same surface regardless of origin', () => {
    const link = filament(net, node)
    expect(link.start.y).toBe(180)
    expect(link.start.x).toBeGreaterThan(460)
    expect(link.start.x).toBeLessThan(500)
    expect(link.end.x).toBeCloseTo(35.2)
    expect(filament(net, { ...node, origin: 'manual' })).toEqual(link)
  })
  it.each([
    [-.0041, 'rgb(237,116,115)'], [.0041, 'rgb(93,218,175)'], [-0, 'rgb(112,202,255)'],
    [null, 'rgb(146,161,175)'], [NaN, 'rgb(146,161,175)'], [Infinity, 'rgb(146,161,175)'],
  ] as const)('draws a single curve for open PnL %s', (unrealizedPnl, color) => {
    const link = filament(net, { ...node, unrealizedPnl })
    for (const reach of [.5, 1]) {
      const ctx = { beginPath: vi.fn(), moveTo: vi.fn(), bezierCurveTo: vi.fn(), stroke: vi.fn(), strokeStyle: '' }
      drawFilament(ctx as unknown as CanvasRenderingContext2D, link, 1.5, reach, 1)
      expect(ctx.bezierCurveTo).toHaveBeenCalledTimes(1)
      expect(ctx.stroke).toHaveBeenCalledTimes(1)
      expect(ctx.strokeStyle).toBe(color)
    }
  })
})
