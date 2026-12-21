import { describe, expect, it } from 'vitest'
import {
  profiles,
  progress,
  bindStrategy,
  projectNode,
  projectOrbit,
  pickCandidates,
  createOrbit,
  drawOrbit,
  orbitRimPoint,
  type OrbitPoint,
} from './orbitModel'

it.each([
  ['sample-0', 775, 407, -0.66],
  ['test-campaign-50', 1036, 577, 0],
  ['factory', 320, 650, 0.46],
  ['idle', 610, 260, -0.35],
] as const)('keeps the full rotating mesh inside %s without zooming', (key, width, height, tilt) => {
  const model = createOrbit(key)
  let clearance = Infinity
  const vertex = (x: number, y: number) => {
    clearance = Math.min(clearance, x, width - x, y, height - y)
  }
  const noop = () => {}
  const ctx = {
    clearRect: noop, beginPath: noop, stroke: noop, moveTo: vertex, lineTo: vertex,
  } as unknown as CanvasRenderingContext2D
  const scales = new Set<number>()
  for (let frame = 0; frame < 80; frame++) {
    const view = { width, height, tilt, yaw: 0, time: frame / 4 }
    const v = drawOrbit(ctx, model, view, profiles.still.tint, { dust: 0 })!
    scales.add(v.scale)
  }
  expect(scales.size).toBe(1)
  expect(clearance).toBeGreaterThanOrEqual(7.99)
  expect(clearance).toBeLessThan(Math.min(width, height) * 0.2)
})

it('thins only the idle dust, keeping all filaments and the mining density', () => {
  const model = createOrbit('idle')
  const view = { width: 1036, height: 618, yaw: 0, tilt: 0, time: 0 }
  function paint(tint: number, eco = false) {
    let dust = 0,
      vertices = 0
    const noop = () => {}
    const context = {
      clearRect: noop,
      beginPath: noop,
      fill: noop,
      stroke: noop,
      moveTo: noop,
      rect: () => dust++,
      lineTo: () => vertices++,
    } as unknown as CanvasRenderingContext2D
    drawOrbit(context, model, view, tint, { eco })
    return { dust, vertices }
  }
  const mining = paint(profiles.mining.tint)
  const idle = paint(profiles.still.tint)
  expect(mining.dust).toBe(2435)
  expect(idle.dust).toBe(1826)
  expect(idle.vertices).toBe(mining.vertices)
  expect(paint((profiles.still.tint + profiles.coasting.tint) / 2).dust).toBeGreaterThan(idle.dust)
  expect(paint(profiles.still.tint, true).dust).toBeLessThan(paint(profiles.mining.tint, true).dust)
})

describe('approval departure from an orbit', () => {
  it('starts on a painted filament at the rim facing the destination after rotation and resizing', () => {
    const model = createOrbit('test campaign')
    const vertices: OrbitPoint[] = []
    const record = (x: number, y: number) => vertices.push({ x, y })
    const noop = () => {}
    const context = {
      clearRect: noop,
      beginPath: noop,
      rect: noop,
      fill: noop,
      stroke: noop,
      moveTo: record,
      lineTo: record,
    } as unknown as CanvasRenderingContext2D
    for (const view of [
      { width: 730, height: 400, yaw: 0, tilt: 0, time: 0 },
      { width: 320, height: 650, yaw: -1.6, tilt: -0.4, time: 12 },
    ]) {
      vertices.length = 0
      const projection = drawOrbit(context, model, view)!
      const { cx, cy, scale } = projection
      for (const direction of [
        { x: 1, y: 0 },
        { x: -1, y: 0 },
        { x: 0, y: 1 },
      ]) {
        const target = { x: cx + direction.x * 900, y: cy + direction.y * 900 }
        const point = orbitRimPoint(model, projection, 'SOL:wick', target)!
        const reach = (point.x - cx) * direction.x + (point.y - cy) * direction.y
        expect(reach).toBeGreaterThan(scale * 0.45)
        expect(vertices.some((v) => Math.hypot(v.x - point.x, v.y - point.y) < 0.001)).toBe(true)
        expect(orbitRimPoint(model, projection, 'SOL:wick', target)).toEqual(point)
      }
    }
  })
})

describe('strategy lights', () => {
  it('keeps all 510 variants on actual strands through filtering, resize and rotation', () => {
    const model = createOrbit('c')
    const items = Array.from({ length: 510 }, (_, n) => ({
      symbol: String(n % 51),
      id: (n % 51) + ':' + Math.floor(n / 51),
      profitFactor: n / 90,
    }))
    const nodes = items.map((item) => bindStrategy(model, 'c', item))
    expect(new Set(nodes.map((p) => p.id)).size).toBe(510)
    for (const item of items.filter((row) => row.symbol === '0').reverse()) {
      const point = bindStrategy(model, 'c', item)
      expect(point).toEqual(nodes.find((n) => n.id === item.id))
      expect(point.path).toBe(model.strands[point.lane].points)
    }
    for (const time of [0, 4, 10]) {
      const v = projectOrbit(model, { width: 810 - time * 30, height: 510, yaw: time / 3, tilt: 0.1, time })
      for (const p of nodes) projectNode(p, v)
      expect(nodes.every((p) => [p.x, p.y, p.z].every(Number.isFinite))).toBe(true)
      expect(pickCandidates(nodes, v.cx, v.cy, 1000)).toHaveLength(510)
    }
  })
  it('picks by CSS distance then depth and retains coincident variants', () => {
    const points = [
      { x: 13, y: 0, z: 2 },
      { x: 0, y: 1, z: -1 },
      { x: 0, y: 1, z: 1 },
      { x: 22, y: 0, z: 1 },
    ]
    expect(pickCandidates(points, 0, 0, 13)).toEqual([points[2], points[1], points[0]])
    expect(pickCandidates(points, 0, 0, 22)).toHaveLength(4)
    expect(pickCandidates(points, 0, 0, 0)).toEqual([])
  })
  it('integrates 7/16/80 s periods without resetting phase on irregular frames', () => {
    for (const mode of ['mining', 'coasting', 'still'] as const) {
      const { period, tint } = profiles[mode]
      for (const fps of [7, 30, 120]) {
        const state = { yaw: 0, tilt: 0, time: 3, speed: 20 / period, warmth: tint, reveal: 0 }
        for (let i = 0; i < period * fps; i++) progress(state, 1 / fps, mode)
        expect(state.time).toBeCloseTo(23, 8)
        const single = { ...state }
        progress(single, 1, 'mining')
        for (const dt of [0.11, 0.24, 0.05, 0.6]) progress(state, dt, 'mining')
        expect(state.time).toBeCloseTo(single.time, 9)
        expect(state.warmth).toBeCloseTo(single.warmth, 9)
      }
    }
  })
})
