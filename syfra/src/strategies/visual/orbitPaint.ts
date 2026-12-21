import {
  projectOrbit,
  drawOrbit,
  projectNode,
  type OrbitState,
  type OrbitModel,
  type OrbitProjection,
  type StrategyNode,
} from './orbitModel'
type Context = CanvasRenderingContext2D
type MaybeNode = StrategyNode | undefined
const circle = Math.PI * 2
const clamp = (x: number, a = 0, b = 1) => Math.max(a, Math.min(b, x))
const ease = (x: number) => x * x * (3 - 2 * x)
// The bead is tangent to its strand. No rings or orthogonal marks.
const masks = new Map<boolean, CanvasGradient>()
function softGlow(c: Context, muted = false) {
  if (masks.has(muted)) return masks.get(muted)!
  const g = c.createRadialGradient(0, 0, 0, 0, 0, 1)
  const hue = muted ? '162,171,179' : '128,225,245'
  for (const [f, a] of [
    [0, 1],
    [0.085, 0.8],
    [0.19, 0.36],
    [0.36, 0.155],
    [0.68, 0.038],
    [1, 0],
  ])
    g.addColorStop(f, 'rgba(' + hue + ',' + a + ')')
  masks.set(muted, g)
  return g
}
function tangent(p: StrategyNode, v: OrbitProjection) {
  const path = p.path,
    a = Math.max(0, p.k - 15),
    b = Math.min(path.length - 5, p.k + 15)
  const x = path[b] - path[a],
    y = path[b + 1] - path[a + 1]
  const z =
    path[b + 2] - path[a + 2] + (path[b + 3] - path[a + 3]) * v.waveA + (path[b + 4] - path[a + 4]) * v.waveB
  return Math.atan2(v.yx * x + v.yy * y + v.yz * z, v.xx * x + v.xy * y + v.xz * z)
}
function paintGlyph(c: Context, p: StrategyNode, v: OrbitProjection, r: number, focus: number, eco: boolean) {
  const muted = p.weight == null,
    k = p.strength,
    orientation = tangent(p, v)
  c.save()
  c.translate(p.x, p.y)
  c.rotate(orientation)
  const glow = softGlow(c, muted)
  const alpha = c.globalAlpha
  c.save()
  c.scale(r * (6.5 + focus * 6.4), r * (4.4 + focus * 3.6))
  c.fillStyle = glow
  c.globalAlpha = alpha * (0.53 + 0.39 * k + focus * 0.08)
  c.fillRect(-1, -1, 2, 2)
  c.restore()
  if (!eco || focus) {
    c.save()
    c.scale(r * (8.8 + focus * 10), r * 0.86)
    c.fillStyle = glow
    c.globalAlpha = alpha * 0.89
    c.fillRect(-1, -1, 2, 2)
    c.restore()
  }
  c.globalAlpha = alpha
  c.beginPath()
  c.ellipse(0, 0, r * (1.08 + 0.22 * focus), r * 0.85, 0, 0, circle)
  c.fillStyle = muted ? '#adb8c1' : k > 0.29 ? '#efffff' : '#b6e8f2'
  c.fill()
  c.restore()
}
// Batch dense populations by luminance. Preserve all point locations and IDs.
type Groups = StrategyNode[][]
const colors = ['#8696a2', '#6d9aab', '#8ab6c2', '#9ec6cf', '#a6dce9', '#c4edf4', '#d4fcff', '#f1ffff']
function fieldDots(
  c: Context,
  groups: Groups,
  nodes: StrategyNode[],
  selected: MaybeNode,
  hovered: MaybeNode,
  tint: number,
  size: number,
  zoom: number,
  v: OrbitProjection,
) {
  for (const g of groups) g.length = 0
  for (const p of nodes) {
    if (p === selected || p === hovered) continue
    const band = p.weight == null ? 0 : 1 + Math.round(p.strength * 6)
    groups[band].push(p)
  }
  c.save()
  const alpha = tint * (1 - 0.78 * zoom)
  for (let b = 0; b < 8; b++) {
    const group = groups[b]
    if (!group.length) continue
    const r = Math.max(0.83, size * (1.18 + 0.43 * b) * (1 + zoom * 0.47))
    c.fillStyle = colors[b]
    c.globalAlpha = alpha * (0.6 + 0.05 * b)
    c.beginPath()
    for (const p of group) {
      const angle = tangent(p, v)
      c.moveTo(p.x + Math.cos(angle) * r * 1.16, p.y + Math.sin(angle) * r * 1.16)
      c.ellipse(p.x, p.y, r * 1.16, r * 0.85, angle, 0, circle)
    }
    c.fill()
    if (b >= 4) {
      c.globalAlpha = alpha * 0.1
      c.beginPath()
      for (const p of group) {
        c.moveTo(p.x + r * 2.3, p.y)
        c.arc(p.x, p.y, r * 2.3, 0, circle)
      }
      c.fill()
    }
  }
  c.restore()
}
function showStrand(c: Context, p: StrategyNode, v: OrbitProjection, alpha: number, zoom: number, t: number) {
  const d = p.path
  c.save()
  c.globalAlpha = alpha
  c.beginPath()
  for (let i = 0; i < d.length; i += 5) {
    const x = d[i],
      y = d[i + 1],
      z = d[i + 2] + d[i + 3] * v.waveA + d[i + 4] * v.waveB
    const X = v.cx + v.xx * x + v.xy * y + v.xz * z,
      Y = v.cy + v.yx * x + v.yy * y + v.yz * z
    if (!i) c.moveTo(X, Y)
    else c.lineTo(X, Y)
  }
  c.lineWidth = 5
  c.strokeStyle = '#53ddff20'
  c.stroke()
  c.lineWidth = 1.1
  c.strokeStyle = '#97d8e0'
  c.stroke()
  if (zoom > 0) {
    // Light stays on the geometry, including while dragging.
    const r = zoom * (100 + 21 * Math.sin(t * 0.0037))
    const light = c.createRadialGradient(p.x, p.y, 0, p.x, p.y, r)
    light.addColorStop(0, '#eeffff')
    light.addColorStop(0.3, '#b8f6ffcb')
    light.addColorStop(0.66, '#81eeff5f')
    light.addColorStop(1, '#87edf100')
    c.strokeStyle = light
    c.lineWidth = 1.9
    c.stroke()
    c.globalAlpha = alpha * 0.14
    c.lineWidth = 6
    c.stroke()
  }
  c.restore()
}
export class OrbitRenderer {
  private cam = { scale: 1, x: 0, y: 0, zoom: 0 }
  private transition: (typeof this.cam & { at: number }) | null = null
  private groups: Groups = Array.from({ length: 8 }, () => [])
  private canvasEco?: boolean
  w = 0
  h = 0
  v: OrbitProjection | null = null
  hudMix = 1
  get moving() {
    return this.transition !== null
  }
  constructor(
    private c: Context,
    private model: OrbitModel,
  ) {}
  resize(w: number, h: number) {
    this.w = w
    this.h = h
    this.canvasEco = undefined
  }
  private resizeCanvas(eco: boolean) {
    const { w, h } = this
    const canvas = this.c.canvas
    const dpr = Math.min(
      eco ? 1 : 1.5,
      window.devicePixelRatio || 1,
      Math.sqrt((eco ? 800000 : 1560000) / Math.max(w * h, 1)),
    )
    const nw = Math.max(1, Math.round(w * dpr)),
      nh = Math.max(1, Math.round(h * dpr))
    if (canvas.width !== nw || canvas.height !== nh) {
      canvas.width = nw
      canvas.height = nh
    }
    this.c.setTransform(nw / w, 0, 0, nh / h, 0, 0)
    this.canvasEco = eco
  }
  changeFocus(t: number, off: boolean) {
    this.transition = off ? null : { ...this.cam, at: t }
  }
  paint(
    o: OrbitState,
    nodes: StrategyNode[],
    selected: MaybeNode,
    hovered: MaybeNode,
    focus: MaybeNode,
    t: number,
    eco: boolean,
    narrow: boolean,
  ) {
    const w = this.w,
      h = this.h,
      c = this.c
    if (!w || !h) return
    // Assigning bitmap dimensions clears the canvas. Keep the previous frame
    // until its replacement is painted, including when quality changes.
    if (this.canvasEco !== eco) this.resizeCanvas(eco)
    const view = { width: w, height: h, time: o.time, yaw: o.yaw, tilt: o.tilt }
    const v = projectOrbit(this.model, view)
    const cam = this.cam
    let zoom = focus ? 1 : 0,
      z = focus ? 2.04 : 1,
      dx = 0,
      dy = 0
    if (focus) {
      projectNode(focus, v)
      dx = (narrow ? 0.5 : 0.29) - (focus.x * z) / w
      dy = (narrow ? 0.285 : 0.5) - (focus.y * z) / h
    }
    this.hudMix = 1
    const from = this.transition
    if (from) {
      const a = clamp((t - from.at) / 630),
        k = ease(a)
      if (focus && !from.zoom) this.hudMix = ease(clamp((a - 0.26) / 0.68))
      z = from.scale + (z - from.scale) * k
      dx = from.x + (dx - from.x) * k
      dy = from.y + (dy - from.y) * k
      zoom = from.zoom + (zoom - from.zoom) * k
      if (a >= 1) this.transition = null
    }
    cam.x = dx
    cam.y = dy
    cam.scale = z
    cam.zoom = zoom
    v.cx = v.cx * z + dx * w
    v.cy = v.cy * z + dy * h
    v.xx *= z
    v.xy *= z
    v.xz *= z
    v.yx *= z
    v.yy *= z
    v.yz *= z
    const tint = o.warmth + Math.max(0, o.warmth) * 0.095 * Math.sin(t * 0.0042)
    const visibility = o.reveal
    this.v = drawOrbit(c, this.model, view, tint, {
      projection: v,
      dust: visibility > 0.97 ? 0 : 0.82 * (1 - visibility),
      opacity: (1 - 0.32 * visibility) * (1 - 0.35 * zoom),
      eco,
    })
    if (!visibility || !nodes.length) return
    const n = nodes.length
    const density = clamp(Math.pow(55 / Math.max(1, n), 0.31), 0.46, 1)
    const baseSize = clamp(w / 818, 0.81, 1.14) * density
    c.save()
    const dense = n > 92 || (eco && n > 45)
    const lit = focus || hovered || selected
    if (lit) {
      projectNode(lit, v)
      showStrand(c, lit, v, visibility * (focus ? 0.72 : hovered ? 0.52 : 0.27), focus ? zoom : 0, t)
    }
    const paintNode = (p: StrategyNode, key: boolean) => {
      if (!p || p.x < -35 || p.x > w + 35 || p.y < -35 || p.y > h + 35) return
      const a = 0.7 + 0.27 * p.strength
      const normal = clamp(a + 0.12 * p.z, 0.43, 1)
      c.globalAlpha = visibility * (key ? 1 : normal * (1 - 0.76 * zoom))
      const hot = p === focus ? zoom : 0
      const radius = (1.35 + 2.45 * p.strength) * (key ? 1.13 + hot * 0.5 : baseSize * (1 + 0.34 * zoom))
      paintGlyph(c, p, v, radius, hot, eco)
    }
    for (let i = 0; i < nodes.length; i++) {
      const p = nodes[i]

      projectNode(p, v)
      if (!dense && p !== selected && p !== hovered) paintNode(p, false)
    }
    if (dense) fieldDots(c, this.groups, nodes, selected, hovered, visibility, baseSize, zoom, v)
    if (selected) {
      paintNode(selected, true)
      c.globalAlpha = visibility
      if (focus && zoom > 0.72 && !narrow) {
        const x = selected.x,
          y = selected.y,
          to = w * 0.65
        c.globalAlpha = clamp((zoom - 0.72) / 0.28) * this.hudMix
        const grad = c.createLinearGradient(x, y, to, y)
        grad.addColorStop(0, '#aeecffdb')
        grad.addColorStop(0.42, '#82d1de86')
        grad.addColorStop(1, '#80e0e200')
        c.strokeStyle = grad
        c.lineWidth = 0.89
        c.beginPath()
        c.moveTo(x, y)
        c.bezierCurveTo(x + w * 0.12, y - 6, to - w * 0.15, y - 40, to, y - 24)
        c.stroke()
      }
      if (!focus && zoom < 0.05 && (!hovered || hovered === selected)) {
        c.font = 'bold 11px "Liberation Mono",monospace'
        const label = selected.symbol
        const x = clamp(selected.x, 50, w - 50),
          y = selected.y > h * 0.78 ? selected.y - 14 : selected.y + 21
        const tw = c.measureText(label).width
        c.fillStyle = '#0a151be8'
        c.fillRect(x - tw / 2 - 5, y - 11, tw + 10, 16)
        c.fillStyle = '#bcf6ff'
        c.textAlign = 'center'
        c.fillText(label, x, y)
      }
    }
    if (hovered && selected !== hovered) {
      paintNode(hovered, true)
    }
    c.restore()
  }
}
