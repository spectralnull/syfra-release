import { seededRandom } from './orbitModel'
// CSS pixels, monotonic milliseconds. Only visible approvals use a slot.
export const pulseTime = Object.freeze({ charge: 110, travel: 210, discharge: 375, afterglow: 880, spacing: 170 })
const clamp01 = (x: number) => Math.max(0, Math.min(1, x))
const round = (x: number) => Math.round(x * 10) / 10
export const hitAt = pulseTime.charge + pulseTime.travel
export const duration = hitAt + pulseTime.afterglow

// Fixed seed per approval. Subdivide the channel once so it never strobes.
export function makeDischarge(id: string, length: number, slope: number, eco = false) {
  const random = seededRandom(id + ' / filament'),
    cols = eco ? 32 : 64
  const extent = Math.min(45, length * 0.155),
    drift = extent * (random() * 0.48 + 0.22) * slope
  const ys = new Float32Array(cols + 1)
  for (let span = cols; span >= 2; span /= 2) {
    for (let i = 0; i < cols; i += span) {
      const a = i + span * 0.5
      ys[a] = (ys[i] + ys[i + span]) * 0.5 + (random() - 0.5) * extent * 1.38 * Math.pow(span / cols, 0.75)
    }
  }
  const points = []
  for (let i = 0; i <= cols; i++) {
    const x = i / cols
    // Two short bends articulate the channel. No random per-frame jitter.
    const first = Math.max(0, 1 - Math.abs(x - 0.3125) / 0.092)
    const second = Math.max(0, 1 - Math.abs(x - 0.5625) / 0.12)
    const jolt = Math.max(0, 1 - Math.abs(x - 0.5) / 0.064)
    const bend = (first * 0.36 - second * 0.32 + jolt * 0.18) * slope
    points.push([
      x * length - (first + second) * extent * 0.32,
      ys[i] + extent * bend + drift * Math.sin(Math.PI * x),
    ])
  }
  const limbs = []
  if (!eco) {
    for (const u of [0.14, 0.33, 0.53, 0.69, 0.82]) {
      const k = Math.floor((u + random() * 0.07) * cols),
        d = (random() - 0.5) * 0.15
      const side = random() < 0.5 ? -1 : 1
      const x = points[k][0],
        y = points[k][1]
      const r = Math.min(length * (0.095 + random() * 0.155), 57, length * (1 - k / cols) * 0.89)
      let path = 'M' + round(x) + ' ' + round(y)
      for (let n = 1; n <= 7; n++) {
        const q = n / 7,
          px = x + q * r * (0.72 + random() * 0.24),
          py = y + side * r * (0.51 * q + d + (random() - 0.5) * 0.17)
        path += 'L' + round(px) + ' ' + round(py)
        if (n === 3 && random() < 0.5) {
          path +=
            'l' +
            round(r * 0.12) +
            ' ' +
            round(-side * 3) +
            ' ' +
            round(r * 0.29) +
            ' ' +
            round(-side * 6) +
            'M' +
            round(px) +
            ' ' +
            round(py)
        }
      }
      limbs.push({ u: k / cols, path })
    }
  }
  return { length, points, limbs, cols }
}
function channel(bolt: ReturnType<typeof makeDischarge>, u: number) {
  const segment = bolt.cols * u,
    index = Math.floor(segment)
  let text = 'M0 0'
  for (let k = 1; k <= index; k++) {
    const q = bolt.points[k]
    text += 'L' + round(q[0]) + ' ' + round(q[1])
  }
  if (index < bolt.cols) {
    const p = bolt.points[index],
      q = bolt.points[index + 1]
    text +=
      'L' + round(p[0] + (q[0] - p[0]) * (segment - index)) + ' ' + round(p[1] + (q[1] - p[1]) * (segment - index))
  }
  return text
}

export function envelope(ms: number) {
  const u = clamp01((ms - pulseTime.charge) / pulseTime.travel)
  const age = ms - hitAt
  const fade = 1 - clamp01((age - 65) / (pulseTime.discharge - 65))
  const left = 1 - clamp01(age / pulseTime.afterglow)
  const land = age >= 0 ? left * left : 0
  const alpha = fade * (0.68 + 0.32 * fade) * (0.84 + 0.16 * u)
  const fill = clamp01(age / 310)
  return {
    advance: u * (0.83 + 0.17 * u),
    alpha,
    land,
    charge: clamp01(ms / pulseTime.charge) * alpha * 0.86,
    contact: fade * clamp01((u - 0.88) * 8.34) * 0.84,
    fill: 1 - (1 - fill) ** 2,
  }
}

export function drawDischarge(
  group: SVGGElement,
  bolt: ReturnType<typeof makeDischarge>,
  from: { x: number; y: number },
  to: { x: number; y: number },
  ms: number,
  previous: number,
) {
  const { advance, alpha, charge, contact } = envelope(ms)
  const dx = to.x - from.x,
    dy = to.y - from.y
  const [start, ray, end] = group.children
  group.setAttribute('visibility', 'visible')
  start.setAttribute('transform', 'translate(' + round(from.x) + ' ' + round(from.y) + ')')
  start.setAttribute('opacity', String(charge))
  ray.setAttribute(
    'transform',
    'translate(' +
      round(from.x) +
      ' ' +
      round(from.y) +
      ') rotate(' +
      round((Math.atan2(dy, dx) * 180) / Math.PI) +
      ') scale(' +
      Math.hypot(dx, dy) / bolt.length +
      ' 1)',
  )
  ray.setAttribute('opacity', String(advance ? alpha : 0))
  if (advance !== previous) {
    const path = channel(bolt, advance)
    for (const line of ray.children) if (line !== ray.lastElementChild) line.setAttribute('d', path)
    ray.lastElementChild!.setAttribute(
      'd',
      bolt.limbs
        .filter((b) => advance > b.u + 0.06)
        .map((b) => b.path)
        .join(' '),
    )
  }
  end.setAttribute('transform', 'translate(' + round(to.x) + ' ' + round(to.y) + ')')
  end.setAttribute('opacity', String(contact))
  return advance
}
