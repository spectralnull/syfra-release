import type { PositionObservation } from '../positions/observation'
import type { FieldPosition } from '../positions/types'

export const timing = Object.freeze({ gather: 145, flight: 770, hit: 990, spacing: 350, settle: 470 })
export type ImpactEvent = {
  generation: symbol
  id: string
  positionId: string
  kind: 'full-close' | 'partial-close' | 'open' | 'update'
  stream: 'live-event' | 'snapshot' | 'reconnect' | 'backfill'
  closeRequestId?: string
  confirmed: boolean
  before: number
  after: number
  pnl: number | null
}
export type Closure = ImpactEvent & Pick<FieldPosition, 'origin' | 'symbol' | 'side'>
type ObservedBook = Omit<PositionObservation, 'notices'>

/** Only the incremental, deduplicated stream emitted by observePositions can
 * trigger an impact. The raw history on projection.events is never a trigger. */
export function newWalletClosures(previous: ObservedBook | null, current: ObservedBook,
  generation: symbol): Closure[] {
  const { projection } = current
  const prior = previous?.projection
  const pending = prior?.pendingClose
  if (!previous || !prior || (prior.sync !== 'ready' && !pending) || projection.sync !== 'ready' ||
      previous.baseline === null || current.baseline === null || prior.asOf === null ||
      projection.asOf === null || projection.asOf < prior.asOf || prior.scope !== projection.scope ||
      prior.replay || projection.replay || !current.closes.length || current.closes === previous.closes) return []

  const open = new Map(prior.positions.filter(p => p.status === 'open').map(p => [p.id, p]))
  const since = prior.asOf
  const entries = new Map(projection.events.filter(e => e.kind === 'open' && e.time >= since &&
    !previous.seen.has(e.id)).map(e => [e.positionId, e.time]))
  const closed = new Map(projection.positions.filter(p => p.status === 'closed').map(p => [p.id, p]))
  const result: Closure[] = []
  for (const event of current.closes) {
    const row = closed.get(event.positionId)
    const lifted = pending && pending.row.id === row?.id ? pending : undefined
    if (!row || !row.id || !event.id || event.kind !== 'close' || previous.seen.has(event.id) ||
        !Number.isFinite(event.time) || row.closedAt !== event.time) continue
    // Only this ticket may bridge a fill that predates the provisional snapshot.
    const matched = lifted && row.closeRequestId === lifted.requestId && row.origin === lifted.row.origin
    if (event.time < (matched ? lifted.since : since)) continue
    const before = lifted?.row ?? open.get(row.id)
    if (before && (before.side !== row.side || before.symbol !== row.symbol ||
        before.openedAt !== row.openedAt)) continue
    // A complete, short-lived lot may be published within one poll.
    if (!before && (entries.get(row.id) ?? Infinity) > event.time) continue
    const quantity = before ? before.quantity : row.quantity
    if (quantity === null || !Number.isFinite(quantity) || quantity <= 0) continue
    // position_lifetime publishes total incoming quantity on a closed record.
    // Only its reconciled close fill (or matched Paper exit) proves zero left.
    result.push({ generation, id: event.id, positionId: row.id, symbol: row.symbol, origin: row.origin,
      side: row.side, kind: 'full-close', stream: 'live-event', confirmed: true,
      before: quantity, after: 0, pnl: row.netPnl, ...(row.closeRequestId && { closeRequestId: row.closeRequestId }) })
    closed.delete(row.id)
  }
  return result
}
