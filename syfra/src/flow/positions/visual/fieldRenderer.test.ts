import { afterEach, expect, it, vi } from 'vitest'
import { FieldRenderer, positionNodesChanged } from './fieldRenderer'

afterEach(() => vi.unstubAllGlobals())

function harness() {
  const media = Object.assign(new EventTarget(), { matches: false })
  vi.stubGlobal('document', Object.assign(new EventTarget(), { hidden: false }))
  vi.stubGlobal('window', { matchMedia: () => media, devicePixelRatio: 3 })
  const raf = vi.fn(() => 42), cancel = vi.fn(), disconnected = vi.fn()
  vi.stubGlobal('requestAnimationFrame', raf)
  vi.stubGlobal('cancelAnimationFrame', cancel)
  let resize!: (entries: { contentRect: { width: number; height: number } }[]) => void
  vi.stubGlobal('ResizeObserver', class {
    constructor(cb: typeof resize) { resize = cb }
    observe() {}
    disconnect = disconnected
  })
  vi.stubGlobal('IntersectionObserver', class { observe() {} disconnect = disconnected })
  const offset = { x: 20, y: 80 }
  const readRect = vi.fn((): { left: number; top: number; width: number; height: number } =>
    ({ left: offset.x, top: offset.y, width: canvas.width / 1.5, height: canvas.height / 1.5 }))
  const canvas = Object.assign(new EventTarget(), { width: 1, height: 1, getBoundingClientRect: readRect })
  const ctx = { setTransform: vi.fn(), createRadialGradient: () => ({ addColorStop: vi.fn() }),
    clearRect: vi.fn(), fillRect: vi.fn(), fillText: vi.fn(), measureText: (s: string) => ({ width: s.length * 6 }), arc: vi.fn(),
    beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn() }
  const field = new FieldRenderer(canvas as unknown as HTMLCanvasElement, ctx as unknown as CanvasRenderingContext2D, vi.fn())
  const state = { positions: [{ id: 'm', symbol: 'BTC-USDT', side: 'long', origin: 'manual' as const,
    originLabel: 'MANUAL', notional: 10, roi: null, unrealizedPnl: null }],
    selectedId: 'm', active: true, stale: false }
  return { field, state, canvas, ctx, raf, cancel, media, resize, disconnected, offset, readRect }
}

it('updates the link on PnL alone while ROI is unavailable under system reduced motion', () => {
  const { field, state, canvas, resize, media } = harness()
  media.matches = true
  const lot = { ...state.positions[0], unrealizedPnl: -.0041 }
  const snapshot = { ...state, positions: [lot] }
  field.sync(snapshot)
  resize([{ contentRect: { width: 600, height: 300 } }])
  const [before] = field.visibleNodes()
  expect(before.unrealizedPnl).toBe(-.0041)
  const changed = vi.fn()
  canvas.addEventListener(positionNodesChanged, changed)
  lot.unrealizedPnl = .0041
  field.sync(snapshot)
  field.sync(snapshot)
  expect(changed).toHaveBeenCalledTimes(1)
  expect(field.visibleNodes()).toEqual([{ ...before, unrealizedPnl: .0041 }])
  field.destroy()
})

it('tracks the departure node across resize and stops RAF while hidden or under reduced motion', () => {
  const { field, state, canvas, ctx, raf, cancel, media, resize, disconnected } = harness()
  field.sync(state)
  resize([{ contentRect: { width: 400, height: 300 } }])
  expect(canvas.width).toBe(600)
  expect(ctx.fillText).toHaveBeenCalledWith('MANUAL · ROI N/A', expect.any(Number), expect.any(Number), expect.any(Number))
  expect(raf).toHaveBeenCalledTimes(1)
  ctx.fillText.mockClear()
  resize([{ contentRect: { width: 670, height: 315 } }])
  // The existing RAF is still pending; the new backing store already contains the bodies.
  expect(ctx.fillText).toHaveBeenCalled()
  expect(raf).toHaveBeenCalledTimes(1)
  const [point] = field.visibleNodes()
  expect(point?.x).toBe(355)
  expect(point?.y).toBeGreaterThan(80)
  // Focus on another visible tile merely lowers the sampling rate.
  field.sync({ ...state, active: false })
  expect(raf).toHaveBeenCalledTimes(1)
  const space = Object.assign(new Event('keydown', { cancelable: true }), { key: ' ' })
  canvas.dispatchEvent(space)
  expect(space.defaultPrevented).toBe(false)
  expect(cancel).not.toHaveBeenCalledWith(42)
  raf.mockClear()
  Object.assign(document, { hidden: true })
  document.dispatchEvent(new Event('visibilitychange'))
  expect(cancel).toHaveBeenCalledWith(42)
  field.sync(state)
  expect(raf).not.toHaveBeenCalled()
  Object.assign(document, { hidden: false })
  media.matches = true
  document.dispatchEvent(new Event('visibilitychange'))
  field.sync({ ...state, positions: [] })
  expect(raf).not.toHaveBeenCalled()
  expect(field.visibleNodes()).toEqual([])
  field.sync(state)
  expect(canvas.width).toBe(1005)
  expect(raf).not.toHaveBeenCalled()
  media.matches = false
  media.dispatchEvent(new Event('change'))
  expect(raf).toHaveBeenCalledTimes(1)
  raf.mockClear()
  field.destroy()
  expect(disconnected).toHaveBeenCalledTimes(2)
  media.matches = true
  media.dispatchEvent(new Event('change'))
  expect(raf).not.toHaveBeenCalled()
})

it('keeps every anchor and its scale across selection changes and floating drags', () => {
  const { field, state, resize, offset, readRect } = harness()
  const manual = state.positions[0]
  const book = { ...state, positions: [manual, { ...manual, id: 's', origin: 'monitor' as const, notional: 40 }] }
  field.sync(book)
  resize([{ contentRect: { width: 640, height: 320 } }])
  readRect.mockClear()
  const [a, b] = field.visibleNodes()
  expect(readRect).toHaveBeenCalledTimes(1)
  expect([a.origin, b.origin]).toEqual(['manual', 'monitor'])
  expect(b.radius / a.radius).toBeCloseTo(2)
  offset.x += 97
  offset.y -= 10
  expect(a.label).toBeDefined()
  expect(field.visibleNodes()[0]).toEqual({ ...a, x: a.x + 97, y: a.y - 10, label: {
    left: a.label!.left + 97, right: a.label!.right + 97, top: a.label!.top - 10, bottom: a.label!.bottom - 10,
  } })
  const moved = field.visibleNodes()
  for (const selectedId of ['s', 'missing', null]) {
    field.sync({ ...book, selectedId })
    expect(field.visibleNodes()).toEqual(moved)
  }
  readRect.mockReturnValueOnce({ left: 0, top: 0, width: 0, height: 0 })
  expect(field.visibleNodes()).toEqual([])
  Object.assign(document, { hidden: true })
  expect(field.visibleNodes()).toEqual([])
  Object.assign(document, { hidden: false })
  field.sync({ ...book, positions: [book.positions[1]] })
  expect(field.visibleNodes().map(n => n.id)).toEqual(['s'])
  field.destroy()
})
