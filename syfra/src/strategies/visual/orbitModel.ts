// Store the orbit geometry once. Each frame only projects points and two
// precomputed deformation modes into the current view.
const TAU = Math.PI * 2
const STRIDE = 5
const PALETTE_STEPS = 32
const PITCH_SWING = 0.045
const ROLL = -0.54
const ROLL_SWING = 0.033

export type OrbitPoint = { x: number; y: number }

// Cache the shades per filament, keeping the tint independent of the canvas background.
function filamentPalette(rgb: readonly number[], opacity = 1) {
  const cool = [108, 170, 224]
  const warm = [246, 94, 104]
  const brightness = Math.max(...rgb) / 255
  // Keep the original neutral shades in the center, with a cold and a warm end.
  return Array.from({ length: PALETTE_STEPS * 2 + 1 }, (_, index) => {
    const tint = (index - PALETTE_STEPS) / PALETTE_STEPS
    const target = tint < 0 ? cool : warm
    const strength = Math.abs(tint)
    // Keep dust dimmer than the highlighted strands, including at saturated tints.
    const channels = rgb.map((value, i) => Math.round(value + (target[i] * brightness - value) * strength))
    return `rgba(${channels.join(',')},${opacity})`
  })
}

export function seededRandom(key: string) {
  let s = 2166136261
  for (let i = 0; i < key.length; i++) s = Math.imul(s ^ key.charCodeAt(i), 16777619)
  return () => {
    s += 0x6d2b79f5
    let value = Math.imul(s ^ (s >>> 15), 1 | s)
    value ^= value + Math.imul(value ^ (value >>> 7), 61 | value)
    return ((value ^ (value >>> 14)) >>> 0) / 4294967296
  }
}

type Strand = {
  points: Float32Array
  colors: string[]
  width: number
}

type Grains = {
  points: Float32Array
  colors: string[]
  size: number
}

export interface OrbitModel {
  strands: Strand[]
  dust: Grains[]
  phase: number
  profile: { radius: number; height: number }[]
}

// A point sweeps a circle as the orbit turns. Keep only circles that can
// determine an outer edge, including the full amplitude of the depth wave.
function strandProfile(strands: Strand[]) {
  let profile: OrbitModel['profile'] = []
  for (const { points: p } of strands) {
    for (let i = 0; i < p.length; i += STRIDE) {
      const radius = Math.hypot(p[i], p[i + 1])
      const height = Math.abs(p[i + 2]) + Math.hypot(p[i + 3], p[i + 4])
      if (profile.some((s) => s.radius >= radius && s.height >= height)) continue
      profile = profile.filter((s) => s.radius > radius || s.height > height)
      profile.push({ radius, height })
    }
  }
  return profile
}

// Maximize the projected half-span over the camera sway. Fitting a single
// frame instead would make the camera zoom in and out as the orbit turns.
function halfSpan(profile: OrbitModel['profile'], minDepth: number) {
  const radial = Math.sqrt(1 - minDepth * minDepth)
  let span = 0
  for (const { radius, height } of profile) {
    const peak = height * radial > radius * minDepth
      ? Math.hypot(radius, height)
      : radius * radial + height * minDepth
    span = Math.max(span, peak)
  }
  return span
}

export function createOrbit(key: string): OrbitModel {
  const rand = seededRandom(key)
  const phase = rand() * TAU
  const strands: Strand[] = []
  const edges: Float32Array[] = []
  const highlights: Strand[] = []
  function noiseBand(samples: number) {
    const knots = Float32Array.from({ length: samples }, () => 2 * rand() - 1)
    return (angle: number) => {
      const position = (angle / TAU) * samples
      const whole = Math.floor(position)
      const left = knots[whole % samples],
        right = knots[(whole + 1) % samples]
      return left + (right - left) * (position - whole)
    }
  }
  // A shared low-frequency shape binds the uneven filaments into a torus.
  // Give different strands independent fine variations and occasional gaps.
  for (let index = 0; index < 38; index++) {
    const prominent = index >= 26
    const layer = rand() * TAU
    const phaseA = rand() * TAU
    const phaseB = rand() * TAU
    const start = rand() * TAU
    const coverage = prominent && index % 3 === 0 ? 1 : 0.32 + rand() * 0.68
    const count = Math.ceil(284 * coverage)
    const points = new Float32Array((count + 1) * STRIDE)
    const radial = 0.2 * Math.cos(layer)
    const depth = 0.19 * Math.sin(layer)
    const coarse = noiseBand(17),
      medium = noiseBand(63),
      fine = noiseBand(157)
    for (let j = 0; j <= count; j++) {
      const a = start + (j / count) * TAU * coverage
      const folds = Math.sin(3 * a + phase) * 0.031 + Math.sin(5 * a - phase) * 0.024
      const ridge = 0.034 * coarse(a) + 0.02 * Math.sin(7 * a + phaseA)
      const grain = 0.016 * medium(a) + 0.009 * fine(a)
      const radius = 0.81 + radial + 0.062 * Math.cos(2 * a + layer) + folds + ridge + grain
      const k = j * STRIDE
      points[k] = radius * Math.cos(a)
      points[k + 1] = radius * Math.sin(a)
      points[k + 2] =
        depth +
        0.083 * Math.sin(2 * a + layer + phase) +
        ridge +
        0.047 * Math.cos(4 * a + phaseB) +
        0.014 * medium(a + 1)
      points[k + 3] = 0.037 * Math.sin(3 * a + phaseA)
      points[k + 4] = 0.034 * Math.cos(3 * a + phaseA)
    }
    const rgb = index % 9 === 0 ? [175, 222, 224] : index % 6 === 0 ? [190, 189, 213] : [219, 225, 224]
    const alpha = prominent ? 0.49 + rand() * 0.35 : 0.11 + rand() * 0.23
    strands.push({
      points,
      colors: filamentPalette(rgb, alpha),
      width: prominent ? 0.72 + rand() * 0.68 : 0.42 + rand() * 0.3,
    })
    if (Math.abs(radial) > 0.14) edges.push(points)
    if (prominent && index % 3 === 0) {
      const from = Math.floor(count * rand() * 0.65)
      const length = Math.ceil(count * (0.13 + 0.17 * rand()))
      highlights.push({
        points: points.subarray(STRIDE * from, STRIDE * (from + length)),
        colors: filamentPalette([236, 240, 236], 0.94),
        width: 1.23,
      })
    }
  }

  const dust: Grains[] = []
  for (let group = 0; group < 4; group++) {
    const count = [1060, 755, 435, 185][group]
    const points = new Float32Array(count * STRIDE)
    for (let i = 0; i < count; i++) {
      const strand =
        edges.length && rand() < 0.72
          ? edges[Math.floor(rand() * edges.length)]
          : strands[Math.floor(rand() * strands.length)].points
      const sample = Math.floor(rand() * (strand.length / STRIDE)) * STRIDE
      const k = i * STRIDE
      const spread = group < 2 && i % 7 === 0 ? 0.31 : i % 3 === 0 ? 0.12 : 0.046
      for (let axis = 0; axis < 3; axis++) points[k + axis] = strand[sample + axis] + (rand() - rand()) * spread
      points[k + 3] = strand[sample + 3]
      points[k + 4] = strand[sample + 4]
    }
    dust.push({
      points,
      colors: filamentPalette(
        [
          [122, 131, 133],
          [170, 179, 180],
          [210, 215, 214],
          [231, 235, 232],
        ][group],
      ),
      size: [0.79, 1.01, 1.18, 1.38][group],
    })
  }
  return { strands: [...strands, ...highlights], dust, phase, profile: strandProfile(strands) }
}

export interface OrbitView {
  width: number
  height: number
  yaw: number
  tilt: number
  time: number
}

export function projectOrbit(model: OrbitModel, view: OrbitView) {
  const { width, height, yaw, tilt, time } = view
  const basePitch = 1.01 + tilt
  // Throughout the drag range, pitch stays between 0 and π/2.
  const minSin = Math.sin(basePitch - PITCH_SWING)
  const halfWidth = halfSpan(model.profile, minSin * Math.sin(-ROLL - ROLL_SWING))
  const halfHeight = halfSpan(model.profile, minSin * Math.cos(-ROLL + ROLL_SWING))
  const margin = Math.min(8, width * 0.04, height * 0.04)
  const scale = Math.min(
    width * 0.445, height * 0.525,
    (width / 2 - margin) / halfWidth, (height / 2 - margin) / halfHeight,
  )
  const azimuth = model.phase + (time * TAU) / 20 + yaw
  const pitch = basePitch + Math.sin(time * 0.19) * PITCH_SWING
  const roll = ROLL + Math.sin(time * 0.11) * ROLL_SWING
  const ca = Math.cos(azimuth),
    sa = Math.sin(azimuth)
  const cp = Math.cos(pitch),
    sp = Math.sin(pitch)
  const cr = Math.cos(roll),
    sr = Math.sin(roll)
  // Combined camera transform, shared by all vertices in this frame.
  const xx = scale * (cr * ca - sr * cp * sa),
    xy = scale * (-cr * sa - sr * cp * ca),
    xz = scale * sr * sp
  const yx = scale * (sr * ca + cr * cp * sa),
    yy = scale * (-sr * sa + cr * cp * ca),
    yz = -scale * cr * sp
  const waveA = Math.sin(time * 0.67),
    waveB = Math.cos(time * 0.67)
  const cx = width * 0.5,
    cy = height * 0.5
  return { width, height, cx, cy, scale, xx, xy, xz, yx, yy, yz, waveA, waveB, zx: sp * sa, zy: sp * ca, zz: cp }
}

export type OrbitProjection = ReturnType<typeof projectOrbit>
export type OrbitAnchor = { path: Float32Array; k: number }
export type RimPoint = OrbitPoint & { anchor: OrbitAnchor }

export function orbitRimPoint(
  model: OrbitModel,
  projection: OrbitProjection,
  strategyId: string,
  target: OrbitPoint,
): RimPoint | null {
  const { width, height, cx, cy, xx, xy, xz, yx, yy, yz, waveA, waveB } = projection
  // A small angular spread gives simultaneous approvals distinct departure sites.
  const heading = Math.atan2(target.y - cy, target.x - cx) + (seededRandom(strategyId)() - 0.5) * 0.9
  const dx = Math.cos(heading),
    dy = Math.sin(heading)
  let bestScore = -Infinity
  let best: RimPoint | null = null
  for (const strand of model.strands) {
    if (strand.width < 0.72) continue
    const data = strand.points
    for (let i = 0; i < data.length; i += STRIDE * 4) {
      const x = data[i],
        y = data[i + 1]
      const z = data[i + 2] + waveA * data[i + 3] + waveB * data[i + 4]
      const px = xx * x + xy * y + xz * z,
        py = yx * x + yy * y + yz * z
      if (cx + px < 3 || cx + px > width - 3 || cy + py < 3 || cy + py > height - 3) continue
      const score = px * dx + py * dy - 0.7 * Math.abs(px * dy - py * dx)
      if (score > bestScore) {
        bestScore = score
        best = { x: cx + px, y: cy + py, anchor: { path: data, k: i } }
      }
    }
  }
  return best
}

export function drawOrbit(
  context: CanvasRenderingContext2D,
  model: OrbitModel,
  view: OrbitView,
  warmth = 0,
  { projection = projectOrbit(model, view), dust = 1, opacity = 1, eco = false } = {},
) {
  const { width, height, cx, cy, scale, xx, xy, xz, yx, yy, yz, waveA, waveB } = projection
  context.clearRect(0, 0, width, height)
  if (scale <= 0) return null
  // Signed warmth: -1 is blue, 0 preserves the neutral palette, +1 is red.
  const shade = Math.round((Math.max(-1, Math.min(1, warmth)) + 1) * PALETTE_STEPS)
  const lineScale = Math.max(0.76, Math.min(1.28, scale / 155))
  // Keep a stable subset of each seeded group as the orbit eases into idle blue.
  const idle = (profiles.coasting.tint - warmth) / (profiles.coasting.tint - profiles.still.tint)
  const density = 1 - 0.25 * Math.max(0, Math.min(1, idle))
  context.globalAlpha = dust
  if (dust)
    for (const group of model.dust) {
      const data = group.points
      const limit = Math.round((data.length / STRIDE) * density) * STRIDE
      const dot = group.size * lineScale
      context.fillStyle = group.colors[shade]
      context.beginPath()
      for (let i = 0; i < limit; i += STRIDE * (eco ? 5 : 1)) {
        const x = data[i],
          y = data[i + 1],
          z = data[i + 2] + waveA * data[i + 3] + waveB * data[i + 4]
        context.rect(cx + xx * x + xy * y + xz * z, cy + yx * x + yy * y + yz * z, dot, dot)
      }
      context.fill()
    }
  context.lineJoin = 'round'
  context.lineCap = 'round'
  context.globalAlpha = opacity
  for (const strand of model.strands) {
    context.strokeStyle = strand.colors[shade]
    context.lineWidth = strand.width * lineScale
    context.beginPath()
    const data = strand.points
    for (let i = 0; i < data.length; i += STRIDE) {
      const x = data[i],
        y = data[i + 1],
        z = data[i + 2] + waveA * data[i + 3] + waveB * data[i + 4]
      const px = cx + xx * x + xy * y + xz * z,
        py = cy + yx * x + yy * y + yz * z
      if (!i) context.moveTo(px, py)
      else context.lineTo(px, py)
    }
    context.stroke()
  }
  context.globalAlpha = 1
  return projection
}

export type OrbitMode = 'mining' | 'coasting' | 'still'
export type OrbitMotion = 'auto' | 'eco' | 'off'
export type OrbitState = Pick<OrbitView, 'time' | 'yaw' | 'tilt'> & {
  speed: number
  warmth: number
  reveal: number
}

export const profiles = Object.freeze({
  mining: { period: 7, tint: 0.9 },
  coasting: { period: 16, tint: -0.12 },
  still: { period: 80, tint: -0.9 },
})

export function factorWeight(pf: number | null) {
  if (pf === null || !Number.isFinite(pf) || pf < 0) return null
  return Math.min(1, Math.log1p(pf) / Math.log(5))
}
export function strategyAnchor(campaignId: string, strategyId: string) {
  const next = seededRandom(JSON.stringify([campaignId, strategyId]))
  return { lane: Math.floor(next() * 38), u: next() }
}
// Attach once to the actual 3D geometry. No reindexing on search or pagination.
export function bindStrategy(
  model: OrbitModel,
  campaignId: string,
  strategy: Pick<import('../data/types').Strategy, 'id' | 'symbol' | 'profitFactor'>,
) {
  const { lane, u } = strategyAnchor(campaignId, strategy.id)
  const path = model.strands[lane].points
  const k = 5 * Math.floor((u * path.length) / 5)
  const weight = factorWeight(strategy.profitFactor)
  const strength = weight === null ? 0 : Math.max(0, (weight - 0.43) / 0.57)
  return { id: strategy.id, symbol: strategy.symbol, path, k, lane, x: 0, y: 0, z: 0, weight, strength }
}
export type StrategyNode = ReturnType<typeof bindStrategy>
export function projectNode<T extends OrbitAnchor & OrbitPoint & { z: number }>(p: T, v: OrbitProjection) {
  const { path: d, k } = p
  const x = d[k],
    y = d[k + 1],
    z = d[k + 2] + d[k + 3] * v.waveA + d[k + 4] * v.waveB
  p.x = v.cx + v.xx * x + v.xy * y + v.xz * z
  p.y = v.cy + v.yx * x + v.yy * y + v.yz * z
  p.z = v.zx * x + v.zy * y + v.zz * z
  return p
}
// Query the last displayed frame, in CSS pixels. No hit-test pass during painting.
export function pickCandidates<T extends OrbitPoint & { z: number }>(
  nodes: readonly T[],
  x: number,
  y: number,
  tolerance: number,
) {
  const dist = (p: T) => (x - p.x) ** 2 + (y - p.y) ** 2
  return nodes.filter((p) => dist(p) <= tolerance * tolerance).sort((a, b) => dist(a) - dist(b) || b.z - a.z)
}
// Integrate exponential velocity change analytically. Lower FPS must not slow the orbit.
export function progress(state: OrbitState, dt: number, mode: OrbitMode) {
  const target = profiles[mode],
    v = 20 / target.period,
    k = 3.9,
    b = 1 - Math.exp(-k * dt)
  state.time += v * dt + ((state.speed - v) * b) / k
  state.speed += (v - state.speed) * b
  state.warmth += (target.tint - state.warmth) * b
  state.reveal += ((mode === 'coasting' ? 1 : 0) - state.reveal) * (1 - Math.exp(-5.6 * dt))
  if (Math.abs(state.reveal - (mode === 'coasting' ? 1 : 0)) < 0.004) state.reveal = mode === 'coasting' ? 1 : 0
}
