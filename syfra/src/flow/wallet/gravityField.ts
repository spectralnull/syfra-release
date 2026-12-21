import { absorbMs, dwellMs, type NetClose } from '../netClose'
import { drawFilament, filament, type Bounds } from './magneticField'
import type { Anchor } from './WalletTransfers'

export function attraction(point: Anchor, net: Anchor) {
  const dx = point.x - net.x, dy = point.y - net.y
  const d = Math.hypot(dx, dy)
  const scale = Math.max(0, 1 - d / (3 * net.r + point.r)) / Math.max(d, net.r * .4, 1)
  return { x: dx * scale, y: dy * scale }
}

/** CSS coordinates on the existing transparent workspace layer. Never decides admission. */
export function drawGravity(ctx: CanvasRenderingContext2D, gravity: NetClose, net: Anchor,
  now: number, elapsed: number, phase: number, eco: boolean, still: boolean,
  labels: readonly Bounds[], textRegions: readonly Bounds[]) {
  const f = gravity.flight
  if (!f) return
  const { point, anchor, intent: { row } } = f
  const pull = attraction(point, net)
  const age = Math.max(0, now - f.since)
  if (f.phase === 'return' || f.phase === 'absorb') {
    const absorbing = f.phase === 'absorb'
    const to = absorbing ? net : f.home()
    const u = age / (absorbing ? absorbMs : 290)
    if (still || !to || u >= 1) return gravity.finish()
    const t = u * u * (3 - 2 * u)
    point.x = f.start.x + (to.x - f.start.x) * t
    point.y = f.start.y + (to.y - f.start.y) * t
    if (absorbing) point.r = Math.max(.2, anchor.r * (1 - t))
  } else {
    const orbit = f.phase === 'closing' || f.phase === 'review'
    // Keep the orbit on the constellation side of the NET, clear of the equity readout.
    const angle = Math.PI + (still ? 0 : .38 * Math.sin(phase * .0012))
    const grip = f.entered === null ? 1 : 0
    const x = orbit ? net.x + (net.r + point.r * .82) * Math.cos(angle) :
      f.pointer.x + f.offset.x * grip - pull.x * net.r * .12
    const y = orbit ? net.y + (net.r + point.r * .82) * Math.sin(angle) :
      f.pointer.y + f.offset.y * grip - pull.y * net.r * .12
    const mix = still ? 1 : 1 - Math.exp(-Math.max(1, elapsed) / (orbit ? 80 : 27))
    point.x += (x - point.x) * mix
    point.y += (y - point.y) * mix
  }
  ctx.save()
  drawFilament(ctx, filament({ ...net, radius: net.r }, { ...point, radius: point.r, id: row.id,
    origin: row.origin, unrealizedPnl: f.unrealizedPnl() }), phase / 1000, 1, 1)
  ctx.restore()
  for (const r of labels) ctx.clearRect(r.left, r.top, r.right - r.left, r.bottom - r.top)
  f.draw(ctx, point, { x: -pull.x, y: -pull.y }, eco, textRegions)
  if (f.phase === 'absorb' || (f.phase === 'return' && !f.rejected)) return
  const center = f.rejected ? point : net
  const progress = f.entered === null ? 0 : Math.min(1, (now - f.entered) / dwellMs)
  ctx.save()
  ctx.lineWidth = 1.5
  ctx.strokeStyle = f.rejected ? '#ffb560' : f.phase === 'armed' ? '#7ff4cd' : '#84dfee'
  ctx.globalAlpha = .25
  ctx.beginPath()
  ctx.arc(center.x, center.y, center.r * 1.15, 0, Math.PI * 2)
  ctx.stroke()
  ctx.globalAlpha = .95
  ctx.beginPath()
  ctx.arc(center.x, center.y, center.r * 1.15, -Math.PI / 2, (progress * 2 - .5) * Math.PI)
  ctx.stroke()
  ctx.restore()
}
