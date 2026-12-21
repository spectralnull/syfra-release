import { signedPnl } from '../display'
import { classifyRoi, type ConstellationPosition, type FieldCell, type RoiState } from './constellation'

const TAU = Math.PI * 2
const LINES = 38
const SAMPLES = 97 // Four groups of 24 samples; complete, closed loops.
const SEGMENT = 24
const palette: Record<RoiState, readonly [number, number, number]> = {
  unknown: [145, 163, 177], neutral: [144, 193, 216], gain: [115, 210, 181],
  loss: [229, 137, 125], surge: [137, 223, 231], severe: [236, 105, 117],
}
const roiFormat = new Intl.NumberFormat('en-US', {
  maximumFractionDigits: 1, minimumFractionDigits: 1, signDisplay: 'exceptZero',
})

function randomSource(id: string) {
  let seed = 2166136261
  for (let i = 0; i < id.length; i++) seed = Math.imul(seed ^ id.charCodeAt(i), 16777619)
  return () => {
    seed = (seed + 0x6d2b79f5) | 0
    let n = Math.imul(seed ^ (seed >>> 15), 1 | seed)
    n = (n + Math.imul(n ^ (n >>> 7), 61 | n)) ^ n
    return ((n ^ (n >>> 14)) >>> 0) / 4294967296
  }
}

type Strand = {
  base: Float32Array
  phase: number
  opacity: number
  width: number
}
type Tracer = { strand: number; offset: number; speed: number; size: number; phase: number }

// A family of correlated, tilted loops produces a legible orbital structure
// instead of dozens of unrelated great circles. All geometry is generated
// once from the position ID; market-data refreshes never re-seed it.
function strand(rand: () => number, index: number, orientation: number): Strand {
  const phase = rand() * TAU
  const family = index % 8 === 0 ? 2 : index % 5 === 0 ? 1 : 0
  const azimuth = orientation + (family === 0 ? 0 : family === 1 ? 1.1 : -1.05) + (rand() - .5) * .68
  const inclination = (family === 0 ? .61 : family === 1 ? 1.15 : .24) + (rand() - .5) * .56
  const ca = Math.cos(azimuth), sa = Math.sin(azimuth), ci = Math.cos(inclination), si = Math.sin(inclination)
  const major = .80 + rand() * .16
  const minor = .70 + rand() * .17
  const offset = (rand() - .5) * .23
  const base = new Float32Array(SAMPLES * 3)
  for (let j = 0; j < SAMPLES; j++) {
    const t = TAU * j / (SAMPLES - 1)
    const warp = 1 + .038 * Math.sin(3 * t + phase) + .026 * Math.sin(7 * t - phase * 1.1) +
      .011 * Math.sin(17 * t + phase)
    const x = Math.cos(t) * major * warp
    const yy = Math.sin(t) * minor * warp
    const zz = offset + .085 * Math.sin(2 * t + phase) + .018 * Math.sin(5 * t - phase)
    const y = yy * ci - zz * si, z = yy * si + zz * ci
    const point = j * 3
    base[point] = x * ca + z * sa
    base[point + 1] = y
    base[point + 2] = -x * sa + z * ca
  }
  return { base, phase, opacity: .46 + rand() * .38, width: .52 + rand() * .46 }
}

type Motion = {
  red: number; green: number; blue: number
  flow: number; contraction: number; crown: number; pressure: number
}
function appearance(state: RoiState): Motion {
  const [red, green, blue] = palette[state]
  return {
    red, green, blue,
    flow: state === 'gain' || state === 'surge' ? 1 : state === 'loss' || state === 'severe' ? -1 : 0,
    contraction: state === 'severe' ? 1 : state === 'loss' ? .32 : 0,
    crown: state === 'surge' ? 1 : 0,
    pressure: state === 'severe' ? 1 : 0,
  }
}
const channels: readonly (keyof Motion)[] = ['red', 'green', 'blue', 'flow', 'contraction', 'crown', 'pressure']
const clamp = (n: number, low: number, high: number) => Math.max(low, Math.min(high, n))
const fract = (n: number) => n - Math.floor(n)

export class FilamentBody {
  position: ConstellationPosition
  private state: RoiState
  private target: Motion
  private current: Motion
  private seed: number
  private strands: Strand[]
  private tracers: Tracer[]
  private projected = new Float32Array(SAMPLES * 3)
  roiLabel = ''
  title = ''

  constructor(p: ConstellationPosition) {
    this.position = { ...p }
    this.state = classifyRoi(p.roi, 'unknown')
    this.current = appearance(this.state)
    this.target = { ...this.current }
    const rand = randomSource(p.id)
    this.seed = rand() * TAU
    const orientation = rand() * TAU
    this.strands = Array.from({ length: LINES }, (_, i) => strand(rand, i, orientation))
    this.tracers = Array.from({ length: 58 }, () => ({
      strand: Math.floor(rand() * LINES), offset: rand(), speed: .075 + rand() * .105,
      size: .72 + rand() * .92, phase: rand() * TAU,
    }))
    this.update(p)
  }

  update(p: ConstellationPosition) {
    // Snapshot scalar data: a provider may mutate and reuse an object between
    // polls. Keep a separate copy so FieldRenderer detects ROI/size changes.
    this.position = { ...p }
    const state = classifyRoi(p.roi, this.state)
    this.title = p.symbol + ' ' + p.side.toUpperCase()
    if (state !== this.state) {
      this.state = state
      this.target = appearance(state)
    }
    const roi = p.roi === null || !Number.isFinite(p.roi) ? 'ROI N/A' :
      (p.roi !== 0 && Math.abs(p.roi) < .05 ? signedPnl(p.roi) : roiFormat.format(p.roi)) + '% ROI'
    const missingValue = p.notional === null || !Number.isFinite(p.notional) ? 'USDT N/A' : null
    this.roiLabel = [p.originLabel, roi, missingValue].filter(Boolean).join(' · ')
  }

  draw(ctx: CanvasRenderingContext2D, cell: FieldCell, selected: boolean, time: number,
    yaw: number, pitch: number, mix: number, economy: boolean, pull?: { x: number; y: number }) {
    const m = this.current
    for (const k of channels) m[k] += (this.target[k] - m[k]) * mix
    const tint = `rgb(${Math.round(m.red)},${Math.round(m.green)},${Math.round(m.blue)})`
    const { x, y, radius } = cell
    ctx.globalAlpha = 1
    ctx.strokeStyle = selected ? '#829ba5' : '#3c565f'
    ctx.lineWidth = selected ? .92 : .65
    if (radius === null) {
      ctx.beginPath()
      ctx.moveTo(x - 4, y - 4); ctx.lineTo(x + 4, y + 4)
      ctx.moveTo(x + 4, y - 4); ctx.lineTo(x - 4, y + 4)
      ctx.stroke()
    } else {
      // Static contour = notional area. ROI only animates *inside* this outline.
      ctx.beginPath()
      ctx.arc(x, y, radius, 0, TAU)
      ctx.stroke()
      if (selected && radius > 5) {
        const tick = Math.min(5, cell.cellWidth * .025)
        ctx.beginPath()
        for (let k = 0; k < 4; k++) {
          const dx = Math.cos(k * TAU / 4), dy = Math.sin(k * TAU / 4)
          ctx.moveTo(x + dx * (radius + 2), y + dy * (radius + 2))
          ctx.lineTo(x + dx * (radius + 2 + tick), y + dy * (radius + 2 + tick))
        }
        ctx.stroke()
      }
      if (radius >= 2) {
        if (pull) {
          ctx.save()
          ctx.translate(x + pull.x * radius * .11, y + pull.y * radius * .11)
          ctx.transform(1, pull.y * .06, pull.x * .06, 1, 0, 0)
          ctx.translate(-x, -y)
        }
        this.drawStrands(ctx, x, y, radius, time, yaw, pitch, economy, selected, tint)
        this.drawTracers(ctx, x, y, radius, time, yaw, pitch, economy, tint)
        if (pull) ctx.restore()
        this.drawRings(ctx, x, y, radius, time, tint)
      }
      if (radius >= 8) {
        const glow = ctx.createRadialGradient(x, y, 0, x, y, radius * 1.2)
        glow.addColorStop(0, tint)
        glow.addColorStop(1, 'transparent')
        ctx.fillStyle = glow
        ctx.globalAlpha = .35
        ctx.fillRect(x - radius * 1.2, y - radius * 1.2, radius * 2.4, radius * 2.4)
      }
      ctx.fillStyle = '#e5fcff'
      ctx.globalAlpha = .92
      ctx.fillRect(x - 1, y - 1, 2, 2)
    }
    ctx.globalAlpha = 1
    if (cell.labelLines) {
      ctx.fillStyle = selected ? '#d9e3e8' : '#aebbc4'
      ctx.fillText(this.title, x, cell.labelY, cell.cellWidth - 4)
      if (cell.labelLines === 2) {
        ctx.fillStyle = tint
        ctx.fillText(this.roiLabel, x, cell.labelY + 13, cell.cellWidth - 12)
      }
    }
  }

  private drawStrands(ctx: CanvasRenderingContext2D, x: number, y: number, radius: number,
    time: number, yaw: number, pitch: number, economy: boolean, selected: boolean, tint: string) {
    // ~16s per revolution; visible without appearing frantic. Superimposed slow
    // precession and per-strand breathing remove the 'only moves on drag' look.
    const rotation = time * .39 + this.seed + yaw
    const cy = Math.cos(rotation), sy = Math.sin(rotation), cp = Math.cos(pitch), sp = Math.sin(pitch)
    const contraction = this.current.contraction
    const scale = radius * (.90 - contraction * .25 + contraction * .019 * Math.sin(time * 1.6 + this.seed))
    const stride = economy || radius < 32 ? 2 : 1
    const lineStride = radius < 11 ? 4 : economy || radius < 36 ? 2 : 1
    const points = this.projected
    ctx.strokeStyle = tint
    for (let k = 0; k < this.strands.length; k += lineStride) {
      const { base, phase, opacity, width } = this.strands[k]
      const breathing = 1 + .024 * Math.sin(time * .72 + phase)
      const strokeScale = scale * breathing
      // Calculate only sampled vertices to reduce work for small/dense bodies.
      for (let j = 0; j < SAMPLES; j += stride) {
        const i = j * 3
        const wobble = 1 + .014 * Math.sin(j * .21 + time * 1.05 + phase)
        const bx = base[i] * wobble, by = base[i + 1], bz = base[i + 2]
        const viewX = bx * cy + bz * sy, z = -bx * sy + bz * cy
        const depth = by * sp + z * cp
        const perspective = strokeScale * 6 / (6 + depth)
        points[i] = x + viewX * perspective
        points[i + 1] = y + (by * cp - z * sp) * perspective
        points[i + 2] = depth
      }
      for (let start = 0; start < SAMPLES - 1; start += SEGMENT) {
        const depth = clamp(.63 - points[(start + SEGMENT / 2) * 3 + 2] * .28, .25, .97)
        ctx.globalAlpha = opacity * depth * (selected ? 1 : .90)
        ctx.lineWidth = width * (.72 + depth * .57)
        ctx.beginPath()
        ctx.moveTo(points[start * 3], points[start * 3 + 1])
        for (let j = start + stride; j <= start + SEGMENT; j += stride)
          ctx.lineTo(points[j * 3], points[j * 3 + 1])
        ctx.stroke()
      }
    }
  }

  private drawTracers(ctx: CanvasRenderingContext2D, x: number, y: number, r: number, time: number,
    yaw: number, pitch: number, economy: boolean, tint: string) {
    const flow = this.current.flow
    const rotation = time * .39 + this.seed + yaw
    const cy = Math.cos(rotation), sy = Math.sin(rotation), cp = Math.cos(pitch), sp = Math.sin(pitch)
    const scale = r * (.9 - this.current.contraction * .25)
    ctx.fillStyle = tint
    for (let i = 0; i < this.tracers.length; i += economy ? 3 : 1) {
      const p = this.tracers[i]
      const path = this.strands[p.strand].base
      const progress = fract(p.offset + time * p.speed * (flow < 0 ? -1 : 1))
      const point = progress * (SAMPLES - 1)
      const first = Math.floor(point), next = (first + 1) % (SAMPLES - 1), blend = point - first
      const a = first * 3, b = next * 3
      const bx = path[a] + (path[b] - path[a]) * blend
      const by = path[a + 1] + (path[b + 1] - path[a + 1]) * blend
      const bz = path[a + 2] + (path[b + 2] - path[a + 2]) * blend
      const viewX = bx * cy + bz * sy, z = -bx * sy + bz * cy
      const depth = by * sp + z * cp
      const projectedScale = scale * 6 / (6 + depth)
      const px = x + viewX * projectedScale, py = y + (by * cp - z * sp) * projectedScale
      // A few bright 3D path tracers make the perpetual motion perceptible.
      ctx.globalAlpha = clamp(.26 + .36 * Math.sin(progress * Math.PI) + .16 * Math.sin(time * .9 + p.phase), .12, .86)
      ctx.fillRect(px, py, p.size, p.size)
    }
    // Separate radial flow makes ROI direction legible without changing the
    // invariant notional contour, or using speed as a financial metric.
    if (Math.abs(flow) > .02) {
      const outward = flow > 0
      const count = economy ? 8 : 18
      for (let i = 0; i < count; i++) {
        const phase = fract(i * .618034 + time * .17)
        const angle = i * 2.39996 + this.seed + time * .055
        const distance = r * (outward ? .34 + phase * .72 : 1.06 - phase * .72)
        ctx.globalAlpha = .18 + Math.sin(phase * Math.PI) * .57
        const dot = i % 4 === 0 ? 1.7 : 1.1
        ctx.fillRect(x + Math.cos(angle) * distance, y + Math.sin(angle) * distance, dot, dot)
      }
    }
  }

  private drawRings(ctx: CanvasRenderingContext2D, x: number, y: number, r: number, time: number, tint: string) {
    const { crown, pressure } = this.current
    ctx.strokeStyle = tint
    if (crown > .012) {
      ctx.lineWidth = .77
      for (let k = 0; k < 3; k++) {
        ctx.globalAlpha = crown * (.50 - k * .08)
        ctx.beginPath()
        for (let j = 0; j <= 72; j++) {
          const a = TAU * j / 72
          const ripple = (.5 + .5 * Math.sin(a * 9 + time * .85 + k * 1.4)) ** 3
          const rr = r * (1.025 + k * .05 + ripple * .11)
          const px = x + Math.cos(a) * rr, py = y + Math.sin(a) * rr
          if (j === 0) ctx.moveTo(px, py)
          else ctx.lineTo(px, py)
        }
        ctx.stroke()
      }
    }
    if (pressure > .012) {
      ctx.lineWidth = .88
      for (let k = 0; k < 2; k++) {
        const phase = fract(time * .26 + k * .5 + this.seed / TAU)
        ctx.globalAlpha = pressure * Math.sin(phase * Math.PI) * .58
        ctx.beginPath()
        ctx.arc(x, y, r * (.99 - phase * .70), 0, TAU)
        ctx.stroke()
      }
    }
    ctx.globalAlpha = 1
  }
}
