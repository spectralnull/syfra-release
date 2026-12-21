import { decimalText, validAmount } from '../execution/allocation'
import { reconciliationLimitMs } from '../execution/accountFreshness'
import type { NetCloseAction } from '../execution/contracts'
import { currentPositionSnapshot, type ExecutionFeed } from '../execution/useExecution'
import type { FieldPosition, PositionProjection } from './positions/types'
import type { Bounds } from './wallet/magneticField'
import type { Anchor } from './wallet/WalletTransfers'
import type { Closure } from './wallet/impacts'

export const dwellMs = 450
export const absorbMs = 240
type Point = { x: number; y: number }
type Phase = 'drag' | 'armed' | 'review' | 'closing' | 'return' | 'absorb'
type Intent = { scope: string; row: FieldPosition; action: NetCloseAction; revision: number; fingerprint: string }
export type Lift = {
  anchor: Anchor
  home: () => Anchor | null
  unrealizedPnl: () => number | null
  draw: (ctx: CanvasRenderingContext2D, point: Anchor, pull: Point, eco: boolean, textRegions: readonly Bounds[]) => void
}
export type Flight = Lift & {
  intent: Intent; phase: Phase; keyboard: boolean; since: number; entered: number | null
  point: Anchor; pointer: Point; start: Point; offset: Point; requestId?: string
  uncertain?: boolean; sentAt?: number; rejected?: boolean
}
type Port = { target: () => Anchor | null; exposed: (point: Point) => boolean; redraw: (geometry: boolean) => void }
type Notice = { phase: Phase | 'error'; text: string; detail?: string; keyboard?: boolean } | null

export function proposal(p: PositionProjection, feed: ExecutionFeed, id: string): Intent | null {
  const row = p.positions.find(r => r.id === id && r.status === 'open')
  if (!row || p.replay || p.sync !== 'ready' || !p.asOf || feed.busy || feed.readError ||
      row.quantity == null || row.quantity <= 0 || row.origin === 'unknown' || row.origin === 'shared') return null
  const quantity = decimalText(row.rawQuantity ?? String(row.quantity))
  if (!validAmount(quantity, 'order') || Number(quantity) !== row.quantity) return null
  let action: NetCloseAction
  let revision: number | undefined
  const common = { intervention: 'NET_DRAG', side: row.side, quantity } as const
  if (p.mode === 'paper') {
    const wallets = feed.status?.paper
    if (feed.view.venue !== 'paper' || !wallets || feed.status?.paperError || wallets.activeWalletId !== p.account ||
        !wallets.wallets.find(w => w.id === p.account)?.positions || !row.paperOpenedMs) return null
    revision = wallets.revision
    action = { ...common, action: 'paper-close', walletId: p.account, symbol: row.symbol,
      openedMs: row.paperOpenedMs, campaignId: row.campaignId, strategyId: row.strategyId }
  } else {
    const a = feed.account
    if (!a || !a.netDragSupported || !a.accountTag || feed.view.venue !== a.venue ||
        (feed.view.accountId && feed.view.accountId !== a.id) || p.environment !== a.environment ||
        !currentPositionSnapshot(a, feed) || !row.closeRef || a.positionField?.divergent) return null
    const records = row.kind === 'strategy' ? a.positionField?.records : a.positions
    const exact = records?.find(r => r.closeRef === row.closeRef && r.symbol === row.symbol && r.side === row.side)
    if (!exact || decimalText(exact.quantity) !== quantity ||
        ('entryId' in exact && (exact.entryId !== row.nativeId || exact.closedAt !== null)) ||
        a.manualTickets?.some(t => t.symbol === row.symbol.replace('-', '') &&
          (t.status === 'queued' || t.status === 'cancel_requested' ||
          t.status === 'submitted' && !['filled', 'rejected', 'cancelled'].includes(t.orderStatus ?? '')))) return null
    revision = feed.status?.live?.revision
    action = { ...common, action: 'manual-close', accountId: a.id, positionRef: row.closeRef, orderType: 'market' }
  }
  if (revision == null) return null
  return { scope: p.scope, row: { ...row }, action, revision,
    fingerprint: JSON.stringify([p.scope, id, feed.account?.accountTag, revision, row.origin, action]) }
}

export function inside(net: Anchor, point: Point) {
  return (point.x - net.x) ** 2 + (point.y - net.y) ** 2 <= net.r * net.r
}

/** While fills and the venue snapshot catch up, only a verified, unchanged
 * single lot can stay in orbit. Never attribute a new exposure by symbol. */
export function pendingNetClose(prior: PositionProjection, next: PositionProjection,
  feed: ExecutionFeed, flight: Flight | null): PositionProjection['pendingClose'] {
  const a = feed.account
  if (flight?.phase !== 'closing' || !flight.requestId || next.mode !== 'live' ||
      next.scope !== flight.intent.scope || prior.scope !== next.scope || next.replay ||
      next.sync !== 'stale' || !next.currentPositionSnapshot || feed.snapshotStale ||
      !a?.positionField?.divergent || a.historyBackfillIssue || a.error || a.entryHold ||
      prior.asOf === null || next.asOf === null || next.asOf < prior.asOf) return
  const { row, action } = flight.intent
  const previous = prior.pendingClose
  const since = previous?.since ?? prior.asOf
  if (action.action !== 'manual-close' || action.accountId !== a.id ||
      row.kind !== 'strategy' || !row.nativeId || row.sharedExposure ||
      (previous ? previous.requestId !== flight.requestId : prior.sync !== 'ready') ||
      next.asOf - since > reconciliationLimitMs) return

  const ticket = a.manualTickets?.find(t => t.id === flight.requestId)
  const filled = decimalText(ticket?.filled)
  if (!ticket || ticket.intervention !== 'NET_DRAG' || ticket.action !== 'close' ||
      ticket.positionRef !== action.positionRef || ticket.entryId !== row.nativeId ||
      ticket.positionOrigin !== row.origin || ticket.side !== row.side ||
      ticket.symbol !== row.symbol.replace('-', '') || ticket.limitPrice !== null ||
      decimalText(ticket.quantity) !== action.quantity || (filled !== '0' && filled !== action.quantity) ||
      !['queued', 'submitted'].includes(ticket.status) ||
      ['cancelled', 'rejected', 'partial', 'unknown'].includes(ticket.orderStatus ?? '')) return

  const sameContract = (p: FieldPosition) => p.status === 'open' && p.symbol === row.symbol
  const before = prior.positions.filter(sameContract)
  const after = next.positions.filter(sameContract)
  const venue = after[0]
  if (before.length !== 1 || before[0].id !== (previous?.exchangeId ?? row.id) ||
      decimalText(before[0].rawQuantity) !== action.quantity ||
      after.length !== 1 || venue.kind !== 'exchange' || venue.origin !== 'unknown' ||
      venue.side !== row.side || decimalText(venue.rawQuantity) !== action.quantity ||
      next.positions.some(p => p.id === row.id)) return
  if (row.venueLifetime || venue.nativeId) {
    if (row.venueLifetime !== venue.nativeId) return
  } else if (next.asOf !== since) return
  // A disagreement in another contract must keep the account-wide warning.
  const others = (p: FieldPosition) => p.status === 'open' && p.symbol !== row.symbol
  const remaining = new Map(prior.positions.filter(others).map(p => [p.id, p]))
  for (const p of next.positions.filter(others)) {
    const last = remaining.get(p.id)
    if (!last || p.origin === 'unknown' || last.origin !== p.origin || last.side !== p.side ||
        decimalText(last.rawQuantity) !== decimalText(p.rawQuantity)) return
    remaining.delete(p.id)
  }
  if (remaining.size) return
  return { row, exchangeId: venue.id, requestId: flight.requestId, since }
}

/** One transaction at a time per mounted account. Pointer/animation state never enters React. */
export class NetClose {
  flight: Flight | null = null
  port?: Port
  repaintField?: () => void
  private projection?: PositionProjection
  private feed?: ExecutionFeed
  private refreshPaper?: () => void
  private enabled = false
  private listeners = new Set<() => void>()
  private notice: Notice = null
  private timer?: ReturnType<typeof setTimeout>
  private expiry?: ReturnType<typeof setTimeout>

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  snapshot = () => this.notice
  private publish(notice: Notice) {
    clearTimeout(this.expiry)
    this.notice = notice
    for (const fn of this.listeners) fn()
    if (notice?.phase === 'error') this.expiry = setTimeout(() => this.publish(null), 3600)
  }
  bind(p: PositionProjection, feed: ExecutionFeed, refresh: () => void, enabled: boolean) {
    this.projection = p
    this.feed = feed
    this.refreshPaper = refresh
    this.enabled = enabled
    const f = this.flight
    if (!f) return
    if (p.scope !== f.intent.scope) return this.finish()
    if (f.phase === 'return' || f.phase === 'absorb') return
    if (f.phase !== 'closing') {
      if (!enabled || !this.matches(f.intent)) this.cancel()
      return
    }
    if (p.sync !== 'ready' || !p.asOf || p.replay) return
    const row = p.positions.find(r => r.id === f.intent.row.id)
    // WalletRenderer consumes the incremental full-close event before this layout effect.
    // Reconnection snapshots may resolve a pending operation, never replay an impact.
    if (row?.status === 'closed') return this.finish()
    const ticket = feed.account?.manualTickets?.find(t => t.id === f.requestId && t.intervention === 'NET_DRAG')
    if (ticket) {
      if (ticket.status === 'failed' || ticket.status === 'cancelled' ||
          ticket.orderStatus === 'rejected' || ticket.orderStatus === 'cancelled') {
        this.reject(Number(ticket.filled) > 0 ? 'Redução parcial · saldo reconciliado' :
          ticket.reason || 'Fechamento recusado pelo executor')
      } else if (ticket.orderStatus === 'filled' && !row && f.intent.row.kind === 'exchange' &&
                 !feed.account?.positions.some(pos => pos.symbol === f.intent.row.symbol)) this.finish()
    } else if (f.uncertain && row && p.asOf > (f.sentAt ?? Infinity) + 60_000 && !feed.busy) {
      // A timeout alone never unlocks the lot. Require a subsequent fresh, tradable
      // snapshot with no outstanding ticket. Independent account writes may advance revision.
      const observed = proposal(p, feed, row.id)
      if (observed && observed.row.side === f.intent.row.side && observed.row.origin === f.intent.row.origin)
        this.reject('Resposta não confirmada · exposição reconciliada. Revise a posição.')
    }
  }
  capture(id: string) {
    if (this.flight || !this.enabled || !this.projection || !this.feed || !this.port?.target()) return null
    return proposal(this.projection, this.feed, id)
  }
  private matches(intent: Intent) {
    return !!this.projection && !!this.feed &&
      proposal(this.projection, this.feed, intent.row.id)?.fingerprint === intent.fingerprint
  }
  begin(intent: Intent | null, lift: Lift, pointer: Point, keyboard = false) {
    const net = this.port?.target()
    if (!intent || !net || !this.enabled || this.flight || !this.matches(intent)) {
      if (!this.flight) this.publish({ phase: 'error', text:
        this.projection?.mode === 'live' && !this.feed?.account?.netDragSupported ?
          'NET indisponível · confirme a atualização do executor desta conta' :
          'NET indisponível · verifique a posição e a Wallet' })
      return false
    }
    const { anchor } = lift
    this.flight = { ...lift, intent, keyboard, phase: 'drag', since: performance.now(),
      entered: null, point: { ...anchor }, start: { ...anchor }, pointer: { ...pointer },
      offset: { x: anchor.x - pointer.x, y: anchor.y - pointer.y } }
    this.publish({ phase: 'drag', text: 'Fechar 100% a mercado · mantenha 450 ms no NET · Esc cancela', keyboard })
    this.repaintField?.()
    this.port?.redraw(true)
    if (keyboard) this.move(net.x, net.y)
    return true
  }
  move(x: number, y: number) {
    const f = this.flight
    if (!f || (f.phase !== 'drag' && f.phase !== 'armed')) return
    f.pointer.x = x
    f.pointer.y = y
    this.check()
    this.port?.redraw(false)
  }
  check(now = performance.now()) {
    const f = this.flight
    if (!f || !['drag','armed','review'].includes(f.phase)) return false
    const net = this.port?.target()
    if (!net || !f.home()) { this.cancel(); return false }
    if (f.phase === 'review') return true
    if (f.keyboard) { f.pointer.x = net.x; f.pointer.y = net.y }
    if (!inside(net, f.pointer) || !this.port?.exposed(f.pointer)) {
      if (f.entered !== null) {
        clearTimeout(this.timer)
        f.entered = null
        if (f.phase === 'armed') {
          f.phase = 'drag'
          this.publish({ phase: 'drag', text: 'Mantenha sobre NET por 450 ms · Esc cancela' })
        }
      }
      return false
    }
    if (f.entered === null) {
      f.entered = now
      this.timer = setTimeout(() => { this.check(); this.port?.redraw(false) }, dwellMs + 1)
    }
    if (now - f.entered < dwellMs) return false
    if (f.phase !== 'armed') {
      f.phase = 'armed'
      const { row, action } = f.intent
      this.publish({ phase: 'armed', keyboard: f.keyboard,
        detail: f.keyboard ? [row.symbol, row.side.toUpperCase(), action.quantity, this.projection?.account].join(' · ') : undefined,
        text: (f.keyboard ? 'Enter' : 'Solte') + (f.intent.action.action === 'paper-close' ?
          ' para fechar 100% a mercado no Paper' : ' para revisar o fechamento Live') + ' · Esc cancela' })
    }
    return true
  }
  release() {
    const f = this.flight
    if (!f || (f.phase !== 'drag' && f.phase !== 'armed')) return
    if (!this.check() || !this.matches(f.intent)) return this.cancel()
    if (f.intent.action.action === 'paper-close') void this.send(f)
    else {
      f.phase = 'review'
      const { row, action } = f.intent
      const p = this.projection!
      this.publish({ phase: 'review', text: row.symbol + ' · ' + row.side.toUpperCase() + ' · 100% a mercado',
        detail: [p.venue, p.environment, action.accountId, action.quantity, 'reduce-only'].join(' · ') })
      this.port?.redraw(false)
    }
  }
  confirm = () => {
    const f = this.flight
    if (f?.phase === 'review') void this.send(f)
  }
  private async send(f: Flight) {
    if (!this.feed || !this.enabled || !this.port?.target() || !f.home() || !this.matches(f.intent)) {
      this.cancel()
      return
    }
    clearTimeout(this.timer)
    if (!globalThis.crypto?.randomUUID) {
      this.reject('Contexto seguro indisponível · fechamento não enviado')
      return
    }
    f.phase = 'closing'
    f.sentAt = Date.now()
    f.requestId = crypto.randomUUID()
    this.publish({ phase: 'closing', text: 'CLOSING · ' + f.intent.row.symbol + ' · aguardando conciliação' })
    this.port.redraw(false)
    let result: 'accepted' | 'rejected' | 'uncertain'
    try { result = await this.feed.submitNetClose(f.intent.action, f.requestId) }
    catch { result = 'uncertain' }
    if (this.flight !== f || f.phase !== 'closing') return
    if (result === 'rejected') {
      this.reject('Fechamento recusado · confira a exposição')
      if (f.intent.action.action === 'paper-close') this.refreshPaper?.()
      void this.feed.refresh()
    } else {
      f.uncertain = result === 'uncertain'
      if (f.uncertain) this.publish({ phase: 'closing', text: 'CLOSING · resposta incerta · conciliando' })
      if (f.intent.action.action === 'paper-close') this.refreshPaper?.()
      void this.feed.refresh()
    }
  }
  absorb(close: Closure, now: number, animate: boolean) {
    const f = this.flight
    if (f?.intent.row.id !== close.positionId || close.kind !== 'full-close' || !close.confirmed ||
        close.stream !== 'live-event' || close.after !== 0 || !(close.before > 0) ||
        close.symbol !== f.intent.row.symbol || close.side !== f.intent.row.side || close.origin !== f.intent.row.origin)
      return false
    if (f.phase === 'absorb') return true
    if (f.phase !== 'closing' || !close.closeRequestId || close.closeRequestId !== f.requestId) {
      this.finish()
      return false
    }
    if (animate) {
      f.phase = 'absorb'
      f.start = { ...f.point }
      f.since = now
      this.publish(null)
    } else this.finish()
    return true
  }
  private reject(text: string) {
    if (!this.flight) return
    this.flight.rejected = true
    this.returnHome()
    this.publish({ phase: 'error', text })
  }
  cancel = () => {
    if (this.flight && ['drag','armed','review'].includes(this.flight.phase)) this.returnHome()
  }
  private returnHome() {
    const f = this.flight!
    clearTimeout(this.timer)
    this.publish(null)
    if (!this.port?.target() || !f.home() || document.hidden) return this.finish()
    f.phase = 'return'
    f.start = { ...f.point }
    f.since = performance.now()
    this.port.redraw(false)
  }
  finish() {
    clearTimeout(this.timer)
    this.flight = null
    if (this.notice?.phase !== 'error') this.publish(null)
    this.repaintField?.()
    this.port?.redraw(true)
  }
  destroy() {
    clearTimeout(this.timer)
    clearTimeout(this.expiry)
    this.flight = null
    this.port = undefined
    this.repaintField = undefined
  }
}
