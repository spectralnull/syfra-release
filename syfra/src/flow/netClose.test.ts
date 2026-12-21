import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { ExecutionFeed } from '../execution/useExecution'
import { NetClose, pendingNetClose, proposal } from './netClose'
import { beginObservation, observePositions } from './positions/observation'
import { openPosition } from './positions/testFixtures'
import type { PositionProjection } from './positions/types'
import { newWalletClosures, type Closure } from './wallet/impacts'
import { ImpactQueue } from './wallet/WalletTransfers'

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('document', { hidden: false })
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

const anchor = { x: 20, y: 20, r: 18 }
const net = { x: 220, y: 80, r: 20 }
const lift = { anchor, home: () => anchor, unrealizedPnl: () => 0, draw: vi.fn() }
function fixture(venue: 'bybit' | 'bingx' | 'paper' = 'paper', result: 'accepted' | 'uncertain' | 'rejected' = 'accepted') {
  const g = new NetClose()
  const row = { ...openPosition, paperOpenedMs: openPosition.openedAt, nativeId: 'entry', closeRef: 'a'.repeat(64),
    rawQuantity: '1E-2' }
  const p: PositionProjection = { mode: venue === 'paper' ? 'paper' : 'live', scope: venue + '/desk',
    account: 'desk', venue: venue === 'bingx' ? 'BingX' : 'Bybit', environment: 'sim', sync: 'ready',
    asOf: Date.now(), portfolioOpenPnl: 12, positions: [row], events: [], closedAvailable: true, message: null }
  const submit = vi.fn(async () => result)
  const feed = { view: { venue, accountId: 'desk' }, submitNetClose: submit, refresh: vi.fn(),
    status: { live: { revision: 2 }, paper: { revision: 3, activeWalletId: 'desk', wallets: [{ id: 'desk', positions: 1 }] } },
    account: venue === 'paper' ? undefined : { accountTag: 'tag', id: 'desk', venue, environment: 'sim',
      connected: true, netDragSupported: true, positionCloseSupported: true, positionSnapshotMs: Date.now(),
      positions: [], manualTickets: [], positionField: { records: [{ ...row, quantity: '0.01', entryId: 'entry' }] } },
  } as unknown as ExecutionFeed
  const refresh = vi.fn()
  const bind = () => g.bind(p, feed, refresh, true)
  bind()
  g.port = { target: () => net, exposed: () => true, redraw: vi.fn() }
  const begin = () => {
    expect(g.begin(g.capture(row.id), lift, anchor)).toBe(true)
    g.move(net.x, net.y)
  }
  const drop = () => { begin(); vi.advanceTimersByTime(450); g.release() }
  return { g, row, feed, p, submit, bind, begin, drop, refresh }
}

it('requires 450 continuous milliseconds, including after leaving the target', () => {
  const { g, submit, begin } = fixture()
  begin()
  vi.advanceTimersByTime(449)
  g.move(net.x + 21, net.y)
  g.move(net.x + 20, net.y)
  vi.advanceTimersByTime(449)
  g.release()
  expect(g.flight?.phase).toBe('return')
  expect(submit).not.toHaveBeenCalled()
})

it.each(['scope', 'environment', 'accountTag', 'quantity', 'side', 'hidden', 'covered', 'stale', 'replay', 'revision', 'escape'])(
  'invalidates the pending gesture on %s', change => {
    const { g, row, p, bind, begin, feed, submit } = fixture('bingx')
    begin()
    vi.advanceTimersByTime(451)
    if (change === 'scope') p.scope = 'other'
    if (change === 'environment') p.environment = 'other'
    if (change === 'accountTag') feed.account!.accountTag = 'changed'
    if (change === 'quantity') row.quantity = .003
    if (change === 'side') row.side = 'short'
    if (change === 'hidden') g.port!.target = () => null
    if (change === 'covered') g.port!.exposed = () => false
    if (change === 'stale') p.sync = 'stale'
    if (change === 'replay') p.replay = true
    if (change === 'revision') feed.status!.live!.revision++
    if (change === 'escape') g.cancel()
    bind()
    g.release()
    g.confirm()
    expect(submit).not.toHaveBeenCalled()
  })

it.each(['bybit','bingx'] as const)('requires explicit confirmation and a current lot for %s', venue => {
  const { g, feed, submit, drop, row, p } = fixture(venue)
  drop()
  expect(submit).not.toHaveBeenCalled()
  expect(g.snapshot()?.phase).toBe('review')
  g.confirm()
  g.confirm()
  expect(submit).toHaveBeenCalledTimes(1)
  expect(submit).toHaveBeenCalledWith({ action: 'manual-close', orderType: 'market', positionRef: row.closeRef,
    accountId: 'desk', quantity: '0.01', side: 'long', intervention: 'NET_DRAG' }, g.flight!.requestId)
  expect(g.flight?.phase).toBe('closing')
  feed.account!.netDragSupported = false
  expect(proposal(p, feed, row.id)).toBeNull()
})

it('revalidates after the Live review and never treats key repetition as another confirmation', () => {
  const { g, feed, submit, drop } = fixture('bybit')
  drop()
  feed.view.accountId = 'different'
  g.confirm()
  expect(submit).not.toHaveBeenCalled()
})

function settling() {
  const { g, row, feed, p, drop, submit } = fixture('bingx')
  Object.assign(row, { venueLifetime: 'v1' })
  drop()
  g.confirm()
  const requestId = g.flight!.requestId!
  const ticket = { id: requestId, intervention: 'NET_DRAG', status: 'submitted', orderStatus: 'awaiting-fills',
    action: 'close', side: row.side, symbol: row.symbol, positionRef: row.closeRef, entryId: row.nativeId,
    positionOrigin: row.origin, limitPrice: null, quantity: '0.010', filled: '0.01' }
  Object.assign(feed.account!, { manualTickets: [ticket], positionField: { divergent: true, records: [] } })
  const venue = { ...row, kind: 'exchange' as const, origin: 'unknown' as const, id: 'exchange',
    nativeId: 'v1', closeRef: null, rawQuantity: '0.01000' }
  const stale: PositionProjection = { ...p, asOf: p.asOf! + 8, sync: 'stale', currentPositionSnapshot: true,
    message: 'divergent', positions: [venue] }
  const at = p.asOf! + 5
  const closed: PositionProjection = { ...p, asOf: at + 10, positions: [
    { ...row, status: 'closed', closedAt: at, closeRequestId: requestId }],
    events: [{ id: 'fill', kind: 'close', time: at, positionId: row.id }] }
  const match = (prior = p) => pendingNetClose(prior, stale, feed, g.flight)
  return { g, feed, p, stale, closed, venue, ticket, match, submit }
}

it('keeps the raw disputed venue row read-only and absorbs only one confirmed closing fill', () => {
  const { g, feed, p, stale, closed, venue, ticket, match, submit } = settling()
  const first = observePositions(beginObservation(p), stale, match())
  expect(first.projection.pendingClose?.requestId).toBe(ticket.id)
  expect(first.projection.positions).toEqual([venue])
  expect(first.projection.sync).toBe('stale')
  expect(proposal(first.projection, feed, venue.id)).toBeNull()
  const waiting = observePositions(first, stale, match(first.projection))
  expect(waiting.closes).toEqual([])
  const generation = Symbol()
  const other = { ...closed, positions: [{ ...closed.positions[0], closeRequestId: 'other' }] }
  expect(newWalletClosures(waiting, observePositions(waiting, other), generation)).toEqual([])
  const final = observePositions(waiting, closed)
  const events = newWalletClosures(waiting, final, generation)
  expect(events).toMatchObject([{ closeRequestId: ticket.id, after: 0, pnl: null }])
  expect(g.absorb(events[0], 10, true)).toBe(true)
  expect(newWalletClosures(final, observePositions(final, closed), generation)).toEqual([])
  expect(submit).toHaveBeenCalledTimes(1)
})

it.each(['scope', 'side', 'partial', 'precision', 'lifetime', 'shared', 'different entry', 'different ticket',
  'position ref', 'other exposure', 'history', 'timeout', 'transport'])('keeps real exposure visible on %s', reason => {
  const { p, stale, venue, ticket, feed, match } = settling()
  if (reason === 'scope') stale.scope = 'other'
  if (reason === 'side') venue.side = 'short'
  if (reason === 'partial') Object.assign(ticket, { orderStatus: 'partial', filled: '0.003' })
  if (reason === 'precision') venue.rawQuantity = '0.0100000000000000001'
  if (reason === 'lifetime') venue.nativeId = 'v2'
  if (reason === 'shared') p.positions.push({ ...p.positions[0], id: 'other' })
  if (reason === 'different entry') ticket.entryId = 'other'
  if (reason === 'different ticket') ticket.id = 'other'
  if (reason === 'position ref') ticket.positionRef = 'other'
  if (reason === 'other exposure') stale.positions.push({ ...venue, id: 'other', symbol: 'ETHUSDT' })
  if (reason === 'history') feed.account!.entryHold = 'fill-history-pending'
  if (reason === 'timeout') stale.asOf = p.asOf! + 120001
  if (reason === 'transport') feed.snapshotStale = true
  expect(match()).toBeUndefined()
  const result = observePositions(beginObservation(p), stale, match())
  expect(result.projection).toBe(stale)
  expect(result.baseline).toBeNull()
})

it('resets an in-flight close cursor on disconnection, timeout or visibility loss', () => {
  const { p, stale, closed, match } = settling()
  const pending = observePositions(beginObservation(p), stale, match())
  const lost = observePositions(pending, { ...stale, currentPositionSnapshot: false, sync: 'disconnected' })
  expect(lost.projection.pendingClose).toBeUndefined()
  expect(observePositions(lost, closed).closes).toEqual([])
  expect(observePositions({ ...pending, baseline: null }, closed).closes).toEqual([])
  expect(observePositions(pending, { ...closed, asOf: p.asOf! + 120001 }).closes).toEqual([])
})

function closure(request?: string, pnl: number | null = 0): Closure {
  return { id: 'fill', positionId: openPosition.id, generation: Symbol(), kind: 'full-close',
    stream: 'live-event', confirmed: true, before: .01, after: 0, origin: 'monitor', symbol: 'BTCUSDT',
    side: 'long', pnl, closeRequestId: request }
}

it.each([10, -3, 0, null])('absorbs only a full, attributed Paper exit, net result %s', async pnl => {
  const { g, drop, submit, refresh, row } = fixture()
  drop()
  await Promise.resolve()
  expect(submit).toHaveBeenCalledWith(expect.objectContaining({ walletId: 'desk', openedMs: row.openedAt,
    strategyId: row.strategyId, campaignId: row.campaignId, quantity: '0.01', side: row.side, intervention: 'NET_DRAG' }),
    g.flight!.requestId)
  expect(refresh).toHaveBeenCalled()
  const event = closure(g.flight!.requestId, pnl)
  const q = new ImpactQueue(event.generation)
  expect(g.absorb({ ...event, kind: 'partial-close', after: .002 }, 0, true)).toBe(false)
  expect(g.absorb({ ...event, stream: 'reconnect' }, 0, true)).toBe(false)
  expect(g.flight?.phase).toBe('closing')
  expect(g.absorb(event, 100, true)).toBe(true)
  expect(g.flight?.phase).toBe('absorb')
  expect(q.push(event, 100, null, true, false, 100, true)).toBe('local')
  expect(q.push(event, 101, null, true, false, 100, true)).toBe('duplicate')
  expect(q.active).toHaveLength(1)
  const hit = q.active[0]
  expect(hit.power).toBe(pnl == null ? .24 : Math.min(1, .24 + 12 * Math.abs(pnl) / 100))
  const [r, green, b] = hit.color
  if (pnl === 0) expect(b).toBeGreaterThan(green)
  if (pnl && pnl > 0) expect(green).toBeGreaterThan(r)
  if (pnl && pnl < 0) expect(r).toBeGreaterThan(green)
})

it('preserves the external meteor when a stop wins the race', () => {
  const { g, submit, begin } = fixture()
  begin()
  const e = closure()
  expect(g.absorb(e, 0, true)).toBe(false)
  expect(new ImpactQueue(e.generation).push(e, 0, anchor)).toBe('flight')
  g.release()
  expect(submit).not.toHaveBeenCalled()
})

it('keeps a timeout locked until a later reconciliation, without automatic retries', async () => {
  const { g, submit, p, bind, drop, row, feed } = fixture('paper', 'uncertain')
  drop()
  await Promise.resolve()
  vi.advanceTimersByTime(90_000)
  bind()
  expect(g.capture(row.id)).toBeNull()
  expect(g.flight?.phase).toBe('closing')
  p.asOf = Date.now()
  feed.status!.paper!.revision++
  bind()
  expect(g.snapshot()?.phase).toBe('error')
  expect(submit).toHaveBeenCalledTimes(1)
})

it('keeps a partial open while the ticket is pending and reconciles its cancellation', async () => {
  const { g, row, feed, bind, drop, submit } = fixture('bybit', 'uncertain')
  drop()
  g.confirm()
  await Promise.resolve()
  const ticket = { id: g.flight!.requestId, intervention: 'NET_DRAG', status: 'submitted', orderStatus: 'partial', filled: '.003' }
  Object.assign(feed.account!, { manualTickets: [ticket] })
  row.quantity = .007
  bind()
  expect(g.flight?.phase).toBe('closing')
  ticket.orderStatus = 'cancelled'
  bind()
  expect(g.snapshot()?.text).toContain('parcial')
  expect(submit).toHaveBeenCalledTimes(1)
})

it('reports a definitive rejection even if the target is hidden after submission', async () => {
  const { g, drop } = fixture('paper', 'rejected')
  drop()
  g.port!.target = () => null
  await Promise.resolve()
  expect(g.snapshot()?.phase).toBe('error')
  expect(g.flight).toBeNull()
})
