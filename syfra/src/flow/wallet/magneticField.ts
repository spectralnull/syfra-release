import type { PositionNodeAnchor } from '../positions/visual/fieldRenderer'
import { restingColor } from './WalletTransfers'

export type Bounds = Pick<DOMRect, 'left' | 'top' | 'right' | 'bottom'>
type Point = { x: number; y: number }
export type Core = Point & { radius: number }

export function windowGap(a: Bounds, b: Bounds) {
  return Math.hypot(Math.max(0, a.left - b.right, b.left - a.right),
    Math.max(0, a.top - b.bottom, b.top - a.bottom))
}

export function attachedAt(gap: number, wasAttached: boolean) {
  return wasAttached ? gap < 148 : gap <= 112
}

/** Parts of a window that are still in front of the magnetic field. */
export function subtractRect(a: Bounds, b: Bounds): Bounds[] {
  const left = Math.max(a.left, b.left), right = Math.min(a.right, b.right)
  const top = Math.max(a.top, b.top), bottom = Math.min(a.bottom, b.bottom)
  if (right <= left || bottom <= top) return [a]
  return [
    // DOMRect edges are accessors and are not copied by object spread.
    { left: a.left, right: a.right, top: a.top, bottom: top },
    { left: a.left, right: a.right, top: bottom, bottom: a.bottom },
    { left: a.left, top, right: left, bottom }, { left: right, top, right: a.right, bottom },
  ].filter(r => r.right > r.left && r.bottom > r.top)
}

export function filament(core: Core, node: PositionNodeAnchor) {
  const dx = node.x - core.x, dy = node.y - core.y, length = Math.hypot(dx, dy) || 1
  const ux = dx / length, uy = dy / length
  const fromRadius = Math.min(.82 * core.radius, length * .35)
  const toRadius = Math.min(.76 * node.radius, length * .35)
  let hash = 0
  for (let i = 0; i < node.id.length; i++) hash = (Math.imul(hash, 31) + node.id.charCodeAt(i)) | 0
  return {
    start: { x: core.x + ux * fromRadius, y: core.y + uy * fromRadius },
    end: { x: node.x - ux * toRadius, y: node.y - uy * toRadius },
    nx: -uy, ny: ux, amplitude: Math.min(56, length * .095),
    phase: (hash >>> 0) % 628 / 100,
    color: 'rgb(' + restingColor(node.unrealizedPnl).join(',') + ')',
  }
}

export type Filament = ReturnType<typeof filament>

function between(a: Point, b: Point, t: number): Point {
  return { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t }
}

function drawTo(ctx: CanvasRenderingContext2D, start: Point, a: Point, b: Point, end: Point, t: number) {
  if (t < 1) {
    // De Casteljau subdivision gives the exact prefix of the original curve.
    const ab = between(a, b, t)
    a = between(start, a, t)
    end = between(b, end, t)
    b = between(a, ab, t)
    end = between(b, between(ab, end, t), t)
  }
  ctx.bezierCurveTo(a.x, a.y, b.x, b.y, end.x, end.y)
}

/** One flowing curve per visible position, anchored to the two core surfaces. */
export function drawFilament(ctx: CanvasRenderingContext2D, link: Filament, time: number,
  reach: number, intensity: number) {
  const { start, end, nx, ny, amplitude, phase } = link
  const dx = end.x - start.x, dy = end.y - start.y
  const drift = phase + time * .53
  const near = amplitude * (.55 + Math.sin(drift) * .85)
  const far = amplitude * (-.33 + Math.cos(drift + 1.1) * .95)
  const a = { x: start.x + dx * .33 + nx * near, y: start.y + dy * .33 + ny * near }
  const b = { x: end.x - dx * .31 + nx * far, y: end.y - dy * .31 + ny * far }
  ctx.beginPath()
  ctx.moveTo(start.x, start.y)
  drawTo(ctx, start, a, b, end, reach)
  ctx.strokeStyle = link.color
  ctx.globalAlpha = intensity * .85
  ctx.lineWidth = 1.25
  ctx.stroke()
}
