import { attraction, drawGravity } from './gravityField'
import { pixelRatio } from '../positions/visual/constellation'
import { positionNodesChanged, type PositionNodeSource } from '../positions/visual/fieldRenderer'
import { attachedAt, drawFilament, filament, subtractRect, windowGap, type Bounds, type Filament } from './magneticField'
import { drawFlight, walletCoreRadius } from './walletField'
import type { Anchor, Impact } from './WalletTransfers'

/** The magnet and flights share a pointer-transparent canvas in the workspace.
 * Coordinates are viewport CSS pixels until the final canvas transform. */
export class WalletMagnet {
  private readonly overlay = document.createElement('canvas')
  private readonly ctx = this.overlay.getContext('2d')
  private readonly board: HTMLElement
  private readonly area: HTMLElement
  private readonly wallet: HTMLElement
  private readonly resize: ResizeObserver
  private readonly changes: MutationObserver
  private readonly events = new AbortController()
  private readonly intersection: IntersectionObserver
  private anchors = new Map<string, Anchor>()
  private links: Filament[] = []
  private occluders: Bounds[] = []
  private prompt?: DOMRect
  private textRegions: Bounds[] = []
  private labels: Bounds[] = []
  private attached = false
  private strength = 1
  private reach = 0
  private target: Anchor | null = null
  private left = 0
  private top = 0
  private dpr = 1
  suspendFlight = false

  private get gravity() {
    const gravity = this.nodeSource.gravity
    return this.suspendFlight && gravity?.flight?.phase === 'closing' ? undefined : gravity
  }

  constructor(private stage: HTMLElement, private nodeSource: PositionNodeSource, refresh: () => void) {
    this.wallet = stage.closest<HTMLElement>('[data-tool="wallet"]')!
    this.board = this.wallet.closest<HTMLElement>('.sy-window-canvas')!
    this.area = this.board.parentElement!
    const canvas = this.overlay
    canvas.setAttribute('aria-hidden', 'true')
    canvas.dataset.walletMagnet = ''
    canvas.dataset.links = '0'
    Object.assign(canvas.style, { position: 'absolute', zIndex: '21', pointerEvents: 'none', display: 'none' })
    this.board.appendChild(canvas)
    this.resize = new ResizeObserver(refresh)
    for (const el of [this.area, this.board, this.wallet, stage, stage.parentElement!]) this.resize.observe(el)
    this.intersection = new IntersectionObserver(refresh)
    this.intersection.observe(stage)
    this.changes = new MutationObserver(records => {
      if (records.some(r => r.target !== canvas && (r.type === 'attributes' ||
        [...r.addedNodes, ...r.removedNodes].some(n => n.nodeType === Node.ELEMENT_NODE)))) refresh()
    })
    this.changes.observe(this.board, { subtree: true, attributes: true, childList: true,
      attributeFilter: ['style', 'hidden', 'class', 'data-selected', 'data-phase', 'aria-pressed', 'aria-expanded'] })
    const { signal } = this.events
    this.board.addEventListener(positionNodesChanged, refresh, { signal })
    document.addEventListener('scroll', refresh, { capture: true, passive: true, signal })
    window.addEventListener('resize', refresh, { signal })
    window.visualViewport?.addEventListener('resize', refresh, { signal })
  }

  visibleCore() {
    if (!this.ctx || document.hidden) return null
    const rect = this.stage.getBoundingClientRect()
    const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2
    if (!rect.width || !rect.height || document.elementFromPoint(x, y) !== this.stage) return null
    return { x, y, r: walletCoreRadius(rect.width, rect.height) }
  }

  pull() {
    const point = this.gravity?.flight?.point
    return point && this.target ? attraction(point, this.target) : undefined
  }

  // Use the last visible location of the closing lot, only while Field is still exposed.
  departurePoint(id: string) {
    const point = this.anchors.get(id)
    return point && document.elementFromPoint(point.x, point.y)?.matches('.ef-canvas') ? point : null
  }

  clear() {
    this.anchors.clear()
    this.resetOverlay()
    this.target = null
  }

  private resetOverlay() {
    this.links = []
    this.labels = []
    this.attached = false
    this.reach = 0
    this.overlay.style.display = 'none'
    this.overlay.dataset.links = '0'
    delete this.overlay.dataset.netPhase
    delete this.overlay.dataset.walletTransfer
  }

  // The Wallet and the surrounding workspace can scroll independently.
  // Keep the notice inside their intersection without moving the drag target.
  private placePrompt(box: DOMRect, viewport: DOMRect) {
    const prompt = this.wallet.querySelector<HTMLElement>('.net-prompt')
    if (!prompt) return undefined
    const pane = this.stage.closest('.wt-window')!.getBoundingClientRect()
    const left = Math.max(0, pane.left, viewport.left)
    const right = Math.min(window.innerWidth, pane.right, viewport.right)
    const top = Math.max(0, pane.top, viewport.top)
    const bottom = Math.min(window.innerHeight, pane.bottom, viewport.bottom)
    prompt.style.right = Math.max(7, box.right - right + 7) + 'px'
    prompt.style.bottom = Math.max(6, box.bottom - bottom + 6) + 'px'
    prompt.style.maxWidth = Math.max(0, right - left - 14) + 'px'
    prompt.style.maxHeight = Math.max(0, bottom - top - 12) + 'px'
    return prompt.getBoundingClientRect()
  }

  measure(box: DOMRect, eco: boolean, sources: readonly Anchor[]) {
    const stage = this.stage.getBoundingClientRect()
    const viewport = this.area.getBoundingClientRect()
    this.prompt = this.placePrompt(box, viewport)
    const core = { x: stage.left + stage.width / 2, y: stage.top + stage.height / 2,
      r: walletCoreRadius(stage.width, stage.height) }
    const net = { x: core.x - box.left, y: core.y - box.top, r: core.r }
    if (!stage.width || !stage.height || document.elementFromPoint(core.x, core.y) !== this.stage) {
      this.clear()
      return { net: stage.width && stage.height ? net : null, visible: false }
    }
    this.target = core
    const pos = this.board.querySelector<HTMLElement>('[data-tool="positions"]:not([hidden])')
    const field = pos && this.ctx ? this.nodeSource.current?.visibleNodes() ?? [] : []
    const nodes = field.filter(n => document.elementFromPoint(n.x, n.y)?.matches('.ef-canvas'))
    this.anchors = new Map(nodes.map(n => [n.id, { x: n.x, y: n.y, r: n.radius }]))
    const posRect = pos?.getBoundingClientRect()
    const walletRect = this.wallet.getBoundingClientRect()
    const distance = posRect ? windowGap(walletRect, posRect) : Infinity
    this.attached = attachedAt(distance, this.attached)
    const flight = this.gravity?.flight
    this.links = this.attached || (this.reach && distance < 260)
      ? nodes.filter(n => n.id !== flight?.intent.row.id).map(n => filament({ ...core, radius: core.r }, n)) : []
    this.strength = Math.max(.2, 1 - Math.max(0, distance - 16) / 174) / Math.sqrt(Math.max(1, nodes.length / 2))
    if (!flight && !this.links.length && !sources.length) {
      this.resetOverlay()
      return { net, visible: true }
    }

    const root = this.board.getBoundingClientRect()
    const points = [core, ...sources, ...nodes.map(n => ({ ...n, r: n.radius }))]
    const pad = Math.max(65, ...points.map(p => p.r * 1.5))
    const xs = points.map(p => p.x), ys = points.map(p => p.y)
    const left = this.left = Math.floor(Math.max(viewport.left, 0, flight ? viewport.left : Math.min(...xs) - pad))
    const top = this.top = Math.floor(Math.max(viewport.top, 0, flight ? viewport.top : Math.min(...ys) - pad))
    const width = Math.ceil(Math.min(viewport.right, window.innerWidth, flight ? viewport.right : Math.max(...xs) + pad) - left)
    const height = Math.ceil(Math.min(viewport.bottom, window.innerHeight, flight ? viewport.bottom : Math.max(...ys) + pad) - top)
    const canvas = this.overlay
    this.dpr = pixelRatio(width, height, eco)
    if (canvas.width !== Math.round(width * this.dpr)) canvas.width = Math.round(width * this.dpr)
    if (canvas.height !== Math.round(height * this.dpr)) canvas.height = Math.round(height * this.dpr)
    Object.assign(canvas.style, { left: left - root.left + 'px', top: top - root.top + 'px',
      width: width + 'px', height: height + 'px', display: 'block' })
    canvas.dataset.links = String(this.attached ? this.links.length : 0)

    // Cut out only the exposed parts of third-party tiles behind a float.
    const layers = [...this.board.querySelectorAll<HTMLElement>(':scope > [data-tool]:not([hidden])')]
      .sort((a, b) => Number(a.style.zIndex) - Number(b.style.zIndex))
    const posIndex = pos ? layers.indexOf(pos) : -1, walletIndex = layers.indexOf(this.wallet)
    this.labels = field.flatMap(({ id, label }) => {
      if (!label || id === flight?.intent.row.id) return []
      return walletIndex > posIndex ? subtractRect(label, walletRect) : [label]
    })
    this.occluders = layers.flatMap((el, i) => {
      if (el === pos || el === this.wallet) return []
      let pieces: Bounds[] = [el.getBoundingClientRect()]
      if (posRect && i < posIndex) pieces = pieces.flatMap(piece => subtractRect(piece, posRect))
      if (i < walletIndex) pieces = pieces.flatMap(piece => subtractRect(piece, walletRect))
      return pieces
    })
    this.textRegions = layers.flatMap(el => {
      if (el !== this.wallet && el !== pos) return []
      const above = el === pos && walletIndex > posIndex ? walletRect :
        el === this.wallet && posIndex > walletIndex ? posRect : null
      const text = el.querySelectorAll('.pos-detail, .pos-registry, .pos-toolbar, .ef-summary, ' +
        '.wt-metrics, .wt-equity, .wt-context, .sy-window-chrome')
      return [...text].flatMap(part => {
        const rect = part.getBoundingClientRect()
        return above ? subtractRect(rect, above) : [rect]
      })
    })
    if (this.prompt) this.textRegions.push(this.prompt)
    return { net, visible: true }
  }

  draw(now: number, phase: number, elapsed: number, impacts: readonly Impact[], eco: boolean, still: boolean) {
    const { ctx, overlay, target, dpr, left, top } = this
    if (!ctx || !target || overlay.style.display === 'none') return
    const flying = impacts.some(e => e.from && now < e.arrive + 195)
    const step = still ? 1 : Math.min(1, Math.max(0, elapsed) / 220)
    this.reach = this.attached ? Math.min(1, this.reach + step) : Math.max(0, this.reach - step)
    const g = this.gravity
    if (g?.flight) {
      if (overlay.dataset.netPhase !== g.flight.phase) overlay.dataset.netPhase = g.flight.phase
    } else delete overlay.dataset.netPhase
    if (!g?.flight && !flying && (!this.links.length || !this.reach)) return this.resetOverlay()
    if (flying) overlay.dataset.walletTransfer = ''
    else delete overlay.dataset.walletTransfer
    ctx.setTransform(1, 0, 0, 1, 0, 0)
    ctx.clearRect(0, 0, overlay.width, overlay.height)
    ctx.setTransform(dpr, 0, 0, dpr, -left * dpr, -top * dpr)
    const eased = this.reach * this.reach * (3 - 2 * this.reach)
    ctx.save()
    for (const link of this.links) drawFilament(ctx, link, phase / 1000, eased, this.strength * eased)
    ctx.restore()
    for (const r of this.labels) ctx.clearRect(r.left, r.top, r.right - r.left, r.bottom - r.top)
    for (const impact of impacts) drawFlight(ctx, impact, target, now, eco)
    ctx.save()
    ctx.globalCompositeOperation = 'destination-out'
    ctx.globalAlpha = .78
    for (const r of this.textRegions) ctx.fillRect(r.left, r.top, r.right - r.left, r.bottom - r.top)
    ctx.restore()
    for (const r of this.occluders) ctx.clearRect(r.left, r.top, r.right - r.left, r.bottom - r.top)
    if (g?.flight) {
      const prompt = this.prompt
      drawGravity(ctx, g, target, now, elapsed, phase, eco, still, this.labels, this.textRegions)
      if (prompt) ctx.clearRect(prompt.left, prompt.top, prompt.width, prompt.height)
    }
  }

  destroy() {
    this.changes.disconnect()
    this.resize.disconnect()
    this.intersection.disconnect()
    this.events.abort()
    this.overlay.remove()
  }
}
