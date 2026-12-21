import { timing } from './impacts'
import type { Anchor, Color, Impact } from './WalletTransfers'

type Context = CanvasRenderingContext2D
type Bounds = { x: number; y: number; w: number; h: number }
type DrawOptions = { net?: boolean; eco?: boolean; color: Color; hit?: Impact | null; pulse?: number; now?: number; pull?: { x: number; y: number } }

export function walletCoreRadius(width: number, height: number) {
  return Math.max(2, Math.min(176, width * 0.38, height * 0.37))
}

const PI = Math.PI,
  TAU = 2 * PI,
  sin = Math.sin,
  cos = Math.cos
const cap = (v: number, a = 0, b = 1) => Math.max(a, Math.min(b, v))
const smooth = (v: number) => {
  const t = cap(v)
  return t * t * (3 - 2 * t)
}
const rgb = (c: Color, a: number) => 'rgba(' + c[0] + ',' + c[1] + ',' + c[2] + ',' + cap(a) + ')'
const white: Color = [242, 255, 255]
const mix = (a: Color, b: Color, k: number): Color => {
  const channel = (i: number) => Math.round(a[i] * (1 - k) + b[i] * k)
  return [channel(0), channel(1), channel(2)]
}
const frac = (n: number) => n - Math.floor(n)
const noise = (n: number) => frac(sin(n * 478.13 + 25.12) * 37437.36)
const sparks = Array.from({ length: 72 }, (_, i) => ({
  a: TAU * noise(i + 1),
  u: noise(240 + i),
  z: noise(500 + i),
  v: noise(880 + i),
  w: noise(144 + i),
}))
function disk(c: Context, x: number, y: number, r: number, color: string) {
  if (r <= 0) return
  c.beginPath()
  c.arc(x, y, r, 0, TAU)
  c.fillStyle = color
  c.fill()
}
function glow(c: Context, x: number, y: number, r: number, tone: Color, alpha: number) {
  if (r <= 0 || alpha <= 0) return
  const g = c.createRadialGradient(x, y, 0, x, y, r)
  g.addColorStop(0, rgb(tone, alpha))
  g.addColorStop(0.15, rgb(tone, alpha * 0.63))
  g.addColorStop(0.48, rgb(tone, alpha * 0.19))
  g.addColorStop(1, rgb(tone, 0))
  c.fillStyle = g
  c.fillRect(x - r, y - r, r * 2, r * 2)
}
function ring(
  c: Context,
  x: number,
  y: number,
  r: number,
  color: Color,
  alpha: number,
  lw = 1,
  start = 0,
  end = TAU,
) {
  if (r <= 0 || alpha <= 0) return
  c.beginPath()
  c.arc(x, y, r, start, end)
  c.strokeStyle = rgb(color, alpha)
  c.lineWidth = lw
  c.stroke()
}
function light(c: Context, x: number, y: number, r: number, color: Color, power: number) {
  c.save()
  c.translate(x, y)
  c.scale(1, 0.042)
  glow(c, 0, 0, r, color, power)
  c.restore()
  c.save()
  c.translate(x, y)
  c.scale(0.042, 1)
  glow(c, 0, 0, r * 0.38, white, power * 0.5)
  c.restore()
}
// Precompute projected wire paths once instead of recomputing each vertex every frame.
const wireCache = new Map<number, { path: Path2D; p: number }[]>()
function wires(isNet: boolean, eco: boolean) {
  const key = (isNet ? 2 : 0) + (eco ? 1 : 0)
  const cached = wireCache.get(key)
  if (cached) return cached
  const n = isNet ? (eco ? 14 : 23) : eco ? 7 : 12,
    m = eco ? 46 : 72,
    items = []
  for (let i = 0; i < n; i++) {
    const path = new Path2D(),
      p = (i / n) * TAU
    const rx = 0.84 + 0.1 * cos(p * 3),
      ry = (isNet ? 0.38 : 0.27) + 0.16 * sin(p * 2 + 0.1)
    for (let j = 0; j <= m; j++) {
      const a = (j / m) * TAU,
        drift = (isNet ? 0.048 : 0.08) * sin(a * 3 - p * 2) + 0.017 * sin(a * 8 + p * 4)
      const x = rx * cos(a) + drift * cos(a * 2 + p) - 0.06 * sin(p)
      const y = ry * sin(a) + drift * sin(a * 2 + p) + 0.15 * cos(p + a * 2)
      if (!j) path.moveTo(x, y)
      else path.lineTo(x, y)
    }
    path.closePath()
    items.push({ path, p })
  }
  wireCache.set(key, items)
  return items
}
// Rectangular clip is local to Wallet. All other panes retain their normal contrast.
export function paintWave(c: Context, box: Bounds, net: Anchor, hit: Impact | null, t: number, eco = false) {
  if (!hit) return
  const a = cap((t - hit.arrive) / timing.hit),
    x = net.x,
    y = net.y,
    C = hit.color
  if (a >= 1) return
  const d = Math.hypot(Math.max(x - box.x, box.x + box.w - x), Math.max(y - box.y, box.y + box.h - y))
  const fade = (hit.power ?? 1) * (1 - smooth((a - 0.11) / 0.89)),
    r = d * (0.035 + 1.4 * (1 - Math.pow(1 - cap(a * 1.35), 2)))
  c.save()
  c.beginPath()
  c.rect(box.x, box.y, box.w, box.h)
  c.clip()
  const wave = c.createRadialGradient(x, y, 0, x, y, Math.max(r, 1))
  wave.addColorStop(0, rgb(C, 0.47 * fade))
  wave.addColorStop(0.26, rgb(C, 0.22 * fade))
  wave.addColorStop(0.66, rgb(C, 0.13 * fade))
  wave.addColorStop(0.84, rgb(C, 0.19 * fade))
  wave.addColorStop(0.91, rgb(C, 0.26 * fade))
  wave.addColorStop(1, rgb(C, 0))
  c.fillStyle = wave
  c.fillRect(box.x, box.y, box.w, box.h)
  ring(c, x, y, r * 0.91, C, 0.48 * fade, 1.45)
  if (!eco) ring(c, x, y, r * 0.82, C, 0.13 * fade, 0.8)
  c.strokeStyle = rgb(C, 0.82 * fade * smooth(a * 8))
  c.lineWidth = 2
  c.strokeRect(box.x + 1, box.y + 1, box.w - 2, box.h - 2)
  c.restore()
}
export function drawNucleus(c: Context, node: Anchor, t: number, opts: DrawOptions) {
  const { x, y } = node,
    net = !!opts.net,
    eco = !!opts.eco
  let C = opts.color,
    r = node.r
  const moving = t * 0.001,
    s = opts.pulse ?? 0.5
  let force = 0
  if (opts.hit) {
    const a = cap(((opts.now ?? t) - opts.hit.arrive) / timing.hit)
    force = (opts.hit.power ?? 1) * (1 - smooth((a - 0.25) / 0.75))
    const sign = Math.sign(opts.hit.pnl ?? 0)
    r *= 1 + sign * (opts.hit.power ?? 1) * (0.29 * sin(PI * cap(a / 0.44)) - 0.068 * sin(PI * cap((a - 0.44) / 0.38)))
    C = mix(C, opts.hit.color, force)
  }
  const phase = moving * (0.52 + s * 0.56)
  const breath = sin(phase * (net ? 2.35 : 3.45))
  r *= 1 + (net ? 0.015 : 0.012 + 0.03 * s) * breath
  c.save()
  c.translate(x, y)
  c.globalCompositeOperation = 'lighter'
  glow(c, 0, 0, r * 1.42, C, (net ? 0.13 : 0.096) + 0.035 * breath + force * 0.14)
  if (net) {
    const outer = node.r * 1.14,
      n = 60
    ring(c, 0, 0, outer, C, 0.23, 0.7)
    c.lineWidth = 0.85
    c.strokeStyle = rgb(C, 0.4)
    c.beginPath()
    for (let i = 0; i < n; i++) {
      const a = (TAU * i) / n,
        k = i % 5 === 0 ? 4 : 1.3,
        co = cos(a),
        si = sin(a)
      c.moveTo(co * (outer + 1), si * (outer + 1))
      c.lineTo(co * (outer + k), si * (outer + k))
    }
    c.stroke()
    ring(c, 0, 0, outer, C, 0.75, 1.2, phase * 0.82, phase * 0.82 + 0.58)
    ring(c, 0, 0, outer, C, 0.6, 1.2, phase * 0.82 + PI, phase * 0.82 + PI + 0.39)
  } else ring(c, 0, 0, node.r * 1.14, C, 0.21, 0.65)
  c.save()
  c.scale(r, r)
  if (opts.pull) c.translate(opts.pull.x * .09, opts.pull.y * .09)
  const items = wires(net, eco)
  for (let i = 0; i < items.length; i++) {
    const w = items[i],
      p = w.p
    const theta = p + 0.16 * sin(p * 3 + phase * 0.64) + (i % 2 === 0 ? phase * 0.44 : -phase * 0.26)
    c.save()
    c.rotate(theta)
    c.scale(0.99, 0.84 + 0.26 * cos(p + phase))
    c.lineWidth = (net ? 0.78 : 0.73) / r
    c.strokeStyle = rgb(C, (0.27 + 0.09 * sin(phase + p * 3) + force * 0.07) * (eco ? 1.26 : 1))
    c.stroke(w.path)
    c.restore()
  }
  c.restore()
  const count = net ? (eco ? 26 : 66) : eco ? 9 : 21
  for (let i = 0; i < count; i++) {
    const z = sparks[i],
      v = z.a + phase * (0.12 + z.v * 0.37),
      q = r * (0.26 + 0.79 * z.u)
    disk(
      c,
      cos(v) * q,
      sin(v) * q * (0.8 + z.v * 0.25),
      z.w * 0.7 + 0.25,
      rgb(C, 0.33 + 0.28 * sin(3 * v + phase) + 0.23 * z.u),
    )
  }
  const core = (net ? 5.0 : 2.8) + force * 2 + 0.38 * breath
  glow(c, 0, 0, core * 5, C, 0.7)
  glow(c, 0, 0, core * 2.4, white, 0.35)
  light(c, 0, 0, core * 5, C, 0.65)
  disk(c, 0, 0, core * 0.61, rgb(white, 0.96))
  ring(c, 0, 0, core * 1.52, C, 0.78, 0.75)
  c.restore()
}
function curve(p: Anchor, q: Anchor) {
  const dx = q.x - p.x,
    dy = q.y - p.y
  // A smooth bend toward either rim avoids flipping mid-flight when a pane resizes.
  const radius = q.r || 52
  const side = cap((-dy / radius - 1.44) * 4, -1, 1)
  const arc = cap(Math.hypot(dx, dy) * 0.143, 19, radius * 1.86) * side
  return [
    p.x,
    p.y,
    p.x + dx * 0.34 + dy * 0.07,
    p.y + dy * 0.12 + arc * 0.26,
    q.x - dx * 0.29,
    q.y + arc * 0.83,
    q.x,
    q.y,
  ]
}
function point(arr: number[], k: number, a: number) {
  const z = 1 - a
  return z * z * z * arr[k] + 3 * z * z * a * arr[2 + k] + 3 * z * a * a * arr[4 + k] + a * a * a * arr[6 + k]
}
export function drawFlight(c: Context, e: Impact, net: Anchor, t: number, eco = false) {
  if (!e.from || t >= e.arrive + 195) return
  const p = e.from,
    C = e.color,
    dt = t - e.start
  if (dt < timing.gather) {
    const z = smooth(dt / timing.gather)
    drawNucleus(c, { x: p.x, y: p.y, r: p.r * (1 - z * 0.84) }, t, { color: C, eco, pulse: 1 })
    ring(c, p.x, p.y, p.r * (1.22 - z * 0.92), C, 0.33 + 0.55 * z, 1.2)
    glow(c, p.x, p.y, 37, C, z * 0.57)
    return
  }
  const u = (dt - timing.gather) / timing.flight,
    z = cap(u),
    fade = 1 - smooth((u - 1) / 0.25)
  const v = cap(0.12 * z + 0.88 * Math.pow(z, 1.52)),
    rv = cap((u - 1) * 4)
  const path = curve(p, net)
  const hx = point(path, 0, v),
    hy = point(path, 1, v)
  const angle = Math.atan2(hy - point(path, 1, v - 0.007), hx - point(path, 0, v - 0.007))
  const trail = Math.min(v, 0.32 + 0.26 * v) * (1 - 0.97 * rv)
  c.save()
  c.globalCompositeOperation = 'lighter'
  // Fast layered Bézier wake, tapered into multiple individually curved threads.
  const tx = point(path, 0, v - trail),
    ty = point(path, 1, v - trail)
  const grad = c.createLinearGradient(tx, ty, hx, hy)
  grad.addColorStop(0, rgb(C, 0))
  grad.addColorStop(0.57, rgb(C, 0.28))
  grad.addColorStop(0.88, rgb(C, 0.65))
  grad.addColorStop(1, rgb(white, 0.95))
  const n = eco ? 16 : 27,
    m = eco ? 5 : 10
  const px: number[] = [],
    py: number[] = []
  for (let j = 0; j <= n; j++) {
    const a = v - trail * (1 - j / n)
    px.push(point(path, 0, a))
    py.push(point(path, 1, a))
  }
  c.strokeStyle = grad
  c.lineCap = 'round'
  for (let k = -3; k < m; k++) {
    c.globalAlpha = fade * (k < 0 ? [0.051, 0.09, 0.22][k + 3] : k === 0 ? 0.98 : 0.5)
    c.lineWidth = k < 0 ? [22, 12, 6][k + 3] : k === 0 ? 2.15 : 0.65 + ((0.31 * k) % 1)
    c.beginPath()
    for (let j = 0; j <= n; j++) {
      const f = j / n,
        lat = k <= 0 ? 0 : sin(4.14 * k + f * 7.7 + t * 0.006) * (1 - f) * 17 * (0.38 + k / m)
      const x = px[j] - sin(angle) * lat,
        y = py[j] + cos(angle) * lat
      if (!j) c.moveTo(x, y)
      else c.lineTo(x, y)
    }
    c.stroke()
  }
  c.globalAlpha = fade
  for (let i = 0; i < (eco ? 12 : 31); i++) {
    const sp = sparks[i],
      f = frac(sp.u * 3.7 + t * 0.0013),
      a = v - f * trail
    const lat = (sp.v - 0.5) * 65 * f
    const x = point(path, 0, a) - sin(angle) * lat,
      y = point(path, 1, a) + cos(angle) * lat
    c.strokeStyle = rgb(C, (1 - f) * sp.z * 0.96)
    c.lineWidth = 0.55 + sp.w * 1.2
    c.beginPath()
    c.moveTo(x, y)
    c.lineTo(x - cos(angle) * sp.z * 9, y - sin(angle) * sp.z * 9)
    c.stroke()
  }
  if (u < 1) {
    const r = cap(p.r * 0.17, 4, 7.5)
    glow(c, hx, hy, r * 7.8, C, 0.57)
    glow(c, hx, hy, r * 3.1, C, 0.97)
    light(c, hx, hy, r * 8.2, white, 0.77)
    c.translate(hx, hy)
    c.rotate(angle)
    c.scale(1.65, 1)
    disk(c, -1, 0, r * 0.81, rgb(white, 0.97))
    ring(c, 0, 0, r * 1.28, C, 0.82, 1.1, -1.84, 1.84)
  }
  c.restore()
}
export function drawImpact(c: Context, e: Impact, box: Bounds, net: Anchor, t: number, eco = false) {
  const a = (t - e.arrive) / timing.hit
  if (a < 0 || a >= 1) return
  const C = e.color,
    k = 1 - smooth((a - 0.1) / 0.9)
  c.save()
  c.beginPath()
  c.rect(box.x, box.y, box.w, box.h)
  c.clip()
  c.translate(net.x, net.y)
  c.globalCompositeOperation = 'lighter'
  c.globalAlpha = e.power ?? 1
  const star = Math.pow(1 - cap(a / 0.48), 2)
  glow(c, 0, 0, net.r * 1.85, C, star * 0.82)
  glow(c, 0, 0, net.r * 0.78, white, star * 0.78)
  light(c, 0, 0, net.r * 3.6, white, star * 0.92)
  const shock = 1 - Math.pow(1 - cap(a / 0.7), 3)
  ring(c, 0, 0, net.r * (0.11 + 1.84 * shock), C, 0.68 * (1 - shock), 1.45)
  ring(c, 0, 0, net.r * (0.08 + 1.65 * shock), C, 0.4 * (1 - shock), 0.74)
  if ((e.pnl ?? 0) < 0) ring(c, 0, 0, net.r * 1.75 * (1 - cap(a / 0.42)), C, 0.7 * (1 - cap(a / 0.42)), 1.3)
  const m = Math.ceil((eco ? 24 : 64) * (e.power ?? 1))
  for (let i = 0; i < m; i++) {
    const sp = sparks[i],
      s = cap((a - sp.u * 0.08) / (0.39 + 0.56 * sp.v))
    if (s === 0 || s === 1) continue
    const angle = sp.a + sp.z * 0.2 * s,
      dx = cos(angle),
      dy = sin(angle)
    const h = net.r * (0.1 + (0.74 + sp.w * 1.52) * (1 - Math.pow(1 - s, 2.7)))
    const len = 1 + (1 - s) * (4 + sp.z * 15),
      x = dx * h,
      y = dy * h + 14 * s * s
    c.strokeStyle = rgb(i % 6 === 0 ? white : C, k * (1 - s) * 0.73)
    c.lineWidth = 0.56 + sp.z * 1.14
    c.beginPath()
    c.moveTo(x - dx * len, y - dy * len)
    c.lineTo(x, y)
    c.stroke()
    if (i % 3 === 0) disk(c, x, y, 0.6 + sp.z, rgb(white, k * (1 - s)))
  }
  c.restore()
}
