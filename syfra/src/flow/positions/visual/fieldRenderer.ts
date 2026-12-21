import type { NetClose, Lift } from '../../netClose'
import { signedPnl } from '../display'
import { FilamentBody } from './filaments'
import type { FieldPosition } from '../types'
import { layoutConstellation, positionAt, pixelRatio, type ConstellationPosition, type FieldCell } from './constellation'

interface FieldSnapshot {
  positions: readonly ConstellationPosition[]
  selectedId: string | null
  active: boolean
  stale: boolean
}

type Point = { x: number; y: number }
const labelFont = '10px "Fira Code", monospace'
export interface PositionNodeAnchor extends Point {
  id: string
  origin: FieldPosition['origin']
  unrealizedPnl: number | null
  radius: number
  label?: Pick<DOMRect, 'left' | 'right' | 'top' | 'bottom'>
}
export const positionNodesChanged = 'syfra-position-nodes-changed'
export type PositionNodeSource = {
  gravity?: NetClose
  current: {
    visibleNodes(): readonly PositionNodeAnchor[]
  } | null
}

export class FieldRenderer {
  private bodies = new Map<string, FilamentBody>()
  private cells: FieldCell[] = []
  private selectedId: string | null = null
  // "active" is a frame-rate hint (focused workspace/window), not an animation gate.
  // A visible but unfocused tile must continue moving.
  private active = false
  private stale = false
  private visible = true
  private disposed = false
  private raf = 0
  private last: number | null = null
  private time = 0
  private width = 0
  private height = 0
  private dpr = 1
  private pointer: { id: number; x: number; y: number; body: string; dragged: boolean;
    intent: ReturnType<NetClose['capture']> } | null = null
  private media = window.matchMedia('(prefers-reduced-motion: reduce)')
  private events = new AbortController()
  private resize: ResizeObserver
  private intersection: IntersectionObserver

  constructor(private canvas: HTMLCanvasElement, private ctx: CanvasRenderingContext2D,
    private onSelect: (id: string) => void, private gravity?: NetClose) {
    if (gravity) gravity.repaintField = () => this.refreshSurface()
    const options = { signal: this.events.signal }
    this.resize = new ResizeObserver(([entry]) => {
      this.width = entry.contentRect.width
      this.height = entry.contentRect.height
      this.resizeBitmap()
      this.layout()
      this.refreshSurface()
    })
    this.intersection = new IntersectionObserver(([entry]) => {
      this.visible = entry.isIntersecting && entry.intersectionRatio > 0
      this.refreshSurface()
      canvas.dispatchEvent(new Event(positionNodesChanged, { bubbles: true }))
    })
    this.resize.observe(canvas)
    this.intersection.observe(canvas)
    this.media.addEventListener('change', this.refresh, options)
    document.addEventListener('visibilitychange', this.refresh, options)
    canvas.addEventListener('pointerdown', this.pointerDown, options)
    canvas.addEventListener('pointermove', this.pointerMove, options)
    canvas.addEventListener('pointerup', this.pointerUp, options)
    canvas.addEventListener('pointercancel', this.cancelPointer, options)
    canvas.addEventListener('lostpointercapture', this.cancelPointer, options)
    canvas.addEventListener('keydown', this.keyDown, options)
    if (gravity) window.addEventListener('blur', this.abortGesture, options)
  }

  sync({ positions, selectedId, active, stale }: FieldSnapshot) {
    let layoutChanged = false
    let dirty = this.active !== active || this.stale !== stale || this.selectedId !== selectedId
    this.active = active
    this.stale = stale
    this.selectedId = selectedId
    let anchorsChanged = false
    const present = new Set<string>()
    for (const p of positions) {
      present.add(p.id)
      const body = this.bodies.get(p.id)
      if (!body) {
        this.bodies.set(p.id, new FilamentBody(p))
        layoutChanged = true
        continue
      }
      const old = body.position
      if (p.notional !== old.notional) layoutChanged = true
      if (old.unrealizedPnl !== p.unrealizedPnl || old.roi !== p.roi || old.notional !== p.notional || old.symbol !== p.symbol ||
          old.side !== p.side || old.origin !== p.origin || old.originLabel !== p.originLabel) {
        body.update(p)
        anchorsChanged = true
        dirty = true
      }
    }
    for (const id of this.bodies.keys()) {
      if (!present.has(id)) {
        this.bodies.delete(id)
        layoutChanged = true
      }
    }
    if (layoutChanged) this.layout()
    else if (anchorsChanged) this.canvas.dispatchEvent(new Event(positionNodesChanged, { bubbles: true }))
    if (dirty || layoutChanged) this.refresh()
  }

  private layout() {
    // Map insertion order preserves body locations when a poll reorders the rows.
    const positions = Array.from(this.bodies.values(), body => body.position)
    this.cells = layoutConstellation(positions, this.width, this.height)
    this.canvas.dispatchEvent(new Event(positionNodesChanged, { bubbles: true }))
  }

  /** Current field geometry in viewport CSS pixels. One layout read also tracks floating drags. */
  visibleNodes = (): readonly PositionNodeAnchor[] => {
    if (!this.canDraw() || !this.cells.length) return []
    const rect = this.canvas.getBoundingClientRect()
    if (!rect.width || !rect.height) return []
    const sx = rect.width / this.width, sy = rect.height / this.height
    this.ctx.font = labelFont
    return this.cells.map(cell => {
      const { id, radius, labelLines, cellWidth } = cell
      const body = this.bodies.get(id)!
      const x = rect.left + cell.x * sx
      let label: PositionNodeAnchor['label']
      if (labelLines) {
        const name = Math.min(cellWidth - 4, this.ctx.measureText(body.title).width)
        const roi = labelLines === 2 ? Math.min(cellWidth - 12, this.ctx.measureText(body.roiLabel).width) : 0
        const half = (Math.max(name, roi) / 2 + 2) * sx
        label = { left: x - half, right: x + half, top: rect.top + (cell.labelY - 7) * sy,
          bottom: rect.top + (cell.labelY + (labelLines - 1) * 13 + 7) * sy }
      }
      return { id, label, x, y: rect.top + cell.y * sy,
        origin: body.position.origin ?? 'unknown', unrealizedPnl: body.position.unrealizedPnl,
        // Missing notional uses a 4px cross. A zero-radius contour retains its 2px center mark.
        radius: Math.max(1, radius ?? 4) * Math.min(sx, sy) }
    })
  }

  private resizeBitmap() {
    if (this.width <= 0 || this.height <= 0) return
    this.dpr = pixelRatio(this.width, this.height)
    const width = Math.max(1, Math.round(this.width * this.dpr))
    const height = Math.max(1, Math.round(this.height * this.dpr))
    if (this.canvas.width !== width) this.canvas.width = width
    if (this.canvas.height !== height) this.canvas.height = height
  }

  private canDraw() {
    return !this.disposed && !document.hidden && this.visible && this.width > 0 && this.height > 0
  }
  private canAnimate() {
    return !this.media.matches && this.cells.length > 0
  }

  private refreshSurface() {
    // Redraw after a resize without advancing the simulation clock.
    if (this.canDraw()) this.draw(0)
    this.refresh()
  }

  private refresh = () => {
    if (!this.canDraw() || !this.canAnimate()) {
      cancelAnimationFrame(this.raf)
      this.raf = 0
      this.last = null
      if (this.canDraw()) this.draw(1)
    } else if (!this.raf) {
      this.raf = requestAnimationFrame(this.frame)
    }
  }

  private frame = (now: number) => {
    this.raf = 0
    if (!this.canDraw() || !this.canAnimate()) return
    const elapsed = this.last === null ? 0 : now - this.last
    // Fewer frames for dense portfolios and non-focused tiles, while still
    // keeping every visible constellation in continuous motion.
    const fps = this.cells.length > 12 ? 18 : this.active ? 30 : 24
    if (this.last === null || elapsed >= 1000 / fps - 1) {
      const seconds = Math.min(elapsed, 90) / 1000
      this.time += seconds * (this.stale ? .45 : 1)
      this.draw(this.last === null ? 1 : 1 - Math.exp(-seconds * 5))
      this.last = now
    }
    this.raf = requestAnimationFrame(this.frame)
  }

  private draw(mix: number) {
    const ctx = this.ctx
    if (this.dpr !== pixelRatio(this.width, this.height)) this.resizeBitmap()
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0)
    ctx.globalAlpha = 1
    ctx.clearRect(0, 0, this.width, this.height)
    ctx.lineJoin = 'round'
    ctx.lineCap = 'round'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.font = labelFont
    // Micro-precession makes movement apparent even when an orbital filament
    // passes through a nearly symmetric projected orientation.
    const yaw = Math.sin(this.time * .23) * .085
    const pitch = -.35 + Math.sin(this.time * .31) * .055
    for (const cell of this.cells) {
      if (this.gravity?.flight?.intent.row.id === cell.id && this.gravity.port?.target()) continue
      this.bodies.get(cell.id)?.draw(ctx, cell, cell.id === this.selectedId, this.time,
        yaw, pitch, mix, this.cells.length > 12)
    }
  }

  private hit(x: number, y: number) {
    const box = this.canvas.getBoundingClientRect()
    return box.width && box.height ? positionAt(this.cells,
      (x - box.left) * this.width / box.width, (y - box.top) * this.height / box.height) : null
  }

  private lift(id: string): Lift | null {
    const body = this.bodies.get(id)
    const cell = this.cells.find(c => c.id === id)
    const home = () => {
      const node = this.cells.find(c => c.id === id)
      if (!node || !this.canDraw()) return null
      const rect = this.canvas.getBoundingClientRect()
      const sx = rect.width / this.width, sy = rect.height / this.height
      const x = rect.left + node.x * sx, y = rect.top + node.y * sy
      if (!sx || !sy || document.elementFromPoint(x, y) !== this.canvas) return null
      return { x, y, r: Math.max(1, node.radius ?? 4) * Math.min(sx, sy) }
    }
    const anchor = home()
    if (!body || !cell || !anchor) return null
    const copy = { ...cell, labelLines: 0 }
    // The ticket keeps its captured identity. Only the rendering reads the latest mark.
    return { anchor, home, unrealizedPnl: () => body.position.unrealizedPnl, draw: (ctx, point, pull, eco, textRegions) => {
      copy.x = point.x
      copy.y = point.y
      copy.radius = cell.radius == null ? null : point.r
      ctx.save()
      ctx.lineJoin = ctx.lineCap = 'round'
      ctx.textBaseline = 'middle'
      ctx.textAlign = 'center'
      ctx.font = labelFont
      const t = this.time
      body.draw(ctx, copy, true, t, Math.sin(t * .23) * .085, -.35 + Math.sin(t * .31) * .055,
        1, eco || this.cells.length > 12, pull)
      if (point.r >= anchor.r * .95) {
        const { unrealizedPnl } = body.position
        const label = [body.title, body.roiLabel,
          signedPnl(unrealizedPnl) + (unrealizedPnl === null ? '' : ' USDT')].join(' · ')
        const w = Math.min(342, ctx.measureText(label).width + 12, window.innerWidth - 16)
        const clampX = (x: number) => Math.max(w / 2 + 4, Math.min(window.innerWidth - w / 2 - 4, x))
        let x = clampX(point.x)
        const offset = point.r * 1.18 + 13
        const fits = (y: number) => y >= 58 && y < window.innerHeight - 56 && !textRegions.some(r =>
          x + w / 2 > r.left && x - w / 2 < r.right && y + 10 > r.top && y - 10 < r.bottom)
        let y = point.y + offset
        if (!fits(y)) y = point.y - offset
        if (!fits(y)) {
          // In a compact Wallet, use the empty cell back in Field rather
          // than covering the account, balance or confirmation controls.
          const source = home() ?? anchor
          x = clampX(source.x)
          y = source.y
        }
        ctx.fillStyle = '#091116eb'
        ctx.fillRect(x - w / 2, y - 9, w, 18)
        ctx.fillStyle = '#e0edf2'
        ctx.fillText(label, x, y, w - 8)
      }
      ctx.restore()
    } }
  }

  private keyDown = (e: KeyboardEvent) => {
    if (e.ctrlKey || e.altKey || e.metaKey || e.shiftKey || !this.cells.length || !this.gravity) return
    const current = this.cells.findIndex(c => c.id === this.selectedId)
    if (e.key === 'Enter') {
      e.preventDefault()
      if (e.repeat) return
      const g = this.gravity
      if (g.flight) {
        if (g.flight.keyboard && g.flight.phase === 'armed') g.release()
        return
      }
      if (current < 0) {
        this.onSelect(this.cells[0].id)
        return
      }
      const id = this.cells[current].id, lift = this.lift(id)
      if (lift) g.begin(g.capture(id), lift, lift.anchor, true)
      return
    }
    if (this.gravity.flight) return
    const delta = ['ArrowLeft', 'ArrowUp'].includes(e.key) ? -1 : ['ArrowRight', 'ArrowDown'].includes(e.key) ? 1 : 0
    if (!delta && e.key !== 'Home' && e.key !== 'End') return
    e.preventDefault()
    const i = e.key === 'Home' ? 0 : e.key === 'End' ? this.cells.length - 1 :
      current < 0 ? (delta > 0 ? 0 : this.cells.length - 1) :
      (current + delta + this.cells.length) % this.cells.length
    this.onSelect(this.cells[i].id)
  }

  private pointerDown = (e: PointerEvent) => {
    if (!e.isPrimary || e.button !== 0 || this.pointer || this.gravity?.flight) return
    const body = this.hit(e.clientX, e.clientY)
    if (!body) return
    this.pointer = { id: e.pointerId, x: e.clientX, y: e.clientY, body, dragged: false,
      intent: this.gravity?.capture(body) ?? null }
    this.canvas.setPointerCapture(e.pointerId)
  }
  private pointerMove = (e: PointerEvent) => {
    const p = this.pointer
    if (!p || p.id !== e.pointerId) return
    if (!p.dragged) {
      if (Math.hypot(e.clientX - p.x, e.clientY - p.y) < 5) return
      p.dragged = true
      const lift = this.lift(p.body)
      if (!lift || !this.gravity?.begin(p.intent, lift, p)) { this.clearPointer(); return }
      this.onSelect(p.body)
    }
    this.gravity?.move(e.clientX, e.clientY)
  }
  private pointerUp = (e: PointerEvent) => {
    const p = this.pointer
    if (!p || p.id !== e.pointerId) return
    this.clearPointer()
    if (p.dragged) {
      this.gravity?.move(e.clientX, e.clientY)
      this.gravity?.release()
    } else if (this.hit(e.clientX, e.clientY) === p.body) this.onSelect(p.body)
  }
  private clearPointer() {
    const p = this.pointer
    this.pointer = null
    if (p && this.canvas.hasPointerCapture(p.id)) this.canvas.releasePointerCapture(p.id)
  }
  private abortGesture = () => { this.clearPointer(); this.gravity?.cancel() }
  private cancelPointer = (e: PointerEvent) => {
    if (this.pointer?.id === e.pointerId) this.abortGesture()
  }

  destroy() {
    this.disposed = true
    if (this.gravity) this.gravity.repaintField = undefined
    this.abortGesture()
    cancelAnimationFrame(this.raf)
    this.resize.disconnect()
    this.intersection.disconnect()
    this.events.abort()
    if (this.pointer && this.canvas.hasPointerCapture(this.pointer.id)) this.canvas.releasePointerCapture(this.pointer.id)
    this.pointer = null
    this.bodies.clear()
    this.cells = []
  }
}
