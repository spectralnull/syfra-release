import { afterEach, expect, it, vi } from 'vitest'
import { pixelRatio } from '../positions/visual/constellation'
import { timing, type Closure } from './impacts'
import { EquityDisplay, WalletRenderer } from './walletRenderer'

const magnet = vi.hoisted(() => ({
  departurePoint: vi.fn(() => ({ x: 0, y: 10, r: 12 })),
  measure: vi.fn(() => ({ net: { x: 55, y: 78, r: 24 }, visible: true })),
  pull: vi.fn(), draw: vi.fn(), clear: vi.fn(), destroy: vi.fn(),
}))
vi.mock('./WalletMagnet', () => ({ WalletMagnet: class { constructor() { return magnet } } }))

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.clearAllMocks() })

it('bounds both buffers on high DPR displays', () => {
  vi.stubGlobal('window', { devicePixelRatio: 4 })
  expect(pixelRatio(360, 210, false)).toBe(1.5)
  expect(pixelRatio(360, 210, true)).toBe(1)
  for (const eco of [true, false]) {
    const area = 3840 * 2160
    expect(pixelRatio(3840, 2160, eco) ** 2 * area).toBeCloseTo(eco ? 890000 : 1650000)
  }
})

it('waits for the newest aggregate target, ignores duplicates and retargets from the displayed amount', () => {
  const display = new EquityDisplay()
  display.confirm(100, 0, true)
  display.confirm(111, 915, true)
  expect(display.sample(900)).toBe(100)
  display.confirm(108, 1265, true)
  expect(display.sample(1265)).toBe(100)
  expect(display.sample(1500)).toBe(104)
  display.confirm(108, 1500, true)
  expect(display.sample(1500)).toBe(104)
  display.confirm(102, 1501, true)
  expect(display.sample(1501)).toBe(104)
  expect(display.sample(1501 + timing.settle)).toBe(102)
  expect(display.moving).toBe(false)
  display.confirm(null, 2000, true)
  expect(display.sample(2001)).toBeNull()
})

function harness() {
  const media = Object.assign(new EventTarget(), { matches: false })
  const doc = Object.assign(new EventTarget(), { hidden: false })
  vi.stubGlobal('document', doc)
  vi.stubGlobal('window', { devicePixelRatio: 1, matchMedia: () => media })
  vi.stubGlobal('Path2D', class { moveTo() {} lineTo() {} closePath() {} })
  let now = 100
  vi.spyOn(performance, 'now').mockImplementation(() => now)
  let frame: FrameRequestCallback | null = null
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frame = cb; return 1 })
  vi.stubGlobal('cancelAnimationFrame', () => { frame = null })
  const canvas = { width: 0, height: 0, getBoundingClientRect: () => ({ width: 540, height: 241 }) } as HTMLCanvasElement
  const ctx = Object.fromEntries(['arc', 'fillRect', 'beginPath', 'stroke', 'fill', 'moveTo', 'lineTo', 'strokeRect',
    'clearRect', 'setTransform', 'rect', 'clip', 'save', 'restore', 'translate', 'scale', 'rotate']
    .map(key => [key, vi.fn()])) as unknown as CanvasRenderingContext2D
  ctx.createRadialGradient = () => ({ addColorStop() {} })
  const output = { dataset: {}, textContent: '' } as HTMLElement
  const generation = Symbol()
  const renderer = new WalletRenderer(canvas, ctx, output, {} as HTMLElement, { current: null }, generation)
  const base = { active: true, stale: false, equity: 100, pnl24h: -1 }
  const event: Closure = { generation, id: 'close', positionId: 'lot', symbol: 'BTCUSDT', origin: 'manual',
    side: 'long', before: .01, after: 0, pnl: 90, confirmed: true, stream: 'live-event', kind: 'full-close' }
  renderer.sync(base, [])
  function step(ms: number) {
    now += ms
    const cb = frame
    frame = null
    cb?.(now)
  }
  return { renderer, base, event, ctx, canvas, output, step, media, doc, pending: () => !!frame,
    cost(ms: number) { vi.mocked(ctx.clearRect).mockImplementation(() => { now += ms }) } }
}

it('paints an updated static frame when the center is covered and the bitmap resizes', () => {
  const { renderer, base, ctx, canvas, pending } = harness()
  vi.mocked(ctx.clearRect).mockClear()
  vi.mocked(ctx.arc).mockClear()
  canvas.width = 1
  magnet.measure.mockReturnValueOnce({ net: { x: 55, y: 78, r: 24 }, visible: false })
  renderer.sync({ ...base, pnl24h: 2 }, [])
  expect(canvas.width).toBe(540)
  expect(ctx.clearRect).toHaveBeenCalledWith(0, 0, 540, 241)
  expect(ctx.arc).toHaveBeenCalled()
  expect(pending()).toBe(false)
  renderer.destroy()
})

it('restores the high DPI buffer only after a sustained recovery', () => {
  const { renderer, step, cost, canvas } = harness()
  Object.assign(window, { devicePixelRatio: 2 })
  cost(9)
  for (let i = 0; i < 7; i++) step(110)
  expect(canvas.width).toBe(540)
  cost(2)
  step(110)
  step(1800)
  cost(8)
  step(120)
  cost(2)
  step(120)
  step(1900)
  expect(canvas.width).toBe(540)
  step(120)
  step(20)
  expect(canvas.width).toBe(810)
  renderer.destroy()
})

it('clips the wave on arrival and animates a decreasing equity even on a gain', () => {
  const { renderer, base, event, ctx, output, step } = harness()
  renderer.sync({ ...base, equity: 97.3 }, [event])
  step(905)
  expect(output.textContent).toBe('100.00')
  expect(ctx.clip).not.toHaveBeenCalled()
  step(245)
  expect(output.dataset.impact).toBe('gain')
  expect(output.textContent).toBe('98.65')
  expect(ctx.rect).toHaveBeenCalledWith(0, 0, 540, 241)
  expect(ctx.clip).toHaveBeenCalledTimes(2)
  step(1000)
  expect(output.textContent).toBe('97.30')
  expect(output.dataset.impact).toBe('')
  renderer.destroy()
  expect(magnet.destroy).toHaveBeenCalledOnce()
})

it('holds equity until a delayed snapshot and applies overflow without queuing another tween', () => {
  const { renderer, base, event, output, step } = harness()
  renderer.sync(base, [event])
  step(990)
  expect(output.textContent).toBe('100.00')
  renderer.sync({ ...base, equity: 109 }, [])
  step(235)
  expect(output.textContent).toBe('104.50')
  step(235)
  expect(output.textContent).toBe('109.00')
  renderer.sync({ ...base, equity: 110 }, ['a', 'b', 'c'].map(id => ({ ...event, id })))
  expect(output.textContent).toBe('110.00')
  renderer.destroy()
})

it.each(['hidden', 'reduced', 'covered', 'inactive', 'stale'])('cancels without replay when %s', reason => {
  const { renderer, base, event, media, doc, output, pending, step } = harness()
  const next = { ...base, equity: 22 }
  renderer.sync(next, [event])
  step(400)
  expect(pending()).toBe(true)
  if (reason === 'hidden') {
    doc.hidden = true
    doc.dispatchEvent(new Event('visibilitychange'))
  } else if (reason === 'reduced') {
    media.matches = true
    media.dispatchEvent(new Event('change'))
  } else {
    if (reason === 'covered') magnet.measure.mockReturnValueOnce({ net: { x: 55, y: 78, r: 24 }, visible: false })
    renderer.sync({ ...next, active: reason !== 'inactive', stale: reason === 'stale' }, [])
  }
  expect(pending()).toBe(false)
  expect(output.textContent).toBe('22.00')
  media.matches = doc.hidden = false
  renderer.sync(next, [])
  step(600)
  expect(output.dataset.impact).toBe('')
  renderer.destroy()
  expect(pending()).toBe(false)
})
