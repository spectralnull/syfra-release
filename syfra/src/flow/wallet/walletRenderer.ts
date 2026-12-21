import { pixelRatio } from '../positions/visual/constellation'
import type { PositionNodeSource } from '../positions/visual/fieldRenderer'
import { timing, type Closure } from './impacts'
import { drawImpact, drawNucleus, paintWave } from './walletField'
import { WalletMagnet } from './WalletMagnet'
import { ImpactQueue, restingColor, type Anchor } from './WalletTransfers'

type Snapshot = {
  active: boolean
  stale: boolean
  unmatched?: boolean
  equity: number | null
  pnl24h: number | null
}

const money = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 4 })
export const walletAmount = (n: number | null) => n === null ? 'N/A' : money.format(n)

/** Only the output's text is interpolated. No trade amounts enter this model. */
export class EquityDisplay {
  value: number | null = null
  private tween: { from: number; to: number; start: number } | null = null

  get moving() { return !!this.tween }

  confirm(equity: number | null, start: number, animate: boolean) {
    if (!animate || this.value === null || equity === null || equity === this.value) {
      this.tween = null
      this.value = equity
    } else if (this.tween?.to !== equity) {
      this.tween = { from: this.value, to: equity, start }
    }
  }

  sample(now: number) {
    if (!this.tween) return this.value
    const { start, from, to } = this.tween
    const u = Math.max(0, (now - start) / timing.settle)
    if (u >= 1) {
      this.tween = null
      this.value = to
    } else this.value = from + (to - from) * u * u * (3 - 2 * u)
    return this.value
  }
}

/** One RAF timestamp drives the workspace overlay and the clipped Wallet canvas. */
export class WalletRenderer {
  private state: Snapshot | null = null
  private readonly effects: ImpactQueue
  private readonly amount = new EquityDisplay()
  private readonly magnet: WalletMagnet
  private readonly media = window.matchMedia('(prefers-reduced-motion: reduce)')
  private net: Anchor | null = null
  private box = { x: 0, y: 0, w: 0, h: 0 }
  private visible = false
  private dirty = true
  private frame = 0
  private lastDraw = 0
  private phase = 0
  private slow = 0
  private eco = false
  private fastSince: number | null = null
  private readonly gravity: PositionNodeSource['gravity']

  constructor(private canvas: HTMLCanvasElement, private ctx: CanvasRenderingContext2D, private output: HTMLElement,
    stage: HTMLElement, source: PositionNodeSource, generation: symbol) {
    this.effects = new ImpactQueue(generation)
    this.magnet = new WalletMagnet(stage, source, this.refresh)
    this.gravity = source.gravity
    if (this.gravity) this.gravity.port = {
      target: () => this.state?.active && !this.state.stale ? this.magnet.visibleCore() : null,
      exposed: point => document.elementFromPoint(point.x, point.y) === stage,
      redraw: geometry => {
        if (geometry) this.dirty = true
        if (!this.frame && !document.hidden && this.state?.active) this.frame = requestAnimationFrame(this.tick)
      },
    }
    this.media.addEventListener('change', this.suspend)
    document.addEventListener('visibilitychange', this.suspend)
  }

  private canAnimate() {
    return !!this.state?.active && this.visible && !document.hidden && !this.media.matches && !this.state.stale
  }

  sync(next: Snapshot, closes: readonly Closure[]) {
    const prior = this.state
    this.state = next
    // If identity is uncertain, show the authoritative exposure in Positions
    // and keep the pending request locked without drawing a second nucleus.
    this.magnet.suspendFlight = next.stale || !!next.unmatched
    if (this.gravity?.flight && prior?.stale !== next.stale) this.gravity.repaintField?.()
    const now = performance.now()
    let instant = false
    for (const close of closes) {
      const direct = this.gravity?.absorb(close, now, this.canAnimate() && !instant)
      const from = !direct && this.canAnimate() && !instant ? this.magnet.departurePoint(close.positionId) : null
      const path = this.effects.push(close, now, from, this.canAnimate(), false, next.equity, direct)
      if (path === 'instant') instant = true
    }
    // One aggregate snapshot gets a single target. A newer confirmation
    // replaces any pending target, starting from the last painted value.
    const arrival = Math.max(now, this.effects.active.at(-1)?.arrive ?? now)
    this.amount.confirm(next.equity, arrival, this.canAnimate() && !instant && !!prior && !prior.stale)
    this.dirty = true
    this.paint(now)
    this.schedule()
  }

  private suspend = () => {
    this.dirty = true
    this.paint(performance.now())
    this.schedule()
  }

  private refresh = () => {
    this.dirty = true
    if (this.state?.active && !document.hidden && !this.frame) this.frame = requestAnimationFrame(this.tick)
  }

  private schedule() {
    if (!this.canAnimate()) {
      cancelAnimationFrame(this.frame)
      this.frame = this.lastDraw = 0
    } else if (!this.frame) this.frame = requestAnimationFrame(this.tick)
  }

  private tick = (now: number) => {
    this.frame = 0
    const hot = this.gravity?.flight || this.effects.active.length || this.amount.moving
    const interval = hot ? (this.eco ? 31 : 15) : (this.eco ? 98 : 48)
    if (this.dirty || !this.canAnimate() || now - this.lastDraw >= interval) this.paint(now)
    this.schedule()
  }

  private measure() {
    this.dirty = false
    if (!this.state?.active || document.hidden) {
      this.visible = false
      this.net = null
      this.magnet.clear()
      return
    }
    const box = this.canvas.getBoundingClientRect()
    const sources = this.effects.active.flatMap(e => e.from ? [e.from] : [])
    const { net, visible } = this.magnet.measure(box, this.eco, sources)
    this.visible = visible
    this.net = box.width && box.height ? net : null
    this.box = { x: 0, y: 0, w: box.width, h: box.height }
    const dpr = pixelRatio(box.width, box.height, this.eco)
    const w = Math.max(1, Math.round(box.width * dpr)), h = Math.max(1, Math.round(box.height * dpr))
    if (this.canvas.width !== w) this.canvas.width = w
    if (this.canvas.height !== h) this.canvas.height = h
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  }

  private paint(now: number) {
    const state = this.state
    if (!state) return
    const started = performance.now()
    if (this.dirty) {
      this.measure()
      const g = this.gravity
      if (g?.flight) {
        g.check()
        if ((!this.visible || state.stale) && (g.flight?.phase === 'return' || g.flight?.phase === 'absorb')) g.finish()
      }
    }
    const elapsed = this.lastDraw ? Math.max(0, now - this.lastDraw) : 48
    this.lastDraw = now
    const still = !this.canAnimate()
    if (still) {
      this.fastSince = null
      this.effects.clear()
      this.amount.confirm(state.equity, now, false)
    } else {
      this.phase += Math.min(110, elapsed)
      this.effects.prune(now)
    }
    const formatted = walletAmount(this.amount.sample(now))
    if (this.output.textContent !== formatted) this.output.textContent = formatted
    const hit = this.effects.latest(now)
    const effect = !hit ? '' : hit.pnl === null ? 'unknown' : hit.pnl > 0 ? 'gain' : hit.pnl < 0 ? 'loss' : 'flat'
    if (this.output.dataset.impact !== effect) this.output.dataset.impact = effect
    const { net, ctx, box, eco } = this
    // A covered center disables transfers. The exposed part of the bitmap
    // still needs a current static frame after a resize or a new snapshot.
    if (!net) return
    ctx.clearRect(0, 0, box.w, box.h)
    paintWave(ctx, box, net, hit, now, eco)
    drawNucleus(ctx, net, this.phase, { net: true, color: restingColor(state.pnl24h), hit, eco,
      pull: this.magnet.pull(), now })
    if (hit) drawImpact(ctx, hit, box, net, now, eco)
    this.magnet.draw(now, this.phase, elapsed, this.effects.active, eco, still)
    if (!still) this.adaptQuality(now, performance.now() - started)
  }

  private adaptQuality(now: number, cost: number) {
    if (!this.eco) {
      this.slow = Math.max(0, this.slow + (cost > 7 ? 1 : -1))
      if (this.slow < 6) return
    } else {
      // Require sustained headroom before resuming full resolution.
      if (cost > 5) this.fastSince = null
      else this.fastSince ??= now
      if (this.fastSince === null || now - this.fastSince < 2000) return
    }
    this.eco = !this.eco
    this.slow = 0
    this.fastSince = null
    this.dirty = true
  }

  destroy() {
    cancelAnimationFrame(this.frame)
    if (this.gravity) {
      this.gravity.port = undefined
      this.gravity.cancel()
    }
    this.magnet.destroy()
    this.media.removeEventListener('change', this.suspend)
    document.removeEventListener('visibilitychange', this.suspend)
    this.state = null
  }
}
